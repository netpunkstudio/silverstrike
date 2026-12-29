from datetime import date, timedelta

from django.db import models
from django.urls import reverse
from django.utils.translation import gettext as _

from .account_type import AccountType
from .transaction import Split, Transaction


class AccountQuerySet(models.QuerySet):
    def personal(self):
        return self.filter(account_type=AccountType.PERSONAL)

    def foreign(self):
        return self.filter(account_type=AccountType.FOREIGN)

    def active(self):
        return self.filter(active=True)

    def inactive(self):
        return self.filter(active=False)

    def shown_on_dashboard(self):
        return self.filter(show_on_dashboard=True)

    def load_balances(self):
        """
        Evaluates the queryset and fetches the current balance of all its accounts
        with one query, instead of one for every access to Account.balance.
        """
        balances = _balances_on([account.pk for account in self], date.today())
        for account in self:
            account._loaded_balance = balances[account.pk]
        return self


def _balances_on(account_ids, date):
    sums = dict(Split.objects.filter(account_id__in=account_ids, date__lte=date).order_by().values_list(
        'account_id').annotate(models.Sum('amount')))
    return {pk: round(sums.get(pk) or 0, 2) for pk in account_ids}


class Account(models.Model):

    name = models.CharField(max_length=64)
    account_type = models.IntegerField(choices=AccountType.choices, default=AccountType.PERSONAL)
    active = models.BooleanField(default=True)
    last_modified = models.DateTimeField(auto_now=True)
    show_on_dashboard = models.BooleanField(default=False)
    iban = models.CharField(max_length=34, blank=True, null=True)
    import_ibans = models.TextField(default='[]')
    import_names = models.TextField(default='[]')

    objects = AccountQuerySet.as_manager()

    class Meta:
        ordering = ['-active', 'name']
        unique_together = (('name', 'account_type'),)

    def __str__(self):
        return self.name

    @property
    def account_type_str(self):
        return AccountType.labels[self.account_type - 1]

    @property
    def is_personal(self):
        return self.account_type == AccountType.PERSONAL

    @property
    def transaction_num(self):
        """
        TODO do we really want the number of splits?
        """
        return Split.objects.filter(account=self).count()

    @property
    def balance(self):
        if hasattr(self, '_loaded_balance'):
            return self._loaded_balance
        return self.balance_on(date.today())

    def balance_on(self, date):
        return round(Split.objects.filter(account=self, date__lte=date).aggregate(
            models.Sum('amount'))['amount__sum'] or 0, 2)

    def get_absolute_url(self):
        return reverse('account_view', args=[self.pk])

    def get_data_points(self, dstart=date.today() - timedelta(days=365),
                        dend=date.today(), steps=30):
        return self.data_points([self.pk], dstart, dend, steps)[self.pk]

    @staticmethod
    def data_points(account_ids, dstart, dend, steps=30):
        """
        Returns the data points of several accounts, using two queries in total
        """
        balances = _balances_on(account_ids, dstart - timedelta(days=1))
        transactions = {pk: [] for pk in account_ids}
        for pk, transaction_date, amount in Split.objects.filter(
                account_id__in=account_ids).date_range(dstart, dend).order_by(
                '-transaction__date').values_list('account_id', 'transaction__date', 'amount'):
            transactions[pk].append((transaction_date, amount))
        return {pk: Account._get_steps(balances[pk], transactions[pk], dstart, dend, steps)
                for pk in account_ids}

    @staticmethod
    def _get_steps(balance, transactions, dstart, dend, steps):
        """
        transactions are tuples of date and amount, latest first
        """
        step = (dend - dstart) / steps
        if step < timedelta(days=1):
            step = timedelta(days=1)
            steps = int((dend - dstart) / step)
        data_points = []
        for i in range(steps):
            while len(transactions) > 0 and transactions[-1][0] <= dstart:
                balance += transactions.pop()[1]
            data_points.append((dstart, balance))
            dstart += step
        for _date, amount in transactions:
            balance += amount
        data_points.append((dend, balance))
        return data_points

    def set_initial_balance(self, amount):
        system = Account.objects.get(account_type=AccountType.SYSTEM)
        transaction = Transaction.objects.create(title=_('Initial Balance'),
                                                 transaction_type=Transaction.SYSTEM,
                                                 src=system,
                                                 dst=self,
                                                 amount=amount)
        Split.objects.create(transaction=transaction, amount=-amount,
                             account=system, opposing_account=self)
        Split.objects.create(transaction=transaction, amount=amount,
                             account=self, opposing_account=system)
