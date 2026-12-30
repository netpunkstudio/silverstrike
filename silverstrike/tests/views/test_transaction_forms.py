from datetime import date

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from silverstrike.models import (Account, AccountType, Category,
                                 RecurringTransaction, Split, Transaction)
from silverstrike.tests import create_transaction


class TransactionFormTestCase(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_user('user'))
        self.personal = Account.objects.create(name='personal')
        self.savings = Account.objects.create(name='savings')
        self.shop = Account.objects.create(name='shop', account_type=AccountType.FOREIGN)
        self.food = Category.objects.create(name='food')
        self.rent = Category.objects.create(name='rent')

    def create(self, type=Transaction.WITHDRAW, category=None):
        src, dst = {
            Transaction.WITHDRAW: (self.personal, self.shop),
            Transaction.DEPOSIT: (self.shop, self.personal),
            Transaction.TRANSFER: (self.personal, self.savings),
        }[type]
        return create_transaction('title', src, dst, 10, type, date(2020, 1, 1), category)

    def submit_unchanged(self, url, **changes):
        """Submits what the page shows, except for the changes"""
        form = self.client.get(url).context['form']
        data = {field.html_name: field.value() for field in form if field.value() is not None}
        response = self.client.post(url, {**data, **changes})
        self.assertEqual(response.status_code, 302, response.context and response.context['form'].errors)

    def assertCategories(self, transaction, negative, positive):
        self.assertEqual([split.category for split in transaction.splits.order_by('amount')],
                         [negative, positive])


class EditCategoryTests(TransactionFormTestCase):
    def check(self, type, negative, positive, expected):
        transaction = self.create(type)
        transaction.splits.filter(amount__lt=0).update(category=negative)
        transaction.splits.filter(amount__gt=0).update(category=positive)
        url = reverse('transaction_update', args=[transaction.pk])
        if expected:
            self.assertContains(self.client.get(url), '<option value="{}" selected>{}</option>'.format(
                expected.pk, expected.name), count=1, html=True)
        self.submit_unchanged(url)
        self.assertCategories(transaction, expected, expected)

    def test_category_of_either_split_is_kept(self):
        for type in (Transaction.WITHDRAW, Transaction.DEPOSIT, Transaction.TRANSFER):
            for splits in ((self.food, None), (None, self.food), (self.food, self.food)):
                with self.subTest(type=type, splits=splits):
                    self.check(type, *splits, self.food)

    def test_split_used_by_reports_wins(self):
        self.check(Transaction.WITHDRAW, self.food, self.rent, self.food)
        self.check(Transaction.DEPOSIT, self.food, self.rent, self.rent)
        self.check(Transaction.TRANSFER, self.food, self.rent, self.food)

    def test_no_category(self):
        self.check(Transaction.WITHDRAW, None, None, None)

    def test_category_can_be_removed(self):
        transaction = self.create(category=self.food)
        self.submit_unchanged(reverse('transaction_update', args=[transaction.pk]), category='')
        self.assertCategories(transaction, None, None)

    def test_inactive_category_is_kept(self):
        Category.objects.filter(pk=self.food.pk).update(active=False)
        self.check(Transaction.WITHDRAW, self.food, self.food, self.food)
        self.check(Transaction.WITHDRAW, self.food, None, self.food)

    def test_other_inactive_categories_are_not_offered(self):
        Category.objects.update(active=False)
        transaction = self.create(category=self.food)
        url = reverse('transaction_update', args=[transaction.pk])
        response = self.client.get(url)
        self.assertEqual(list(response.context['form'].fields['category'].queryset), [self.food])
        response = self.client.post(url, {
            'title': 'title', 'src': self.personal.pk, 'dst': 'shop', 'amount': 10,
            'date': '2020-01-01', 'category': self.rent.pk})
        self.assertEqual(list(response.context['form'].errors), ['category'])
        self.assertCategories(transaction, self.food, self.food)


