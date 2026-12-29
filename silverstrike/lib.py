import datetime

from dateutil.relativedelta import relativedelta

from django.http import Http404


def last_day_of_month(any_day):
    next_month = any_day.replace(day=28) + datetime.timedelta(days=4)
    return next_month - datetime.timedelta(days=next_month.day)


def month_or_404(year, month):
    """The first day of the month, for years and months entered by users"""
    try:
        first_day = datetime.date(year, month, 1)
        # the pages show up to two months before and one after, these have to exist as well
        first_day - relativedelta(months=2)
        first_day + relativedelta(months=1)
    except (ValueError, OverflowError):
        raise Http404('Invalid month')
    return first_day
