from django.core.validators import MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from .account_type import AccountType
from .transaction import Split, Transaction


class Category(models.Model):
    name = models.CharField(max_length=64)
    active = models.BooleanField(default=True)
    monthly_budget = models.DecimalField(
        _('monthly budget'), max_digits=10, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(0)],
        help_text=_('Applies to every month that has no amount of its own. Leave empty for no monthly budget.'))
    last_modified = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = 'categories'
        ordering = ['name']

    def __str__(self):
        return self.name

    @property
    def money_spent(self):
        return abs(Split.objects.filter(
                category=self, account__account_type=AccountType.PERSONAL,
                transaction__transaction_type=Transaction.WITHDRAW).aggregate(
            models.Sum('amount'))['amount__sum'] or 0)

    @property
    def default_budget(self):
        """The amount of every month without a Budget. The monthly budget of inactive categories is ignored."""
        return self.monthly_budget or 0 if self.active else 0

    def get_absolute_url(self):
        return reverse('category_detail', args=[self.id])
