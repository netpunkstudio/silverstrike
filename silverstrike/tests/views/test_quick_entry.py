from datetime import date

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.test import TestCase
from django.urls import reverse

from silverstrike.models import (Account, AccountType, Category,
                                 RecurringTransaction, Split, Transaction)
from silverstrike.tests import create_account, create_transaction

TYPES = {'withdraw': Transaction.WITHDRAW, 'deposit': Transaction.DEPOSIT, 'transfer': Transaction.TRANSFER}


class QuickEntryTestCase(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user('user'))
        self.personal = create_account('personal')
        self.savings = create_account('savings')
        self.shop = create_account('shop', AccountType.FOREIGN)
        self.food = Category.objects.create(name='food')
        self.rent = Category.objects.create(name='rent')

    def accounts(self, type):
        return {
            'withdraw': (self.personal, self.shop),
            'deposit': (self.shop, self.personal),
            'transfer': (self.personal, self.savings),
        }[type]

    def shown(self, response):
        """What the browser would submit: a value that is not a choice of a select is not selected"""
        values = {}
        for field in response.context['form']:
            value = field.value()
            if hasattr(field.field, 'queryset'):
                pk = getattr(value, 'pk', value)
                value = str(pk) if '<option value="{}" selected>'.format(pk) in str(field) else ''
            values[field.name] = '' if value is None else str(value)
        return values


class SaveAndAddAnotherTests(QuickEntryTestCase):
    def data(self, type, **changes):
        src, dst = self.accounts(type)
        return {
            'title': 'title', 'amount': '10', 'date': '2020-01-02', 'value_date': '2020-01-05',
            'src': src.name if type == 'deposit' else src.pk,
            'dst': dst.name if type == 'withdraw' else dst.pk,
            'category': self.food.pk, 'notes': 'some notes', **changes}

    def test_returns_to_a_form_with_date_and_own_accounts(self):
        personal, savings = str(self.personal.pk), str(self.savings.pk)
        for type, src, dst in (('withdraw', personal, ''), ('deposit', '', personal),
                               ('transfer', personal, savings)):
            with self.subTest(type=type):
                url = reverse(type + '_new')
                response = self.client.post(url, self.data(type, add_another='1'), follow=True)
                self.assertEqual(response.request['PATH_INFO'], url)
                self.assertEqual(self.shown(response), {
                    'title': '', 'amount': '', 'date': '2020-01-02', 'value_date': '',
                    'src': src, 'dst': dst, 'category': '', 'notes': ''})
                self.assertContains(response, 'Transaction &quot;title&quot; saved.')
                transaction = Transaction.objects.get(transaction_type=TYPES[type])
                self.assertEqual((transaction.src, transaction.dst), self.accounts(type))
                self.assertEqual(transaction.splits.count(), 2)

    def test_normal_button_opens_the_transaction(self):
        response = self.client.post(reverse('withdraw_new'), self.data('withdraw'))
        self.assertRedirects(response, Transaction.objects.get().get_absolute_url())
        self.assertEqual(list(get_messages(response.wsgi_request)), [])

    def test_invalid_input_is_kept(self):
        url = reverse('withdraw_new')
        response = self.client.post(
            '{}?date=2019-01-01&src={}'.format(url, self.savings.pk),
            self.data('withdraw', add_another='1', amount='abc'))
        self.assertEqual(list(response.context['form'].errors), ['amount'])
        self.assertEqual(self.shown(response), {
            'title': 'title', 'amount': 'abc', 'date': '2020-01-02', 'value_date': '2020-01-05',
            'src': str(self.personal.pk), 'dst': 'shop', 'category': str(self.food.pk), 'notes': 'some notes'})
        self.assertContains(response, 'name="add_another"')
        self.assertFalse(Transaction.objects.exists())

    def test_invalid_query_strings_are_ignored(self):
        Account.objects.filter(pk=self.savings.pk).update(active=False)
        url = reverse('withdraw_new')
        default = self.shown(self.client.get(url))
        self.assertEqual((default['date'], default['src']), (str(date.today()), ''))
        for query in ('src=abc&date=abc', 'src=&date=', 'src=99999&date=2020-02-31', 'src=-1',
                      'src={}&date=99999-01-01'.format('9' * 30), 'src=%00&date=%00',
                      'src={}'.format(self.shop.pk), 'src={}'.format(self.savings.pk),
                      'title=title&dst=shop&amount=5'):
            with self.subTest(query=query):
                response = self.client.get('{}?{}'.format(url, query))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.shown(response), default)

    def test_one_invalid_value_does_not_drop_the_others(self):
        shown = self.shown(self.client.get(
            '{}?src=abc&dst={}&date=2020-01-02'.format(reverse('transfer_new'), self.savings.pk)))
        self.assertEqual((shown['src'], shown['dst'], shown['date']), ('', str(self.savings.pk), '2020-01-02'))

    def test_button_is_after_the_default_one(self):
        # browsers use the first submit button of the form if Enter is pressed
        for type in TYPES:
            content = self.client.get(reverse(type + '_new')).content.decode()
            form = content[content.index('<form method="post" class="form-horizontal">'):]
            self.assertEqual(form.count('type="submit"'), 2)
            self.assertLess(form.index('>Create</button>'), form.index('name="add_another"'))

    def test_button_is_not_shown_on_other_pages(self):
        transaction = create_transaction('title', self.personal, self.shop, 10, Transaction.WITHDRAW)
        recurrence = RecurringTransaction.objects.create(
            title='title', amount=10, date=date(2020, 1, 1), src=self.personal, dst=self.shop,
            interval=RecurringTransaction.MONTHLY, transaction_type=Transaction.WITHDRAW)
        for url in (reverse('transaction_update', args=[transaction.pk]),
                    reverse('recurrence_transaction_create', args=[recurrence.pk])):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, 'add_another')


