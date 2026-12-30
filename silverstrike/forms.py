from django import forms
from django.core.exceptions import ValidationError
from django.db import transaction as db_transaction
from django.db.models import Q
from django.db.models.functions import Trim
from django.utils.translation import gettext as _, gettext_lazy

from silverstrike import importers, models


def find_account(accounts, name):
    """
    Returns the account with this name. Input is trimmed, but the stored names may not be, so if there
    is none it returns the first one that only differs by surrounding spaces, or None.
    """
    accounts = accounts.order_by('account_type', 'pk')
    return (accounts.filter(name=name).first()
            or accounts.annotate(trimmed_name=Trim('name')).filter(trimmed_name=name).first())


class ImportUploadForm(forms.ModelForm):
    class Meta:
        model = models.ImportFile
        fields = ['file', 'account', 'importer']
    account = forms.ModelChoiceField(queryset=models.Account.objects.personal().active())
    importer = forms.ChoiceField(choices=enumerate(importers.IMPORTER_NAMES))


class ForeignAccountForm(forms.ModelForm):
    class Meta:
        model = models.Account
        fields = ['name']

    def clean_name(self):
        name = self.cleaned_data['name']
        if models.Account.objects.filter(name=name,
                                         account_type=models.AccountType.FOREIGN).exists():
            raise ValidationError(_('An account with this name already exists'))
        return name


class AccountCreateForm(forms.ModelForm):
    class Meta:
        model = models.Account
        fields = ['name', 'initial_balance', 'active', 'show_on_dashboard']

    initial_balance = forms.DecimalField(max_digits=10, decimal_places=2, initial=0)

    def clean_name(self):
        name = self.cleaned_data['name']
        if models.Account.objects.filter(name=name,
                                         account_type=models.AccountType.PERSONAL).exists():
            raise ValidationError(_('An account with this name already exists'))
        return name

    def save(self, commit=True):
        account = super(AccountCreateForm, self).save(commit)
        if self.cleaned_data['initial_balance']:
            account.set_initial_balance(self.cleaned_data['initial_balance'])
        return account


class AccountUpdateForm(forms.ModelForm):
    class Meta:
        model = models.Account
        fields = ['name', 'active', 'show_on_dashboard']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.is_personal:
            del self.fields['active']
            del self.fields['show_on_dashboard']

    def clean_name(self):
        # the account type is not part of the form, so the model's unique check is skipped
        name = self.cleaned_data['name']
        if models.Account.objects.filter(
                name=name, account_type=self.instance.account_type).exclude(pk=self.instance.pk).exists():
            raise ValidationError(_('An account with this name already exists'))
        return name


class BudgetForm(forms.Form):
    budget_id = forms.IntegerField()
    category_id = forms.IntegerField()
    category_name = forms.CharField(max_length=64)
    spent = forms.CharField(max_length=32)
    amount = forms.DecimalField(max_digits=10, decimal_places=2, min_value=0)
    # the amount the page was loaded with, the budget may have changed since
    original_amount = forms.DecimalField(required=False)
    # the amount of every month without a budget, stored in the category
    monthly_budget = forms.DecimalField(max_digits=10, decimal_places=2, min_value=0, required=False)
    original_monthly_budget = forms.DecimalField(required=False)
    left = forms.CharField(max_length=32)
    month = forms.DateField()

    @property
    def is_override(self):
        """Whether the month had an amount instead of the monthly budget when the page was loaded"""
        return (str(self['budget_id'].value()) != '-1'
                and self['original_monthly_budget'].value() not in (None, ''))

    def save(self, category):
        """The category has to be up to date, the page may be outdated"""
        amount = self.cleaned_data['amount']
        original_amount = self.cleaned_data['original_amount']
        monthly_budget = self.cleaned_data['monthly_budget']
        monthly_budget_changed = monthly_budget != self.cleaned_data['original_monthly_budget']
        if monthly_budget_changed:
            category.monthly_budget = monthly_budget
            category.save(update_fields=['monthly_budget', 'last_modified'])

        # a new budget may exist by now, an existing one may be gone
        key = {'category_id': category.id, 'month': self.cleaned_data['month']}
        if amount == original_amount:
            if monthly_budget_changed and amount == category.default_budget:
                # the month no longer differs, so it doesn't need its own budget
                models.Budget.objects.filter(**key, amount=amount).delete()
        elif amount != category.default_budget:
            models.Budget.objects.update_or_create(**key, defaults={'amount': amount})
        elif original_amount is not None:
            models.Budget.objects.filter(**key).delete()
        else:
            # without the original amount the row may be untouched, only delete what it was loaded for
            models.Budget.objects.filter(id=self.cleaned_data['budget_id']).delete()


