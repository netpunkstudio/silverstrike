from datetime import date

from django.test import TestCase
from django.urls import reverse

from silverstrike.models import Account, AccountType, RecurringTransaction, Transaction
from silverstrike.tests import create_transaction


class RecurrenceTests(TestCase):
    def setUp(self):
        self.personal = Account.objects.create(name='personal')
        self.foreign = Account.objects.create(
            name='foreign',
            account_type=AccountType.FOREIGN)

        self.date = date(2018, 1, 30)
        self.recurrence = RecurringTransaction.objects.create(
            title='some recurrence',
            amount=25,
            date=self.date,
            usual_month_day=30,
            src=self.personal,
            dst=self.foreign,
            interval=RecurringTransaction.MONTHLY,
            transaction_type=Transaction.WITHDRAW)

    def test_average_with_no_transactions(self):
        self.assertEqual(self.recurrence.average_amount, '—')

    def test_str_method(self):
        self.assertEqual('{}'.format(self.recurrence), 'some recurrence')

    def test_absolute_url(self):
        self.assertEqual(self.recurrence.get_absolute_url(),
                         reverse('recurrence_detail', args=[self.recurrence.pk]))

    def test_past_date_is_due(self):
        self.assertTrue(self.recurrence.is_due)

    def test_current_date_is_due(self):
        self.recurrence.date = date.today()
        self.assertTrue(self.recurrence.is_due)

    def test_future_date_is_not_due(self):
        self.recurrence.date = date(2100, 1, 1)
        self.assertFalse(self.recurrence.is_due)

    def test_update_monthly(self):
        self.recurrence.update_date(save=True)
        self.assertEqual(self.recurrence.date, date(2018, 2, 28))
        self.recurrence.update_date(save=True)
        self.assertEqual(self.recurrence.date, date(2018, 3, 30))

    def test_update_quarterly(self):
        self.recurrence.interval = RecurringTransaction.QUARTERLY
        self.recurrence.update_date(save=True)
        self.assertEqual(self.recurrence.date, date(2018, 4, 30))

    def test_update_biannually(self):
        self.recurrence.interval = RecurringTransaction.BIANNUALLY
        self.recurrence.update_date(save=True)
        self.assertEqual(self.recurrence.date, date(2018, 7, 30))

    def test_update_annually(self):
        self.recurrence.interval = RecurringTransaction.ANNUALLY
        self.recurrence.update_date(save=True)
        self.assertEqual(self.recurrence.date, date(2019, 1, 30))

    def assertNextDates(self, start, *expected, **values):
        for name, value in dict(values, date=start).items():
            setattr(self.recurrence, name, value)
        self.recurrence.save()
        dates = []
        for _ in expected:
            self.recurrence.update_date(save=True)
            self.recurrence.refresh_from_db()
            dates.append(self.recurrence.date)
        self.assertEqual(dates, list(expected))

    def test_next_weekday_in_next_month(self):
        # august 31st 2019 is a saturday, november 30th as well
        self.assertNextDates(
            date(2019, 7, 31), date(2019, 9, 2), date(2019, 9, 30), date(2019, 10, 31),
            date(2019, 12, 2), date(2019, 12, 31),
            usual_month_day=31, weekend_handling=RecurringTransaction.NEXT_WEEKDAY)

    def test_previous_weekday_in_previous_month(self):
        # september 1st 2018 is a saturday
        self.assertNextDates(
            date(2018, 7, 2), date(2018, 8, 31), date(2018, 11, 1), date(2019, 1, 1), date(2019, 3, 1),
            usual_month_day=1, multiplier=2, weekend_handling=RecurringTransaction.PREVIOUS_WEEKDAY)

    def test_previous_weekday_in_previous_year(self):
        # january 1st is a saturday in 2022, and a sunday in 2023
        self.assertNextDates(
            date(2021, 1, 1), date(2021, 12, 31), date(2022, 12, 30), date(2024, 1, 1),
            usual_month_day=1, interval=RecurringTransaction.ANNUALLY,
            weekend_handling=RecurringTransaction.PREVIOUS_WEEKDAY)

    def test_date_that_does_not_match_the_usual_day(self):
        # the 3rd is not a shifted 31st, and the 2nd is only one after a weekend
        for start in (date(2019, 9, 3), date(2019, 10, 2)):
            with self.subTest(start=start):
                last_day = date(2019, 10, 31) if start.month == 9 else date(2019, 12, 2)
                self.assertNextDates(start, last_day, usual_month_day=31,
                                     weekend_handling=RecurringTransaction.NEXT_WEEKDAY)

    def test_shifted_date_without_usual_day(self):
        self.assertNextDates(date(2019, 9, 2), date(2019, 10, 2), usual_month_day=0,
                             weekend_handling=RecurringTransaction.NEXT_WEEKDAY)

    def test_shifted_dates_at_the_ends_of_the_calendar(self):
        # the first possible date is a monday, the last one a friday
        for handling in (RecurringTransaction.NEXT_WEEKDAY, RecurringTransaction.PREVIOUS_WEEKDAY):
            with self.subTest(handling=handling):
                self.assertNextDates(date.min, date(1, 2, 15), usual_month_day=15, weekend_handling=handling)
                self.assertNextDates(date.max, date.max, usual_month_day=1, weekend_handling=handling)

    def test_update_disabled_recurrences(self):
        self.recurrence.interval = RecurringTransaction.DISABLED
        self.recurrence.update_date(save=True)
        self.assertEqual(self.recurrence.date, self.date)

    def test_active_recurrences_are_not_disabled(self):
        self.assertFalse(self.recurrence.is_disabled)

    def test_disabled_recurrences_are_disabled(self):
        self.recurrence.interval = RecurringTransaction.DISABLED
        self.assertTrue(self.recurrence.is_disabled)

    def test_recurrence_string(self):
        self.assertEqual(self.recurrence.get_recurrence, 'Monthly')

    def test_signed_amount_for_withdraws(self):
        self.assertEqual(self.recurrence.signed_amount, -25)

    def test_signed_amount_for_deposits(self):
        self.recurrence.transaction_type = Transaction.DEPOSIT
        self.assertEqual(self.recurrence.signed_amount, 25)

    def test_is_withdraw_method(self):
        self.assertTrue(self.recurrence.is_withdraw)
        self.assertFalse(self.recurrence.is_deposit)

    def test_is_deposit_method(self):
        self.recurrence.transaction_type = Transaction.DEPOSIT
        self.assertTrue(self.recurrence.is_deposit)
        self.assertFalse(self.recurrence.is_withdraw)

    def test_average_amount_for_withdrawals(self):
        for i in range(1, 11):
            t = create_transaction('meh', self.personal, self.foreign, i * 10, Transaction.WITHDRAW)
            t.recurrence = self.recurrence
            t.save()
        self.assertEqual(self.recurrence.average_amount, -sum([i * 10 for i in range(1, 11)]) / 10)

    def test_average_amount_for_deposits(self):
        for i in range(1, 11):
            t = create_transaction('meh', self.foreign, self.personal, i * 10, Transaction.DEPOSIT)
            t.recurrence = self.recurrence
            t.save()
        self.recurrence.transaction_type = Transaction.DEPOSIT
        self.recurrence.save()
        self.assertEqual(self.recurrence.average_amount, sum([i * 10 for i in range(1, 11)]) / 10)

    def test_due_in_month_queryset(self):
        # TODO add a test
        pass
