from datetime import date, timedelta
from urllib.parse import urlencode

from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.decorators import manager_or_admin_required

from .forms import ExpenseForm
from .models import CATEGORIES, CATEGORY_LABELS, Expense


def _date_param(request, name, default):
    try:
        return date.fromisoformat(request.GET.get(name, ''))
    except ValueError:
        return default


def _expense_json(expense):
    return {
        'pk': expense.pk,
        'date': expense.date.isoformat(),
        'category': expense.category,
        'category_label': CATEGORY_LABELS.get(expense.category, expense.category),
        'name': expense.name,
        'amount': str(expense.amount),
        'note': expense.note,
    }


@manager_or_admin_required
def expense_list(request):
    today = timezone.localdate()
    start = _date_param(request, 'start', today.replace(day=1))
    end = _date_param(request, 'end', today)
    category = request.GET.get('category', '')
    q = request.GET.get('q', '').strip()

    expenses = Expense.objects.filter(date__range=(start, end)).select_related('created_by', 'updated_by')
    if category in CATEGORY_LABELS:
        expenses = expenses.filter(category=category)
    else:
        category = ''
    if q:
        expenses = expenses.filter(Q(name__icontains=q) | Q(note__icontains=q))

    total = expenses.aggregate(t=Sum('amount'))['t'] or 0
    page_obj = Paginator(expenses, 25).get_page(request.GET.get('page'))

    last_month_end = today.replace(day=1) - timedelta(days=1)
    return render(request, 'expenses/expense_list.html', {
        'expenses': page_obj,
        'page_obj': page_obj,
        'categories': CATEGORIES,
        'start': start,
        'end': end,
        'category': category,
        'q': q,
        'count': page_obj.paginator.count,
        'total': total,
        'filter_qs': urlencode({'start': start, 'end': end, 'category': category, 'q': q}),
        'today': today,
        'this_month': (today.replace(day=1), today),
        'last_month': (last_month_end.replace(day=1), last_month_end),
        'this_year': (today.replace(month=1, day=1), today),
    })


@manager_or_admin_required
@require_POST
def add_expense(request):
    form = ExpenseForm(request.POST)
    if not form.is_valid():
        return JsonResponse({'success': False, 'errors': form.errors.get_json_data()})
    expense = form.save(commit=False)
    expense.created_by = expense.updated_by = request.user
    expense.save()
    return JsonResponse({'success': True, 'expense': _expense_json(expense)})


@manager_or_admin_required
@require_POST
def edit_expense(request, pk):
    expense = get_object_or_404(Expense, pk=pk)
    form = ExpenseForm(request.POST, instance=expense)
    if not form.is_valid():
        return JsonResponse({'success': False, 'errors': form.errors.get_json_data()})
    expense = form.save(commit=False)
    expense.updated_by = request.user
    expense.save()
    return JsonResponse({'success': True, 'expense': _expense_json(expense)})


@manager_or_admin_required
@require_POST
def delete_expense(request, pk):
    get_object_or_404(Expense, pk=pk).delete()
    return JsonResponse({'success': True})