BudgetFormSet = forms.formset_factory(BudgetForm, extra=0)


class TransactionForm(forms.ModelForm):
    class Meta:
        model = models.Transaction
        fields = ['title', 'src', 'dst',
                  'amount', 'date', 'value_date', 'category', 'notes']

    amount = forms.DecimalField(max_digits=10, decimal_places=2, min_value=0.01)
    category = forms.ModelChoiceField(
        queryset=models.Category.objects.exclude(active=False).order_by('name'), required=False)
    value_date = forms.DateField(required=False)

    src = forms.ModelChoiceField(queryset=models.Account.objects.filter(
        account_type=models.AccountType.PERSONAL, active=True))
    dst = forms.ModelChoiceField(queryset=models.Account.objects.filter(
        account_type=models.AccountType.PERSONAL, active=True))

    def offer_category(self, category):
        """
        Adds a category that is already in use to the choices. If it is inactive it would be missing,
        and saving the form would remove it.
        """
        if category and not category.active:
            self.fields['category'].queryset = models.Category.objects.filter(
                Q(active=True) | Q(pk=category.pk)).order_by('name')

    def save(self, commit=True):
        # Imported transactions have the booking date on one split and the transaction date on the
        # other. The form shows only one of them, so both are kept unless it was changed.
        keep_dates = (self.instance.pk and self.cleaned_data.get('value_date')
                      and 'value_date' not in self.changed_data)
        transaction = super().save(commit)
        self._save_split(transaction, keep_dates, amount=-transaction.amount,
                         account=transaction.src, opposing_account=transaction.dst)
        self._save_split(transaction, keep_dates, amount=transaction.amount,
                         account=transaction.dst, opposing_account=transaction.src)
        return transaction

    def _save_split(self, transaction, keep_date, amount, **accounts):
        values = {'amount': amount, 'title': transaction.title,
                  'category': self.cleaned_data['category'], **accounts}
        with_date = {**values, 'date': self.cleaned_data.get('value_date') or transaction.date}
        side = {'amount__lt': 0} if amount < 0 else {'amount__gt': 0}
        models.Split.objects.update_or_create(
            transaction=transaction, **side,
            defaults=values if keep_date else with_date, create_defaults=with_date)


class TransferForm(TransactionForm):
    def clean(self):
        super().clean()
        self.instance.transaction_type = models.Transaction.TRANSFER
        src = self.cleaned_data.get('src')
        if src and src == self.cleaned_data.get('dst'):
            error = 'source and destination account have to be different'
            self.add_error('dst', error)
            self.add_error('src', error)


class ForeignAccountTransactionForm(TransactionForm):
    """
    One of the accounts is entered by name, and created on saving if it doesn't exist.
    Its field is not in Meta.fields, because the name can't be assigned to the instance.
    """
    foreign_account_field = None

    @db_transaction.atomic
    def save(self, commit=True):
        name = self.cleaned_data[self.foreign_account_field]
        account = find_account(models.Account.objects.foreign(), name)
        if not account:
            account, _ = models.Account.objects.get_or_create(
                name=name, account_type=models.AccountType.FOREIGN)
        setattr(self.instance, self.foreign_account_field, account)
        return super().save(commit)


