from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User

from rest_framework.test import APITestCase

from silverstrike.models import (Account, AccountType, Category, RecurringTransaction,
                                 Split, Transaction)
from silverstrike.tests import create_transaction


class RestTestCase(APITestCase):
    def setUp(self):
        # report a server error as response, like a client sees it
        self.client.raise_request_exception = False
        self.client.force_login(User.objects.create_user(username='user', password='pass'))
        self.personal = Account.objects.create(name='Personal')
        self.savings = Account.objects.create(name='Savings')
        self.shop = Account.objects.create(name='Shop', account_type=AccountType.FOREIGN)
        self.other_shop = Account.objects.create(name='Other', account_type=AccountType.FOREIGN)
        self.system, _ = Account.objects.get_or_create(
            account_type=AccountType.SYSTEM, defaults={'name': 'System'})
        self.category = Category.objects.create(name='Category')

    def request(self, method, path, data=None, status=200):
        response = getattr(self.client, method)('/rest/' + path, data, format='json')
        self.assertEqual(response.status_code, status, getattr(response, 'data', None))
        return getattr(response, 'data', None)


def split(account, opposing_account, amount, **kwargs):
    return dict({'title': 'split', 'account': account.pk, 'opposing_account': opposing_account.pk,
                 'amount': amount, 'date': '2020-01-03'}, **kwargs)


