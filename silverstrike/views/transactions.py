from datetime import date
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.utils.translation import gettext as _
from django.views import generic

from silverstrike.forms import DepositForm, TransactionFormSet, TransferForm, WithdrawForm
from silverstrike.models import AccountType, Split, Transaction


def get_simple_pair(splits):
    """
    Returns the negative and the positive split if the splits of a transaction only move one amount
    between two accounts. Everything else can't be shown by the normal edit page, the result is None.
    """
    if len(splits) != 2:
        return None
    negative, positive = sorted(splits, key=lambda split: split.amount)
    if (positive.amount > 0 and negative.amount == -positive.amount
            and negative.account_id == positive.opposing_account_id
            and negative.opposing_account_id == positive.account_id):
        return negative, positive
    return None


def get_simple_pair_of(transaction):
    return get_simple_pair(transaction.splits.select_related('account', 'opposing_account', 'category'))


def get_shown_category_and_date(pair):
    """
    The splits may have different categories and dates. Lists and reports use the split of the
    personal account, and the negative one of a transfer.
    """
    used, mirrored = pair if pair[0].account.is_personal else reversed(pair)
    return used.category or mirrored.category, used.date


class TransactionDetailView(LoginRequiredMixin, generic.DetailView):
    model = Transaction
    context_object_name = 'transaction'

    def get_context_data(self, **kwargs):
        context = super(TransactionDetailView, self).get_context_data(**kwargs)
        context['menu'] = 'transactions'
        context['splits'] = self.object.splits.transfers_once().select_related(
            'account', 'opposing_account', 'category')
        context['is_simple'] = get_simple_pair_of(self.object) is not None
        return context


class TransactionDeleteView(LoginRequiredMixin, generic.edit.DeleteView):
    model = Transaction
    success_url = reverse_lazy('accounts')

    def get_context_data(self, **kwargs):
        context = super(TransactionDeleteView, self).get_context_data(**kwargs)
        context['menu'] = 'transactions'
        return context


class TransactionIndex(LoginRequiredMixin, generic.ListView):
    template_name = 'silverstrike/transaction_overview.html'
    context_object_name = 'transactions'
    model = Split
    paginate_by = 50

    def get_queryset(self):
        queryset = super().get_queryset().filter(
            account__account_type=AccountType.PERSONAL).select_related(
            'account', 'opposing_account', 'category', 'transaction')

        if 'category' in self.request.GET:
            queryset = queryset.filter(category_id=self.request.GET['category'])
        if 'recurrence' in self.request.GET:
            queryset = queryset.filter(transaction__recurrence_id=self.request.GET['recurrence'])
        if 'account' in self.request.GET:
            queryset = queryset.filter(account_id=self.request.GET['account'])
        elif 'opposing_account' in self.request.GET:
            queryset = queryset.filter(opposing_account_id=self.request.GET['opposing_account'])
        else:
            queryset = queryset.transfers_once()
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['menu'] = 'transactions'
        context['submenu'] = 'all'
        return context


class TransactionCreate(LoginRequiredMixin, generic.edit.CreateView):
    model = Transaction
    template_name = 'silverstrike/transaction_edit.html'
    # what "Save and add another" passes on to the next form
    kept_fields = {
        'transfer': ('date', 'src', 'dst'),
        'withdraw': ('date', 'src'),
        'deposit': ('date', 'dst'),
    }

    def dispatch(self, request, *args, **kwargs):
        self.type = kwargs.pop('type', None)
        return super(TransactionCreate, self).dispatch(request, *args, **kwargs)

    def get_form_class(self):
        if self.type == 'transfer':
            return TransferForm
        elif self.type == 'withdraw':
            return WithdrawForm
        else:
            return DepositForm

    def get_initial(self):
        initial = super().get_initial()
        fields = self.get_form_class().base_fields
        for name in self.kept_fields[self.type]:
            try:
                value = fields[name].clean(self.request.GET.get(name))
            except ValidationError:
                # missing, invalid or not selectable, the form shows its default
                continue
            initial[name] = value
        return initial

    def form_valid(self, form):
        response = super().form_valid(form)
        if 'add_another' not in self.request.POST:
            return response
        messages.success(self.request, _('Transaction "%(title)s" saved.') % {'title': self.object.title})
        kept = {'date': self.object.date, 'src': self.object.src_id, 'dst': self.object.dst_id}
        return HttpResponseRedirect('{}?{}'.format(
            reverse(self.type + '_new'),
            urlencode({name: kept[name] for name in self.kept_fields[self.type]})))

    def get_context_data(self, **kwargs):
        context = super(TransactionCreate, self).get_context_data(**kwargs)
        context['menu'] = 'transactions'
        context['submenu'] = self.type
        context['can_add_another'] = True
        return context


