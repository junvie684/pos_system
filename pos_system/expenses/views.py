from datetime import date, timedelta
from urllib.parse import urlencode

from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.db.models.functions import Lower
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.decorators import manager_or_admin_required

from .forms import ExpenseForm
from .models import Expense, ExpenseCategory

MAX_CATEGORY_NAME = ExpenseCategory._meta.get_field('name').max_length


def _date_param(request, name, default):
    try:
        return date.fromisoformat(request.GET.get(name, ''))
    except ValueError:
        return default


def _expense_json(expense):
    return {
        'pk': expense.pk,
        'date': expense.date.isoformat(),
        'category': expense.category_id,
        'category_label': expense.category.name,
        'name': expense.name,
        'amount': str(expense.amount),
        'note': expense.note,
    }


@manager_or_admin_required
def expense_list(request):
    today = timezone.localdate()
    start = _date_param(request, 'start', today.replace(day=1))
    end = _date_param(request, 'end', today)
    categories = list(ExpenseCategory.objects.all())
    category = next((c.pk for c in categories if str(c.pk) == request.GET.get('category', '')), '')
    q = request.GET.get('q', '').strip()

    expenses = (Expense.objects.filter(date__range=(start, end))
                .select_related('category', 'created_by', 'updated_by'))
    if category:
        expenses = expenses.filter(category_id=category)
    if q:
        expenses = expenses.filter(Q(name__icontains=q) | Q(note__icontains=q))

    total = expenses.aggregate(t=Sum('amount'))['t'] or 0
    page_obj = Paginator(expenses, 25).get_page(request.GET.get('page'))

    last_month_end = today.replace(day=1) - timedelta(days=1)
    return render(request, 'expenses/expense_list.html', {
        'expenses': page_obj,
        'page_obj': page_obj,
        'categories': categories,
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


# ─── Expense categories: each store's own list (like product categories) ───

def _category_name(request):
    """(name, error) from the posted name."""
    name = ' '.join(request.POST.get('name', '').split())
    if not name:
        return None, 'Category name is required.'
    if len(name) > MAX_CATEGORY_NAME:
        return None, f'Use at most {MAX_CATEGORY_NAME} characters.'
    return name, None


def _name_taken(name, exclude_pk=None):
    clash = ExpenseCategory.objects.annotate(lname=Lower('name')).filter(lname=name.lower())
    if exclude_pk:
        clash = clash.exclude(pk=exclude_pk)
    return clash.exists()


@manager_or_admin_required
def category_list(request):
    categories = ExpenseCategory.objects.annotate(expense_count=Count('expenses')).order_by(Lower('name'))
    return render(request, 'expenses/category_list.html', {'categories': categories})


@manager_or_admin_required
@require_POST
def add_category(request):
    name, error = _category_name(request)
    if error:
        return JsonResponse({'ok': False, 'error': error})
    if _name_taken(name):
        return JsonResponse({'ok': False, 'error': 'Category already exists.'})
    category = ExpenseCategory.objects.create(name=name)
    return JsonResponse({'ok': True, 'id': category.pk, 'name': category.name})


@manager_or_admin_required
@require_POST
def edit_category(request, pk):
    category = get_object_or_404(ExpenseCategory, pk=pk)
    name, error = _category_name(request)
    if error:
        return JsonResponse({'ok': False, 'error': error})
    if _name_taken(name, exclude_pk=category.pk):
        return JsonResponse({'ok': False, 'error': 'Category already exists.'})
    category.name = name
    category.save(update_fields=['name'])
    return JsonResponse({'ok': True, 'id': category.pk, 'name': category.name})


@manager_or_admin_required
@require_POST
def delete_category(request, pk):
    """Only an unused category goes: one with expenses would change past statements.
    Rename it, or move its expenses to another category first."""
    category = get_object_or_404(ExpenseCategory, pk=pk)
    used = category.expenses.count()
    if used:
        return JsonResponse({'ok': False, 'error': f'{used} expense{"s" if used != 1 else ""} use{"" if used != 1 else "s"} '
                                                   f'"{category.name}". Rename it, or move '
                                                   f'{"those expenses" if used != 1 else "that expense"} '
                                                   'to another category first.'})
    name = category.name
    category.delete()
    return JsonResponse({'ok': True, 'name': name})