class WithdrawForm(ForeignAccountTransactionForm):
    class Meta(TransactionForm.Meta):
        fields = [name for name in TransactionForm.Meta.fields if name != 'dst']

    foreign_account_field = 'dst'
    dst = forms.CharField(max_length=64, label=_('Debitor'),
                          widget=forms.TextInput(attrs={'autocomplete': 'off'}))

    def clean(self):
        super().clean()
        self.instance.transaction_type = models.Transaction.WITHDRAW


class DepositForm(ForeignAccountTransactionForm):
    class Meta(TransactionForm.Meta):
        fields = [name for name in TransactionForm.Meta.fields if name != 'src']

    foreign_account_field = 'src'
    src = forms.CharField(max_length=64, label=_('Creditor'),
                          widget=forms.TextInput(attrs={'autocomplete': 'off'}))

    def clean(self):
        super().clean()
        self.instance.transaction_type = models.Transaction.DEPOSIT


class RecurringTransactionForm(forms.ModelForm):
    class Meta:
        model = models.RecurringTransaction
        fields = ['title', 'date', 'amount', 'src', 'dst', 'category',
                  'interval', 'multiplier', 'weekend_handling', 'usual_month_day']

    # inactive accounts are included, an existing recurrence may use one
    src = forms.ModelChoiceField(queryset=models.Account.objects.exclude(
        account_type=models.AccountType.SYSTEM))
    dst = forms.ModelChoiceField(queryset=models.Account.objects.exclude(
        account_type=models.AccountType.SYSTEM))

    def clean_amount(self):
        amount = self.cleaned_data['amount']
        if amount < 0:
            raise forms.ValidationError(_('Amount has to be positive'))
        return amount

    def clean(self):
        super(RecurringTransactionForm, self).clean()
        src = self.cleaned_data.get('src')
        dst = self.cleaned_data.get('dst')
        if not src or not dst:
            # they have their own errors
            return
        if src == dst:
            error = _('source and destination account have to be different')
            self.add_error('src', error)
            self.add_error('dst', error)
            return
        if src.account_type == models.AccountType.PERSONAL:
            if dst.account_type == models.AccountType.PERSONAL:
                self.transaction_type = models.Transaction.TRANSFER
            else:
                self.transaction_type = models.Transaction.WITHDRAW
        elif dst.account_type == models.AccountType.PERSONAL:
            self.transaction_type = models.Transaction.DEPOSIT
        else:
            raise forms.ValidationError(
                _('You are trying to create a transaction between two foreign accounts'))

    def save(self, commit=False):
        recurrence = super(RecurringTransactionForm, self).save(commit=False)
        recurrence.transaction_type = self.transaction_type
        recurrence.save()
        return recurrence


class ReconcilationForm(forms.ModelForm):
    class Meta:
        model = models.Transaction
        fields = ['title', 'balance', 'notes']

    balance = forms.DecimalField(max_digits=10, decimal_places=2, required=True,
                                 label=_('Actual balance'))

    def __init__(self, *args, **kwargs):
        self.account = kwargs.pop('account')
        super(ReconcilationForm, self).__init__(*args, **kwargs)

    def save(self, commit=True):
        transaction = super().save(False)
        transaction.transaction_type = models.Transaction.SYSTEM
        transaction.src = models.Account.objects.get(account_type=models.AccountType.SYSTEM)
        transaction.dst = models.Account.objects.get(pk=self.account)

        balance = self.cleaned_data['balance']
        amount = balance - transaction.dst.balance
        transaction.amount = abs(amount)

        transaction.save()

        models.Split.objects.create(transaction=transaction, amount=-amount,
                                    account=transaction.src, opposing_account=transaction.dst,
                                    title=transaction.title)
        models.Split.objects.create(transaction=transaction, amount=amount,
                                    account=transaction.dst, opposing_account=transaction.src,
                                    title=transaction.title)
        return transaction

    def clean(self):
        super().clean()
        if self.cleaned_data.get('balance') == models.Account.objects.get(pk=self.account).balance:
            self.add_error('balance', 'You provided the same balance!')


