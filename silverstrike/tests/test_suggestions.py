from datetime import date

from django.test import TestCase

from silverstrike.models import Account, AccountType, Category, Transaction
from silverstrike.suggestions import last_used_categories, normalize_description, suggest_title, used_titles
from silverstrike.tests import create_transaction


class NormalizeDescriptionTests(TestCase):
    def assertSame(self, *descriptions):
        self.assertEqual(len({normalize_description(d) for d in descriptions}), 1, descriptions)
        self.assertIsNotNone(normalize_description(descriptions[0]))

    def assertDifferent(self, first, second):
        first, second = normalize_description(first), normalize_description(second)
        self.assertTrue(first is None or second is None or first != second, (first, second))

    def test_changing_numbers(self):
        self.assertSame('SHELL OIL 57444212', 'SHELL OIL 12345678', 'shell  oil', ' Shell Oil ')
        self.assertSame('AMAZON MKTPL*2K3AB', 'AMAZON MKTPL*9ZZ1C')
        self.assertSame('AMAZON MKTPL*2K3AB Amzn.com/bill WA', 'AMAZON MKTPL*9ZZ1C Amzn.com/bill WA')
        self.assertSame('STARBUCKS STORE #1234', 'STARBUCKS STORE 98765', 'STARBUCKS STORE#4321')
        self.assertSame('SHELL OIL 57444212 AUSTIN TX', 'SHELL OIL 12345678 AUSTIN TX')
        self.assertSame('7-ELEVEN 35291', '7-ELEVEN 12345', '7-Eleven')

    def test_different_payees(self):
        for first, second in (
                ('7-ELEVEN', '9-ELEVEN'), ('7-ELEVEN', 'ELEVEN'), ('MOTEL 6', 'MOTEL 8'),
                ('1800 FLOWERS', '1900 FLOWERS'), ('#100 CHINA BUFFET', '#200 CHINA BUFFET'),
                ('SHELL OIL 57444212 AUSTIN TX', 'SHELL OIL 57444212 DALLAS TX'),
                ('PAYPAL *4EVER21', 'PAYPAL *2K3AB'), ('PAYPAL *12345678', 'PAYPAL *87654321'),
                ('SQ *4EVER21 AUSTIN', 'SQ *2K3AB AUSTIN'), ('SHOPIFY*CAFE21', 'SHOPIFY*STORE24'),
                ('RENT UNIT #101', 'RENT UNIT #102'),
                ('Payment to Chase card ending in 1234', 'Payment to Chase card ending in 5678'),
                ('Online Transfer to CHK ...1234', 'Online Transfer to CHK ...5678')):
            self.assertDifferent(first, second)

    def test_too_little_left(self):
        for description in ('', '  ', '12345678', '#1234', 'BP#1234567', 'CHECK 1234', 'ATM WITHDRAWAL 001234',
                            'PAYPAL *12345678', '*2K3AB'):
            self.assertIsNone(normalize_description(description), description)


class SuggestionTests(TestCase):
    def setUp(self):
        self.personal = Account.objects.create(name='personal')
        self.savings = Account.objects.create(name='savings')
        self.shop = Account.objects.create(name='shop', account_type=AccountType.FOREIGN)
        self.old, self.new = [Category.objects.create(name=name) for name in ('old', 'new')]

    def create(self, title, day, category=None, dst=None):
        return create_transaction(title, self.personal, dst or self.shop, 1, Transaction.WITHDRAW,
                                  date(2020, 1, day), category)

    def test_last_used_category(self):
        self.assertEqual(last_used_categories(), {})
        self.create('x', 2, self.new)
        self.create('x', 1, self.old)
        self.create('x', 3)
        self.assertEqual(last_used_categories(), {self.shop.pk: self.new.pk})

    def test_inactive_category(self):
        self.create('x', 1, self.old)
        self.create('x', 2, self.new)
        self.new.active = False
        self.new.save()
        self.assertEqual(last_used_categories(), {})

    def test_used_titles(self):
        for title, day in (('Snacks', 1), ('Fuel', 3), ('Snacks', 2)):
            self.create(title, day)
        create_transaction('To savings', self.personal, self.savings, 1, Transaction.TRANSFER, date(2020, 1, 1))
        # not a title of the transfers to this account
        create_transaction('Dinner', self.savings, self.shop, 1, Transaction.WITHDRAW, date(2020, 1, 4))
        self.assertEqual(used_titles([self.shop.pk, self.savings.pk]), {
            self.shop.pk: ['Dinner', 'Fuel', 'Snacks'], self.savings.pk: ['To savings']})

    def test_suggest_title(self):
        def check(titles, known, expected):
            self.assertEqual(suggest_title('SHELL OIL 1234', known, titles), expected)

        shell = 'SHELL OIL 5678'
        check([], [shell], 'SHELL OIL 1234')
        check(['Fuel', 'Gas'], [shell, 'Shell Oil'], 'Fuel')
        check(['Shell Oil'], [shell], 'Shell Oil')
        # the reference number of another purchase
        check([shell, 'Fuel'], [shell], 'SHELL OIL 1234')
        # several descriptions
        check(['Fuel', 'Car wash'], [shell, 'SHELL CAR WASH'], 'SHELL OIL 1234')
        check(['Shell'], [shell, 'SHELL CAR WASH'], 'Shell')
        # matched by IBAN, the description is new
        check(['Car wash'], ['SHELL CAR WASH'], 'SHELL OIL 1234')
