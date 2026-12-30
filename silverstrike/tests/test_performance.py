from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from silverstrike.models import (Account, AccountType, Budget, Category,
                                 RecurringTransaction, Split, Transaction)
from silverstrike.tests import create_transaction


class QueryCountTests(TestCase):
    """
    The number of queries must not depend on the number of objects a page shows.
    """
    def setUp(self):
        self.client.force_login(User.objects.create_superuser(username='admin', password='pass'))
        self.today = date.today()
        self.month = self.today.replace(day=1)
        self.checking = Account.objects.create(name='Checking', show_on_dashboard=True)
        self.shop = Account.objects.create(name='Shop', account_type=AccountType.FOREIGN)
        self.category = Category.objects.create(name='Category')
        self.counter = 0
        self._add_objects()
        self.transaction = Transaction.objects.first()

    def _add_objects(self):
        """Everything references new objects, so nothing is hidden by a shared instance"""
        for _ in range(3):
            self.counter += 1
            i = self.counter
            personal = Account.objects.create(name='Personal %d' % i, show_on_dashboard=True)
            foreign = Account.objects.create(name='Foreign %d' % i, account_type=AccountType.FOREIGN)
            category = Category.objects.create(name='Category %d' % i)
            Budget.objects.create(category=category, month=self.month, amount=10)
            Category.objects.create(name='Monthly budget %d' % i, monthly_budget=10)
            for interval in (RecurringTransaction.MONTHLY, RecurringTransaction.DISABLED):
                recurrence = RecurringTransaction.objects.create(
                    title='Recurrence %d' % i, amount=5, date=self.today, src=personal, dst=foreign,
                    interval=interval, transaction_type=Transaction.WITHDRAW, category=category)
            for day in (self.today, self.today + timedelta(days=3)):
                for c in (category, self.category, None):
                    create_transaction('t%d' % i, personal, foreign, 7, Transaction.WITHDRAW, day, c)
                create_transaction('shop%d' % i, self.checking, foreign, 7, Transaction.WITHDRAW, day, category)
                create_transaction('income%d' % i, self.shop, personal, 7, Transaction.DEPOSIT, day, category)
            t = create_transaction('r%d' % i, personal, foreign, 5, Transaction.WITHDRAW, self.today)
            t.recurrence = recurrence
            t.save()

    def _count(self, url):
        # don't count what is only done once, like loading the content types
        self.client.get(url)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200, url)
        return len(queries)

    def _assert_constant(self, urls, add_objects=None):
        before = {url: self._count(url) for url in urls}
        (add_objects or self._add_objects)()
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self._count(url), before[url])

    def test_lists(self):
        transactions = reverse('transactions')
        self._assert_constant([
            reverse('index'),
            transactions,
            '{}?category={}'.format(transactions, self.category.pk),
            '{}?account={}'.format(transactions, self.checking.pk),
            '{}?opposing_account={}'.format(transactions, self.shop.pk),
            reverse('accounts'),
            reverse('foreign_accounts'),
            reverse('account_view', args=[self.checking.pk]),
            reverse('account_detail_all', args=[self.checking.pk]),
            reverse('recurrences'),
            reverse('disabled_recurrences'),
            reverse('budgets'),
            reverse('category_by_month'),
            reverse('category_assign'),
            reverse('category_detail', args=[self.category.pk]),
            reverse('charts'),
        ])

    def test_api(self):
        dates = [self.today - timedelta(days=90), self.today]
        self._assert_constant([
            reverse('api_accounts_balance', args=dates),
            reverse('api_account_balance', args=[self.checking.pk, *dates]),
            reverse('api_balance', args=dates),
            reverse('api_non_dashboard_balance', args=dates),
            reverse('category_spending', args=dates),
            '/rest/accounts/{}/transactions/'.format(self.checking.pk),
        ])

    def test_rest_transactions(self):
        # the page size is 10, start with less than that
        Transaction.objects.filter(pk__in=Transaction.objects.values_list('pk')[5:]).delete()
        self._assert_constant(['/rest/transactions/'])

    def test_splits_of_transaction(self):
        def add_splits():
            for i in range(5):
                Split.objects.create(
                    title='split', transaction=self.transaction, amount=-1, date=self.today,
                    account=Account.objects.create(name='A%d' % i),
                    opposing_account=Account.objects.create(name='B%d' % i, account_type=AccountType.FOREIGN),
                    category=Category.objects.create(name='C%d' % i))
        self._assert_constant([
            reverse('transaction_detail', args=[self.transaction.pk]),
            reverse('split_update', args=[self.transaction.pk]),
            reverse('admin:silverstrike_transaction_change', args=[self.transaction.pk]),
        ], add_splits)

    def test_update_recurrences(self):
        # only recurrences that change are allowed to need another query
        RecurringTransaction.objects.update(date=self.today + timedelta(days=1))
        url = reverse('update_current_recurrences')
        with CaptureQueriesContext(connection) as before:
            self.client.post(url)
        self._add_objects()
        RecurringTransaction.objects.update(date=self.today + timedelta(days=1))
        with self.assertNumQueries(len(before)):
            self.client.post(url)


class BalanceTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser(username='admin', password='pass'))
        self.shop = Account.objects.create(name='Shop', account_type=AccountType.FOREIGN)
        self.first = Account.objects.create(name='A', show_on_dashboard=True)
        self.second = Account.objects.create(name='B', show_on_dashboard=True)
        self.empty = Account.objects.create(name='C', show_on_dashboard=True)
        create_transaction('x', self.shop, self.first, Decimal('100.50'), Transaction.DEPOSIT, date(2020, 1, 1))
        create_transaction('x', self.first, self.shop, Decimal('0.25'), Transaction.WITHDRAW, date(2020, 1, 11))
        t = create_transaction('x', self.first, self.second, Decimal('20.10'), Transaction.TRANSFER, date(2020, 1, 12))
        # chart points use the date of the transaction, the range is checked with the split's
        t.splits.filter(account=self.second).update(date=date(2020, 1, 13))

    def test_load_balances(self):
        accounts = Account.objects.personal().load_balances()
        with self.assertNumQueries(0):
            balances = [account.balance for account in accounts]
        self.assertEqual(balances, [Decimal('80.15'), Decimal('20.10'), 0])
        self.assertEqual(balances, [Account.objects.get(pk=a.pk).balance for a in accounts])

    def test_index_balance(self):
        context = self.client.get(reverse('index')).context
        self.assertEqual(context['balance'], Decimal('100.25'))
        self.assertEqual([a.balance for a in context['accounts']], [Decimal('80.15'), Decimal('20.10'), 0])

    def test_accounts_balance(self):
        response = self.client.get(reverse('api_accounts_balance', args=['2020-01-10', '2020-01-13']))
        self.assertEqual(response.json(), {
            'labels': ['10 Jan 2020', '11 Jan 2020', '12 Jan 2020', '13 Jan 2020'],
            'dataset': [
                {'name': 'A', 'data': ['100.50', '100.25', '80.15', '80.15']},
                {'name': 'B', 'data': [0, 0, '20.10', '20.10']},
                {'name': 'C', 'data': [0, 0, 0, 0]},
            ]})
        response = self.client.get(
            reverse('api_account_balance', args=[self.first.pk, '2020-01-10', '2020-01-13']))
        self.assertEqual(response.json()['data'], ['100.50', '100.25', '80.15', '80.15'])

    def test_accounts_balance_without_accounts(self):
        Account.objects.personal().delete()
        response = self.client.get(reverse('api_accounts_balance', args=['2020-01-10', '2020-01-13']))
        self.assertEqual(response.json(), {'labels': [], 'dataset': []})


class AssignCategoriesTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser(username='admin', password='pass'))
        personal = Account.objects.create(name='Personal')
        foreign = Account.objects.create(name='Foreign', account_type=AccountType.FOREIGN)
        self.category = Category.objects.create(name='Category')
        for amount in (1, 2, 3):
            create_transaction('same', personal, foreign, amount, Transaction.WITHDRAW, date(2020, 1, 1))
        self.splits = list(Split.objects.expense().order_by('pk'))

    def _post(self, **kwargs):
        data = {'form-TOTAL_FORMS': 2, 'form-INITIAL_FORMS': 2,
                'form-0-id': self.splits[0].pk, 'form-0-category': '',
                'form-1-id': self.splits[1].pk, 'form-1-category': self.category.pk}
        data.update(kwargs)
        return self.client.post(reverse('category_assign'), data)

    def test_rows_match_their_forms(self):
        for split, form in self.client.get(reverse('category_assign')).context['results']:
            self.assertEqual(split, form.instance)

    def test_assign(self):
        self.assertRedirects(self._post(), reverse('category_assign'))
        self.assertCountEqual(Split.objects.exclude(category=None), self.splits[1].transaction.splits.all())

    def test_invalid_ids(self):
        for value in ('x', '', '99999999', '9' * 30):
            response = self._post(**{'form-0-id': value})
            self.assertEqual(response.status_code, 200)
            self.assertFalse(Split.objects.exclude(category=None).exists())
