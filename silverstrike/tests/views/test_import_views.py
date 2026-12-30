import json
import shutil
import tempfile
from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import override_settings, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from silverstrike import importers
from silverstrike.importers.import_statement import ImportStatement
from silverstrike.models import Account, AccountType, Category, ImportFile, Split, Transaction
from silverstrike.tests import create_transaction

CARD_HEADER = 'Transaction Date,Post Date,Description,Category,Type,Amount,Memo\n'
CHECKING_HEADER = 'Details,Posting Date,Description,Amount,Type,Balance,Check or Slip #\n'


class ImportTestCase(TestCase):
    def setUp(self):
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media)
        settings = override_settings(MEDIA_ROOT=media)
        settings.enable()
        self.addCleanup(settings.disable)
        self.client.force_login(User.objects.create_user('test'))
        self.account = Account.objects.create(name='Chase')

    def upload(self, content):
        return self.client.post(reverse('import_upload'), {
            'file': SimpleUploadedFile('chase.csv', content.encode()),
            'account': self.account.id,
            'importer': importers.IMPORTERS.index(importers.chase)})

    def rows(self, url):
        return self.client.get(url).context['data']

    def form_data(self, rows):
        data = {}
        for i, row in enumerate(rows):
            data['date-{}'.format(i)] = row.transaction_date.isoformat()
            data['title-{}'.format(i)] = row.account
            data['account-{}'.format(i)] = row.account
            data['recurrence-{}'.format(i)] = '-1'
        return data