class SharedChoicesMixin:
    """
    A ModelChoiceField queries its choices again for every form of a formset.
    This loads them once, when the first form is rendered, and shares them.
    """
    shared_choices = ['account', 'opposing_account', 'category']

    def add_fields(self, form, index):
        super().add_fields(form, index)
        for name in self.shared_choices:
            if name in form.fields:
                form.fields[name].choices = self._get_shared_choices(name, form.fields[name].choices)

    def _get_shared_choices(self, name, choices):
        cache = self.__dict__.setdefault('_shared_choices', {})

        def load():
            if name not in cache:
                # not list(choices), that runs a count query for the length first
                cache[name] = [choice for choice in choices]
            return cache[name]
        return load


class SplitInlineFormSet(SharedChoicesMixin, forms.models.BaseInlineFormSet):
    pass


class TransactionSplitFormSet(SplitInlineFormSet):
    """
    Requires splits that add up to 0. The admin uses SplitInlineFormSet, without this rule.
    """
    def clean(self):
        super().clean()
        # does not include errors of rows that are going to be deleted
        if any(self.errors):
            return
        splits = [form for form in self.forms
                  if not self._should_delete_form(form)
                  and (form.has_changed() or form.instance.pk)]
        if not splits:
            raise ValidationError(_('A split transaction needs at least one split'))
        remaining = sum(form.cleaned_data['amount'] for form in splits)
        if remaining != 0:
            raise ValidationError(
                _('Sum of all splits has to be 0. You have {} remaining').format(remaining))


class CategoryAssignForm(forms.ModelForm):
    # the suggestion the page was loaded with, missing if the user picked a category
    suggested = forms.CharField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = models.Split
        fields = ['category']

    def is_assigned(self):
        """
        The page lists uncategorized splits only. If the split was categorized since the page was loaded,
        neither a blank row nor a suggestion the user didn't touch may replace that category.
        """
        category = self.cleaned_data['category']
        if not category or 'category' not in self.changed_data:
            return False
        return not self.initial['category'] or str(category.pk) != self.cleaned_data['suggested']


class CategoryAssignBaseFormSet(SharedChoicesMixin, forms.models.BaseModelFormSet):
    def suggest(self, categories):
        """
        Preselects categories by the id of the opposing account. Only for showing the page: when it is
        submitted, the forms have to be compared to the saved category.
        """
        for form in self.forms:
            category = categories.get(form.instance.opposing_account_id)
            if category:
                form.initial.update(category=category, suggested=category)


class SplitForm(forms.ModelForm):
    class Meta:
        model = models.Split
        fields = ['title', 'account', 'opposing_account', 'date', 'amount', 'category']
    account = forms.ModelChoiceField(queryset=models.Account.objects.exclude(
        account_type=models.AccountType.SYSTEM))
    opposing_account = forms.ModelChoiceField(queryset=models.Account.objects.exclude(
        account_type=models.AccountType.SYSTEM))


TransactionFormSet = forms.models.inlineformset_factory(
    models.Transaction, models.Split, form=SplitForm, formset=TransactionSplitFormSet,
    extra=1)


class ExportForm(forms.Form):
    start = forms.DateField()
    end = forms.DateField()
    accounts = forms.ModelMultipleChoiceField(
        queryset=models.Account.objects.personal())


