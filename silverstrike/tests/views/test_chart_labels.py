import json
import re
from datetime import date
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import formats, translation

from silverstrike.models import Account, AccountType, Category, Transaction
from silverstrike.tests import create_transaction

NAMES = [
    'Joe\'s "shop" \\',
    '</script><b>x',
    'Müller & Söhne',
    'two\nlines',
]


def script_strings(response):
    """Every one-line string literal in the page's inline scripts, as JavaScript reads it"""
    scripts = ''.join(re.findall(r'<script[^>]*>(.*?)</script>', response.content.decode(), re.S))
    literals = re.findall(r'"((?:[^"\\\n]|\\.)*)"|\'((?:[^\'\\\n]|\\.)*)\'', scripts)
    return [json.loads('"{}"'.format((double or single).replace("\\'", "'").replace('"', '\\"')))
            for double, single in literals]


class ChartLabelTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser(username='admin'))
        self.personal = [Account.objects.create(name=name) for name in NAMES]
        self.foreign = [Account.objects.create(name=name + '!', account_type=AccountType.FOREIGN)
                        for name in NAMES]
        self.categories = [Category.objects.create(name=name) for name in NAMES]

    def assertInScripts(self, response, expected):
        strings = script_strings(response)
        for text in expected:
            with self.subTest(text=text):
                self.assertIn(text, strings)

    def test_account_names_in_category_detail(self):
        for personal, foreign in zip(self.personal, self.foreign):
            create_transaction('buy', personal, foreign, 10, Transaction.WITHDRAW,
                               category=self.categories[0])
        response = self.client.get(reverse('category_detail', args=[self.categories[0].pk]))
        self.assertInScripts(response, NAMES + [name + '!' for name in NAMES])

    def test_category_names_in_category_by_month(self):
        for category in self.categories:
            create_transaction('buy', self.personal[0], self.foreign[0], 10, Transaction.WITHDRAW,
                               category=category)
        strings = script_strings(self.client.get(reverse('category_by_month')))
        for name in NAMES:
            with self.subTest(name=name):
                # once in the expense chart and once in the income chart
                self.assertEqual(strings.count(name), 2)

    def test_month_names_with_apostrophe(self):
        # February in Breton is "C'hwevrer"
        february = date(2020, 2, 1)
        create_transaction('buy', self.personal[0], self.foreign[0], 10, Transaction.WITHDRAW,
                           date=february, category=self.categories[0])
        with translation.override('br'):
            long_name = formats.date_format(february, 'F Y')
            short_name = formats.date_format(february, 'M Y')
        self.assertIn("'", long_name)
        self.assertIn("'", short_name)

        headers = {'accept-language': 'br'}
        response = self.client.get(
            reverse('category_month', args=[self.categories[0].pk, 2020, 2]), headers=headers)
        self.assertInScripts(response, [long_name])
        response = self.client.get(reverse('income_expense_report'), headers=headers)
        self.assertInScripts(response, [short_name])

    def test_translations_with_quotes(self):
        create_transaction('buy', self.personal[0], self.foreign[0], 10, Transaction.WITHDRAW)
        pages = [
            (reverse('income_expense_report'), ['Income', 'Expense', 'Total']),
            (reverse('category_by_month'), ['Uncategorized']),
            (reverse('account_view', args=[self.personal[0].pk]),
             ['Last 30 days', 'Last 6 months', 'Last year', 'Apply', 'Cancel', 'Custom Range']),
        ]
        catalog = translation.trans_real.translation('en')
        for url, texts in pages:
            translated = {text: 'l\'"{}"'.format(text) for text in texts}
            with mock.patch.dict(catalog._catalog._catalogs[0], translated):
                response = self.client.get(url)
            self.assertInScripts(response, translated.values())