class ChaseImportViewTests(ImportTestCase):
    def test_card_statement(self):
        url = self.upload(CARD_HEADER + '01/30/2025,02/01/2025,SHOP,Food,Sale,-5.25,\n').url
        response = self.client.post(url, self.form_data(self.rows(url)))
        self.assertRedirects(response, '/', fetch_redirect_response=False)
        transaction = Transaction.objects.get()
        self.assertEqual(transaction.transaction_type, Transaction.WITHDRAW)
        self.assertEqual(str(transaction.date), '2025-01-30')
        self.assertEqual(str(Split.objects.get(account=self.account).amount), '-5.25')
        self.assertEqual(str(Split.objects.exclude(account=self.account).get().amount), '5.25')

    def test_checking_statement(self):
        # checking exports have a trailing comma, i.e. one field more than the header
        url = self.upload(CHECKING_HEADER + 'DEBIT,02/01/2025,RENT,"-1,200.00",ACH_DEBIT,55.00,,\n'
                          'CREDIT,02/02/2025,SALARY,2000.00,ACH_CREDIT, ,,\n').url
        self.assertEqual([(r.account, r.amount) for r in self.rows(url)],
                         [('RENT', -1200), ('SALARY', 2000)])

    def test_byte_order_mark(self):
        url = self.upload('\ufeff' + CARD_HEADER + '01/30/2025,02/01/2025,SHOP,Food,Sale,-5.25,\n').url
        self.assertEqual(len(self.rows(url)), 1)

    def test_large_statement(self):
        url = self.upload(CARD_HEADER + ''.join(
            '01/30/2025,02/01/2025,SHOP,Food,Sale,-{}.00,\n'.format(i + 1) for i in range(300))).url
        self.client.post(url, self.form_data(self.rows(url)))
        self.assertEqual(Transaction.objects.count(), 300)
        self.assertEqual(Split.objects.count(), 600)

    def test_unreadable_uploads_are_rejected(self):
        for content in ('a,b,c,d,e,f\n1,2,3,4,5,6\n',
                        CARD_HEADER,
                        CARD_HEADER + '01/30/2025,02/01/2025,SHOP,Food,Sale,oops,\n'):
            response = self.upload(content)
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, 'errorlist')
            self.assertFalse(ImportFile.objects.exists())

    def test_duplicates(self):
        row = '01/30/2025,02/01/2025,SHOP,Food,Sale,-5.25,\n'
        url = self.upload(CARD_HEADER + row).url
        self.client.post(url, self.form_data(self.rows(url)))
        # one row is known, the second identical purchase and the refund are new
        url = self.upload(CARD_HEADER + row + row + row.replace('-5.25', '5.25')).url
        self.assertEqual([getattr(r, 'ignore', False) for r in self.rows(url)], [True, False, False])

    def test_duplicates_only_consider_the_imported_account(self):
        content = CARD_HEADER + '01/30/2025,02/01/2025,SHOP,Food,Sale,-5.25,\n'
        url = self.upload(content).url
        self.client.post(url, self.form_data(self.rows(url)))
        self.account = Account.objects.create(name='Other card')
        self.assertFalse(hasattr(self.rows(self.upload(content).url)[0], 'ignore'))

    def test_incomplete_rows_are_reported(self):
        url = self.upload(CARD_HEADER + '01/30/2025,02/01/2025,SHOP,Food,Sale,-5.25,\n'
                          '01/30/2025,02/01/2025,CAFE,Food,Sale,-3.00,\n').url
        data = self.form_data(self.rows(url))
        data['account-1'] = ''
        response = self.client.post(url, data)
        self.assertRedirects(response, url, fetch_redirect_response=False)
        response = self.client.get(url)
        self.assertContains(response, '1 transactions were NOT imported')
        self.assertEqual([getattr(r, 'ignore', False) for r in response.context['data']], [True, False])

    def test_edited_date(self):
        url = self.upload(CARD_HEADER + '01/30/2025,02/01/2025,SHOP,Food,Sale,-5.25,\n').url
        data = self.form_data(self.rows(url))
        data['date-0'] = '2025-01-15'
        self.client.post(url, data)
        self.assertEqual(str(Transaction.objects.get().date), '2025-01-15')
        self.assertEqual(str(Split.objects.get(account=self.account).date), '2025-02-01')
        self.assertEqual(str(Split.objects.exclude(account=self.account).get().date), '2025-01-15')

    def test_cleared_date_uses_statement_date(self):
        url = self.upload(CARD_HEADER + '01/30/2025,02/01/2025,SHOP,Food,Sale,-5.25,\n').url
        data = self.form_data(self.rows(url))
        data['date-0'] = ''
        self.client.post(url, data)
        self.assertEqual(str(Transaction.objects.get().date), '2025-01-30')

    def test_invalid_date_is_reported(self):
        url = self.upload(CARD_HEADER + '01/30/2025,02/01/2025,SHOP,Food,Sale,-5.25,\n').url
        for value in ('2025-02-31', 'nonsense'):
            data = self.form_data(self.rows(url))
            data['date-0'] = value
            self.assertRedirects(self.client.post(url, data), url, fetch_redirect_response=False)
            self.assertFalse(Transaction.objects.exists())

    def test_edited_rows_stay_ignored_after_partial_import(self):
        url = self.upload(CARD_HEADER + '01/30/2025,02/01/2025,SHOP,Food,Sale,-5.25,\n'
                          '01/30/2025,02/01/2025,CAFE,Food,Sale,-3.00,\n').url
        data = self.form_data(self.rows(url))
        data['date-0'] = '2025-01-15'
        data['account-1'] = ''
        self.client.post(url, data)
        self.assertEqual([getattr(r, 'ignore', False) for r in self.rows(url)], [True, False])

    def test_failure_imports_nothing(self):
        url = self.upload(CARD_HEADER + '01/30/2025,02/01/2025,SHOP,Food,Sale,-5.25,\n').url
        data = self.form_data(self.rows(url))
        with mock.patch.object(Split.objects, 'bulk_create', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.client.post(url, data)
        self.assertFalse(Transaction.objects.exists())
        self.assertFalse(Account.objects.filter(name='SHOP').exists())

    def test_name_shared_by_personal_and_foreign_account(self):
        Account.objects.create(name='SHOP', account_type=AccountType.FOREIGN)
        personal = Account.objects.create(name='SHOP')
        url = self.upload(CARD_HEADER + '01/30/2025,02/01/2025,SHOP,Food,Sale,-5.25,\n').url
        self.client.post(url, self.form_data(self.rows(url)))
        self.assertEqual(Transaction.objects.get().dst, personal)

    def test_account_with_surrounding_whitespace_is_reused(self):
        shop = Account.objects.create(name='SHOP ', account_type=AccountType.FOREIGN)
        url = self.upload(CARD_HEADER + '01/30/2025,02/01/2025,SHOP,Food,Sale,-5.25,\n').url
        self.client.post(url, self.form_data(self.rows(url)))
        self.assertEqual(Transaction.objects.get().dst, shop)

    def test_shortened_account_name_has_no_trailing_whitespace(self):
        name = 'x' * 63
        url = self.upload(CARD_HEADER + '01/30/2025,02/01/2025,{} SHOP,Food,Sale,-5.25,\n'.format(name)).url
        self.client.post(url, self.form_data(self.rows(url)))
        self.assertEqual(Transaction.objects.get().dst.name, name)


class SuggestionTests(ImportTestCase):
    ROW = '01/30/2025,02/01/2025,{},Food,Sale,-5.25,\n'

    def setUp(self):
        super().setUp()
        self.food = Category.objects.create(name='Food')
        self.rent = Category.objects.create(name='Rent')
        self.shell = self.create_account('Shell', 'SHELL OIL 57444212')

    def create_account(self, name, *descriptions, **kwargs):
        return Account.objects.create(**{
            'name': name, 'account_type': AccountType.FOREIGN, 'import_names': json.dumps(descriptions), **kwargs})

    def upload_rows(self, *descriptions):
        return self.upload(CARD_HEADER + ''.join(self.ROW.format(d) for d in descriptions)).url

    def buy(self, account, title, category=None, day=date(2025, 1, 1)):
        return create_transaction(title, self.account, account, Decimal('5.25'), Transaction.WITHDRAW, day, category)

    def test_similar_description_is_a_guess(self):
        url = self.upload_rows('SHELL OIL 57444212', 'Shell  Oil 12345678', 'OTHER')
        rows = self.rows(url)
        self.assertEqual([getattr(r, 'suggested_account', None) for r in rows], [self.shell, self.shell, None])
        self.assertEqual([hasattr(r, 'is_guess') for r in rows], [False, True, False])
        response = self.client.get(url)
        self.assertContains(response, 'Guess, please check', count=1)
        self.assertContains(response, '<td>Shell  Oil 12345678</td>')

    def test_ambiguous_guess(self):
        self.create_account('Other', 'SHELL OIL 99999999')
        rows = self.rows(self.upload_rows('SHELL OIL 12345678', 'SHELL OIL 57444212'))
        self.assertFalse(hasattr(rows[0], 'suggested_account'))
        self.assertEqual(rows[1].suggested_account, self.shell)

    def test_guess_is_not_a_duplicate(self):
        self.buy(self.shell, 'Fuel', day=date(2025, 1, 30))
        guess, = self.rows(self.upload_rows('SHELL OIL 12345678'))
        self.assertEqual(guess.suggested_account, self.shell)
        self.assertFalse(hasattr(guess, 'ignore'))
        exact, = self.rows(self.upload_rows('SHELL OIL 57444212'))
        self.assertTrue(exact.ignore)

    def test_title(self):
        self.buy(self.shell, 'Fuel')
        rows = self.rows(self.upload_rows('SHELL OIL 57444212', 'SHELL OIL 12345678', 'OTHER 1234'))
        self.assertEqual([r.suggested_title for r in rows], ['Fuel', 'Fuel', 'OTHER 1234'])

    def test_category_is_suggested(self):
        self.buy(self.shell, 'Fuel', self.food)
        url = self.upload_rows('SHELL OIL 57444212', 'OTHER')
        response = self.client.get(url)
        self.assertContains(response, '<option value="{}" selected>Food</option>'.format(self.food.pk),
                            count=1, html=True)
        self.assertEqual(response.context['account_categories'], {'Shell': self.food.pk, 'Chase': None})
        self.food.active = False
        self.food.save()
        self.assertNotContains(self.client.get(url), 'Food</option>')
        self.assertEqual(self.client.get(url).context['account_categories']['Shell'], '')

    def test_personal_account_takes_precedence(self):
        # the same as when the row is imported
        self.buy(self.shell, 'Fuel', self.food)
        Account.objects.create(name='Shell')
        context = self.client.get(self.upload_rows('OTHER')).context
        self.assertIsNone(context['account_categories']['Shell'])

    def test_names_are_escaped(self):
        self.create_account('</script><script>alert(1)</script>')
        self.assertNotContains(self.client.get(self.upload_rows('OTHER')), '<script>alert(1)')

    def import_with_category(self, category, account='Shell'):
        url = self.upload_rows('SHELL OIL 57444212')
        response = self.client.post(url, {
            **self.form_data(self.rows(url)), 'account-0': account, 'category-0': category})
        self.assertRedirects(response, '/', fetch_redirect_response=False)
        return [split.category for split in Transaction.objects.latest('pk').splits.all()]

    def test_category_is_saved_on_both_splits(self):
        self.assertEqual(self.import_with_category(self.food.pk), [self.food, self.food])

    def test_unusable_categories(self):
        deleted = self.rent.pk
        self.rent.delete()
        self.food.active = False
        self.food.save()
        for value in ('', 'x', '-1', '9' * 30, deleted, self.food.pk):
            with self.subTest(value=value):
                self.assertEqual(self.import_with_category(value), [None, None])

    def test_transfers_have_no_category(self):
        Account.objects.create(name='Savings')
        self.assertEqual(self.import_with_category(self.food.pk, 'Savings'), [None, None])
        self.assertEqual(Transaction.objects.get().transaction_type, Transaction.TRANSFER)

    def test_notes_are_saved(self):
        url = self.upload_rows('SHOP')
        data = self.form_data(self.rows(url))
        statement = ImportStatement(account='SHOP', notes='invoice 7', amount=-1, book_date=date(2025, 2, 1))
        with mock.patch.object(importers.chase, 'import_transactions', return_value=[statement]):
            self.client.post(url, data)
        self.assertEqual(Transaction.objects.get().notes, 'invoice 7')

    def test_number_of_queries(self):
        def count(start, stop):
            for i in range(start, stop):
                name = 'SHOP {}'.format(chr(65 + i) * 5)
                account = self.create_account(name, name)
                self.buy(account, 'Title', Category.objects.create(name=name))
                self.create_account('No match %d' % i)
            url = self.upload_rows(*['SHOP {} 1234'.format(chr(65 + i) * 5) for i in range(stop)])
            with CaptureQueriesContext(connection) as queries:
                rows = self.rows(url)
            self.assertTrue(all(row.is_guess and row.suggested_category for row in rows))
            return len(queries)

        self.assertEqual(count(0, 2), count(2, 12))
