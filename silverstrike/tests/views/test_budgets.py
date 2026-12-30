from datetime import date
from html.parser import HTMLParser
from unittest import mock

from django.contrib.auth.models import User
from django.db import connection
from django.test import TestCase
from django.urls import reverse

from silverstrike.models import Account, AccountType, Budget, Category, Transaction
from silverstrike.models.budget import BudgetQuerySet
from silverstrike.tests import create_transaction


class FakeDate(date):
    @classmethod
    def today(cls):
        return cls(2026, 6, 15)


class FormParser(HTMLParser):
    """Collects the fields of the budget formset"""
    def __init__(self, response):
        super().__init__()
        self.data = {}
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'input' and attrs.get('name', '').startswith('form-'):
            self.data[attrs['name']] = attrs.get('value', '')


class BudgetPageMixin:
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
        return self._fill(self.client.get(url), **amounts)

    def _fill(self, response, **amounts):
        """Returns what a browser would post after entering the amounts, by category name"""
        data = FormParser(response).data
        for i in range(int(data['form-TOTAL_FORMS'])):
            name = data['form-{}-category_name'.format(i)]
            if name in amounts:
                data['form-{}-amount'.format(i)] = amounts[name]
        return data

    def _without_original_amounts(self, data):
        return {name: value for name, value in data.items() if 'original_amount' not in name}

    def _set_budget(self, category, amount):
        Budget.objects.filter(category=category, month=self.other).delete()
        if amount:
            Budget.objects.create(category=category, month=self.other, amount=amount)

    def _budgets(self):
        return sorted((b.category.name, b.month, b.amount) for b in Budget.objects.all())


class BudgetSaveTests(BudgetPageMixin, TestCase):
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

    def test_untouched_row_does_nothing(self):
        for language in ('en-us', 'de'):
            self.client.defaults['HTTP_ACCEPT_LANGUAGE'] = language
            for loaded, meanwhile in (
                    ('1234.50', 30), ('1234.50', None), ('1234.50', '1234.50'), (None, 30), (None, None)):
                with self.subTest(language=language, loaded=loaded, meanwhile=meanwhile):
                    self._set_budget(self.food, loaded)
                    self._set_budget(self.rent, None)
                    data = self._load(self.other_url, Rent='500')
                    self._set_budget(self.food, meanwhile)
                    before = list(Budget.objects.values())
                    self.assertRedirects(self.client.post(self.other_url, data), self.other_url)
                    self.assertEqual(
                        list(Budget.objects.filter(category=self.food).values()), before)
                    self.assertEqual(Budget.objects.get(category=self.rent).amount, 500)

    def test_changed_row_wins(self):
        for loaded in (20, None):
            for meanwhile in (30, None):
                with self.subTest(loaded=loaded, meanwhile=meanwhile):
                    self._set_budget(self.food, loaded)
                    data = self._load(self.other_url, Food='25')
                    self._set_budget(self.food, meanwhile)
                    self.client.post(self.other_url, data)
                    self.assertEqual(self._budgets(), [('Food', self.other, 25)])

    def test_zero_removes_recreated_budget(self):
        self._set_budget(self.food, 20)
        Budget.objects.create(category=self.food, month=self.current, amount=10)
        data = self._load(self.other_url, Food='0.00')
        # an id is not reused as long as a newer budget exists
        Budget.objects.create(category=self.rent, month=self.current, amount=10)
        self._set_budget(self.food, 30)
        self.client.post(self.other_url, data)
        self.assertEqual(self._budgets(), [('Food', self.current, 10), ('Rent', self.current, 10)])

    def test_same_amount_in_other_notation_is_untouched(self):
        for loaded, posted in ((5, '5'), (5, '5.0'), (5, '05.00'), (None, '0.00')):
            with self.subTest(loaded=loaded, posted=posted):
                self._set_budget(self.food, loaded)
                data = self._load(self.other_url, Food=posted)
                self._set_budget(self.food, 30)
                self.client.post(self.other_url, data)
                self.assertEqual(self._budgets(), [('Food', self.other, 30)])

    def test_original_amounts_survive_invalid_amount(self):
        self._set_budget(self.food, 20)
        self._set_budget(self.rent, 500)
        pets = Category.objects.create(name='Pets')
        data = self._load(self.other_url, Food='25', Pets='abc')
        self._set_budget(self.food, 30)
        self._set_budget(self.rent, 600)
        response = self.client.post(self.other_url, data)
        self.assertEqual(response.status_code, 200)
        self.client.post(self.other_url, self._fill(response, Pets='7'))
        self.assertEqual(self._budgets(), [
            ('Food', self.other, 25), ('Pets', self.other, 7), ('Rent', self.other, 600)])
        self.assertTrue(Budget.objects.filter(category=pets).exists())

    def test_without_original_amounts(self):
        self._set_budget(self.food, 20)
        data = self._without_original_amounts(self._load(self.other_url, Food='25'))
        self._set_budget(self.rent, 500)
        self.assertRedirects(self.client.post(self.other_url, data), self.other_url)
        self.assertEqual(self._budgets(), [('Food', self.other, 25), ('Rent', self.other, 500)])

        data = self._without_original_amounts(self._load(self.other_url, Food='0'))
        self.assertRedirects(self.client.post(self.other_url, data), self.other_url)
        self.assertEqual(self._budgets(), [('Rent', self.other, 500)])

    def test_without_original_amounts_after_invalid_amount(self):
        data = self._without_original_amounts(self._load(self.other_url, Food='25', Rent='abc'))
        response = self.client.post(self.other_url, data)
        self.assertEqual(response.status_code, 200)
        self.client.post(self.other_url, self._fill(response, Rent='500'))
        self.assertEqual(self._budgets(), [('Food', self.other, 25), ('Rent', self.other, 500)])