class TransactionDuplicateView(TransactionCreate):
    """A create form that is filled with the values of an existing transaction"""
    types = {
        Transaction.TRANSFER: 'transfer',
        Transaction.WITHDRAW: 'withdraw',
        Transaction.DEPOSIT: 'deposit',
    }

    def get_form(self, form_class=None):
        self.original = get_object_or_404(
            Transaction, pk=self.kwargs['pk'], transaction_type__in=self.types)
        self.pair = get_simple_pair_of(self.original)
        if self.pair is None:
            raise Http404
        self.type = self.types[self.original.transaction_type]
        self.category = get_shown_category_and_date(self.pair)[0]
        form = super().get_form(form_class)
        form.offer_category(self.category)
        return form

    def get_initial(self):
        negative, positive = self.pair
        # The foreign account is a text field, which shows the name of the account. An inactive
        # personal account is not a choice, so none is selected and the user has to pick one.
        return {
            'title': self.original.title,
            'src': negative.account,
            'dst': positive.account,
            'amount': positive.amount,
            'date': date.today(),
            'category': self.category,
            'notes': self.original.notes,
        }


class TransactionUpdateView(LoginRequiredMixin, generic.edit.UpdateView):
    template_name = 'silverstrike/transaction_edit.html'
    model = Transaction

    def get(self, request, *args, **kwargs):
        return self._redirect_to_splits() or generic.edit.ProcessFormView.get(self, request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        return self._redirect_to_splits() or generic.edit.ProcessFormView.post(self, request, *args, **kwargs)

    def _redirect_to_splits(self):
        self.object = self.get_object()
        pair = get_simple_pair_of(self.object)
        if pair is None:
            return redirect('split_update', pk=self.object.pk)
        self.transaction = pair[1]
        self.category, self.value_date = get_shown_category_and_date(pair)

    def get_initial(self):
        initial = super().get_initial()
        initial['src'] = self.transaction.opposing_account.pk
        initial['dst'] = self.transaction.account.pk
        if self.object.transaction_type == Transaction.WITHDRAW:
            initial['dst'] = self.transaction.account
        elif self.object.transaction_type == Transaction.DEPOSIT:
            initial['src'] = self.transaction.opposing_account
        initial['amount'] = self.transaction.amount
        initial['category'] = self.category
        initial['value_date'] = self.value_date
        return initial

    def get_queryset(self):
        queryset = super(TransactionUpdateView, self).get_queryset()
        return queryset.exclude(transaction_type=Transaction.SYSTEM)

    def get_form_class(self):
        if self.object.transaction_type == Transaction.WITHDRAW:
            return WithdrawForm
        elif self.object.transaction_type == Transaction.DEPOSIT:
            return DepositForm
        else:
            return TransferForm

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        form.offer_category(self.category)
        return form

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['menu'] = 'transactions'
        return context


class SplitFormMixin:
    model = Transaction
    template_name = 'silverstrike/transaction_split_form.html'
    formset_class = TransactionFormSet
    fields = '__all__'

    def get_formset(self, form):
        kwargs = self.get_form_kwargs()
        kwargs['instance'] = form.instance
        return self.formset_class(**kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if 'formset' not in context:
            # bound to the submitted data if there is any, so errors and entered rows are shown
            context['formset'] = self.get_formset(context['form'])
        return context

    def form_valid(self, form):
        formset = self.get_formset(form)
        if not formset.is_valid():
            return self.render_to_response(self.get_context_data(form=form, formset=formset))
        with transaction.atomic():
            self.object = form.save()
            formset.save()
        return HttpResponseRedirect(self.get_success_url())


class SplitCreate(LoginRequiredMixin, SplitFormMixin, generic.edit.CreateView):
    pass


class SplitUpdate(LoginRequiredMixin, SplitFormMixin, generic.edit.UpdateView):
    pass
