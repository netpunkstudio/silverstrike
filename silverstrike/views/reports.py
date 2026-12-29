from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import models
from django.db.models.functions.datetime import TruncMonth
from django.views import generic

from silverstrike.models import AccountType, Split


class ReportView(LoginRequiredMixin, generic.TemplateView):
    template_name = 'silverstrike/reports.html'


class IncomeExpenseReport(LoginRequiredMixin, generic.TemplateView):
    template_name = 'silverstrike/income_expense_report.html'

    def get_context_data(self, **kwargs):
        context = super(IncomeExpenseReport, self).get_context_data(**kwargs)
        months = Split.objects.past().filter(
            opposing_account__account_type=AccountType.FOREIGN,
        ).exclude(amount=0).annotate(month=TruncMonth('date')).values('month').annotate(
            income=models.Sum('amount', filter=models.Q(amount__gt=0)),
            expense=models.Sum('amount', filter=models.Q(amount__lt=0)),
        ).order_by('month')
        result = []
        for row in months:
            income = row['income'] or 0
            expense = row['expense'] or 0
            result.append({
                'month': row['month'],
                'income': round(income, 2),
                'expense': round(expense, 2),
                'total': round(income + expense, 2)
            })
        context['result'] = result
        return context
