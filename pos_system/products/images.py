"""Product photos. A store shows and takes them only when the platform admin turned
"Product images" on (Tenant.product_images). Uploads are checked to be real
pictures, shrunk to fit MAX_SIDE and saved as WebP, so a big phone photo becomes a
small file that loads fast on the till."""
import uuid
from io import BytesIO

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from PIL import Image, ImageOps, UnidentifiedImageError

from tenants.models import Tenant

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_SIDE = 600
ALLOWED_FORMATS = {'JPEG', 'PNG', 'WEBP'}
WRONG_TYPE = 'Choose a JPG, PNG or WebP picture.'
TOO_BIG = 'Choose a picture of 5 MB or less.'


def images_on(tenant_id):
    """True when the store shows product photos."""
    if not tenant_id:
        return False
    return bool(Tenant.objects.filter(pk=tenant_id).values_list('product_images', flat=True).first())


def process_upload(upload):
    """A checked, resized WebP ContentFile for an uploaded picture, or ValidationError."""
    if upload.size > MAX_UPLOAD_BYTES:
        raise ValidationError(TOO_BIG)
    try:
        upload.seek(0)
        with Image.open(upload) as probe:
            fmt = probe.format
            probe.verify()             # a truncated or fake file fails here
        if fmt not in ALLOWED_FORMATS:
            raise ValidationError(WRONG_TYPE)
        upload.seek(0)
        with Image.open(upload) as img:
            img = ImageOps.exif_transpose(img)   # phone photos come out the right way up
            img.thumbnail((MAX_SIDE, MAX_SIDE))
            img = img.convert('RGBA' if img.mode in ('RGBA', 'LA', 'P') else 'RGB')
            out = BytesIO()
            img.save(out, 'WEBP', quality=82, method=4)
    except ValidationError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise ValidationError(WRONG_TYPE)
    return ContentFile(out.getvalue(), name=f'{uuid.uuid4().hex}.webp')
