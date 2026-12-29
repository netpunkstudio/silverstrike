import re
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from silverstrike.models import AccountType, Category, Transaction
from silverstrike.tests import create_account, create_transaction


def chart_data(response):
    """Returns the contents of every data array in the page's scripts, without whitespace"""
    script = response.content.decode().split('<script type="text/javascript">')[-1]
    return [re.sub(r'\s', '', data) for data in re.findall(r'\bdata: \[(.*?)\]', script, re.DOTALL)]


class ReportTestCase(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_user(username='user'))
        self.personal = create_account('personal')
        self.savings = create_account('savings')
        self.shop = create_account("Joe's shop", AccountType.FOREIGN)
        self.employer = create_account('employer', AccountType.FOREIGN)

    def deposit(self, amount, date, **kwargs):
        return create_transaction('in', self.employer, self.personal, Decimal(amount),
                                  Transaction.DEPOSIT, date, **kwargs)

    def withdraw(self, amount, date, **kwargs):
        return create_transaction('out', self.personal, self.shop, Decimal(amount),
                                  Transaction.WITHDRAW, date, **kwargs)


class IncomeExpenseReportTests(ReportTestCase):
    def get(self, **kwargs):
        response = self.client.get(reverse('income_expense_report'), **kwargs)
        self.assertEqual(response.status_code, 200)
        return response

    def rows(self):
        return [(row['month'], row['income'], row['expense'], row['total'])
                for row in self.get().context['result']]

    def test_no_transactions(self):
        response = self.get()
        self.assertEqual(response.context['result'], [])
        self.assertEqual(chart_data(response), ['', '', ''])

    def test_month_with_income_and_expenses(self):
        self.deposit('1000.50', date(2020, 1, 1))
        self.deposit('10', date(2020, 1, 31))
        self.withdraw('20.25', date(2020, 1, 15))
        self.withdraw('5', date(2020, 1, 16))
        self.assertEqual(self.rows(), [
            (date(2020, 1, 1), Decimal('1010.50'), Decimal('-25.25'), Decimal('985.25'))])

    def test_month_with_only_income(self):
        self.deposit('100', date(2020, 1, 5))
        self.assertEqual(self.rows(), [(date(2020, 1, 1), 100, 0, 100)])

    def test_month_with_only_expenses(self):
        self.withdraw('30', date(2020, 1, 5))
        self.assertEqual(self.rows(), [(date(2020, 1, 1), 0, -30, -30)])

    def test_one_sided_months_do_not_shift_other_months(self):
        # not created in order, and nothing happened in april
        self.withdraw('50', date(2020, 5, 5))
        self.deposit('500', date(2020, 5, 5))
        self.withdraw('30', date(2020, 3, 5))
        self.deposit('200', date(2020, 2, 5))
        self.deposit('100', date(2019, 12, 5))
        self.withdraw('10', date(2019, 12, 5))
        self.assertEqual(self.rows(), [
            (date(2019, 12, 1), 100, -10, 90),
            (date(2020, 2, 1), 200, 0, 200),
            (date(2020, 3, 1), 0, -30, -30),
            (date(2020, 5, 1), 500, -50, 450)])

    def test_months_without_income_or_expenses_are_left_out(self):
        create_transaction('transfer', self.personal, self.savings, 10,
                           Transaction.TRANSFER, date(2020, 1, 5))
        self.withdraw('0', date(2020, 2, 5))
        self.withdraw('10', date.today() + timedelta(days=1))
        self.assertEqual(self.rows(), [])

    def test_german_locale(self):
        self.deposit('1234.56', date(2020, 3, 5))
        self.withdraw('34.06', date(2020, 3, 5))
        self.deposit('7.25', date(2020, 5, 5))
        response = self.get(headers={'accept-language': 'de'})
        self.assertEqual(chart_data(response), ['1234.56,7.25,', '-34.06,0,', '1200.50,7.25,'])
        self.assertContains(response, "'Mär 2020',")
        self.assertContains(response, '<td class="money">1.234,56</td>', html=True)


class CategoryDetailChartTests(ReportTestCase):
    def test_german_locale(self):
        category = Category.objects.create(name='category')
        self.withdraw('1.25', date(2020, 1, 5), category=category)
        self.withdraw('2.50', date(2020, 2, 5), category=category)
        self.withdraw('1234.56', date(2020, 3, 5), category=category)
        response = self.client.get(
            reverse('category_month', args=[category.pk, 2020, 3]), headers={'accept-language': 'de'})
        self.assertEqual(chart_data(response), ['1234.56,', '1234.56,', '-1.25,-2.50,-1234.56'])
        self.assertContains(response, '"Januar 2020", "Februar 2020", "März 2020"')
        self.assertContains(response, '"Joe\\u0027s shop",')
        self.assertContains(response, '<td class="money">-1.234,56</td>', html=True)