class TransactionCreateTests(RestTestCase):
    def payload(self, *splits, **kwargs):
        return dict({'title': 'groceries', 'date': '2020-01-02', 'transaction_type': Transaction.WITHDRAW,
                     'splits': splits or [split(self.personal, self.shop, '-10.50'),
                                          split(self.shop, self.personal, '10.50')]}, **kwargs)

    def create(self, *splits, status=201, **kwargs):
        return self.request('post', 'transactions/', self.payload(*splits, **kwargs), status)

    def assertRejected(self, *splits, **kwargs):
        response = self.create(*splits, status=400, **kwargs)
        self.assertFalse(Transaction.objects.exists())
        self.assertFalse(Split.objects.exists())
        return response

    def test_derives_accounts_and_amount(self):
        data = self.create()
        transaction = Transaction.objects.get()
        self.assertEqual(data['id'], transaction.pk)
        self.assertEqual((data['src'], data['dst'], data['amount']), (self.personal.pk, self.shop.pk, '10.50'))
        self.assertEqual((transaction.src, transaction.dst, transaction.amount),
                         (self.personal, self.shop, Decimal('10.50')))
        self.assertEqual(
            set(transaction.splits.values_list('account', 'opposing_account', 'amount', 'date')),
            {(self.personal.pk, self.shop.pk, Decimal('-10.50'), date(2020, 1, 3)),
             (self.shop.pk, self.personal.pk, Decimal('10.50'), date(2020, 1, 3))})

    def test_every_type(self):
        for transaction_type, src, dst in ((Transaction.DEPOSIT, self.shop, self.personal),
                                           (Transaction.WITHDRAW, self.personal, self.shop),
                                           (Transaction.TRANSFER, self.personal, self.savings)):
            with self.subTest(type=transaction_type):
                data = self.create(split(dst, src, 5), split(src, dst, -5), transaction_type=transaction_type)
                self.assertEqual((data['src'], data['dst'], data['amount']), (src.pk, dst.pk, '5.00'))

    def test_accepts_matching_summary(self):
        self.create(src=self.personal.pk, dst=self.shop.pk, amount='10.50')

    def test_rejects_contradicting_summary(self):
        for field, value in (('src', self.savings.pk), ('dst', self.other_shop.pk), ('dst', self.personal.pk),
                             ('amount', 11), ('amount', '-10.50'), ('src', None), ('src', 10 ** 30), ('amount', 'x')):
            with self.subTest(field=field, value=value):
                self.assertIn(field, self.assertRejected(**{field: value}))

    def test_several_splits_between_the_same_accounts(self):
        data = self.create(split(self.personal, self.shop, -6, category=self.category.pk),
                           split(self.personal, self.shop, -4), split(self.shop, self.personal, 10))
        self.assertEqual((data['src'], data['dst'], data['amount']), (self.personal.pk, self.shop.pk, '10.00'))
        self.assertEqual(len(data['splits']), 3)

    def test_several_destinations(self):
        splits = [split(self.personal, self.shop, -6), split(self.shop, self.personal, 6),
                  split(self.personal, self.other_shop, -4), split(self.other_shop, self.personal, 4)]
        self.assertEqual(list(self.assertRejected(*splits)), ['dst'])
        data = self.create(*splits, dst=self.shop.pk)
        self.assertEqual((data['src'], data['dst'], data['amount']), (self.personal.pk, self.shop.pk, '10.00'))

    def test_ambiguous_amount(self):
        splits = [split(self.personal, self.shop, -6), split(self.shop, self.personal, 5),
                  split(self.savings, self.other_shop, -4), split(self.other_shop, self.savings, 5)]
        accounts = {'src': self.personal.pk, 'dst': self.shop.pk}
        self.assertEqual(list(self.assertRejected(*splits, **accounts)), ['amount'])
        self.assertEqual(self.create(*splits, amount=6, **accounts)['amount'], '6.00')

    def test_rejects_bad_splits(self):
        good = split(self.personal, self.shop, -5)
        for splits in ([good, split(self.shop, self.personal, 4)],
                       [split(self.personal, self.shop, 0), split(self.shop, self.personal, 0)],
                       [good, split(self.personal, self.shop, 5)],
                       [good, {'amount': 5}], [good, 'x'], [good, None],
                       [good, dict(split(self.shop, self.personal, 5), account=99999)],
                       [good, split(self.shop, self.personal, 5, category=99999)],
                       [split(self.system, self.personal, -5), split(self.personal, self.system, 5)],
                       [split(self.personal, self.personal, -5), split(self.personal, self.personal, 5)],
                       # the total doesn't fit in the column
                       [split(self.personal, self.shop, '-99999999.99')] * 2 +
                       [split(self.shop, self.personal, '99999999.99')] * 2):
            with self.subTest(splits=splits):
                self.assertRejected(*splits)
        for value in ([], None, 'x', {}):
            with self.subTest(splits=value):
                self.assertRejected(**{'splits': value})
        self.request('post', 'transactions/', {'title': 'x', 'transaction_type': 2}, 400)

    def test_type_has_to_match_accounts(self):
        for transaction_type in (Transaction.DEPOSIT, Transaction.TRANSFER, Transaction.SYSTEM, 9, None, 'x'):
            with self.subTest(type=transaction_type):
                self.assertIn('transaction_type', self.assertRejected(transaction_type=transaction_type))

    def test_split_date_defaults_to_the_transaction(self):
        splits = self.payload()['splits']
        for s in splits:
            del s['date']
        self.create(*splits)
        self.assertEqual(set(Split.objects.values_list('date', flat=True)), {date(2020, 1, 2)})

    def test_ignores_id_and_transaction_of_splits(self):
        other = create_transaction('other', self.savings, self.shop, 1, Transaction.WITHDRAW)
        before = list(other.splits.order_by('pk').values())
        data = self.create(split(self.personal, self.shop, -5, id=before[0]['id'], transaction=other.pk),
                           split(self.shop, self.personal, 5, id=before[1]['id'], transaction=other.pk))
        self.assertEqual(list(other.splits.order_by('pk').values()), before)
        self.assertEqual({s['transaction'] for s in data['splits']}, {data['id']})
        self.assertEqual(Split.objects.count(), 4)

    def test_is_atomic(self):
        create = Split.objects.create
        with mock.patch.object(Split.objects, 'create', side_effect=[mock.DEFAULT, ValueError], wraps=create):
            self.create(status=500)
        self.assertFalse(Transaction.objects.exists())
        self.assertFalse(Split.objects.exists())


