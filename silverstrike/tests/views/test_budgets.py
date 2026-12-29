from datetime import date
from unittest import mock

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.urls import reverse

from silverstrike.models import Budget, Category
from silverstrike.models.budget import BudgetQuerySet


class FakeDate(date):
    @classmethod
    def today(cls):
        return cls(2026, 6, 15)


class BudgetSaveTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser(username='admin', password='pass'))
        self.food = Category.objects.create(name='Food')
        self.rent = Category.objects.create(name='Rent')
        self.current = date(2026, 6, 1)
        self.other = date(2026, 3, 1)
        self.current_url = reverse('budgets')
        self.other_url = reverse('budget_month', args=[2026, 3])
        self._set_today(FakeDate)

    def _set_today(self, fake):
        patcher = mock.patch('silverstrike.views.budgets.date', fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _load(self, url, **amounts):
        """Returns what a browser would post after entering the amounts, by category name"""
        formset = self.client.get(url).context['form']
        data = {field.html_name: field.value() for field in formset.management_form}
        for form in formset:
            data.update({field.html_name: str(field.value()) for field in form})
            if form['category_name'].value() in amounts:
                data[form['amount'].html_name] = amounts[form['category_name'].value()]
        return data

    def _budgets(self):
        return sorted((b.category.name, b.month, b.amount) for b in Budget.objects.all())

    def test_save_other_month(self):
        Budget.objects.create(category=self.food, month=self.current, amount=10)
        Budget.objects.create(category=self.food, month=self.other, amount=20)
        response = self.client.post(self.other_url, self._load(self.other_url, Food='25', Rent='500'))
        self.assertRedirects(response, self.other_url)
        self.assertEqual(self._budgets(), [
            ('Food', self.other, 25), ('Food', self.current, 10), ('Rent', self.other, 500)])

    def test_save_current_month(self):
        Budget.objects.create(category=self.food, month=self.other, amount=20)
        response = self.client.post(self.current_url, self._load(self.current_url, Rent='500'))
        self.assertRedirects(response, self.current_url)
        self.assertEqual(self._budgets(), [('Food', self.other, 20), ('Rent', self.current, 500)])

    def test_zero_removes_budget_of_that_month_only(self):
        Budget.objects.create(category=self.food, month=self.current, amount=10)
        Budget.objects.create(category=self.food, month=self.other, amount=20)
        self.client.post(self.other_url, self._load(self.other_url, Food='0'))
        self.assertEqual(self._budgets(), [('Food', self.current, 10)])

    def _load_before_month_change(self, **amounts):
        data = self._load(self.current_url, **amounts)

        class NextMonth(date):
            @classmethod
            def today(cls):
                return cls(2026, 7, 1)
        self._set_today(NextMonth)
        return data

    def test_save_after_month_change(self):
        data = self._load_before_month_change(Food='30')
        response = self.client.post(self.current_url, data)
        self.assertRedirects(response, reverse('budget_month', args=[2026, 6]))
        self.assertEqual(self._budgets(), [('Food', self.current, 30)])

    def test_invalid_amount_after_month_change(self):
        response = self.client.post(self.current_url, self._load_before_month_change(Food='-1'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['month'], self.current)

    def test_invalid_amounts(self):
        Budget.objects.create(category=self.food, month=self.other, amount=20)
        for amount in ('abc', '', '-1', '1.234', '123456789012'):
            with self.subTest(amount=amount):
                response = self.client.post(
                    self.other_url, self._load(self.other_url, Food=amount, Rent='500'))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context['month'], self.other)
                self.assertContains(response, 'Budget for March 2026')
                self.assertContains(response, 'errorlist')
                self.assertContains(response, 'value="500"')
                # nothing is saved, not even the valid rows
                self.assertEqual(self._budgets(), [('Food', self.other, 20)])

    def test_malformed_month(self):
        for month in ('', 'abc', '2026-13-01'):
            with self.subTest(month=month):
                data = self._load(self.current_url, Food='5')
                data['form-0-month'] = month
                response = self.client.post(self.current_url, data)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context['month'], self.current)
                self.assertFalse(Budget.objects.exists())

    def test_saving_new_budget_twice_keeps_one(self):
        data = self._load(self.other_url, Food='25')
        self.client.post(self.other_url, data)
        self.client.post(self.other_url, data)
        self.assertEqual(self._budgets(), [('Food', self.other, 25)])

    def test_saving_budget_removed_meanwhile(self):
        Budget.objects.create(category=self.food, month=self.other, amount=20)
        for amount, expected in (('0', []), ('25', [('Food', self.other, 25)])):
            with self.subTest(amount=amount):
                data = self._load(self.other_url, Food=amount)
                Budget.objects.all().delete()
                self.assertRedirects(self.client.post(self.other_url, data), self.other_url)
                self.assertEqual(self._budgets(), expected)
                Budget.objects.all().delete()
                Budget.objects.create(category=self.food, month=self.other, amount=20)

    def test_category_removed_meanwhile(self):
        for existing in (False, True):
            for amount in ('0', '25'):
                with self.subTest(existing=existing, amount=amount):
                    removed = Category.objects.create(name='Removed')
                    if existing:
                        Budget.objects.create(category=removed, month=self.other, amount=20)
                    data = self._load(self.other_url, Removed=amount, Rent='500')
                    removed.delete()
                    self.assertRedirects(self.client.post(self.other_url, data), self.other_url)
                    # the database only checks foreign keys at the end of the transaction
                    connection.check_constraints()
                    self.assertEqual(self._budgets(), [('Rent', self.other, 500)])
                    Budget.objects.all().delete()

    def test_untouched_row_keeps_budget_created_meanwhile(self):
        data = self._load(self.other_url, Rent='500')
        Budget.objects.create(category=self.food, month=self.other, amount=20)
        self.client.post(self.other_url, data)
        self.assertEqual(self._budgets(), [('Food', self.other, 20), ('Rent', self.other, 500)])

    def test_budget_created_by_simultaneous_save(self):
        data = self._load(self.other_url, Food='25', Rent='500')
        get = BudgetQuerySet.get

        def get_before_other_save(queryset, *args, **kwargs):
            try:
                return get(queryset, *args, **kwargs)
            except Budget.DoesNotExist:
                # the other request saves right after this one found nothing
                Budget.objects.bulk_create([Budget(amount=1, **kwargs)])
                raise
        with mock.patch.object(BudgetQuerySet, 'get', get_before_other_save):
            self.assertRedirects(self.client.post(self.other_url, data), self.other_url)
        self.assertEqual(self._budgets(), [('Food', self.other, 25), ('Rent', self.other, 500)])

    def test_saving_updates_last_modified(self):
        budget = Budget.objects.create(category=self.food, month=self.other, amount=20)
        self.client.post(self.other_url, self._load(self.other_url, Food='25'))
        self.assertGreater(Budget.objects.get(pk=budget.pk).last_modified, budget.last_modified)
