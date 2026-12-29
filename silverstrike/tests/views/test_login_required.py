from django.test import TestCase
from django.urls import URLPattern, reverse

from silverstrike import urls
from silverstrike.models import Account, AccountType, Category, Split, Transaction

PUBLIC = {'manifest'}
ARGS = {
    'year': 2026, 'month': 1, 'account_type': 'all',
    'dstart': '2026-01-01', 'dend': '2026-01-31', 'uuid': '00000000-0000-0000-0000-000000000000',
}


class LoginRequiredTests(TestCase):
    def test_pages_redirect_anonymous_users_to_login(self):
        login = reverse('account_login')
        account = Account.objects.create(name='personal')
        args = dict(ARGS, pk=account.pk, account_id=account.pk)
        checked = 0
        for pattern in urls.urlpatterns:
            if not isinstance(pattern, URLPattern) or not pattern.name or pattern.name in PUBLIC:
                continue
            kwargs = {name: args[name] for name in pattern.pattern.converters}
            url = reverse(pattern.name, kwargs=kwargs)
            for method in (self.client.get, self.client.post):
                with self.subTest(url=url, method=method.__name__):
                    response = method(url)
                    self.assertEqual(response.status_code, 302)
                    self.assertTrue(response.url.startswith(login), response.url)
            checked += 1
        self.assertGreater(checked, 40)

    def test_anonymous_users_can_not_assign_categories(self):
        personal = Account.objects.create(name='personal')
        foreign = Account.objects.create(name='foreign', account_type=AccountType.FOREIGN)
        category = Category.objects.create(name='category')
        transaction = Transaction.objects.create(
            title='t', src=personal, dst=foreign, amount=10, transaction_type=Transaction.WITHDRAW)
        split = Split.objects.create(
            title='t', account=personal, opposing_account=foreign, amount=-10, transaction=transaction)
        self.client.post(reverse('category_assign'), {
            'form-TOTAL_FORMS': 1, 'form-INITIAL_FORMS': 1,
            'form-0-id': split.id, 'form-0-category': category.id})
        split.refresh_from_db()
        self.assertIsNone(split.category)

    def test_rest_api_rejects_anonymous_users(self):
        account = Account.objects.create(name='personal')
        for path in ('accounts/', 'accounts/{}/'.format(account.pk),
                     'accounts/{}/transactions/'.format(account.pk),
                     'transactions/', 'categories/', 'recurrences/', 'account_names',
                     'recurrence_names', 'accounts/personal', 'accounts/foreign'):
            with self.subTest(path=path):
                self.assertEqual(self.client.get('/rest/' + path).status_code, 401)
        self.assertEqual(self.client.post('/rest/accounts/', {'name': 'new', 'account_type': 1}).status_code, 401)
        self.assertEqual(self.client.delete('/rest/accounts/{}/'.format(account.pk)).status_code, 401)
        self.assertTrue(Account.objects.filter(pk=account.pk).exists())
