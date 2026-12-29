from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from silverstrike.models import AccountType, Category, Split, Transaction
from silverstrike.tests import create_account, create_transaction


class TransactionUpdateTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user('user'))
        self.personal = create_account('personal')
        self.savings = create_account('savings')
        self.shop = create_account('shop', AccountType.FOREIGN)
        self.other_shop = create_account('other shop', AccountType.FOREIGN)

    def _create(self, *splits, type=Transaction.WITHDRAW, dst=None):
        """splits are tuples of account, opposing account, amount and optionally the category"""
        transaction = Transaction.objects.create(
            title='original', date=date(2020, 1, 1), transaction_type=type,
            src=self.personal, dst=dst or self.shop, amount=10)
        for account, opposing_account, amount, *category in splits:
            Split.objects.create(
                transaction=transaction, title='original', date=date(2020, 1, 1), account=account,
                opposing_account=opposing_account, amount=amount, category=(category or [None])[0])
        return transaction

    def _urls(self, transaction):
        return [reverse(name, args=[transaction.pk])
                for name in ('transaction_update', 'split_update', 'transaction_detail')]

    def _state(self):
        return (list(Transaction.objects.order_by('pk').values()),
                list(Split.objects.order_by('pk').values()))

    def assertUsesSplitPage(self, transaction):
        update, split, detail = self._urls(transaction)
        before = self._state()
        self.assertRedirects(self.client.get(update), split)
        self.assertRedirects(self.client.post(update, {
            'title': 'changed', 'src': self.personal.pk,
            'dst': self.savings.pk if transaction.is_transfer else 'shop',
            'amount': '20', 'date': '2020-02-02'}), split)
        self.assertEqual(self._state(), before)
        response = self.client.get(detail)
        self.assertNotContains(response, 'href="{}"'.format(update))
        self.assertContains(response, 'href="{}"'.format(split))

    def test_several_positive_splits(self):
        self.assertUsesSplitPage(self._create(
            (self.personal, self.shop, -4), (self.shop, self.personal, 4),
            (self.personal, self.other_shop, -6), (self.other_shop, self.personal, 6)))

    def test_one_positive_split_over_categories(self):
        food, rent = [Category.objects.create(name=name) for name in ('food', 'rent')]
        self.assertUsesSplitPage(self._create(
            (self.personal, self.shop, -4, food), (self.personal, self.shop, -6, rent),
            (self.shop, self.personal, 10)))

    def test_transfer_with_several_splits(self):
        self.assertUsesSplitPage(self._create(
            (self.personal, self.savings, -4), (self.personal, self.savings, -6),
            (self.savings, self.personal, 10), type=Transaction.TRANSFER, dst=self.savings))

    def test_no_positive_split(self):
        self.assertUsesSplitPage(self._create())
        self.assertUsesSplitPage(self._create((self.personal, self.shop, -10)))

    def test_single_positive_split(self):
        self.assertUsesSplitPage(self._create((self.shop, self.personal, 10)))

    def test_zero_amount(self):
        self.assertUsesSplitPage(create_transaction(
            'zero', self.personal, self.shop, 0, Transaction.WITHDRAW))

    def test_two_splits_that_do_not_match(self):
        self.assertUsesSplitPage(self._create(
            (self.personal, self.shop, -10), (self.other_shop, self.personal, 10)))
        self.assertUsesSplitPage(self._create(
            (self.personal, self.shop, -10), (self.shop, self.personal, 9)))

    def test_simple_transaction(self):
        transaction = self._create((self.personal, self.shop, -10), (self.shop, self.personal, 10))
        update, split, detail = self._urls(transaction)
        self.assertContains(self.client.get(detail), 'href="{}"'.format(update))
        self.assertEqual(self.client.get(update).status_code, 200)
        self.assertRedirects(self.client.post(update, {
            'title': 'changed', 'src': self.personal.pk, 'dst': 'other shop',
            'amount': '20', 'date': '2020-02-02'}), detail)
        self.assertEqual(
            sorted(transaction.splits.values_list('amount', 'account__name', 'title')),
            [(-20, 'personal', 'changed'), (20, 'other shop', 'changed')])

    def test_system_transaction(self):
        transaction = self._create((self.personal, self.shop, -10), type=Transaction.SYSTEM)
        update, split, detail = self._urls(transaction)
        self.assertEqual(self.client.get(update).status_code, 404)
        self.assertEqual(self.client.post(update).status_code, 404)
        self.assertNotContains(self.client.get(detail), 'href="{}"'.format(update))

    def test_requires_login(self):
        transaction = self._create()
        self.client.logout()
        update = self._urls(transaction)[0]
        self.assertRedirects(self.client.get(update), '{}?next={}'.format(reverse('account_login'), update))