class TransactionUpdateTests(RestTestCase):
    def setUp(self):
        super().setUp()
        self.transaction = create_transaction(
            'old', self.personal, self.shop, Decimal('10.00'), Transaction.WITHDRAW, date(2020, 1, 1))
        self.other = create_transaction(
            'other', self.savings, self.shop, Decimal('10.00'), Transaction.WITHDRAW, date(2020, 1, 1))
        self.path = 'transactions/{}/'.format(self.transaction.pk)
        self.debit = self.transaction.splits.get(amount__lt=0)
        self.credit = self.transaction.splits.get(amount__gt=0)

    def rows(self):
        return [list(m.objects.order_by('pk').values()) for m in (Transaction, Split)]

    def assertRejected(self, method, data):
        before = self.rows()
        response = self.request(method, self.path, data, 400)
        self.assertEqual(self.rows(), before)
        return response

    def assertSummary(self, src, dst, amount):
        self.transaction.refresh_from_db()
        self.assertEqual((self.transaction.src, self.transaction.dst, self.transaction.amount), (src, dst, amount))

    def test_list_and_retrieve(self):
        self.assertEqual(self.request('get', 'transactions/')['count'], 2)
        data = self.request('get', self.path)
        self.assertEqual(set(data), {'id', 'title', 'date', 'transaction_type', 'src', 'dst', 'amount',
                                     'splits', 'last_modified'})
        self.assertEqual(set(data['splits'][0]), {
            'id', 'title', 'date', 'account', 'opposing_account', 'amount', 'category', 'transaction',
            'last_modified'})

    def test_patch_without_splits(self):
        data = self.request('patch', self.path, {'title': 'new', 'date': '2020-02-02'})
        self.assertEqual((data['title'], data['date']), ('new', '2020-02-02'))
        self.assertEqual(len(data['splits']), 2)
        self.assertSummary(self.personal, self.shop, 10)

    def test_put_what_was_received(self):
        self.request('put', self.path, self.request('get', self.path))
        self.assertSummary(self.personal, self.shop, 10)

    def test_put_todays_payload(self):
        data = self.request('get', self.path)
        for name in ('src', 'dst', 'amount'):
            del data[name]
        for s in data['splits']:
            sign = -1 if s['amount'].startswith('-') else 1
            s.update(amount=20 * sign, title='new', category=self.category.pk)
            s['account' if sign < 0 else 'opposing_account'] = self.savings.pk
        data = self.request('put', self.path, data)
        self.assertEqual({s['amount'] for s in data['splits']}, {'-20.00', '20.00'})
        self.assertEqual({s['category'] for s in data['splits']}, {self.category.pk})
        self.assertSummary(self.savings, self.shop, 20)

    def test_put_changed_splits_with_old_summary(self):
        data = self.request('get', self.path)
        for s in data['splits']:
            s['amount'] = '-20' if s['amount'].startswith('-') else '20'
        self.request('put', self.path, data)
        self.assertSummary(self.personal, self.shop, 20)

    def test_put_requires_splits(self):
        self.assertIn('splits', self.assertRejected('put', {'title': 'new', 'transaction_type': 2}))

    def test_patch_partial_split(self):
        self.request('patch', self.path, {'splits': [{'id': self.debit.pk, 'title': 'new'}]})
        self.debit.refresh_from_db()
        self.assertEqual((self.debit.title, self.debit.amount), ('new', -10))
        self.request('patch', self.path, {'splits': [
            {'id': self.debit.pk, 'amount': -7}, {'id': self.credit.pk, 'amount': 7}]})
        self.assertSummary(self.personal, self.shop, 7)

    def test_rejects_unbalanced_splits(self):
        self.assertRejected('patch', {'splits': [{'id': self.debit.pk, 'amount': -7}]})
        # the ones that were sent balance, but not together with the other one
        self.assertRejected('patch', {'splits': [{'id': self.debit.pk, 'amount': 0}]})

    def test_rejects_wrong_split_ids(self):
        foreign = self.other.splits.first()
        for pk in (foreign.pk, 99999, 10 ** 30, None, 'x', self.credit.pk):
            with self.subTest(id=pk):
                splits = [split(self.personal, self.shop, -5, id=pk),
                          split(self.shop, self.personal, 5, id=self.credit.pk)]
                payload = {'title': 'new', 'transaction_type': 2, 'splits': splits}
                self.assertIn('splits', self.assertRejected('patch', payload))
                self.assertIn('splits', self.assertRejected('put', payload))
        self.assertIn('splits', self.assertRejected('patch', {'splits': [split(self.personal, self.shop, 0)]}))

    def test_does_not_move_splits_to_other_transactions(self):
        self.request('patch', self.path, {'splits': [{'id': self.debit.pk, 'transaction': self.other.pk}]})
        self.assertEqual(self.transaction.splits.count(), 2)

    def test_rejects_summary_that_contradicts_splits(self):
        for field, value in (('amount', 20), ('src', self.savings.pk), ('dst', self.other_shop.pk),
                             ('transaction_type', Transaction.DEPOSIT),
                             ('transaction_type', Transaction.SYSTEM)):
            with self.subTest(field=field, value=value):
                self.assertIn(field, self.assertRejected('patch', {field: value}))

    def test_rejects_system_account(self):
        self.assertRejected('patch', {'splits': [
            {'id': self.debit.pk, 'account': self.system.pk},
            {'id': self.credit.pk, 'opposing_account': self.system.pk}]})

    def test_change_type(self):
        self.request('patch', self.path, {'transaction_type': Transaction.TRANSFER, 'splits': [
            {'id': self.debit.pk, 'opposing_account': self.savings.pk},
            {'id': self.credit.pk, 'account': self.savings.pk}]})
        self.assertSummary(self.personal, self.savings, 10)

    def test_several_destinations(self):
        create_splits = [(self.personal, self.other_shop, -4), (self.other_shop, self.personal, 4)]
        pks = [Split.objects.create(title='x', transaction=self.transaction, account=a, opposing_account=o,
                                    amount=amount).pk for a, o, amount in create_splits]
        # the accounts are kept, as they are still valid
        self.request('patch', self.path, {'splits': [
            {'id': pks[0], 'amount': -5}, {'id': pks[1], 'amount': 5}]})
        self.assertSummary(self.personal, self.shop, 15)
        self.request('patch', self.path, {'dst': self.other_shop.pk})
        self.assertSummary(self.personal, self.other_shop, 15)

    def test_system_transaction(self):
        self.personal.set_initial_balance(Decimal('-5.00'))
        self.transaction = Transaction.objects.get(transaction_type=Transaction.SYSTEM)
        self.transaction.splits.update(title='x')
        self.path = 'transactions/{}/'.format(self.transaction.pk)
        self.request('put', self.path, self.request('get', self.path))
        self.assertSummary(self.system, self.personal, -5)
        self.request('patch', self.path, {'title': 'new'})
        self.assertSummary(self.system, self.personal, -5)

    def test_update_is_atomic(self):
        before = self.rows()
        with mock.patch.object(Split, 'save', side_effect=ValueError):
            self.request('patch', self.path, {'title': 'new', 'splits': [{'id': self.debit.pk}]}, 500)
        self.assertEqual(self.rows(), before)

    def test_delete(self):
        self.request('delete', self.path, status=204)
        self.assertEqual(Split.objects.count(), 2)
        self.request('get', self.path, status=404)