class AssignCategoryTests(TransactionFormTestCase):
    def assign(self, *splits, category=None):
        data = {'form-TOTAL_FORMS': len(splits), 'form-INITIAL_FORMS': len(splits)}
        for i, split in enumerate(splits):
            data['form-{}-id'.format(i)] = split.pk
            data['form-{}-category'.format(i)] = (category or self.food).pk
        self.assertRedirects(self.client.post(reverse('category_assign'), data), reverse('category_assign'))

    def test_assigned_category_survives_an_edit(self):
        transaction = self.create()
        split, = self.client.get(reverse('category_assign')).context['formset'].queryset
        self.assign(split)
        self.assertCategories(transaction, self.food, self.food)
        self.submit_unchanged(reverse('transaction_update', args=[transaction.pk]))
        self.assertCategories(transaction, self.food, self.food)

    def test_only_the_mirrored_split_is_changed(self):
        other = self.create()
        transaction = self.create()
        self.assign(transaction.splits.get(amount__lt=0))
        self.assertCategories(transaction, self.food, self.food)
        self.assertCategories(other, None, None)

    def test_complex_transaction(self):
        transaction = self.create()
        Split.objects.create(transaction=transaction, title='fee', amount=-3, date=date(2020, 1, 1),
                             account=self.personal, opposing_account=self.shop)
        Split.objects.create(transaction=transaction, title='fee', amount=3, date=date(2020, 1, 1),
                             account=self.shop, opposing_account=self.personal)
        split = transaction.splits.get(amount=-10)
        self.assign(split)
        self.assertEqual(list(transaction.splits.exclude(category=None)), [split])

    def test_two_splits_that_do_not_mirror_each_other(self):
        transaction = self.create()
        transaction.splits.filter(amount__gt=0).update(amount=9)
        self.assign(transaction.splits.get(amount__lt=0))
        self.assertCategories(transaction, self.food, None)

    def test_split_without_transaction(self):
        split = Split.objects.create(title='alone', amount=-3, account=self.personal, opposing_account=self.shop)
        self.assign(split)
        split.refresh_from_db()
        self.assertEqual(split.category, self.food)

    def test_blank_row_keeps_a_category_assigned_meanwhile(self):
        stale, other = self.create(), self.create()
        rows = [transaction.splits.get(amount__lt=0) for transaction in (stale, other)]
        stale.splits.update(category=self.rent)
        self.client.post(reverse('category_assign'), {
            'form-TOTAL_FORMS': 2, 'form-INITIAL_FORMS': 2,
            'form-0-id': rows[0].pk, 'form-0-category': '',
            'form-1-id': rows[1].pk, 'form-1-category': self.food.pk})
        self.assertCategories(stale, self.rent, self.rent)
        self.assertCategories(other, self.food, self.food)

    def rows(self):
        """What a browser submits if the page is left alone"""
        formset = self.client.get(reverse('category_assign')).context['formset']
        data = {field.html_name: field.value() for form in formset for field in form if field.value()}
        return {'form-TOTAL_FORMS': len(formset), 'form-INITIAL_FORMS': len(formset), **data}

    def test_suggestion_is_saved(self):
        self.create(category=self.food)
        transaction = self.create()
        response = self.client.get(reverse('category_assign'))
        self.assertContains(response, '<option value="{}" selected>food</option>'.format(self.food.pk), html=True)
        self.assertContains(response, 'label-info', count=1)
        self.assertCategories(transaction, None, None)
        self.client.post(reverse('category_assign'), self.rows())
        self.assertCategories(transaction, self.food, self.food)

    def test_cleared_suggestion_is_not_saved(self):
        self.create(category=self.food)
        transaction = self.create()
        self.client.post(reverse('category_assign'), {**self.rows(), 'form-0-category': ''})
        self.assertCategories(transaction, None, None)

    def test_other_category_than_suggested(self):
        self.create(category=self.food)
        transaction = self.create()
        self.client.post(reverse('category_assign'), {**self.rows(), 'form-0-category': self.rent.pk})
        self.assertCategories(transaction, self.rent, self.rent)

    def test_suggestion_does_not_replace_a_category_assigned_meanwhile(self):
        self.create(category=self.food)
        transaction = self.create()
        data = self.rows()
        transaction.splits.update(category=self.rent)
        self.client.post(reverse('category_assign'), data)
        self.assertCategories(transaction, self.rent, self.rent)
        # the page removes this input when the user picks a category
        del data['form-0-suggested']
        self.client.post(reverse('category_assign'), data)
        self.assertCategories(transaction, self.food, self.food)

    def test_no_suggestion(self):
        self.create()
        self.assertNotContains(self.client.get(reverse('category_assign')), 'label-info')
        self.create(category=self.food)
        Category.objects.update(active=False)
        self.assertNotContains(self.client.get(reverse('category_assign')), 'label-info')

    def test_one_more_query_per_changed_row(self):
        def count_updates(changed, unchanged):
            splits = [self.create().splits.get(amount__lt=0) for _ in range(changed + unchanged)]
            data = {'form-TOTAL_FORMS': len(splits), 'form-INITIAL_FORMS': len(splits)}
            for i, split in enumerate(splits):
                data['form-{}-id'.format(i)] = split.pk
                data['form-{}-category'.format(i)] = self.food.pk if i < changed else ''
            with CaptureQueriesContext(connection) as queries:
                self.client.post(reverse('category_assign'), data)
            # validating the formset needs a query per row
            queries = [query['sql'] for query in queries if 'silverstrike_split' in query['sql']]
            updates = [sql for sql in queries if sql.startswith('UPDATE')]
            selects = len(queries) - len(updates)
            return len(updates), selects - len(splits)

        self.assertEqual(count_updates(0, 3), (0, 1))
        self.assertEqual(count_updates(1, 3), (2, 2))
        self.assertEqual(count_updates(4, 3), (8, 2))