class MonthlyBudgetTests(BudgetPageMixin, TestCase):
    def _set(self, monthly_budget, amount=None):
        Category.objects.filter(pk=self.food.pk).update(monthly_budget=monthly_budget)
        Budget.objects.all().delete()
        if amount is not None:
            Budget.objects.create(category=self.food, month=self.other, amount=amount)

    def _get(self):
        """The monthly budget and the amount of the month, None if there is no budget for it"""
        self.food.refresh_from_db()
        budget = Budget.objects.filter(category=self.food, month=self.other).first()
        return self.food.monthly_budget, budget and budget.amount

    def _save(self, data):
        self.assertRedirects(self.client.post(self.other_url, data), self.other_url)

    def _load_food(self, monthly_budget=None, amount=None):
        """None leaves a field as it was loaded"""
        data = self._load(self.other_url)
        index = next(name.split('-')[1] for name, value in data.items() if value == 'Food')
        for name, value in (('monthly_budget', monthly_budget), ('amount', amount)):
            if value is not None:
                data['form-{}-{}'.format(index, name)] = value
        return data

    def _row(self, url=None):
        response = self.client.get(url or self.other_url)
        form, = [form for form in response.context['form'] if form.initial['category_name'] == 'Food']
        return form

    def test_every_combination(self):
        for before, monthly_budget, amount, after in (
                # nothing changed
                ((None, None), None, None, (None, None)),
                ((100, None), None, None, (100, None)),
                ((100, 70), None, None, (100, 70)),
                ((100, 100), None, None, (100, 100)),
                ((100, 0), None, None, (100, 0)),
                # only the monthly budget changed
                ((None, None), '100', None, (100, None)),
                ((None, None), '0', None, (0, None)),
                ((None, 70), '100', None, (100, 70)),
                ((None, 70), '70', None, (70, None)),
                ((100, None), '120', None, (120, None)),
                ((100, None), '', None, (None, None)),
                ((100, 70), '120', None, (120, 70)),
                ((100, 70), '70.0', None, (70, None)),
                ((100, 70), '', None, (None, 70)),
                ((100, 0), '120', None, (120, 0)),
                ((100, 0), '', None, (None, None)),
                # only the month changed
                ((100, None), None, '70', (100, 70)),
                ((100, None), None, '0', (100, 0)),
                ((100, 70), None, '80', (100, 80)),
                ((100, 70), None, '0', (100, 0)),
                ((100, 70), None, '100', (100, None)),
                ((100, 0), None, '100', (100, None)),
                ((0, None), None, '70', (0, 70)),
                ((0, 70), None, '0', (0, None)),
                # both changed
                ((None, None), '100', '70', (100, 70)),
                ((None, None), '100', '100', (100, None)),
                ((None, 70), '100', '0', (100, 0)),
                ((100, None), '120', '70', (120, 70)),
                ((100, None), '120', '120', (120, None)),
                ((100, None), '120', '0', (120, 0)),
                ((100, None), '', '70', (None, 70)),
                ((100, None), '', '0', (None, None)),
                ((100, 70), '120', '100', (120, 100)),
                ((100, 70), '120', '120', (120, None)),
                ((100, 70), '', '0', (None, None))):
            with self.subTest(before=before, monthly_budget=monthly_budget, amount=amount):
                self._set(*before)
                self._save(self._load_food(monthly_budget, amount))
                self.assertEqual(self._get(), after)

    def test_applies_to_every_month_without_budgets(self):
        self._set(100, 70)
        for url, amount, override in ((self.current_url, 100, False), (self.other_url, 70, True),
                                      (reverse('budget_month', args=[2020, 1]), 100, False)):
            with self.subTest(url=url):
                row = self._row(url)
                self.assertEqual((row.initial['amount'], row.is_override), (amount, override))
                self.assertContains(self.client.get(url), 'Only this month', count=int(override))
        self.assertEqual(Budget.objects.count(), 1)

    def test_only_other_months_keep_their_budget(self):
        self._set(100, 70)
        Budget.objects.create(category=self.food, month=self.current, amount=70)
        self._save(self._load_food(amount='100'))
        self.assertEqual(self._budgets(), [('Food', self.current, 70)])

    def test_budget_without_monthly_budget_is_not_marked(self):
        self._set(None, 70)
        self.assertFalse(self._row().is_override)
        self.assertNotContains(self.client.get(self.other_url), 'Only this month')

    def test_totals(self):
        checking = Account.objects.create(name='Checking')
        shop = Account.objects.create(name='Shop', account_type=AccountType.FOREIGN)
        pets = Category.objects.create(name='Pets')
        for category, amount in ((self.food, 30), (self.rent, 500), (pets, 7)):
            create_transaction('t', checking, shop, amount, Transaction.WITHDRAW, self.other, category)
        Category.objects.filter(pk=self.rent.pk).update(monthly_budget=450)
        for amount, allocated, left in ((None, 550, 70), (40, 490, 10), (0, 450, -30)):
            with self.subTest(amount=amount):
                self._set(100, amount)
                context = self.client.get(self.other_url).context
                self.assertEqual((context['allocated'], context['spent'], context['left']),
                                 (allocated, 530, allocated - 530))
                self.assertEqual(self._row().initial['left'], left)

    def test_inactive_category(self):
        self._set(100, 70)
        Category.objects.filter(pk=self.food.pk).update(active=False)
        response = self.client.get(self.other_url)
        self.assertEqual(response.context['allocated'], 70)
        self.assertContains(response, 'Inactive')
        self.assertNotContains(response, 'Only this month')
        response = self.client.get(self.current_url)
        self.assertEqual(response.context['allocated'], 0)
        self.assertNotContains(response, 'Food')

        # the monthly budget can't be edited here, and isn't what the amount is compared to
        self._save(self._load_food(amount='100'))
        self.assertEqual(self._get(), (100, 100))
        data = self._load_food(amount='abc')
        response = self.client.post(self.other_url, data)
        self.assertContains(response, 'errorlist')
        self.assertContains(response, 'Inactive')
        self._save(self._load_food(amount='0'))
        self.assertEqual(self._get(), (100, None))

    def test_untouched_row_does_nothing(self):
        states = ((None, None), (None, 30), ('1234.50', None), ('1234.50', 30), (0, None), (100, 0))
        for language in ('en-us', 'de'):
            self.client.defaults['HTTP_ACCEPT_LANGUAGE'] = language
            for loaded in states:
                for meanwhile in states:
                    with self.subTest(language=language, loaded=loaded, meanwhile=meanwhile):
                        self._set(*loaded)
                        data = self._load_food()
                        self._set(*meanwhile)
                        before = list(Category.objects.values()), list(Budget.objects.values())
                        self._save(data)
                        self.assertEqual(
                            (list(Category.objects.values()), list(Budget.objects.values())), before)

    def test_monthly_budget_changed_meanwhile(self):
        for loaded, posted, meanwhile, after in (
                # only the field that was changed is saved, and the month gets the entered amount
                ((100, None), (None, '70'), (120, None), (120, 70)),
                ((100, None), (None, '120'), (120, None), (120, None)),
                ((100, 70), (None, '100'), (120, 70), (120, 100)),
                ((100, None), (None, '0'), (None, None), (None, None)),
                ((None, 70), (None, '0'), (120, 70), (120, 0)),
                # a changed monthly budget wins
                ((100, None), ('90', None), (120, None), (90, None)),
                ((100, None), ('', None), (120, None), (None, None)),
                # but leaves amounts entered elsewhere alone
                ((100, None), ('90', None), (100, 70), (90, 70)),
                ((100, 90), ('90', None), (100, 70), (90, 70))):
            with self.subTest(loaded=loaded, posted=posted, meanwhile=meanwhile):
                self._set(*loaded)
                data = self._load_food(*posted)
                self._set(*meanwhile)
                self._save(data)
                self.assertEqual(self._get(), after)

    def test_category_removed_meanwhile(self):
        data = self._load_food('100')
        self.food.delete()
        self._save(data)
        self.assertFalse(Category.objects.filter(name='Food').exists())

    def test_page_without_monthly_budgets(self):
        """A page that was loaded before there were monthly budgets"""
        self._set(100)
        data = {name: value for name, value in self._load_food(amount='70').items()
                if 'monthly_budget' not in name}
        self._save(data)
        self.assertEqual(self._get(), (100, 70))

    def test_invalid_monthly_budgets(self):
        self._set(100, 70)
        for value in ('abc', '-1', '1.234', '123456789012', 'NaN'):
            with self.subTest(value=value):
                response = self.client.post(self.other_url, self._load_food(value, '80'))
                self.assertContains(response, 'errorlist')
                self.assertContains(response, 'Only this month')
                self.assertEqual(self._get(), (100, 70))

    def test_original_monthly_budget_survives_invalid_amount(self):
        self._set(100)
        response = self.client.post(self.other_url, self._load_food(amount='abc'))
        self._set(120)
        self._save(self._fill(response, Food='70'))
        self.assertEqual(self._get(), (120, 70))

    def test_saving_updates_last_modified(self):
        self._save(self._load_food('100'))
        self.assertGreater(Category.objects.get(pk=self.food.pk).last_modified, self.food.last_modified)
