from django.db import transaction as db_transaction

from rest_framework import serializers

from silverstrike.models import (Account, AccountType, Category,
                                 RecurringTransaction, Split, Transaction)

# what fits in the amount of a transaction, 10 digits with 2 decimal places
AMOUNT_LIMIT = 10 ** 8


def validate_type_matches_accounts(transaction_type, src, dst):
    """The same combinations of accounts the web forms allow"""
    if src == dst:
        raise serializers.ValidationError({'dst': "src and dst have to be different accounts"})
    expected = get_transaction_type(src, dst)
    if expected is None:
        raise serializers.ValidationError(
            "At least one of src and dst has to be a personal account, and none a system account")
    if transaction_type != expected:
        raise serializers.ValidationError({
            'transaction_type': "The accounts require transaction_type {}".format(expected)})


def get_transaction_type(src, dst):
    return {
        (AccountType.PERSONAL, AccountType.PERSONAL): Transaction.TRANSFER,
        (AccountType.PERSONAL, AccountType.FOREIGN): Transaction.WITHDRAW,
        (AccountType.FOREIGN, AccountType.PERSONAL): Transaction.DEPOSIT,
    }.get((src.account_type, dst.account_type))


class AccountSerializer(serializers.ModelSerializer):
    class Meta:
        model = Account
        fields = ('id', 'name', 'account_type', 'active', 'show_on_dashboard', 'last_modified')
        read_only_fields = ('last_modified',)

    def validate_account_type(self, value):
        if value == AccountType.SYSTEM:
            raise serializers.ValidationError("You can't create system accounts")
        return value


class AccountNameSerializer(serializers.ModelSerializer):
    class Meta:
        model = Account
        fields = ('id', 'name', 'account_type')


class RecurrenceNameSerializer(serializers.ModelSerializer):
    class Meta:
        model = RecurringTransaction
        fields = ('id', 'title')


class SplitSerializer(serializers.ModelSerializer):
    class Meta:
        model = Split
        fields = ('id', 'title', 'date', 'account', 'opposing_account',
                  'amount', 'category', 'transaction', 'last_modified')
        # a split always belongs to the transaction it is sent with
        read_only_fields = ('transaction', 'last_modified')

    # needed so that the id is transfered for update actions
    id = serializers.IntegerField(required=False)


