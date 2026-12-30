import csv
import json
from collections import Counter, defaultdict

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction as db_transaction
from django.db.models import Q
from django.http import HttpResponse, HttpResponseRedirect
from django.urls import reverse
from django.utils.dateparse import parse_date
from django.utils.translation import gettext as _
from django.views import generic

from silverstrike import forms
from silverstrike import importers
from silverstrike import models
from silverstrike import suggestions


def _update_account(account, data):
    ibans = json.loads(account.import_ibans)
    names = json.loads(account.import_names)
    save = False
    if data.iban and data.iban not in ibans:
        ibans.append(data.iban)
        account.import_ibans = json.dumps(ibans)
        save = True
    if data.account and data.account not in names:
        names.append(data.account)
        account.import_names = json.dumps(names)
        save = True
    if save:
        account.save()


class ImportView(LoginRequiredMixin, generic.TemplateView):
    template_name = 'silverstrike/import.html'


class ImportUploadView(LoginRequiredMixin, generic.edit.CreateView):
    model = models.ImportFile
    form_class = forms.ImportUploadForm
    template_name = 'silverstrike/import_upload.html'

    def form_valid(self, form):
        self.object = form.save()
        error = None
        try:
            importer = importers.IMPORTERS[int(self.object.importer)]
            if not importer.import_transactions(self.object.file.path):
                error = _('No transactions were found in this file. Is the right importer selected?')
        except ValueError as e:
            error = str(e)
        if error:
            self.object.file.delete(save=False)
            self.object.delete()
            self.object = None
            form.add_error('file', error)
            return self.form_invalid(form)
        return HttpResponseRedirect(
            reverse('import_process', args=[self.object.pk]))