class RecurrenceTests(RestTestCase):
    def setUp(self):
        super().setUp()
        self.payload = {
            'title': 'rent', 'src': self.personal.pk, 'dst': self.shop.pk, 'amount': '900.00',
            'date': '2020-01-31', 'interval': RecurringTransaction.MONTHLY, 'multiplier': 2,
            'weekend_handling': RecurringTransaction.NEXT_WEEKDAY, 'usual_month_day': 31,
            'category': self.category.pk, 'transaction_type': Transaction.WITHDRAW}

    def test_crud(self):
        data = self.request('post', 'recurrences/', self.payload, 201)
        path = 'recurrences/{}/'.format(data['id'])
        self.assertEqual(self.request('get', 'recurrences/')['results'], [data])
        self.assertEqual(self.request('get', path), data)
        self.assertEqual({name: data[name] for name in self.payload}, self.payload)
        data = self.request('patch', path, {'interval': RecurringTransaction.DISABLED})
        self.assertEqual(data['interval'], RecurringTransaction.DISABLED)
        self.assertEqual(self.request('put', path, self.payload)['interval'], RecurringTransaction.MONTHLY)
        self.request('delete', path, status=204)

    def test_type_follows_accounts(self):
        del self.payload['transaction_type']
        data = self.request('post', 'recurrences/', self.payload, 201)
        self.assertEqual(data['transaction_type'], Transaction.WITHDRAW)
        path = 'recurrences/{}/'.format(data['id'])
        data = self.request('patch', path, {'dst': self.savings.pk})
        self.assertEqual(data['transaction_type'], Transaction.TRANSFER)
        self.request('patch', path, {'transaction_type': Transaction.DEPOSIT}, 400)

    def test_bad_input(self):
        pk = self.request('post', 'recurrences/', self.payload, 201)['id']
        for field, value in (('interval', 9), ('interval', None), ('multiplier', 0), ('multiplier', 1001),
                             ('multiplier', 10 ** 30),
                             ('usual_month_day', 32), ('usual_month_day', -1), ('weekend_handling', 7),
                             ('amount', -1), ('amount', 10 ** 9), ('src', 99999), ('src', self.other_shop.pk),
                             ('dst', self.personal.pk), ('dst', self.system.pk), ('category', 99999),
                             ('transaction_type', Transaction.SYSTEM), ('transaction_type', Transaction.DEPOSIT),
                             ('title', ''), ('date', 'x')):
            with self.subTest(field=field, value=value):
                self.request('post', 'recurrences/', dict(self.payload, **{field: value}), 400)
                self.request('patch', 'recurrences/{}/'.format(pk), {field: value}, 400)
        self.request('post', 'recurrences/', {}, 400)