class DuplicateTests(QuickEntryTestCase):
    def create(self, type='withdraw', category=None):
        transaction = create_transaction(
            'title', *self.accounts(type), 10, TYPES[type], date(2020, 1, 1), category)
        Transaction.objects.filter(pk=transaction.pk).update(notes='some notes')
        return transaction

    def url(self, transaction):
        return reverse('transaction_duplicate', args=[transaction.pk])

    def test_values_are_copied(self):
        recurrence = RecurringTransaction.objects.create(
            title='title', amount=10, date=date(2020, 1, 1), src=self.personal, dst=self.shop,
            interval=RecurringTransaction.MONTHLY, transaction_type=Transaction.WITHDRAW)
        for type in TYPES:
            with self.subTest(type=type):
                original = self.create(type, self.food)
                Transaction.objects.filter(pk=original.pk).update(recurrence=recurrence)
                before = Transaction.objects.count()
                url = self.url(original)
                self.assertContains(
                    self.client.get(original.get_absolute_url()), 'href="{}"'.format(url))
                response = self.client.get(url)
                self.assertEqual(Transaction.objects.count(), before)
                shown = self.shown(response)
                src, dst = self.accounts(type)
                self.assertEqual(shown, {
                    'title': 'title', 'amount': '10.00', 'date': str(date.today()), 'value_date': '',
                    'src': 'shop' if type == 'deposit' else str(src.pk),
                    'dst': 'shop' if type == 'withdraw' else str(dst.pk),
                    'category': str(self.food.pk), 'notes': 'some notes'})

                response = self.client.post(url, shown)
                copy = Transaction.objects.latest('pk')
                self.assertRedirects(response, copy.get_absolute_url())
                self.assertEqual(Transaction.objects.count(), before + 1)
                self.assertEqual((copy.src, copy.dst, copy.amount, copy.date, copy.transaction_type),
                                 (src, dst, 10, date.today(), TYPES[type]))
                self.assertIsNone(copy.recurrence)
                self.assertEqual({split.category for split in copy.splits.all()}, {self.food})
                original.refresh_from_db()
                self.assertEqual((original.date, original.recurrence), (date(2020, 1, 1), recurrence))
                self.assertEqual(original.splits.count(), 2)

    def test_category_of_the_split_used_by_reports(self):
        for type, expected in (('withdraw', self.food), ('deposit', self.rent), ('transfer', self.food)):
            with self.subTest(type=type):
                transaction = self.create(type)
                transaction.splits.filter(amount__lt=0).update(category=self.food)
                transaction.splits.filter(amount__gt=0).update(category=self.rent)
                shown = self.shown(self.client.get(self.url(transaction)))
                self.assertEqual(shown['category'], str(expected.pk))

    def test_inactive_category_is_kept(self):
        Category.objects.update(active=False)
        url = self.url(self.create(category=self.food))
        response = self.client.get(url)
        self.assertEqual(list(response.context['form'].fields['category'].queryset), [self.food])
        self.assertEqual(self.client.post(url, self.shown(response)).status_code, 302)
        self.assertEqual(Transaction.objects.latest('pk').splits.filter(category=self.food).count(), 2)

    def test_inactive_account_has_to_be_replaced(self):
        for type, field in (('withdraw', 'src'), ('deposit', 'dst'), ('transfer', 'src')):
            with self.subTest(type=type):
                Account.objects.filter(pk=self.personal.pk).update(active=False)
                url = self.url(self.create(type))
                response = self.client.get(url)
                shown = self.shown(response)
                self.assertEqual(shown[field], '')
                self.assertNotIn(' selected', str(response.context['form'][field]))
                before = Transaction.objects.count()
                response = self.client.post(url, shown)
                self.assertEqual(list(response.context['form'].errors), [field])
                self.assertEqual(Transaction.objects.count(), before)

    def test_invalid_input_is_kept(self):
        url = self.url(self.create(category=self.food))
        data = {**self.shown(self.client.get(url)), 'title': 'changed', 'amount': '-5', 'category': ''}
        response = self.client.post(url, data)
        self.assertEqual(list(response.context['form'].errors), ['amount'])
        self.assertEqual(self.shown(response), data)

    def test_save_and_add_another(self):
        url = self.url(self.create())
        data = {**self.shown(self.client.get(url)), 'date': '2020-03-04', 'add_another': '1'}
        self.assertRedirects(self.client.post(url, data), '{}?date=2020-03-04&src={}'.format(
            reverse('withdraw_new'), self.personal.pk))
        self.assertEqual(Transaction.objects.count(), 2)

    def test_not_available(self):
        split = self.create()
        Split.objects.create(transaction=split, title='fee', amount=-3, date=date(2020, 1, 1),
                             account=self.personal, opposing_account=self.shop)
        system = create_transaction('system', self.personal, self.shop, 10, Transaction.SYSTEM)
        for transaction in (split, system):
            self.assertNotContains(
                self.client.get(transaction.get_absolute_url()), self.url(transaction))
        before = Transaction.objects.count()
        for pk in (split.pk, system.pk, 99999):
            with self.subTest(pk=pk):
                url = reverse('transaction_duplicate', args=[pk])
                self.assertEqual(self.client.get(url).status_code, 404)
                self.assertEqual(self.client.post(url, {
                    'title': 'title', 'src': self.personal.pk, 'dst': 'shop', 'amount': '10',
                    'date': '2020-01-01'}).status_code, 404)
        self.assertEqual(Transaction.objects.count(), before)
