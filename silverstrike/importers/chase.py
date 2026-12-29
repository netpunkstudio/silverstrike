import csv
import datetime

from silverstrike.importers.import_statement import ImportStatement

# Chase uses different layouts depending on the kind of account:
#
# Credit cards:
# Transaction Date,Post Date,Description,Category,Type,Amount,Memo
#
# Checking / savings:
# Details,Posting Date,Description,Amount,Type,Balance,Check or Slip #
#
# Columns are looked up by header name, so both are supported.


def _parse_date(value):
    return datetime.datetime.strptime(value.strip(), '%m/%d/%Y').date()


def import_transactions(csv_path):
    """
    Raises ValueError if the file is not a Chase export or a row can't be read,
    so that transactions are never dropped silently.
    """
    lines = []
    columns = None
    with open(csv_path, encoding='latin-1') as csv_file:
        reader = csv.reader(csv_file, delimiter=',', quotechar='"')
        for line in reader:
            if not any(field.strip() for field in line):
                continue
            if columns is None:
                # a UTF-8 byte order mark shows up as these characters in latin-1
                header = [field.replace('\u00ef\u00bb\u00bf', '').strip().lower() for field in line]
                columns = {name: i for i, name in enumerate(header)}
                book_column = columns.get('post date', columns.get('posting date'))
                if book_column is None or 'description' not in columns or 'amount' not in columns:
                    raise ValueError('This does not look like a Chase CSV export: unknown header line')
                transaction_column = columns.get('transaction date', book_column)
                continue
            try:
                lines.append(ImportStatement(
                    book_date=_parse_date(line[book_column]),
                    transaction_date=_parse_date(line[transaction_column]),
                    account=line[columns['description']].strip(),
                    amount=float(line[columns['amount']].replace(',', '').replace('$', '')),
                    ))
            except (ValueError, IndexError) as e:
                raise ValueError('Could not read line {}: {}'.format(reader.line_num, e)) from e
    return lines
