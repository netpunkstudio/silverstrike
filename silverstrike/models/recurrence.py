from calendar import monthrange
from datetime import date, timedelta

from dateutil.relativedelta import relativedelta

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils.translation import gettext as _

from .account import Account
from .category import Category
from .transaction import Split, Transaction
from ..lib import last_day_of_month


class RecurringTransactionManager(models.Manager):
    def due_in_month(self, month=None):
        if not month:
            month = date.today()
        month = last_day_of_month(month)
        queryset = self.get_queryset().filter(date__lte=month)
        return queryset.exclude(interval=RecurringTransaction.DISABLED)


class RecurringTransaction(models.Model):
    DISABLED = 0
    MONTHLY = 1
    QUARTERLY = 2
    BIANNUALLY = 3
    ANNUALLY = 4
    WEEKLY = 5
    DAILY = 6

    RECCURENCE_OPTIONS = (
        (DISABLED, _('Disabled')),
        (DAILY, _('Daily')),
        (WEEKLY, _('Weekly')),
        (MONTHLY, _('Monthly')),
        (QUARTERLY, _('Quarterly')),
        (BIANNUALLY, _('Biannually')),
        (ANNUALLY, _('Annually'))
        )

    SAME_DAY = 0
    PREVIOUS_WEEKDAY = 1
    NEXT_WEEKDAY = 2
    SKIP = 3

    WEEKEND_SKIPPING = (
        (SKIP, _('Skip recurrence')),
        (SAME_DAY, _('Same day')),
        (PREVIOUS_WEEKDAY, _('Previous weekday')),
        (NEXT_WEEKDAY, _('Next weekday'))
    )

    class Meta:
        ordering = ['date']

    objects = RecurringTransactionManager()

    title = models.CharField(max_length=64)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    usual_month_day = models.PositiveIntegerField(
        default=0, validators=[MinValueValidator(0), MaxValueValidator(31)])
    date = models.DateField()
    src = models.ForeignKey(Account, models.CASCADE)
    dst = models.ForeignKey(Account, models.CASCADE,
                            related_name='opposing_recurring_transactions')
    interval = models.IntegerField(choices=RECCURENCE_OPTIONS)
    transaction_type = models.IntegerField(choices=Transaction.TRANSACTION_TYPES[:3])
    category = models.ForeignKey(Category, models.SET_NULL, null=True, blank=True)
    last_modified = models.DateTimeField(auto_now=True)

    multiplier = models.PositiveIntegerField(
        default=1, validators=[MinValueValidator(1), MaxValueValidator(1000)])
    weekend_handling = models.IntegerField(default=SAME_DAY, choices=WEEKEND_SKIPPING)

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse('recurrence_detail', args=[self.pk])

    @property
    def is_due(self):
        return date.today() >= self.date

    def update_date(self, date=None, save=False):
        """
        Calculates the date to the next occurence and optionally saves it.
        It uses the usual_month_day if set for setting the correct day in a monthly recurrence

        Only the date after weekend handling is stored. With a usual_month_day the original date can
        be derived from it, so a shift into another month doesn't affect later dates. Without one the
        original day is not known, and later dates are based on the shifted one.

        The new date is always later, or the last possible date if there is no later one.
        """
        delta = None
        if not date:
            date = self.date
        if self.interval == self.MONTHLY:
            delta = relativedelta(months=1)
        elif self.interval == self.QUARTERLY:
            delta = relativedelta(months=3)
        elif self.interval == self.BIANNUALLY:
            delta = relativedelta(months=6)
        elif self.interval == self.ANNUALLY:
            delta = relativedelta(years=1)
        elif self.interval == self.WEEKLY:
            delta = relativedelta(weeks=1)
        elif self.interval == self.DAILY:
            delta = relativedelta(days=1)
        else:
            return
        # existing rows may have a multiplier of 0, which would never advance the date
        delta *= max(self.multiplier, 1)
        try:
            date = self._get_next_date(date, delta)
        except (OverflowError, ValueError):
            # after the year 9999
            date = date.max
        if save:
            self.date = date
            self.save()
        return date

    def _get_next_date(self, start, delta):
        if self.interval in [self.WEEKLY, self.DAILY]:
            return start + delta
        day = self._get_unshifted_date(start)
        while True:
            day = self._set_usual_day(day + delta)
            result = self._handle_weekend(day)
            # the previous weekday of the 1st may be the date in the previous month we started from
            if result and result > start:
                return result

    def _set_usual_day(self, day):
        if self.usual_month_day > 0:
            return day.replace(day=min(self.usual_month_day, monthrange(day.year, day.month)[1]))
        return day

    def _handle_weekend(self, day):
        """Returns the date to use instead of day, or None if it is skipped"""
        if day.weekday() > 4:
            if self.weekend_handling == self.SKIP:
                return None
            elif self.weekend_handling == self.NEXT_WEEKDAY:
                return day + timedelta(days=7 - day.weekday())
            elif self.weekend_handling == self.PREVIOUS_WEEKDAY:
                return day - timedelta(days=day.weekday() - 4)
        return day

    def _get_unshifted_date(self, shifted):
        """
        Returns the occurrence that weekend handling moved to the given date. That is the date itself
        if there is none, because it was not moved or doesn't match the usual_month_day.
        """
        if self.usual_month_day > 0 and self.weekend_handling in [self.NEXT_WEEKDAY, self.PREVIOUS_WEEKDAY]:
            for offset in (-2, -1, 1, 2):
                try:
                    day = shifted + timedelta(days=offset)
                    if day == self._set_usual_day(day) and self._handle_weekend(day) == shifted:
                        return day
                except OverflowError:
                    # outside of the calendar
                    continue
        return shifted

    @property
    def is_disabled(self):
        return self.interval == self.DISABLED

    @property
    def get_recurrence(self):
        for r, name in self.RECCURENCE_OPTIONS:
            if r == self.interval:
                return name

    @property
    def signed_amount(self):
        if self.transaction_type == Transaction.WITHDRAW:
            return -self.amount
        else:
            return self.amount

    @property
    def is_withdraw(self):
        return self.transaction_type == Transaction.WITHDRAW

    @property
    def is_deposit(self):
        return self.transaction_type == Transaction.DEPOSIT

    @property
    def average_amount(self):
        average = Split.objects.personal().recurrence(self.id).aggregate(
            models.Avg('amount'))['amount__avg']
        if not average:
            return '—'
        return round(average, 2)
