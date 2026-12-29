from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from silverstrike.models import Account, AccountType
from silverstrike.tests import create_account


class AccountRenameTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user('user'))
        for account_type in (AccountType.PERSONAL, AccountType.FOREIGN):
            create_account('first', account_type)
            create_account('second', account_type)
        create_account('only personal')
        create_account('only foreign', AccountType.FOREIGN)

    def _rename(self, account_type, name, **kwargs):
        account = Account.objects.get(name='first', account_type=account_type)
        response = self.client.post(
            reverse('account_update', args=[account.pk]), {'name': name, **kwargs})
        account.refresh_from_db()
        return account, response

    def test_name_of_same_type(self):
        for account_type in (AccountType.PERSONAL, AccountType.FOREIGN):
            for name in ('second', ' second '):
                with self.subTest(account_type=account_type, name=name):
                    account, response = self._rename(account_type, name)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.context['form'].errors,
                                     {'name': ['An account with this name already exists']})
                    self.assertContains(response, 'An account with this name already exists', count=1)
                    self.assertContains(response, 'value="{}"'.format(name))
                    self.assertEqual(account.name, 'first')

    def test_name_of_other_type(self):
        for account_type, name in ((AccountType.PERSONAL, 'only foreign'),
                                   (AccountType.FOREIGN, 'only personal')):
            with self.subTest(account_type=account_type):
                account, response = self._rename(account_type, name)
                self.assertRedirects(response, account.get_absolute_url())
                self.assertEqual(account.name, name)

    def test_own_name(self):
        account, response = self._rename(AccountType.FOREIGN, 'first')
        self.assertRedirects(response, account.get_absolute_url())
        self.assertTrue(account.active)

        account, response = self._rename(AccountType.PERSONAL, 'first', show_on_dashboard='on')
        self.assertRedirects(response, account.get_absolute_url())
        self.assertTrue(account.show_on_dashboard)
        self.assertFalse(account.active)
