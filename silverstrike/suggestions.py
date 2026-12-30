"""
Guesses what the user is going to enter, based on the existing transactions.
"""
import re
from collections import defaultdict

from django.db.models import Max, OuterRef, Subquery

from silverstrike.models import Account, Category, Split

# the numbers next to these words tell different payees or accounts apart
_IDENTIFYING_WORDS = {
    'account', 'acct', 'apartment', 'apt', 'card', 'checking', 'chk', 'ending', 'konto', 'loan', 'policy',
    'room', 'sav', 'savings', 'suite', 'unit'}
# the text following these is the actual payee, e.g. "PAYPAL *4EVER21"
_PAYMENT_PROCESSORS = {
    'apple', 'cash', 'google', 'klarna', 'paypal', 'pp', 'sp', 'sq', 'square', 'stripe', 'sumup', 'toast', 'tst',
    'venmo', 'zelle', 'zettle'}
# a description that consists of nothing else says nothing about the payee
_GENERIC_WORDS = _PAYMENT_PROCESSORS | {
    'ach', 'app', 'atm', 'bank', 'bill', 'cafe', 'check', 'cheque', 'com', 'credit', 'debit', 'deposit', 'direct',
    'fee', 'from', 'hotel', 'id', 'in', 'inc', 'interest', 'invoice', 'llc', 'market', 'mobile', 'no', 'number',
    'of', 'online', 'order', 'payment', 'pos', 'purchase', 'ref', 'reference', 'refund', 'restaurant', 'shop',
    'store', 'the', 'to', 'transaction', 'transfer', 'web', 'wire', 'withdrawal'}
_MIN_LETTERS = 4


def _is_reference_code(code):
    """Numbers, or letters and digits that alternate: 2K3AB, but not CAFE21 or 7ELEVEN"""
    if code.isdecimal():
        return len(code) >= 4
    return len(code) >= 5 and len(re.findall(r'\d+|\D+', code)) >= 3


def normalize_description(text):
    """
    The part of a bank description that stays the same for every purchase: without case, repeated
    whitespace and store or reference numbers. Returns None if too little is left to identify a payee.
    Anything that is not clearly a reference is kept, a missed match is better than a wrong one.
    """
    text = ' '.join(str(text).casefold().split())
    words = set(re.findall(r'[^\W\d_]+', text))
    if not words & _IDENTIFYING_WORDS:
        payee, star, rest = text.partition('*')
        payee_words = payee.split()
        if star and len(payee.strip()) >= 6 and payee_words[0] not in _PAYMENT_PROCESSORS:
            code, _space, remaining = rest.strip().partition(' ')
            if _is_reference_code(code):
                text = '{} {}'.format(payee.strip(), remaining).strip()
        # never at the start, that is part of a name: "1800 FLOWERS", "#1 CHINA BUFFET"
        text = re.sub(r'(?<=\S) ?# ?\d{3,}(?!\S)', '', text)
        text = re.sub(r'(?<=\S) \d{4,}(?!\S)', '', text)
    letters = sum(len(word) for word in re.findall(r'[^\W\d_]+', text) if word not in _GENERIC_WORDS)
    return text if letters >= _MIN_LETTERS else None


def last_used_categories():
    """
    Maps the ids of foreign accounts to the id of the category they were last used with.
    Accounts are missing if that category is inactive by now.
    """
    last_category = Split.objects.filter(
        opposing_account=OuterRef('pk'), category__isnull=False).order_by('-date', '-pk').values('category')[:1]
    active = set(Category.objects.filter(active=True).values_list('pk', flat=True))
    accounts = Account.objects.foreign().order_by().values_list('pk', Subquery(last_category))
    return {account: category for account, category in accounts if category in active}


def used_titles(account_ids):
    """
    Maps the ids of accounts to the different titles of their transactions, last used one first.
    """
    titles = defaultdict(list)
    # only the personal side, the other one has the purchases made with a personal account
    for account, title in Split.objects.personal().filter(
            opposing_account__in=account_ids, transaction__isnull=False).values(
            'opposing_account', 'transaction__title').annotate(
            last_date=Max('transaction__date'), last_pk=Max('transaction')).order_by(
            '-last_date', '-last_pk').values_list('opposing_account', 'transaction__title'):
        titles[account].append(title)
    return titles


def suggest_title(description, known_descriptions, titles):
    """
    The last used title of an account, or the description if it's unclear whether that title fits.
    """
    if not titles:
        return description
    # copied from the bank, with the reference number of another transaction
    if titles[0] in {str(known).strip()[:64].strip() for known in known_descriptions}:
        return description
    # if the account covers several descriptions, there is no telling which one the title belongs to
    payees = {normalize_description(known) or known for known in known_descriptions}
    if (normalize_description(description) or description) not in payees or (len(payees) > 1 and len(titles) > 1):
        return description
    return titles[0]
