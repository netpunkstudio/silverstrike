from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from silverstrike.models import Budget, Category

# the pages link to the months around the shown one, the first and last ones do not have these
INVALID = [(2026, 13), (2026, 0), (0, 1), (1, 1), (1, 2), (9999, 12), (10000, 1), (10 ** 30, 1), (2026, 10 ** 30)]
VALID = [(2026, 1), (2026, 12), (1, 3), (1, 12), (9999, 1), (9999, 11)]


class InvalidMonthTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(username='admin', password='pass')
        self.category = Category.objects.create(name='Food')

    def _urls(self, months):
        for year, month in months:
            yield '/budgets/{}/{}/'.format(year, month)
            yield '/categories/month/{}/{}/'.format(year, month)
            yield '/categories/{}/{}/{}/'.format(self.category.pk, year, month)

    def test_anonymous_users_are_redirected_to_login(self):
        for url in self._urls(INVALID + VALID):
            for method in (self.client.get, self.client.post):
                with self.subTest(url=url, method=method.__name__):
                    self.assertRedirects(
                        method(url), '{}?next={}'.format(reverse('account_login'), url),
                        fetch_redirect_response=False)

    def test_invalid_months_are_not_found(self):
        self.client.force_login(self.user)
        for url in self._urls(INVALID):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)

    def test_first_and_last_months(self):
        self.client.force_login(self.user)
        for url in self._urls(VALID):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_posted_month(self):
        data = {'form-TOTAL_FORMS': 1, 'form-INITIAL_FORMS': 1, 'form-0-budget_id': -1,
                'form-0-category_id': self.category.pk, 'form-0-category_name': 'Food',
                'form-0-spent': 0, 'form-0-left': 0, 'form-0-amount': 5}
        url = reverse('budgets')
        for month in ('0001-01-01', '9999-12-01', '9999-12-31'):
            with self.subTest(month=month):
                data['form-0-month'] = month
                self.assertRedirects(
                    self.client.post(url, data), '{}?next={}'.format(reverse('account_login'), url),
                    fetch_redirect_response=False)
                self.client.force_login(self.user)
                self.assertEqual(self.client.post(url, data).status_code, 404)
                self.client.logout()
        self.assertFalse(Budget.objects.exists())