class RecurrenceCategoryTests(TransactionFormTestCase):
    def setUp(self):
        super().setUp()
        self.recurrence = RecurringTransaction.objects.create(
            title='title', amount=10, date=date(2020, 1, 1), src=self.personal, dst=self.shop,
            category=self.food, interval=RecurringTransaction.MONTHLY,
            transaction_type=Transaction.WITHDRAW)
        self.url = reverse('recurrence_transaction_create', args=[self.recurrence.pk])
        Category.objects.update(active=False)

    def test_inactive_category_is_used(self):
        self.assertContains(self.client.get(self.url), '<option value="{}" selected>food</option>'.format(
            self.food.pk), count=1, html=True)
        self.submit_unchanged(self.url)
        self.assertCategories(Transaction.objects.get(), self.food, self.food)

    def test_other_inactive_categories_are_not_offered(self):
        form = self.client.get(self.url).context['form']
        self.assertEqual(list(form.fields['category'].queryset), [self.food])

    def test_no_category(self):
        RecurringTransaction.objects.update(category=None)
        self.submit_unchanged(self.url)
        self.assertCategories(Transaction.objects.get(), None, None)


class ValueDateTests(TransactionFormTestCase):
    def data(self, type, **kwargs):
        return {
            'title': 'title', 'amount': 10, 'date': '2020-01-01',
            'src': 'shop' if type == 'deposit' else self.personal.pk,
            'dst': {'withdraw': 'shop', 'deposit': self.personal.pk, 'transfer': self.savings.pk}[type],
            **kwargs}

    def assertDates(self, transaction, transaction_date, value_date):
        transaction.refresh_from_db()
        self.assertEqual(transaction.date, transaction_date)
        self.assertEqual([split.date for split in transaction.splits.all()], [value_date] * 2)

    def test_value_date(self):
        for type in ('withdraw', 'deposit', 'transfer'):
            with self.subTest(type=type):
                self.client.post(reverse(type + '_new'), self.data(type, value_date='2020-01-03'))
                transaction = Transaction.objects.latest('pk')
                self.assertDates(transaction, date(2020, 1, 1), date(2020, 1, 3))
                url = reverse('transaction_update', args=[transaction.pk])
                self.assertContains(self.client.get(url), 'name="value_date" value="2020-01-03"')
                self.submit_unchanged(url)
                self.assertDates(transaction, date(2020, 1, 1), date(2020, 1, 3))
                self.submit_unchanged(url, value_date='2020-01-05', amount=20)
                self.assertDates(transaction, date(2020, 1, 1), date(2020, 1, 5))
                self.assertEqual(sorted(split.amount for split in transaction.splits.all()), [-20, 20])
                self.submit_unchanged(url, value_date='')
                self.assertDates(transaction, date(2020, 1, 1), date(2020, 1, 1))

    def test_blank_value_date(self):
        for type in ('withdraw', 'deposit', 'transfer'):
            with self.subTest(type=type):
                self.client.post(reverse(type + '_new'), self.data(type))
                self.assertDates(Transaction.objects.latest('pk'), date(2020, 1, 1), date(2020, 1, 1))


