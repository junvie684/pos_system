"""Keeps an uploaded import file between the preview and Import. The folder is
private (not under MEDIA_ROOT); a file lasts 24 hours."""
import os
import re
import secrets
import time
from pathlib import Path

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile

LIFETIME = 24 * 60 * 60
_TOKEN = re.compile(r'[A-Za-z0-9_-]{16,}')


def save_upload(upload, tenant_id):
    """The upload's name must already be known good (read_sheet accepted it)."""
    folder = Path(settings.PRODUCT_IMPORT_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    _delete_expired(folder)
    token = secrets.token_urlsafe(16)
    extension = os.path.splitext(upload.name)[1].lower()
    upload.seek(0)
    (folder / f'{tenant_id}-{token}{extension}').write_bytes(upload.read())
    return token


def open_upload(token, tenant_id):
    """The stored file as an upload, or None if there is none or it has expired."""
    if not _TOKEN.fullmatch(token or ''):
        return None
    for path in Path(settings.PRODUCT_IMPORT_DIR).glob(f'{tenant_id}-{token}.*'):
        if not _expired(path):
            return SimpleUploadedFile(f'upload{path.suffix}', path.read_bytes())
    return None


def _expired(path):
    return time.time() - path.stat().st_mtime > LIFETIME


def _delete_expired(folder):
    for path in folder.iterdir():
        try:
            if path.is_file() and _expired(path):
                path.unlink()
        except OSError:
            pass    # locked, or another request deleted it first: not this upload's problem