class TransactionSerializer(serializers.ModelSerializer):
    """
    src, dst and amount summarize the splits. They are derived from them and only
    have to be sent if the splits involve more than one source or destination.
    """
    class Meta:
        model = Transaction
        fields = ('id', 'title', 'date', 'transaction_type', 'src', 'dst', 'amount',
                  'splits', 'last_modified')
        read_only_fields = ('last_modified',)
        extra_kwargs = {'src': {'required': False}, 'dst': {'required': False}}

    splits = SplitSerializer(many=True)

    def validate_transaction_type(self, value):
        if value == Transaction.SYSTEM and not (self.instance and self.instance.is_system):
            raise serializers.ValidationError("You can't create system transactions")
        return value

    def validate(self, data):
        # clients send back what they received, so only a different value is a request to change it
        requested = {name: data.pop(name) for name in ('src', 'dst', 'amount') if name in data}
        if self.instance:
            requested = {name: value for name, value in requested.items()
                         if value != getattr(self.instance, name)}
            before = {split.id: (split.account, split.opposing_account, split.amount)
                      for split in self.instance.splits.select_related('account', 'opposing_account')}
            after = self._merge_splits(before, data.get('splits', []))
            changed = before != after
            splits = list(after.values())
        else:
            changed = True
            splits = [(split['account'], split['opposing_account'], split['amount'])
                      for split in data['splits']]

        if 'splits' in data and sum(amount for _, _, amount in splits) != 0:
            raise serializers.ValidationError("The sum of splits does not balance")
        if changed or requested:
            data.update(self._summarize(splits, requested))
        self._validate_accounts(data, splits, changed)
        return data

    def _merge_splits(self, existing, sent):
        merged = dict(existing)
        seen = set()
        for split in sent:
            pk = split.get('id')
            if pk is None:
                raise serializers.ValidationError({'splits': "Every split needs its id for an update"})
            if pk not in existing:
                raise serializers.ValidationError({
                    'splits': "The transaction has no split with id {}".format(pk)})
            if pk in seen:
                raise serializers.ValidationError({'splits': "Split {} was sent twice".format(pk)})
            seen.add(pk)
            account, opposing_account, amount = existing[pk]
            merged[pk] = (split.get('account', account),
                          split.get('opposing_account', opposing_account),
                          split.get('amount', amount))
        return merged

    def _summarize(self, splits, requested):
        """
        Returns src, dst and amount for splits, which are tuples of account, opposing account and amount
        """
        if not any(amount for _, _, amount in splits):
            raise serializers.ValidationError({'splits': "At least two splits with an amount are required"})
        # a negative split moves money away from its account, a positive one to it
        negative = [split for split in splits if split[2] < 0]
        positive = [split for split in splits if split[2] > 0]
        sources = {split[0] for split in negative} | {split[1] for split in positive}
        destinations = {split[1] for split in negative} | {split[0] for split in positive}
        src = self._pick_account('src', requested, sources, {split[0] for split in negative})
        dst = self._pick_account('dst', requested, destinations, {split[0] for split in positive})

        sent = -sum(split[2] for split in splits if split[0] == src)
        received = sum(split[2] for split in splits if split[0] == dst)
        possible = {amount for amount in (sent, received) if amount > 0}
        if 'amount' in requested:
            amount = requested['amount']
        elif len(possible) == 1:
            amount, = possible
        elif len(sources) == 1:
            amount = sent
        elif len(destinations) == 1:
            amount = received
        else:
            amount = getattr(self.instance, 'amount', None)
        if amount is None:
            raise serializers.ValidationError({
                'amount': "The amount can't be derived from the splits, please provide it"})
        if amount not in possible:
            raise serializers.ValidationError({'amount': "The amount does not match the splits"})
        if amount >= AMOUNT_LIMIT:
            raise serializers.ValidationError({'amount': "The total of the splits is too large"})
        return {'src': src, 'dst': dst, 'amount': amount}

    def _pick_account(self, name, requested, candidates, valid):
        if name in requested:
            account = requested[name]
        elif len(candidates) == 1:
            account, = candidates
        else:
            account = getattr(self.instance, name, None)
            if account not in valid:
                raise serializers.ValidationError({
                    name: "{} can't be derived from the splits, please provide it".format(name)})
        if account not in valid:
            raise serializers.ValidationError({name: "{} does not match the splits".format(name)})
        return account

    def _validate_accounts(self, data, splits, splits_changed):
        transaction_type, src, dst = (
            data[name] if name in data else getattr(self.instance, name)
            for name in ('transaction_type', 'src', 'dst'))
        if transaction_type == Transaction.SYSTEM:
            return
        if splits_changed and any(account.account_type == AccountType.SYSTEM
                                  for split in splits for account in split[:2]):
            raise serializers.ValidationError({'splits': "Splits can't use system accounts"})
        if not self.instance or (transaction_type, src, dst) != (
                self.instance.transaction_type, self.instance.src, self.instance.dst):
            validate_type_matches_accounts(transaction_type, src, dst)

    @db_transaction.atomic
    def create(self, validated_data):
        split_data = validated_data.pop('splits')
        transaction = super().create(validated_data)
        for split in split_data:
            split.pop('id', None)
            split.setdefault('date', transaction.date)
            Split.objects.create(transaction=transaction, **split)
        return transaction

    @db_transaction.atomic
    def update(self, instance, validated_data):
        split_data = validated_data.pop('splits', [])
        instance = super().update(instance, validated_data)
        splits = {split.id: split for split in instance.splits.all()}
        for data in split_data:
            split = splits[data.pop('id')]
            for name, value in data.items():
                setattr(split, name, value)
            split.save()
        return instance


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ('id', 'name', 'active', 'last_modified')
        read_only_fields = ('last_modified',)


class RecurringTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = RecurringTransaction
        fields = ('id', 'title', 'src', 'dst', 'amount', 'date',
                  'interval', 'multiplier', 'weekend_handling', 'usual_month_day',
                  'category', 'transaction_type', 'last_modified')
        read_only_fields = ('last_modified',)
        extra_kwargs = {
            'amount': {'min_value': 0},
            # the next date can't be calculated with other values
            'multiplier': {'min_value': 1},
            'usual_month_day': {'max_value': 31},
            # depends on the accounts
            'transaction_type': {'required': False},
        }

    def validate(self, data):
        src, dst = (data[name] if name in data else getattr(self.instance, name)
                    for name in ('src', 'dst'))
        if not self.instance or (src, dst) != (self.instance.src, self.instance.dst):
            data.setdefault('transaction_type', get_transaction_type(src, dst))
            validate_type_matches_accounts(data['transaction_type'], src, dst)
        elif data.get('transaction_type', self.instance.transaction_type) != self.instance.transaction_type:
            validate_type_matches_accounts(data['transaction_type'], src, dst)
        return data
