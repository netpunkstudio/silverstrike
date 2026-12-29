from django.db import migrations, models


def merge_duplicate_budgets(apps, schema_editor):
    """Keeps the most recently modified budget of every category and month"""
    # historical models have neither the custom manager nor a default ordering
    budgets = apps.get_model('silverstrike', 'Budget').objects.using(schema_editor.connection.alias)
    kept = None
    duplicates = []
    for budget in budgets.select_related('category').order_by('category_id', 'month', '-last_modified', '-id'):
        if kept and (kept.category_id, kept.month) == (budget.category_id, budget.month):
            duplicates.append((budget, kept))
        else:
            kept = budget
    if duplicates:
        print()  # migrate does not end its line before running this
    for budget, kept in duplicates:
        budgets.filter(pk=budget.pk).delete()
        print('  Removed duplicate budget: {}, {:%Y-%m-%d}, removed {}, kept {}'.format(
            budget.category.name, budget.month, budget.amount, kept.amount))


class Migration(migrations.Migration):
    # Both steps are safe in one transaction on postgres: nothing references budgets,
    # so deleting them leaves no pending trigger events that would block the constraint.

    dependencies = [
        ('silverstrike', '0011_date_indexes'),
    ]

    operations = [
        migrations.RunPython(merge_duplicate_budgets, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name='budget',
            constraint=models.UniqueConstraint(fields=('category', 'month'), name='unique_budget'),
        ),
    ]
