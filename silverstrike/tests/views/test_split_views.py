from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from silverstrike.models import AccountType, Split, Transaction
from silverstrike.tests import create_account, create_transaction

SUM_ERROR = 'Sum of all splits has to be 0. You have {} remaining'
EMPTY_ERROR = 'A split transaction needs at least one split'


class SplitViewTestCase(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user('user'))
        self.personal = create_account('personal')
        self.foreign = create_account('foreign', AccountType.FOREIGN)

    def row(self, amount, title='row', **kwargs):
        return {'title': title, 'account': self.personal.pk, 'opposing_account': self.foreign.pk,
                'date': '2020-01-01', 'amount': amount, 'category': '', **kwargs}

    def blank_row(self):
        today = date.today().isoformat()
        return {'title': '', 'account': '', 'opposing_account': '', 'date': today,
                'amount': '', 'category': '', 'initial-date': today}

    def data(self, *rows, **kwargs):
        data = {'title': 'transaction', 'date': '2020-01-01', 'notes': '',
                'transaction_type': Transaction.WITHDRAW, 'src': self.personal.pk,
                'dst': self.foreign.pk, 'amount': '10', 'recurrence': '',
                'splits-TOTAL_FORMS': len(rows),
                'splits-INITIAL_FORMS': len([row for row in rows if 'id' in row]), **kwargs}
        for i, row in enumerate(rows):
            for name, value in row.items():
                # the date has a callable default, so its initial value is submitted as well
                prefix = 'initial-' if name.startswith('initial-') else ''
                name = name[len(prefix):]
                data['{}splits-{}-{}'.format(prefix, i, name)] = value
        return data

    def assertRowsKept(self, response, *rows):
        self.assertEqual(response.status_code, 200)
        forms = response.context['formset'].forms
        self.assertEqual(len(forms), len(rows))
        for form, row in zip(forms, rows):
            for name in ['title', 'account', 'opposing_account', 'date', 'amount']:
                self.assertEqual(str(form[name].value()), str(row[name]))
            if row['title']:
                self.assertContains(response, 'value="{}"'.format(row['title']))


