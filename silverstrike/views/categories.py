from collections import defaultdict
from datetime import date

from dateutil.relativedelta import relativedelta

from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.db.models import Sum
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.views import generic

from silverstrike.forms import CategoryAssignFormset
from silverstrike.lib import last_day_of_month, month_or_404
from silverstrike.models import AccountType, Category, Split
from silverstrike.views.transactions import get_simple_pair


class CategoryIndex(LoginRequiredMixin, generic.ListView):
    template_name = 'silverstrike/category_index.html'
    model = Category

    def get_queryset(self):
        return super().get_queryset().filter(active=True)


class CategoryByMonth(LoginRequiredMixin, generic.TemplateView):
    template_name = 'silverstrike/category_by_month.html'

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if 'month' in kwargs:
            self.month = month_or_404(kwargs.pop('year'), kwargs.pop('month'))
        else:
            self.month = date.today().replace(day=1)
        return super(CategoryByMonth, self).dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['menu'] = 'categories'
        dstart = self.month
        dend = last_day_of_month(dstart)

        expenses = Split.objects.personal().expense().past().date_range(dstart, dend).order_by(
            'category').values('category', 'category__name').annotate(spent=Sum('amount'))
        income = Split.objects.personal().income().past().date_range(dstart, dend).order_by(
            'category').values('category', 'category__name').annotate(income=Sum('amount'))

        categories = []
        sum_income = round(sum(x['income'] for x in income), 2) 
        sum_expense = round(sum(x['spent'] for x in expenses), 2)

        category_map = {}
        for index, c in enumerate(expenses):
            id = c['category']
            categories.append({
                'id': id,
                'name': c['category__name'] or '',
                'spent': round(c['spent'], 2),
                'income': 0
            })
            category_map[id] = index

        for c in income:
            id = c['category']
            if id in category_map:
                categories[category_map[id]]['income'] = c['income']
            else:
                categories.append({
                    'id': id,
                    'name': c['category__name'] or '',
                    'income': round(c['income'], 2),
                    'spent': 0
                })

        categories.sort(key=lambda c: c['name'])

        context['categories'] = categories
        context['sum_income'] = sum_income
        context['sum_expense'] = sum_expense

        context['month'] = self.month
        context['next_month'] = self.month + relativedelta(months=1)
        context['previous_month'] = self.month - relativedelta(months=1)
        return context


class CategoryCreateView(LoginRequiredMixin, generic.edit.CreateView):
    model = Category
    fields = ['name', 'active', 'monthly_budget']
    success_url = reverse_lazy('categories')


class CategoryUpdateView(LoginRequiredMixin, generic.edit.UpdateView):
    model = Category
    fields = ['name', 'active', 'monthly_budget']

    def get_success_url(self):
        return reverse('category_detail', args=[self.object.id])


class CategoryDeleteView(LoginRequiredMixin, generic.edit.DeleteView):
    model = Category
    success_url = reverse_lazy('categories')


class InactiveCategoriesView(LoginRequiredMixin, generic.ListView):
    model = Category
    template_name = 'silverstrike/inactive_categories.html'

    def get_queryset(self):
        return super(InactiveCategoriesView, self).get_queryset().filter(active=False)


def _categorize_mirrored_splits(assigned):
    """
    Both splits of a simple transaction get the same category, as if it was edited.
    The splits of all other transactions are independent of each other.
    """
    transactions = defaultdict(list)
    for split in Split.objects.filter(transaction__in=[split.transaction_id for split in assigned]):
        transactions[split.transaction_id].append(split)
    for split in assigned:
        pair = get_simple_pair(transactions[split.transaction_id])
        if pair:
            mirrored, = [other for other in pair if other.pk != split.pk]
            mirrored.category_id = split.category_id
            mirrored.save(update_fields=['category', 'last_modified'])


@login_required
def assign_categories(request):
    # Without a total order the formset would run its own query, sorted by pk as well
    queryset = Split.objects.expense().filter(category=None).order_by('-date', 'title', 'pk')
    if request.method == 'POST':
        # Only load the submitted splits, by default the formset loads all existing ones.
        # The formset reports invalid ids, but numbers that are too long would fail in the query.
        ids = [value for key, value in request.POST.items()
               if key.startswith('form-') and key.endswith('-id') and value.isdecimal() and len(value) < 19]
        formset = CategoryAssignFormset(request.POST, queryset=Split.objects.filter(pk__in=ids))
        if formset.is_valid():
            with transaction.atomic():
                # The page lists uncategorized splits only. A blank row was left alone, and
                # must not clear a category that was assigned since the page was loaded.
                _categorize_mirrored_splits([
                    f.save() for f in formset if f.has_changed() and f.cleaned_data['category']])
            return redirect('category_assign')
    else:
        formset = CategoryAssignFormset(queryset=queryset)
    results = zip(queryset, formset.forms)
    return render(request, 'silverstrike/category_assign.html',
                  {'formset': formset, 'results': results})


class CategoryDetailView(LoginRequiredMixin, generic.DetailView):
    model = Category
    context_object_name = 'category'

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if 'month' in kwargs:
            self.current_month = month_or_404(kwargs.pop('year'), kwargs.pop('month'))
        else:
            self.current_month = date.today().replace(day=1)
        return super(CategoryDetailView, self).dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super(CategoryDetailView, self).get_context_data(**kwargs)
        next_month = self.current_month + relativedelta(months=1)
        two_months_ago = self.current_month - relativedelta(months=2)
        last_month = self.current_month - relativedelta(months=1)
        splits = context['category'].splits.filter(
            account__account_type=AccountType.PERSONAL,
            date__gte=self.current_month,
            date__lt=next_month)
        last_two_months_splits = context['category'].splits.filter(
            account__account_type=AccountType.PERSONAL,
            date__gte=two_months_ago, date__lt=self.current_month)
        sum_last_month = 0
        sum_two_months_ago = 0
        for s in last_two_months_splits:
            if s.date < last_month:
                sum_two_months_ago += s.amount
            else:
                sum_last_month += s.amount
        context['sum_two_months_ago'] = sum_two_months_ago
        context['sum_last_month'] = sum_last_month
        context['average'] = (sum_last_month + sum_two_months_ago) / 2
        splits = splits.select_related('account', 'opposing_account', 'transaction')
        spent_this_month = 0
        account_spending = defaultdict(int)
        destination_spending = defaultdict(int)
        for s in splits:
            spent_this_month += s.amount
            account_spending[s.account] += s.amount
            destination_spending[s.opposing_account] += s.amount

        context['sum_this_month'] = spent_this_month
        context['splits'] = splits
        for account in account_spending.keys():
            account_spending[account] = abs(account_spending[account])

        for account in destination_spending.keys():
            destination_spending[account] = abs(destination_spending[account])
        context['account_spending'] = dict(account_spending)
        context['destination_spending'] = dict(destination_spending)

        context['current_month'] = self.current_month
        context['previous_month'] = last_month
        context['next_month'] = self.current_month + relativedelta(months=1)
        context['month_before'] = two_months_ago

        return context
