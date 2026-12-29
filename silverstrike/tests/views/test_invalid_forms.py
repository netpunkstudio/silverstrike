from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from silverstrike.models import Account, AccountType, RecurringTransaction, Split, Transaction


class InvalidFormTestCase(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser(username='admin', password='pass'))
        self.personal = Account.objects.create(name='personal')
        self.savings = Account.objects.create(name='savings')
        self.foreign = Account.objects.create(name='foreign', account_type=AccountType.FOREIGN)

    def assertErrors(self, url, data, *fields):
        """The page is shown again, with the errors and the entered title"""
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 200)
        errors = response.context['form'].errors
        self.assertEqual(set(errors), set(fields))
        for messages in errors.values():
            for message in messages:
                self.assertContains(response, message)
        self.assertContains(response, 'value="entered title"')
        return response


class InvalidTransactionTests(InvalidFormTestCase):
    def data(self, **kwargs):
        return {'title': 'entered title', 'src': self.personal.pk, 'dst': self.savings.pk,
                'amount': '12.50', 'date': '2020-01-01', **kwargs}

    def assertNothingCreated(self):
        self.assertFalse(Transaction.objects.exists())
        self.assertEqual(Account.objects.foreign().get(), self.foreign)

    def test_transfer(self):
        url = reverse('transfer_new')
        for value in ('', 'x', 99999, self.foreign.pk):
            with self.subTest(value=value):
                self.assertErrors(url, self.data(src=value), 'src')
                self.assertErrors(url, self.data(dst=value), 'dst')
                response = self.assertErrors(url, self.data(src=value, dst=value), 'src', 'dst')
                self.assertNotContains(response, 'have to be different')
        self.assertContains(self.assertErrors(url, self.data(src=''), 'src'), 'value="12.50"')
        self.assertErrors(url, self.data(dst=self.personal.pk), 'src', 'dst')
        self.assertNothingCreated()

    def test_update_transfer_of_inactive_account(self):
        self.client.post(reverse('transfer_new'), self.data())
        Account.objects.filter(pk=self.savings.pk).update(active=False)
        self.assertErrors(reverse('transaction_update', args=[Transaction.objects.get().pk]),
                          self.data(), 'dst')

    def check_foreign_account(self, url, personal, foreign):
        valid = self.data(**{personal: self.personal.pk, foreign: 'new shop'})
        for field, value in ((personal, ''), (personal, 99999), ('amount', ''), ('amount', 0),
                             ('date', 'x'), ('category', 99999), ('value_date', 'x')):
            with self.subTest(field=field, value=value):
                response = self.assertErrors(url, dict(valid, **{field: value}), field)
                self.assertContains(response, 'value="new shop"')
        for value in ('', ' ', 'x' * 65):
            with self.subTest(field=foreign, value=value):
                self.assertErrors(url, dict(valid, **{foreign: value}), foreign)
        self.assertNothingCreated()

        self.assertEqual(self.client.post(url, valid).status_code, 302)
        self.assertEqual(self.client.post(url, valid).status_code, 302)
        shop = Account.objects.foreign().get(name='new shop')
        for transaction in Transaction.objects.all():
            self.assertEqual(getattr(transaction, foreign), shop)
            self.assertEqual(transaction.splits.get(account=shop).opposing_account, self.personal)
        self.assertEqual(Transaction.objects.count(), 2)

    def test_withdraw(self):
        self.check_foreign_account(reverse('withdraw_new'), 'src', 'dst')

    def test_deposit(self):
        self.check_foreign_account(reverse('deposit_new'), 'dst', 'src')

    def test_update_foreign_account(self):
        for name, field in (('withdraw_new', 'dst'), ('deposit_new', 'src')):
            with self.subTest(name=name):
                data = self.data(src=self.personal.pk, dst=self.personal.pk)
                self.client.post(reverse(name), dict(data, **{field: 'foreign'}))
                transaction = Transaction.objects.latest('pk')
                url = reverse('transaction_update', args=[transaction.pk])
                self.assertContains(self.client.get(url), 'value="foreign"')
                self.assertErrors(url, dict(data, **{field: name, 'amount': ''}), 'amount')
                self.assertFalse(Account.objects.filter(name=name).exists())
                self.assertEqual(self.client.post(url, dict(data, **{field: name})).status_code, 302)
                transaction.refresh_from_db()
                self.assertEqual(getattr(transaction, field).name, name)
                self.assertEqual(Split.objects.filter(transaction=transaction, account__name=name).count(), 1)


class InvalidRecurrenceTests(InvalidFormTestCase):
    def test_create(self):
        url = reverse('recurrence_create')
        data = {'title': 'entered title', 'date': '2020-01-01', 'amount': '12.50',
                'src': self.personal.pk, 'dst': self.foreign.pk, 'interval': RecurringTransaction.MONTHLY,
                'multiplier': 1, 'weekend_handling': RecurringTransaction.SKIP, 'usual_month_day': 0}
        for field in ('src', 'dst', 'amount', 'date', 'interval'):
            for value in ('', 'x'):
                with self.subTest(field=field, value=value):
                    self.assertErrors(url, dict(data, **{field: value}), field)
        self.assertErrors(url, {'title': 'entered title'}, *(set(data) - {'title'}))
        self.assertErrors(url, dict(data, src=self.foreign.pk), 'src', 'dst')
        other = Account.objects.create(name='other', account_type=AccountType.FOREIGN)
        self.assertErrors(url, dict(data, src=other.pk), '__all__')
        self.assertFalse(RecurringTransaction.objects.exists())


class InvalidAccountTests(InvalidFormTestCase):
    def test_reconcile(self):
        url = reverse('account_reconcile', args=[self.personal.pk])
        for value in ('', 'x', '1.234', 0):
            with self.subTest(value=value):
                self.assertErrors(url, {'title': 'entered title', 'balance': value}, 'balance')
        self.assertFalse(Transaction.objects.exists())

    def test_create_account(self):
        for name in ('account_new', 'foreign_account_new'):
            for value in ('', 'x' * 65):
                with self.subTest(name=name, value=value):
                    response = self.client.post(reverse(name), {'name': value, 'initial_balance': 'x'})
                    self.assertEqual(response.status_code, 200)
                    self.assertIn('name', response.context['form'].errors)
