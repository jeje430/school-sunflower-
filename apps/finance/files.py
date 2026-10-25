"""حفظ مرفقات المصروف خارج MEDIA_ROOT."""

import secrets
from io import BytesIO
from pathlib import Path

from django.conf import settings
from django.core.files.uploadedfile import UploadedFile
from PIL import Image, UnidentifiedImageError

from apps.core.storage import private_path

MAX_BYTES = 5 * 1024 * 1024
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"
PDF_MAGIC = b"%PDF"


class AttachmentError(Exception):
    def __init__(self, message):
        self.message = message
        super().__init__(message)


def store_expense_file(uploaded):
    """PNG أو JPEG يُعاد ترميزهما، وPDF يُفحص سحره. الاسم عشوائي."""
    if not isinstance(uploaded, UploadedFile):
        raise AttachmentError("المرفق غير مفهوم.")
    content_type = (getattr(uploaded, "content_type", "") or "").split(";")[0].strip().lower()
    name = (getattr(uploaded, "name", "") or "").lower()
    if content_type in {"image/svg+xml", "image/svg"} or name.endswith(".svg"):
        raise AttachmentError("صيغة SVG غير مقبولة.")
    raw = uploaded.read()
    if len(raw) > MAX_BYTES:
        raise AttachmentError("حجم المرفق يتجاوز 5 ميغابايت.")
    if b"<svg" in raw[:500].lower():
        raise AttachmentError("صيغة SVG غير مقبولة.")
    if raw.startswith(PDF_MAGIC) or content_type == "application/pdf":
        if not raw.startswith(PDF_MAGIC):
            raise AttachmentError("ملف PDF لا يطابق محتواه.")
        payload = raw
        extension = "pdf"
    else:
        payload, extension = _image_bytes(raw, content_type)
    filename = f"{secrets.token_hex(16)}.{extension}"
    target = private_path("expenses", filename)
    if target is None:
        raise AttachmentError("مسار الحفظ غير مسموح.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    media_copy = Path(settings.MEDIA_ROOT) / "expenses" / filename
    if media_copy.exists():
        raise AttachmentError("مسار الحفظ غير مسموح.")
    return filename


def expense_file_path(filename):
    path = private_path("expenses", filename)
    if path is None or not path.is_file():
        return None
    return path


def _image_bytes(raw, content_type):
    is_png = raw.startswith(PNG_MAGIC)
    is_jpeg = raw.startswith(JPEG_MAGIC)
    if content_type == "image/png" and not is_png:
        raise AttachmentError("نوع الملف لا يطابق محتواه.")
    if content_type in {"image/jpeg", "image/jpg"} and not is_jpeg:
        raise AttachmentError("نوع الملف لا يطابق محتواه.")
    if content_type not in {"image/png", "image/jpeg", "image/jpg"}:
        raise AttachmentError("يُقبل PNG و JPG و PDF فقط.")
    if not is_png and not is_jpeg:
        raise AttachmentError("يُقبل PNG و JPG و PDF فقط.")
    try:
        Image.open(BytesIO(raw)).verify()
        image = Image.open(BytesIO(raw))
        image.load()
    except (UnidentifiedImageError, OSError, ValueError):
        raise AttachmentError("تعذّر قراءة الصورة.")
    if image.format not in {"PNG", "JPEG"}:
        raise AttachmentError("يُقبل PNG و JPG و PDF فقط.")
    image.thumbnail((2000, 2000))
    output = BytesIO()
    if image.mode == "RGBA" and is_png:
        image.save(output, format="PNG", optimize=True)
        return output.getvalue(), "png"
    image.convert("RGB").save(output, format="JPEG", quality=85)
    return output.getvalue(), "jpg"
