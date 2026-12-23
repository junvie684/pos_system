"""Bulk product import pages: template, upload and preview, import, rows to fix."""
from django.contrib import messages
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from accounts.decorators import feature_required
from tenants.middleware import get_current_tenant_id

from .import_check import check_rows
from .import_file import ImportFileError, read_sheet, rows_xlsx, template_xlsx
from .import_save import ImportSaveError, import_rows
from .import_store import lock_imports_for_store, open_upload, save_upload

SESSION_KEY = 'product_import'
EXPIRED_MESSAGE = 'That upload has expired. Upload the file again.'
XLSX_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
_PREVIEW_ORDER = {'fix': 0, 'skipped': 1, 'ready': 2}


@feature_required('can_access_products')
def import_products(request):
    data = request.session.get(SESSION_KEY) or {}
    done = data.pop('done', None)
    if done:
        request.session[SESSION_KEY] = data
    return render(request, 'products/import.html',
                  {'done': done, 'token': data.get('token')})


@feature_required('can_access_products')
def import_template(request):
    return _xlsx_response(template_xlsx(), 'products-template.xlsx')


@feature_required('can_access_products')
@require_POST
def import_check(request):
    upload = request.FILES.get('file')
    if upload is None:
        messages.error(request, 'Choose a file to upload.')
        return redirect('products:import_products')
    try:
        rows = read_sheet(upload)
    except ImportFileError as error:
        return render(request, 'products/import.html', {'file_error': str(error)})

    tenant_id = get_current_tenant_id()
    result = check_rows(rows, tenant_id)
    token = save_upload(upload, tenant_id)
    request.session[SESSION_KEY] = {'token': token, 'filename': upload.name,
                                    'ready': len(result.ready)}
    return render(request, 'products/import_preview.html', {
        'result': result,
        'rows': sorted(result.rows, key=lambda row: _PREVIEW_ORDER[row.status]),
        'token': token,
        'filename': upload.name,
    })


@feature_required('can_access_products')
@require_POST
def import_confirm(request):
    data = _session_upload(request, request.POST.get('token'))
    if data is None:
        return _expired_redirect(request)
    try:
        with transaction.atomic():
            # One import per store at a time: a resent confirm waits here, then
            # sees the first one's products and skips them.
            lock_imports_for_store(get_current_tenant_id())
            result = _recheck(data['token'])
            if result is not None:
                created, categories = import_rows(result)
    except ImportSaveError as error:
        messages.error(request, f"Nothing was imported: {error}. "
                                "Your file wasn't changed; try again.")
        return redirect('products:import_products')
    if result is None:
        return _expired_redirect(request)

    request.session[SESSION_KEY] = data | {
        # Nothing is left to add, so sending the form again reports no losses.
        'ready': 0,
        'done': {'created': created, 'categories': categories,
                 'meanwhile': max(data['ready'] - len(result.ready), 0),
                 'fix': len(result.fix)},
    }
    return redirect('products:import_products')


@feature_required('can_access_products')
def import_fix_rows(request):
    data = _session_upload(request, request.GET.get('token'))
    result = _recheck(data['token']) if data else None
    if result is None:
        return _expired_redirect(request)
    content = rows_xlsx([(row.number, row.values, row.problem) for row in result.fix])
    return _xlsx_response(content, 'rows-to-fix.xlsx')


def _session_upload(request, token):
    """The session's import data, or None unless `token` is the one it holds."""
    data = request.session.get(SESSION_KEY)
    if not data or token != data['token']:
        return None
    return data


def _expired_redirect(request):
    messages.error(request, EXPIRED_MESSAGE)
    return redirect('products:import_products')


def _recheck(token):
    """The stored file checked against the store as it is now, or None if it's gone."""
    tenant_id = get_current_tenant_id()
    upload = open_upload(token, tenant_id)
    if upload is None:
        return None
    return check_rows(read_sheet(upload), tenant_id)


def _xlsx_response(content, filename):
    response = HttpResponse(content, content_type=XLSX_TYPE)
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response