class ImportedDatesTests(TransactionFormTestCase):
    """An import stores the booking date for the account of the statement, and the transaction date for the other"""
    booked = date(2020, 2, 3)
    bought = date(2020, 1, 31)

    def create_imported(self, type, negative, positive):
        transaction = self.create(type)
        Transaction.objects.filter(pk=transaction.pk).update(date=self.bought)
        transaction.splits.filter(amount__lt=0).update(date=negative)
        transaction.splits.filter(amount__gt=0).update(date=positive)
        return transaction, reverse('transaction_update', args=[transaction.pk])

    def assertDates(self, transaction, *dates):
        self.assertEqual([split.date for split in transaction.splits.order_by('amount')], list(dates))

    def test_dates_are_kept(self):
        for type, dates, shown in (
                (Transaction.WITHDRAW, (self.booked, self.bought), self.booked),
                (Transaction.DEPOSIT, (self.bought, self.booked), self.booked),
                (Transaction.TRANSFER, (self.booked, self.bought), self.booked),
                (Transaction.TRANSFER, (self.bought, self.booked), self.bought)):
            with self.subTest(type=type, dates=dates):
                transaction, url = self.create_imported(type, *dates)
                self.assertEqual(self.client.get(url).context['form']['value_date'].value(), shown)
                self.submit_unchanged(url, title='new title', amount='12')
                self.assertDates(transaction, *dates)
                self.assertEqual(set(transaction.splits.values_list('title', flat=True)), {'new title'})

    def test_changed_value_date_is_used_for_both(self):
        transaction, url = self.create_imported(Transaction.WITHDRAW, self.booked, self.bought)
        self.submit_unchanged(url, value_date='2020-02-10')
        self.assertDates(transaction, date(2020, 2, 10), date(2020, 2, 10))

    def test_removed_value_date_uses_the_transaction_date(self):
        transaction, url = self.create_imported(Transaction.WITHDRAW, self.booked, self.bought)
        self.submit_unchanged(url, value_date='')
        self.assertDates(transaction, self.bought, self.bought)


class ForeignAccountTests(TransactionFormTestCase):
    def setUp(self):
        super().setUp()
        self.padded = self.foreign(' Padded ')

    def foreign(self, name):
        return Account.objects.create(name=name, account_type=AccountType.FOREIGN)

    def check(self, name, expected):
        accounts = Account.objects.count()
        for type, field, other in (('withdraw', 'dst', 'src'), ('deposit', 'src', 'dst')):
            with self.subTest(type=type):
                with CaptureQueriesContext(connection) as queries:
                    response = self.client.post(reverse(type + '_new'), {
                        'title': 'title', 'amount': 10, 'date': '2020-01-01',
                        field: name, other: self.personal.pk})
                self.assertEqual(response.status_code, 302)
                transaction = Transaction.objects.latest('pk')
                self.assertEqual(getattr(transaction, field), expected)
                self.assertEqual(transaction.splits.filter(account=expected).count(), 1)
        self.assertEqual(Account.objects.count(), accounts)
        return len(queries)

    def test_account_with_surrounding_whitespace_is_reused(self):
        self.check('Padded', self.padded)
        self.check(' Padded ', self.padded)
        self.padded.refresh_from_db()
        self.assertEqual(self.padded.name, ' Padded ')

    def test_exact_name_is_preferred(self):
        self.check('Padded', self.foreign('Padded'))

    def test_first_of_several_accounts_is_used(self):
        self.foreign('Padded ')
        self.check('Padded', self.padded)

    def test_other_account_types_are_ignored(self):
        Account.objects.create(name='shop ')
        Account.objects.create(name='shop')
        self.check('shop', self.shop)

    def test_personal_account_is_not_used(self):
        Account.objects.create(name='Mine ')
        self.client.post(reverse('withdraw_new'), {
            'title': 'title', 'amount': 10, 'date': '2020-01-01', 'src': self.personal.pk, 'dst': 'Mine'})
        account = Transaction.objects.get().dst
        self.assertEqual((account.name, account.account_type), ('Mine', AccountType.FOREIGN))

    def test_queries_do_not_depend_on_the_number_of_accounts(self):
        before = self.check('Padded', self.padded)
        for i in range(20):
            self.foreign('Other {} '.format(i))
        self.assertEqual(self.check('Padded', self.padded), before)

    def test_edit_keeps_the_account(self):
        transaction = create_transaction(
            'title', self.personal, self.padded, 10, Transaction.WITHDRAW, date(2020, 1, 1))
        self.submit_unchanged(reverse('transaction_update', args=[transaction.pk]))
        transaction.refresh_from_db()
        self.assertEqual(transaction.dst, self.padded)