class TransactionFilterForm(forms.Form):
    """
    Filters a list of splits. It is always bound to the query string, so every field is optional.
    """
    search = forms.CharField(required=False, max_length=100, label=gettext_lazy('Search'))
    # the native input always submits the ISO format
    date_from = forms.DateField(
        required=False, label=gettext_lazy('Booking date from'), input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(attrs={'type': 'date'}))
    date_to = forms.DateField(
        required=False, label=gettext_lazy('Booking date to'), input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(attrs={'type': 'date'}))
    amount_min = forms.DecimalField(
        required=False, label=gettext_lazy('Minimum amount'), max_digits=10, decimal_places=2, min_value=0)
    amount_max = forms.DecimalField(
        required=False, label=gettext_lazy('Maximum amount'), max_digits=10, decimal_places=2, min_value=0)
    category = forms.ModelChoiceField(
        required=False, label=gettext_lazy('Category'), empty_label=gettext_lazy('All'),
        queryset=models.Category.objects.all())
    uncategorised = forms.BooleanField(required=False, label=gettext_lazy('Uncategorised only'))

    # These are only set by links from other pages. The form keeps them when it is submitted.
    recurrence = forms.ModelChoiceField(
        required=False, label=gettext_lazy('Recurrence'), widget=forms.HiddenInput,
        queryset=models.RecurringTransaction.objects.all())
    account = forms.ModelChoiceField(
        required=False, label=gettext_lazy('Account'), widget=forms.HiddenInput,
        queryset=models.Account.objects.all())
    opposing_account = forms.ModelChoiceField(
        required=False, label=gettext_lazy('Opposing Account'), widget=forms.HiddenInput,
        queryset=models.Account.objects.all())

    def clean(self):
        super().clean()
        data = self.cleaned_data
        if data.get('date_from') and data.get('date_to') and data['date_from'] > data['date_to']:
            self.add_error('date_to', _('The end is before the start'))
        minimum, maximum = data.get('amount_min'), data.get('amount_max')
        if minimum is not None and maximum is not None and minimum > maximum:
            self.add_error('amount_max', _('The maximum is less than the minimum'))
        if data.get('account'):
            data['opposing_account'] = None

    def detail_fields(self):
        return [field for field in self.visible_fields() if field.name != 'search']

    def show_details(self):
        return any(field.data or field.errors for field in self.detail_fields())

    def active_links(self):
        return [(field, self.cleaned_data[field.name]) for field in self.hidden_fields()
                if self.cleaned_data.get(field.name)]

    def filter(self, splits):
        if not self.is_valid():
            return splits.none()
        data = self.cleaned_data
        for word in data['search'].split():
            splits = splits.filter(
                Q(title__icontains=word)
                | Q(transaction__title__icontains=word)
                | Q(transaction__notes__icontains=word)
                | Q(account__name__icontains=word)
                | Q(opposing_account__name__icontains=word))
        if data['date_from']:
            splits = splits.filter(date__gte=data['date_from'])
        if data['date_to']:
            splits = splits.filter(date__lte=data['date_to'])
        # expenses are negative, the limits are for the absolute amount
        if data['amount_min'] is not None:
            splits = splits.filter(Q(amount__gte=data['amount_min']) | Q(amount__lte=-data['amount_min']))
        if data['amount_max'] is not None:
            splits = splits.filter(amount__gte=-data['amount_max'], amount__lte=data['amount_max'])
        if data['category']:
            splits = splits.filter(category=data['category'])
        if data['uncategorised']:
            # money moved between own accounts or to the system account doesn't need a category
            splits = splits.filter(
                category=None, opposing_account__account_type=models.AccountType.FOREIGN).exclude(
                transaction__transaction_type=models.Transaction.SYSTEM)
        if data['recurrence']:
            splits = splits.filter(transaction__recurrence=data['recurrence'])
        if data['account']:
            return splits.filter(account=data['account'])
        if data['opposing_account']:
            return splits.filter(opposing_account=data['opposing_account'])
        return splits.transfers_once()


CategoryAssignFormset = forms.modelformset_factory(
    models.Split, form=CategoryAssignForm, formset=CategoryAssignBaseFormSet, extra=0)
