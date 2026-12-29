from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from silverstrike.models import Account, AccountType, RecurringTransaction, Transaction
from silverstrike.tests import create_transaction


class RecurrenceValueTestCase(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser(username='admin', password='pass'))
        self.personal = Account.objects.create(name='personal')
        self.foreign = Account.objects.create(name='foreign', account_type=AccountType.FOREIGN)


class RecurrenceValidationTests(RecurrenceValueTestCase):
    invalid = (
        ('multiplier', 0, 'greater than or equal to 1'),
        ('multiplier', 1001, 'less than or equal to 1000'),
        ('usual_month_day', 32, 'less than or equal to 31'),
        ('usual_month_day', -1, 'greater than or equal to 0'),
    )

    def data(self, **kwargs):
        return {'title': 'rent', 'date': '2019-01-01', 'amount': 500, 'src': self.personal.pk,
                'dst': self.foreign.pk, 'interval': RecurringTransaction.MONTHLY, 'multiplier': 1,
                'weekend_handling': RecurringTransaction.SKIP, 'usual_month_day': 0, **kwargs}

    def check_form(self, url, form_name='form', **extra):
        for field, value, message in self.invalid:
            with self.subTest(field=field, value=value):
                response = self.client.post(url, self.data(**{field: value}, **extra))
                self.assertEqual(response.status_code, 200)
                form = response.context[form_name]
                self.assertEqual(list(form.errors), [field])
                self.assertContains(response, message)

    def test_create(self):
        self.check_form(reverse('recurrence_create'))
        self.assertFalse(RecurringTransaction.objects.exists())

    def test_limits_are_accepted(self):
        for values in ({'multiplier': 1, 'usual_month_day': 0}, {'multiplier': 1000, 'usual_month_day': 31}):
            with self.subTest(**values):
                response = self.client.post(reverse('recurrence_create'), self.data(**values))
                self.assertRedirects(response, reverse('recurrences'))

    def test_update(self):
        self.client.post(reverse('recurrence_create'), self.data())
        recurrence = RecurringTransaction.objects.get()
        self.check_form(reverse('recurrence_update', args=[recurrence.pk]))
        recurrence.refresh_from_db()
        self.assertEqual((recurrence.multiplier, recurrence.usual_month_day), (1, 0))

    def test_admin(self):
        self.check_form(reverse('admin:silverstrike_recurringtransaction_add'), 'adminform',
                        transaction_type=Transaction.WITHDRAW)
        self.assertFalse(RecurringTransaction.objects.exists())


class StoredRecurrenceTests(RecurrenceValueTestCase):
    """
    Rows can have any value, validators only check new input. A regression makes these run forever.
    """
    def create(self, day, **kwargs):
        values = {'interval': RecurringTransaction.MONTHLY, **kwargs}
        recurrence = RecurringTransaction.objects.create(
            title='rent', amount=500, date=day, src=self.personal, dst=self.foreign,
            transaction_type=Transaction.WITHDRAW, **values)
        transaction = create_transaction('rent', self.personal, self.foreign, 500, Transaction.WITHDRAW, day)
        transaction.recurrence = recurrence
        transaction.save()
        return recurrence

    def assertNextDate(self, recurrence, expected):
        self.assertRedirects(self.client.post(reverse('update_current_recurrences')), reverse('recurrences'))
        recurrence.refresh_from_db()
        self.assertEqual(recurrence.date, expected)

    def test_multiplier_zero(self):
        self.assertNextDate(self.create(date(2019, 1, 1), multiplier=0), date(2019, 2, 1))

    def test_multiplier_zero_daily(self):
        self.assertNextDate(self.create(date(2019, 1, 1), multiplier=0, interval=RecurringTransaction.DAILY),
                            date(2019, 1, 2))

    def test_multiplier_zero_skipping_weekends(self):
        # a saturday, so are the first of february and march 2020
        recurrence = self.create(date(2020, 2, 1), multiplier=0, usual_month_day=1,
                                 weekend_handling=RecurringTransaction.SKIP)
        response = self.client.post(
            reverse('recurrence_transaction_create', args=[recurrence.pk]),
            {'title': 'rent', 'src': self.personal.pk, 'dst': 'foreign', 'amount': 500, 'date': '2020-02-01'})
        self.assertEqual(response.status_code, 302)
        recurrence.refresh_from_db()
        self.assertEqual(recurrence.date, date(2020, 4, 1))

    def test_previous_weekday_in_previous_month(self):
        # september 1st 2018 is a saturday, its previous weekday is the date we start from
        recurrence = self.create(date(2018, 8, 31), usual_month_day=1,
                                 weekend_handling=RecurringTransaction.PREVIOUS_WEEKDAY)
        self.assertNextDate(recurrence, date(2018, 10, 1))

    def test_usual_month_day_too_large(self):
        self.assertNextDate(self.create(date(2019, 1, 31), usual_month_day=2 ** 31 - 1), date(2019, 2, 28))

    def test_date_out_of_range(self):
        for interval in (RecurringTransaction.DAILY, RecurringTransaction.WEEKLY,
                         RecurringTransaction.MONTHLY, RecurringTransaction.ANNUALLY):
            with self.subTest(interval=interval):
                self.assertNextDate(self.create(date(2019, 1, 1), multiplier=2 ** 31 - 1, interval=interval),
                                    date.max)

    def test_never_on_a_weekday(self):
        # weekdays repeat every 400 years
        recurrence = self.create(date(2020, 2, 1), multiplier=400, interval=RecurringTransaction.ANNUALLY,
                                 weekend_handling=RecurringTransaction.SKIP)
        self.assertNextDate(recurrence, date.max)

    def test_transaction_on_last_possible_date(self):
        recurrence = self.create(date(2019, 1, 1), multiplier=1000, interval=RecurringTransaction.ANNUALLY)
        recurrence.recurrences.update(date=date.max)
        self.assertNextDate(recurrence, date.max)
