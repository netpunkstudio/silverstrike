from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from silverstrike.models import Account, AccountType, Category, RecurringTransaction, Transaction


class RecurrenceViewTestCase(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser(username='admin', password='pass'))
        self.personal = Account.objects.create(name='personal')
        self.savings = Account.objects.create(name='savings')
        self.foreign = Account.objects.create(name='Müller & "Co"', account_type=AccountType.FOREIGN)
        self.category = Category.objects.create(name='category')

    def create(self, src, dst, transaction_type):
        return RecurringTransaction.objects.create(
            title='rent', amount=Decimal('1234.50'), date=date(2019, 1, 31), usual_month_day=31,
            src=src, dst=dst, category=self.category, interval=RecurringTransaction.MONTHLY,
            transaction_type=transaction_type)


class CreateTransactionTests(RecurrenceViewTestCase):
    def check(self, src, dst, transaction_type):
        recurrence = self.create(src, dst, transaction_type)
        accounts = Account.objects.count()
        url = reverse('recurrence_transaction_create', args=[recurrence.pk])
        response = self.client.get(url)
        for account in (src, dst):
            if account.is_personal:
                self.assertContains(response, '<option value="{}" selected>{}</option>'.format(
                    account.pk, account.name), count=1, html=True)
            else:
                self.assertContains(response, 'value="Müller &amp; &quot;Co&quot;"', count=1)
        self.assertContains(response, '<option value="{}" selected>category</option>'.format(
            self.category.pk), html=True)
        for value in ('rent', '1234.50', '2019-01-31'):
            self.assertContains(response, 'value="{}"'.format(value))

        # submit what the page shows
        data = {field.html_name: field.value() for field in response.context['form']
                if field.value() is not None}
        response = self.client.post(url, data)
        transaction = Transaction.objects.get()
        self.assertRedirects(response, transaction.get_absolute_url())
        self.assertEqual(
            (transaction.title, transaction.src, transaction.dst, transaction.amount, transaction.date,
             transaction.transaction_type, transaction.recurrence),
            ('rent', src, dst, Decimal('1234.50'), date(2019, 1, 31), transaction_type, recurrence))
        self.assertCountEqual(
            transaction.splits.values_list('account', 'opposing_account', 'amount', 'date', 'category'),
            [(src.pk, dst.pk, Decimal('-1234.50'), date(2019, 1, 31), self.category.pk),
             (dst.pk, src.pk, Decimal('1234.50'), date(2019, 1, 31), self.category.pk)])
        self.assertEqual(Account.objects.count(), accounts)
        recurrence.refresh_from_db()
        self.assertEqual(recurrence.date, date(2019, 2, 28))

    def test_withdraw(self):
        self.check(self.personal, self.foreign, Transaction.WITHDRAW)

    def test_deposit(self):
        self.check(self.foreign, self.personal, Transaction.DEPOSIT)

    def test_transfer(self):
        self.check(self.personal, self.savings, Transaction.TRANSFER)