class EndpointTests(RestTestCase):
    def test_accounts(self):
        data = self.request('post', 'accounts/', {'name': 'New', 'account_type': 2}, 201)
        path = 'accounts/{}/'.format(data['id'])
        self.assertEqual(self.request('get', path), data)
        self.assertEqual(self.request('patch', path, {'active': False})['active'], False)
        self.request('put', path, {'name': 'Newer', 'account_type': 2})
        for bad in ({'name': 'Shop'}, {'name': ''}, {'account_type': 3}, {'account_type': 'x'}, {'active': None}):
            with self.subTest(data=bad):
                self.request('patch', path, bad, 400)
                self.request('post', 'accounts/', dict({'name': 'x', 'account_type': 2}, **bad), 400)
        self.request('post', 'accounts/', [], 400)
        self.request('delete', path, status=204)

    def test_system_account_is_protected(self):
        path = 'accounts/{}/'.format(self.system.pk)
        self.request('get', path)
        self.request('patch', path, {'name': 'x'}, 403)
        self.request('put', path, {'name': 'x', 'account_type': 1}, 403)
        self.request('delete', path, status=403)

    def test_account_transactions(self):
        create_transaction('t', self.personal, self.shop, 1, Transaction.WITHDRAW)
        self.assertEqual(len(self.request('get', 'accounts/{}/transactions/'.format(self.personal.pk))), 1)
        self.request('get', 'accounts/99999/transactions/', status=404)

    def test_categories(self):
        data = self.request('post', 'categories/', {'name': 'New'}, 201)
        path = 'categories/{}/'.format(data['id'])
        self.assertIn(data, self.request('get', 'categories/'))
        self.assertEqual(self.request('get', path), data)
        self.request('put', path, {'name': 'Newer', 'active': False})
        self.request('patch', path, {'active': True})
        self.assertIsNone(data['monthly_budget'])
        self.request('patch', path, {'monthly_budget': '100.50'})
        # clients that don't know the monthly budget keep it
        data = self.request('put', path, {'name': 'Newer'})
        self.assertEqual(data['monthly_budget'], '100.50')
        self.assertIsNone(self.request('patch', path, {'monthly_budget': None})['monthly_budget'])
        for bad in ({'name': ''}, {'name': 'x' * 65}, {'name': None}, {'active': 'maybe'},
                    {'monthly_budget': -1}):
            with self.subTest(data=bad):
                self.request('patch', path, bad, 400)
                self.request('post', 'categories/', dict({'name': 'x'}, **bad), 400)
        self.request('delete', path, status=204)

    def test_unknown_objects_and_methods(self):
        for name in ('accounts', 'transactions', 'categories', 'recurrences'):
            for pk in ('99999', 'x', '9' * 30):
                for method in ('get', 'put', 'patch', 'delete'):
                    with self.subTest(name=name, pk=pk, method=method):
                        self.request(method, '{}/{}/'.format(name, pk), {} if method != 'get' else None, 404)
            self.request('delete', name + '/', status=405)

    def test_browsable_api(self):
        transaction = create_transaction('t', self.personal, self.shop, 1, Transaction.WITHDRAW)
        recurrence = RecurringTransaction.objects.create(
            title='r', src=self.personal, dst=self.shop, amount=1, date=date(2020, 1, 1),
            interval=RecurringTransaction.MONTHLY, transaction_type=Transaction.WITHDRAW)
        User.objects.update(is_superuser=True)
        for name, pk in (('accounts', self.personal.pk), ('transactions', transaction.pk),
                         ('categories', self.category.pk), ('recurrences', recurrence.pk)):
            for path in (name + '/', '{}/{}/'.format(name, pk)):
                with self.subTest(path=path):
                    self.assertEqual(self.client.get('/rest/' + path, HTTP_ACCEPT='text/html').status_code, 200)

    def test_form_data(self):
        transaction = create_transaction('t', self.personal, self.shop, 1, Transaction.WITHDRAW)
        path = '/rest/transactions/{}/'.format(transaction.pk)
        self.assertEqual(self.client.patch(path, {'title': 'new'}, format='multipart').status_code, 200)
        self.assertEqual(self.client.put(
            path, {'title': 'new', 'transaction_type': 2}, format='multipart').status_code, 400)
        self.assertEqual(self.client.post(
            '/rest/transactions/', {'title': 'new', 'transaction_type': 2}, format='multipart').status_code, 400)

    def test_requires_authentication(self):
        self.client.logout()
        for name in ('accounts', 'transactions', 'categories', 'recurrences'):
            for method, path in (('get', ''), ('post', ''), ('get', '1/'), ('put', '1/'), ('patch', '1/'),
                                 ('delete', '1/')):
                with self.subTest(name=name, method=method):
                    self.request(method, '{}/{}'.format(name, path), status=401)