class SplitCreateTests(SplitViewTestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse('split_create')

    def test_balanced(self):
        response = self.client.post(self.url, self.data(self.row(-10), self.row(10)))
        transaction = Transaction.objects.get()
        self.assertRedirects(response, reverse('transaction_detail', args=[transaction.pk]))
        self.assertEqual(sorted(s.amount for s in transaction.splits.all()), [-10, 10])

    def test_unbalanced_keeps_rows(self):
        rows = [self.row(-10, 'first'), self.row('7.50', 'second')]
        response = self.client.post(self.url, self.data(*rows))
        self.assertRowsKept(response, *rows)
        self.assertContains(response, SUM_ERROR.format('-2.50'), count=1)
        self.assertFalse(Transaction.objects.exists())
        self.assertFalse(Split.objects.exists())

    def test_invalid_row_shows_its_error(self):
        rows = [self.row(-10, 'first'), self.row('', 'second')]
        response = self.client.post(self.url, self.data(*rows))
        self.assertRowsKept(response, *rows)
        self.assertContains(
            response, '<span class="help-block">This field is required.</span>', count=1, html=True)
        self.assertNotContains(response, 'Sum of all splits')
        self.assertFalse(Transaction.objects.exists())

    def test_invalid_form_keeps_valid_rows(self):
        rows = [self.row(-10, 'first'), self.row(10, 'second')]
        response = self.client.post(self.url, self.data(*rows, title=''))
        self.assertRowsKept(response, *rows)
        self.assertEqual(list(response.context['form'].errors), ['title'])
        self.assertFalse(response.context['formset'].non_form_errors())
        self.assertFalse(Transaction.objects.exists())

    def test_errors_of_form_and_splits_are_shown_together(self):
        response = self.client.post(self.url, self.data(self.row(-10), title=''))
        self.assertEqual(list(response.context['form'].errors), ['title'])
        self.assertContains(response, SUM_ERROR.format('-10'))

    def test_blank_rows_are_ignored(self):
        rows = [self.row(-10), self.row(10), self.blank_row()]
        self.assertEqual(self.client.post(self.url, self.data(*rows)).status_code, 302)
        self.assertEqual(Split.objects.count(), 2)

    def test_deleted_rows_are_ignored(self):
        rows = [self.row(-10), self.row(10), self.row('', DELETE='on')]
        self.assertEqual(self.client.post(self.url, self.data(*rows)).status_code, 302)
        self.assertEqual(Split.objects.count(), 2)

    def test_errors_of_deleted_rows_are_hidden(self):
        rows = [self.row(-10), self.row('', DELETE='on')]
        response = self.client.post(self.url, self.data(*rows))
        self.assertContains(response, SUM_ERROR.format('-10'))
        self.assertNotContains(response, 'This field is required.')

    def test_no_splits(self):
        for rows in [], [self.blank_row()], [self.row(5, DELETE='on')]:
            with self.subTest(rows=rows):
                response = self.client.post(self.url, self.data(*rows))
                self.assertContains(response, EMPTY_ERROR, count=1)
                self.assertFalse(Transaction.objects.exists())

    def test_nothing_is_saved_if_a_split_fails(self):
        with mock.patch.object(Split, 'save', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.client.post(self.url, self.data(self.row(-10), self.row(10)))
        self.assertFalse(Transaction.objects.exists())


class SplitUpdateTests(SplitViewTestCase):
    def setUp(self):
        super().setUp()
        self.transaction = create_transaction(
            'old', self.personal, self.foreign, 10, Transaction.WITHDRAW, date(2020, 1, 1))
        self.negative, self.positive = self.transaction.splits.order_by('amount')
        self.url = reverse('split_update', args=[self.transaction.pk])

    def saved_row(self, split, amount=None, **kwargs):
        return self.row(split.amount if amount is None else amount, split.title,
                        id=split.pk, transaction=self.transaction.pk, **kwargs)

    def amounts(self):
        return sorted(self.transaction.splits.values_list('amount', flat=True))

    def post(self, *rows, **kwargs):
        return self.client.post(self.url, self.data(*rows, **kwargs))

    def test_balanced(self):
        response = self.post(self.saved_row(self.negative, -12), self.saved_row(self.positive),
                             self.row(2))
        self.assertRedirects(response, self.transaction.get_absolute_url())
        self.transaction.refresh_from_db()
        self.assertEqual(self.transaction.title, 'transaction')
        self.assertEqual(self.amounts(), [-12, 2, 10])

    def test_unbalanced_keeps_added_and_deleted_rows(self):
        rows = [self.saved_row(self.negative, '-12.00'),
                self.saved_row(self.positive, DELETE='on'), self.row('5.00', 'added')]
        response = self.post(*rows)
        self.assertRowsKept(response, *rows)
        self.assertContains(response, SUM_ERROR.format('-7.00'), count=1)
        self.assertEqual([form['DELETE'].value() for form in response.context['formset']],
                         [False, True, False])
        self.assertEqual(self.amounts(), [-10, 10])
        self.transaction.refresh_from_db()
        self.assertEqual(self.transaction.title, 'old')

    def test_deleted_row_is_not_part_of_the_sum(self):
        response = self.post(self.saved_row(self.negative),
                             self.saved_row(self.positive, DELETE='on'), self.row(10, 'new'))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.amounts(), [-10, 10])
        self.assertFalse(Split.objects.filter(pk=self.positive.pk).exists())

    def test_deleting_a_row_must_leave_the_rest_balanced(self):
        response = self.post(self.saved_row(self.negative),
                             self.saved_row(self.positive, DELETE='on'))
        self.assertContains(response, SUM_ERROR.format('-10.00'))
        self.assertEqual(self.amounts(), [-10, 10])

    def test_blank_rows_are_ignored(self):
        response = self.post(self.saved_row(self.negative), self.saved_row(self.positive),
                             self.blank_row())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.amounts(), [-10, 10])

    def test_deleting_all_splits(self):
        response = self.post(self.saved_row(self.negative, DELETE='on'),
                             self.saved_row(self.positive, DELETE='on'), self.blank_row())
        self.assertContains(response, EMPTY_ERROR, count=1)
        self.assertEqual(self.amounts(), [-10, 10])

    def test_invalid_form_keeps_valid_rows(self):
        rows = [self.saved_row(self.negative, -12), self.saved_row(self.positive),
                self.row(2, 'added')]
        response = self.post(*rows, amount='')
        self.assertRowsKept(response, *rows)
        self.assertEqual(list(response.context['form'].errors), ['amount'])
        self.assertEqual(self.amounts(), [-10, 10])

    def test_nothing_is_saved_if_a_split_fails(self):
        with mock.patch.object(Split, 'save', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.post(self.saved_row(self.negative, -12), self.saved_row(self.positive, 12))
        self.transaction.refresh_from_db()
        self.assertEqual(self.transaction.title, 'old')
        self.assertEqual(self.amounts(), [Decimal(-10), Decimal(10)])


class SplitAdminTests(SplitViewTestCase):
    def test_admin_still_accepts_unbalanced_splits(self):
        self.client.force_login(get_user_model().objects.create_superuser('admin'))
        response = self.client.post(reverse('admin:silverstrike_transaction_add'),
                                    self.data(self.row(-10)))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Split.objects.count(), 1)
