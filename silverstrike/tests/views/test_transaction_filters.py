from datetime import date
from html import unescape
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from silverstrike.models import (Account, AccountType, Category, RecurringTransaction,
                                 Split, Transaction)
from silverstrike.tests import create_transaction


class TransactionFilterTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser(username='admin', password='pass'))
        self.url = reverse('transactions')
        self.checking = Account.objects.create(name='Checking')
        self.savings = Account.objects.create(name='Savings')
        self.shop = Account.objects.create(name='Corner Shop', account_type=AccountType.FOREIGN)
        self.employer = Account.objects.create(name='Employer', account_type=AccountType.FOREIGN)
        self.food = Category.objects.create(name='Food')
        self.groceries = create_transaction(
            'Groceries', self.checking, self.shop, 50, Transaction.WITHDRAW, date(2020, 1, 10), self.food)
        self.snack = create_transaction(
            'Snack', self.checking, self.shop, 5, Transaction.WITHDRAW, date(2020, 1, 20))
        self.salary = create_transaction(
            'Salary', self.employer, self.checking, 1000, Transaction.DEPOSIT, date(2020, 2, 1))
        self.saving = create_transaction(
            'Saving', self.checking, self.savings, 100, Transaction.TRANSFER, date(2020, 2, 2))

    def _get(self, **params):
        response = self.client.get(self.url, params)
        self.assertEqual(response.status_code, 200, params)
        return response

    def _titles(self, **params):
        response = self._get(**params)
        self.assertEqual(response.context['filter_form'].errors, {})
        return [split.transaction.title for split in response.context['transactions']]

    def _add_many(self, count, title='bulk'):
        transaction = create_transaction(title, self.checking, self.shop, 1, Transaction.WITHDRAW, date(2019, 1, 1))
        Split.objects.bulk_create([
            Split(title=title, account=self.checking, opposing_account=self.shop, amount=-1,
                  transaction=transaction, date=date(2019, 1, 1)) for _ in range(count - 1)])

    def test_no_filter(self):
        everything = ['Saving', 'Salary', 'Snack', 'Groceries']
        self.assertEqual(self._titles(), everything)
        self.assertEqual(self._titles(
            search='', date_from='', date_to='', amount_min='', amount_max='', category='',
            recurrence='', account='', opposing_account=''), everything)

    def test_search(self):
        Transaction.objects.filter(pk=self.snack.pk).update(notes='Chocolate for Anna')
        self.salary.splits.update(title='Bonus')
        for search, titles in (
                ('grocer', ['Groceries']),
                ('CHOCOLATE', ['Snack']),
                ('bonus', ['Salary']),
                ('salary', ['Salary']),
                ('employer', ['Salary']),
                ('savings', ['Saving']),
                ('checking', ['Saving', 'Salary', 'Snack', 'Groceries']),
                ('  corner   groceries ', ['Groceries']),
                ('100%', []),
                ('nothing', [])):
            with self.subTest(search=search):
                self.assertEqual(self._titles(search=search), titles)

    def test_search_has_no_duplicates(self):
        # every searched field matches
        Transaction.objects.filter(pk=self.snack.pk).update(notes='Corner')
        self.snack.splits.update(title='Corner')
        self.assertEqual(self._titles(search='corner'), ['Snack', 'Groceries'])

    def test_search_finds_splits_by_transaction_title(self):
        Split.objects.create(title='Drinks', transaction=self.groceries, amount=-3, date=date(2020, 1, 10),
                             account=self.checking, opposing_account=self.shop)
        self.assertEqual(len(self._titles(search='groceries')), 2)
        self.assertEqual(self._titles(search='drinks'), ['Groceries'])

    def test_dates_are_inclusive(self):
        self.assertEqual(self._titles(date_from='2020-01-20'), ['Saving', 'Salary', 'Snack'])
        self.assertEqual(self._titles(date_to='2020-01-20'), ['Snack', 'Groceries'])
        self.assertEqual(self._titles(date_from='2020-01-20', date_to='2020-02-01'), ['Salary', 'Snack'])

    def test_dates_use_the_booking_date(self):
        self.snack.splits.update(date=date(2020, 3, 1))
        self.assertEqual(self._titles(date_from='2020-03-01'), ['Snack'])

    def test_amounts_are_absolute(self):
        self.assertEqual(self._titles(amount_min='50'), ['Saving', 'Salary', 'Groceries'])
        self.assertEqual(self._titles(amount_max='50'), ['Snack', 'Groceries'])
        self.assertEqual(self._titles(amount_min='5.01', amount_max='999.99'), ['Saving', 'Groceries'])
        self.assertEqual(self._titles(amount_max='0'), [])

    def test_category(self):
        self.assertEqual(self._titles(category=self.food.pk), ['Groceries'])
        # category pages link to the list, also those of inactive ones
        Category.objects.update(active=False)
        self.assertEqual(self._titles(category=self.food.pk), ['Groceries'])

    def test_uncategorised(self):
        system = Account.objects.get(account_type=AccountType.SYSTEM)
        create_transaction('Reconcile', system, self.checking, 9, Transaction.SYSTEM, date(2020, 3, 1))
        self.assertIn('Reconcile', self._titles())
        self.assertEqual(self._titles(uncategorised='on'), ['Salary', 'Snack'])
        self.assertEqual(self._titles(uncategorised='on', account=self.savings.pk), [])

    def test_transfers_are_shown_once_unless_filtered_by_account(self):
        def amounts(**params):
            return [split.amount for split in self._get(search='saving', **params).context['transactions']]
        self.assertEqual(amounts(), [-100])
        self.assertEqual(amounts(account=self.savings.pk), [100])
        self.assertEqual(amounts(opposing_account=self.checking.pk), [100])
        self.assertEqual(amounts(account=self.checking.pk, opposing_account=self.checking.pk), [-100])

    def test_linked_filters_are_kept(self):
        recurrence = RecurringTransaction.objects.create(
            title='Weekly <shopping>', amount=5, date=date(2020, 1, 1), src=self.checking, dst=self.shop,
            interval=RecurringTransaction.WEEKLY, transaction_type=Transaction.WITHDRAW)
        Transaction.objects.filter(pk=self.snack.pk).update(recurrence=recurrence)
        self.assertEqual(self._titles(recurrence=recurrence.pk), ['Snack'])
        for name, value, label in (
                ('recurrence', recurrence.pk, 'Weekly &lt;shopping&gt;'),
                ('account', self.savings.pk, 'Savings'),
                ('opposing_account', self.shop.pk, 'Corner Shop')):
            with self.subTest(name=name):
                response = self._get(**{name: value})
                self.assertContains(response, '<strong>{}</strong>'.format(label))
                self.assertContains(
                    response, '<input type="hidden" name="{0}" value="{1}" id="id_{0}">'.format(name, value),
                    html=True)
        self.assertNotContains(self._get(), 'type="hidden"')

    def test_bad_input(self):
        for name, values in {
            'search': ['x' * 101, 'a\x00b'],
            'date_from': ['abc', '2020-02-30', '01/02/2020', '99999-01-01'],
            'date_to': ['abc', '0000-01-01'],
            'amount_min': ['abc', '9' * 30, 'NaN', 'Infinity', '1e999999', '-5', '1.234'],
            'amount_max': ['abc', '9' * 5000],
            'category': ['abc', '99999999', '9' * 30, '9' * 5000, '-1', '1\x00'],
            'recurrence': ['abc', '9' * 30],
            'account': ['abc', '9' * 30],
            'opposing_account': ['abc', '9' * 30],
        }.items():
            for value in values:
                with self.subTest(name=name, value=value[:40]):
                    response = self._get(**{name: value})
                    self.assertEqual(list(response.context['filter_form'].errors), [name])
                    self.assertContains(response, response.context['filter_form'].errors[name][0])
                    self.assertContains(response, 'Please correct the filters.')
                    self.assertEqual(len(response.context['transactions']), 0)

    def test_reversed_ranges(self):
        for name, params in (
                ('date_to', {'date_from': '2020-02-01', 'date_to': '2020-01-01'}),
                ('amount_max', {'amount_min': '10', 'amount_max': '5'})):
            with self.subTest(name=name):
                self.assertEqual(list(self._get(**params).context['filter_form'].errors), [name])

    def test_unknown_pages(self):
        self._add_many(60)
        for page, number in (('abc', 1), ('', 1), ('0', 2), ('999', 2), ('9' * 5000, 1)):
            with self.subTest(page=page[:40]):
                self.assertEqual(self._get(page=page).context['page_obj'].number, number)

    def test_number_of_matches(self):
        self.assertContains(self._get(search='groceries'), '1 entry')
        self._add_many(60)
        self.assertContains(self._get(search='bulk'), '60 entries')

    def test_nothing_found(self):
        response = self._get(search='nothing')
        self.assertContains(response, '0 entries')
        self.assertContains(response, 'No transactions found.')
        self.assertNotContains(self._get(), 'No transactions found.')

    def _page_links(self, response):
        """The queries of the links to other pages, by the class of their icon"""
        links = {}
        for part in response.content.decode().split('<a href="')[1:]:
            href, rest = part.split('"', 1)
            for icon in ('fa-chevron-left', 'fa-chevron-right'):
                if icon in rest.split('</a>')[0]:
                    links[icon] = unescape(href)
        return links

    def test_page_links_keep_filters(self):
        search = 'a&b=c #1 +50% "ä"'
        self._add_many(120, title=search)
        params = {'search': search, 'account': str(self.checking.pk), 'amount_max': '1', 'page': '2'}
        response = self._get(**params)
        self.assertEqual(response.context['paginator'].count, 120)
        self.assertContains(response, 'search=a%26b%3Dc+%231+%2B50%25+%22%C3%A4%22', count=2)
        links = self._page_links(response)
        for icon, page in (('fa-chevron-left', 1), ('fa-chevron-right', 3)):
            query = parse_qs(urlsplit(links[icon]).query, strict_parsing=True)
            self.assertEqual(query, {name: [value] for name, value in {**params, 'page': str(page)}.items()})
            response = self.client.get(links[icon])
            self.assertEqual(response.context['page_obj'].number, page)
            self.assertEqual(response.context['paginator'].count, 120)

    def test_page_select_does_not_affect_other_selects(self):
        self._add_many(60)
        response = self._get()
        self.assertContains(response, 'id="page-select"', count=1)
        self.assertContains(response, "$('#page-select').change")
        self.assertNotContains(response, "$('select')")

    def test_query_count(self):
        params = {'search': 'bulk', 'date_from': '2018-01-01', 'amount_min': '1', 'uncategorised': 'on',
                  'account': self.checking.pk}

        def count():
            with CaptureQueriesContext(connection) as queries:
                self._get(**params)
            return len(queries)
        self._add_many(1)
        count()
        before = count()
        for i in range(10):
            shop = Account.objects.create(name='Shop %d' % i, account_type=AccountType.FOREIGN)
            create_transaction('bulk %d' % i, self.checking, shop, 1, Transaction.WITHDRAW, date(2019, 1, 1))
        self.assertEqual(count(), before)