class ImportProcessView(LoginRequiredMixin, generic.TemplateView):
    template_name = 'silverstrike/import_configure_upload.html'

    def get_context_data(self, **kwargs):
        context = super(ImportProcessView, self).get_context_data(**kwargs)
        file = models.ImportFile.objects.get(uuid=self.kwargs['uuid'])
        importer = file.importer
        iban_accounts = dict()
        names = defaultdict(set)
        similar_names = defaultdict(set)
        account_names = defaultdict(list)
        accounts = list(models.Account.objects.all())
        for a in accounts:
            try:
                for iban in json.loads(a.import_ibans):
                    iban_accounts[iban] = a
            except json.decoder.JSONDecodeError:
                pass
            try:
                for name in json.loads(a.import_names):
                    names[name].add(a)
                    similar_names[suggestions.normalize_description(name)].add(a)
                    account_names[a.id].append(name)
            except json.decoder.JSONDecodeError:
                pass
        context['data'] = importers.IMPORTERS[importer].import_transactions(file.file.path)
        for datum in context['data']:
            candidates = names.get(datum.account, set())
            if datum.iban and datum.iban in iban_accounts:
                datum.suggested_account = iban_accounts[datum.iban]
                candidates = candidates | {datum.suggested_account}
            elif len(candidates) == 1:
                datum.suggested_account = next(iter(candidates))
            elif not candidates:
                self._guess_account(datum, similar_names)
            # guesses are not included, they must not mark a row as duplicate
            datum.candidate_ids = {a.id for a in candidates}
        self._flag_duplicates(file, context['data'])
        # rows with an edited date can't be recognized by comparing transactions
        for i in self.request.session.get(self._session_key(file), []):
            context['data'][i].ignore = True

        context['recurrences'] = models.RecurringTransaction.objects.exclude(
            interval=models.RecurringTransaction.DISABLED).order_by('title')
        context['categories'] = models.Category.objects.filter(active=True)
        last_categories = suggestions.last_used_categories()
        context['account_categories'] = self._categories_by_name(accounts, last_categories)
        matched = {datum.suggested_account.id for datum in context['data'] if hasattr(datum, 'suggested_account')}
        titles = suggestions.used_titles(matched)
        for datum in context['data']:
            datum.suggested_title = datum.account
            if hasattr(datum, 'suggested_account'):
                account_id = datum.suggested_account.id
                datum.suggested_category = last_categories.get(account_id)
                datum.suggested_title = suggestions.suggest_title(
                    datum.account, account_names[account_id], titles[account_id])
        return context

    @staticmethod
    def _guess_account(datum, similar_names):
        description = suggestions.normalize_description(datum.account)
        accounts = similar_names.get(description, set()) if description else set()
        if len(accounts) == 1:
            datum.suggested_account = next(iter(accounts))
            datum.is_guess = True

    @staticmethod
    def _categories_by_name(accounts, last_categories):
        """
        The suggestion for every name that can be entered. It is None for personal accounts, because
        transfers have no category. Names are resolved in the same order as in find_account.
        """
        categories = {}
        for account in sorted(accounts, key=lambda a: (a.name != a.name.strip(), a.account_type, a.pk)):
            if account.account_type == models.AccountType.PERSONAL:
                categories.setdefault(account.name.strip(), None)
            elif account.account_type == models.AccountType.FOREIGN:
                categories.setdefault(account.name.strip(), last_categories.get(account.pk, ''))
        return categories

    @staticmethod
    def _session_key(file):
        return 'imported-rows-{}'.format(file.pk)

    @staticmethod
    def _flag_duplicates(file, data):
        """
        Every existing transaction accounts for one row only, so a second identical
        purchase on the same day is still imported.
        """
        if not data:
            return
        dates = [datum.transaction_date for datum in data]
        existing = Counter()
        for t in models.Transaction.objects.date_range(min(dates), max(dates)).filter(
                Q(src_id=file.account_id) | Q(dst_id=file.account_id)):
            if t.src_id == file.account_id:
                existing[(t.dst_id, t.date, '{:.2f}'.format(-t.amount))] += 1
            else:
                existing[(t.src_id, t.date, '{:.2f}'.format(t.amount))] += 1
        for datum in data:
            for account_id in datum.candidate_ids:
                key = (account_id, datum.transaction_date, '{:.2f}'.format(datum.amount))
                if existing[key] > 0:
                    existing[key] -= 1
                    datum.ignore = True
                    break

    @staticmethod
    def _get_account(name):
        # names are only unique per account type
        account = forms.find_account(
            models.Account.objects.exclude(account_type=models.AccountType.SYSTEM), name)
        return account or models.Account.objects.create(
            name=name, account_type=models.AccountType.FOREIGN)

    # all or nothing: a failure must not leave half of the statement imported.
    # This is also a lot faster than committing every single row.
    @db_transaction.atomic
    def post(self, request, *args, **kwargs):
        file = models.ImportFile.objects.get(uuid=self.kwargs['uuid'])
        importer = file.importer
        data = importers.IMPORTERS[importer].import_transactions(file.file.path)
        accounts = dict()
        # anything else that is submitted was deleted or disabled meanwhile
        categories = {str(pk): pk for pk in models.Category.objects.filter(
            active=True).values_list('pk', flat=True)}
        splits = []
        imported = []
        skipped = 0
        for i in range(len(data)):
            title = request.POST.get('title-{}'.format(i), '').strip()[:64]
            account = request.POST.get('account-{}'.format(i), '').strip()[:64].rstrip()
            recurrence = int(request.POST.get('recurrence-{}'.format(i), '-1'))
            ignore = request.POST.get('ignore-{}'.format(i), '')
            book_date = data[i].book_date
            amount = float(data[i].amount)
            if ignore or amount == 0:
                continue
            try:
                date = parse_date(request.POST.get('date-{}'.format(i)) or data[i].transaction_date.isoformat())
            except ValueError:
                date = None
            if not (title and account and date):
                skipped += 1
                continue
            if account not in accounts:
                accounts[account] = self._get_account(account)
            account = accounts[account]
            _update_account(account, data[i])
            if data[i].iban and not account.iban:
                account.iban = data[i].iban
                account.save()
            transaction = models.Transaction()
            category_id = None
            if account.account_type == models.AccountType.PERSONAL:
                transaction.transaction_type = models.Transaction.TRANSFER
                if amount < 0:
                    transaction.src_id = file.account_id
                    transaction.dst = account
                else:
                    transaction.src = account
                    transaction.dst_id = file.account_id
            elif account.account_type == models.AccountType.FOREIGN:
                category_id = categories.get(request.POST.get('category-{}'.format(i)))
                if amount < 0:
                    transaction.transaction_type = models.Transaction.WITHDRAW
                    transaction.src_id = file.account_id
                    transaction.dst = account
                else:
                    transaction.transaction_type = models.Transaction.DEPOSIT
                    transaction.dst_id = file.account_id
                    transaction.src = account
            transaction.title = title
            transaction.date = date
            transaction.amount = abs(amount)
            transaction.notes = data[i].notes

            if recurrence > 0:
                transaction.recurrence_id = recurrence
            transaction.save()

            splits.append(models.Split(
                title=title,
                amount=amount,
                date=book_date,
                transaction=transaction,
                category_id=category_id,
                account_id=file.account_id,
                opposing_account=account
                ))
            splits.append(models.Split(
                title=title,
                amount=-amount,
                date=date,
                transaction=transaction,
                category_id=category_id,
                account=account,
                opposing_account_id=file.account_id
                ))
            imported.append(i)
        models.Split.objects.bulk_create(splits)
        messages.success(request, _('%(count)d transactions imported.') % {'count': len(imported)})
        session_key = self._session_key(file)
        if skipped:
            request.session[session_key] = request.session.get(session_key, []) + imported
            messages.warning(request, _(
                '%(count)d transactions were NOT imported because the account, title '
                'or a valid date is missing. '
                'Fill them in below and import again; rows that are already imported are '
                'marked as ignored.') % {'count': skipped})
            return HttpResponseRedirect(reverse('import_process', args=[file.pk]))
        request.session.pop(session_key, None)
        return HttpResponseRedirect('/')


class ImportFireflyView(LoginRequiredMixin, generic.edit.CreateView):
    model = models.ImportFile
    fields = ['file']
    template_name = 'silverstrike/import_upload.html'

    def form_valid(self, form):
        self.object = form.save()
        importers.firefly.import_firefly(self.object.file.path)
        return HttpResponseRedirect(reverse('index'))


class ExportView(LoginRequiredMixin, generic.edit.FormView):
    template_name = 'silverstrike/export.html'
    form_class = forms.ExportForm

    def form_valid(self, form):
        response = HttpResponse(content_type='text/csv')

        splits = models.Split.objects.date_range(
            form.cleaned_data['start'], form.cleaned_data['end']).transfers_once()
        splits = splits.filter(account__in=form.cleaned_data['accounts'])
        csv_writer = csv.writer(response, delimiter=';')
        headers = [
            'account',
            'opposing_account',
            'date',
            'amount',
            'category'
            ]
        csv_writer.writerow(headers)
        for split in splits.values_list('account__name', 'opposing_account__name',
                                        'date', 'amount', 'category__name'):
            csv_writer.writerow(split)

        response['Content-Disposition'] = 'attachment; filename=export.csv'
        return response
