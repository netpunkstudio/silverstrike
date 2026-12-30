from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from silverstrike.models import Account, AccountType, Category, Transaction
from silverstrike.tests import create_transaction


class ViewTests(TestCase):
    def setUp(self):
        User.objects.create_superuser(username='admin', email='email@example.com', password='pass')
        self.client.login(username='admin', password='pass')
        self.account = Account.objects.create(name='first account', show_on_dashboard=True)
        self.personal = Account.objects.create(name='personal account')
        self.expense = Account.objects.create(
            name="expense account", account_type=AccountType.FOREIGN)
        self.revenue = Account.objects.create(
            name="revenue account", account_type=AccountType.FOREIGN)

    def test_context_CategoryIndex_with_no_categories(self):
        context = self.client.get(reverse('category_by_month')).context
        self.assertEqual(context['menu'], 'categories')
        self.assertFalse('submenu' in context)
        self.assertEqual(context['categories'], [])

    def test_context_CategoryIndex_with_category(self):
        Category.objects.create(name='Some name')
        response = self.client.get(reverse('category_by_month'))
        self.assertEqual(response.status_code, 200)
        categories = response.context['categories']
        self.assertEqual(categories, [])

    def test_context_CategoryIndex_with_category_with_transactions(self):
        category = Category.objects.create(name='expenses')
        create_transaction('Deposit', self.revenue, self.account, 1500,
                           Transaction.DEPOSIT, category=category)
        create_transaction('Withdraw', self.account, self.expense, 500,
                           Transaction.WITHDRAW, category=category)
        response = self.client.get(reverse('category_by_month'))
        self.assertEqual(response.status_code, 200)
        categories = response.context['categories']
        self.assertEqual(len(categories), 1)
        self.assertEqual(categories[0]['name'], category.name)
        self.assertEqual(categories[0]['spent'], -500)
        self.assertEqual(categories[0]['income'], 1500)

    def test_monthly_budget(self):
        self.client.post(reverse('category_create'), {'name': 'Food', 'active': 'on', 'monthly_budget': '100.50'})
        category = Category.objects.get(name='Food')
        self.assertEqual(category.monthly_budget, 100.5)
        url = reverse('category_update', args=[category.pk])
        self.assertContains(self.client.get(url), 'value="100.50"')
        self.client.post(url, {'name': 'Food', 'active': 'on', 'monthly_budget': ''})
        category.refresh_from_db()
        self.assertIsNone(category.monthly_budget)

    def test_form_shows_errors(self):
        response = self.client.post(reverse('category_create'), {'name': '', 'monthly_budget': '-1'})
        self.assertContains(response, 'This field is required.')
        self.assertContains(response, 'Ensure this value is greater than or equal to 0.')
        self.assertFalse(Category.objects.exists())
