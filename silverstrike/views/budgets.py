from datetime import date

from dateutil.relativedelta import relativedelta

from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.db.models import Sum
from django.urls import reverse
from django.utils.dateparse import parse_date
from django.views import generic

from silverstrike.forms import BudgetFormSet
from silverstrike.lib import last_day_of_month, month_or_404
from silverstrike.models import Budget, Category, Split


class BudgetIndex(LoginRequiredMixin, generic.edit.FormView):
    template_name = 'silverstrike/budget_index.html'
    context_object_name = 'formset'
    form_class = BudgetFormSet

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if 'month' in kwargs:
            self.month = month_or_404(kwargs.pop('year'), kwargs.pop('month'))
        else:
            self.month = self._posted_month() or date.today().replace(day=1)
        return super(BudgetIndex, self).dispatch(request, *args, **kwargs)

    def _posted_month(self):
        """The month the form was loaded for, the current month may have changed since"""
        try:
            month = parse_date(self.request.POST.get('form-0-month', ''))
        except ValueError:
            return None
        return month and month_or_404(month.year, month.month)

    def get_success_url(self):
        if 'month' not in self.kwargs and self.month == date.today().replace(day=1):
            return reverse('budgets')
        return reverse('budget_month', args=[self.month.year, self.month.month])

    def get_initial(self):
        # assigned categories
        self.budgets = Budget.objects.for_month(self.month).prefetch_related('category')
        budget_spending = Split.objects.personal().past().date_range(
            self.month, last_day_of_month(self.month)).order_by('category').values(
                'category', 'category__name').annotate(spent=Sum('amount'))

        self.budget_spending = {e['category']: abs(e['spent']) for e in budget_spending}
        initial = []

        # existing budgets
        for budget in self.budgets:
            initial.append({
                'budget_id': budget.id,
                'category_id': budget.category_id,
                'category_name': budget.category.name,
                'spent': round(self.budget_spending.get(budget.category_id, 0), 2),
                'amount': budget.amount,
                'original_amount': budget.amount,
                'left': round(-self.budget_spending.get(budget.category_id, 0) + budget.amount, 2),
                'month': self.month,
            })

        ids = [budget.category_id for budget in self.budgets]
        for category in Category.objects.exclude(id__in=ids).exclude(active=False):
            initial.append({
                'budget_id': -1,
                'category_id': category.id,
                'category_name': category.name,
                'spent': round(self.budget_spending.get(category.id, 0), 2),
                'amount': 0,
                'original_amount': 0,
                'left': round(-self.budget_spending.get(category.id, 0), 2),
                'month': self.month,
            })
        return initial

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['menu'] = 'budgets'
        context['month'] = self.month
        context['previous_month'] = self.month - relativedelta(months=1)
        context['next_month'] = self.month + relativedelta(months=1)

        context['allocated'] = round(sum([x.amount for x in self.budgets]), 2)
        context['spent'] = round(sum([self.budget_spending.get(x.category_id, 0) for x in self.budgets]), 2)
        context['left'] = context['allocated'] - context['spent']
        return context

    def form_valid(self, form):
        # a single commit is a lot faster than one for every budget
        with transaction.atomic():
            # categories may have been deleted since the page was loaded
            categories = set(Category.objects.values_list('id', flat=True))
            for f in form:
                if f.cleaned_data['category_id'] in categories:
                    f.save()
        return super(BudgetIndex, self).form_valid(form)
