from contextlib import redirect_stdout
from datetime import date, datetime, timezone
from io import StringIO

from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase

from silverstrike.models import Budget, Category


class BudgetTests(TestCase):
    def test_one_budget_per_category_and_month(self):
        food = Category.objects.create(name='Food')
        rent = Category.objects.create(name='Rent')
        Budget.objects.create(category=food, month=date(2026, 3, 1), amount=1)
        Budget.objects.create(category=food, month=date(2026, 4, 1), amount=1)
        Budget.objects.create(category=rent, month=date(2026, 3, 1), amount=1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Budget.objects.create(category=food, month=date(2026, 3, 1), amount=2)


class MergeDuplicateBudgetsTests(TransactionTestCase):
    """Every parallel test process has its own database, so changing the schema is safe"""

    def _migrate(self, targets=None):
        executor = MigrationExecutor(connection)
        targets = targets or executor.loader.graph.leaf_nodes()
        output = StringIO()
        with redirect_stdout(output):
            state = executor.migrate(targets)
        return state.apps, output.getvalue()

    def setUp(self):
        self.addCleanup(self._migrate)
        apps, _ = self._migrate([('silverstrike', '0011_date_indexes')])
        self.OldBudget = apps.get_model('silverstrike', 'Budget')
        OldCategory = apps.get_model('silverstrike', 'Category')
        self.food = OldCategory.objects.create(name='Food')
        self.rent = OldCategory.objects.create(name='Rent')

    def _create(self, category, month, amount, modified_day):
        budget = self.OldBudget.objects.create(category=category, month=date(2026, month, 1), amount=amount)
        # saving always sets the current time
        self.OldBudget.objects.filter(pk=budget.pk).update(
            last_modified=datetime(2026, 1, modified_day, tzinfo=timezone.utc))
        return budget.pk

    def test_keeps_the_most_recently_modified_budget(self):
        self._create(self.food, 3, 10, 1)
        newest = self._create(self.food, 3, 20, 9)
        self._create(self.food, 3, 30, 5)
        self._create(self.rent, 3, 500, 2)
        highest_id = self._create(self.rent, 3, 600, 2)
        other_month = self._create(self.food, 4, 40, 1)
        _, output = self._migrate()
        self.assertEqual(set(Budget.objects.values_list('pk', 'amount')),
                         {(newest, 20), (highest_id, 600), (other_month, 40)})
        self.assertEqual(output.strip().splitlines(), [
            'Removed duplicate budget: Food, 2026-03-01, removed 30.00, kept 20.00',
            '  Removed duplicate budget: Food, 2026-03-01, removed 10.00, kept 20.00',
            '  Removed duplicate budget: Rent, 2026-03-01, removed 500.00, kept 600.00',
        ])
        with self.assertRaises(IntegrityError):
            Budget.objects.create(category_id=self.food.pk, month=date(2026, 3, 1), amount=1)

    def test_prints_nothing_without_duplicates(self):
        self._create(self.food, 3, 10, 1)
        self._create(self.food, 4, 10, 1)
        self._create(self.rent, 3, 10, 1)
        _, output = self._migrate()
        self.assertEqual(output, '')
        self.assertEqual(Budget.objects.count(), 3)
