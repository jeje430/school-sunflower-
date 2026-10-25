"""بيانات المدرسة: القراءة، الساعة، صيغة التاريخ، وحفظ الصور بعد إعادة ترميزها."""

import secrets
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import EmailValidator, URLValidator
from django.utils import timezone
from PIL import Image, UnidentifiedImageError

from .models import SchoolProfile

NAME_AR = "مدرسة دوار الشمس"
NAME_EN = "SUNFLOWER SCHOOL"
DEFAULT_ZONE = "Africa/Tripoli"
MAX_BYTES = 2 * 1024 * 1024
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"
ARABIC_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
ZONES = (
    "Africa/Tripoli",
    "Africa/Tunis",
    "Africa/Cairo",
    "Asia/Riyadh",
    "Asia/Dubai",
    "Europe/London",
    "UTC",
)


class ProfileError(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


def bundled_logo():
    path = Path(settings.BASE_DIR) / "static" / "brand" / "logo.png"
    return path if path.is_file() else None


def get_profile():
    try:
        row = SchoolProfile.objects.first()
    except Exception:
        row = None
    if row is not None:
        return row
    return SchoolProfile(
        name_ar=NAME_AR,
        name_en=NAME_EN,
        timezone=DEFAULT_ZONE,
        date_format=SchoolProfile.DateFormat.DMY,
        digits=SchoolProfile.Digits.WESTERN,
    )


def school_zone():
    name = DEFAULT_ZONE
    try:
        chosen = (get_profile().timezone or "").strip()
        if chosen:
            ZoneInfo(chosen)
            name = chosen
    except (ZoneInfoNotFoundError, Exception):
        name = DEFAULT_ZONE
    return ZoneInfo(name)


def school_now():
    return timezone.now().astimezone(school_zone())


def school_today():
    return school_now().date()


def apply_digits(value):
    text = "" if value is None else str(value)
    try:
        arabic = get_profile().digits == SchoolProfile.Digits.ARABIC
    except Exception:
        arabic = False
    if arabic:
        return text.translate(ARABIC_DIGITS)
    return text


def format_when(value):
    """تاريخ للشاشة وملف الإيصال. القيمة المخزّنة تبقى كما هي."""
    if not value:
        return ""
    try:
        pattern = "%m/%d/%Y" if get_profile().date_format == SchoolProfile.DateFormat.MDY else "%d/%m/%Y"
    except Exception:
        pattern = "%d/%m/%Y"
    if isinstance(value, datetime):
        moment = value if timezone.is_aware(value) else timezone.make_aware(value, school_zone())
        moment = moment.astimezone(school_zone())
        shown = moment.strftime(pattern + " %H:%M")
    elif isinstance(value, date):
        shown = value.strftime(pattern)
    else:
        shown = str(value)
    return apply_digits(shown)


def _stored_path(filename):
    if not filename or "/" in filename or "\\" in filename or filename.startswith("."):
        return None
    root = (Path(settings.MEDIA_ROOT) / "school").resolve()
    path = (root / filename).resolve()
    if path.parent != root:
        return None
    return path


def image_file(filename):
    path = _stored_path(filename)
    if path is not None and path.is_file():
        return path
    return None


def logo_file(profile=None):
    profile = profile or get_profile()
    found = image_file(profile.logo)
    if found is not None:
        return found
    return bundled_logo()


def stamp_file(profile=None):
    from apps.core.storage import private_path

    profile = profile or get_profile()
    private = private_path("stamps", profile.stamp)
    if private is not None and private.is_file():
        return private
    return image_file(profile.stamp)


def logo_url(profile=None):
    from django.templatetags.static import static

    profile = profile or get_profile()
    if image_file(profile.logo):
        return f"{settings.MEDIA_URL}school/{profile.logo}"
    if bundled_logo() is not None:
        return static("brand/logo.png")
    return ""


def delete_stored(filename):
    path = image_file(filename)
    if path is not None:
        path.unlink(missing_ok=True)


def delete_stamp(filename):
    from apps.core.storage import private_path

    path = private_path("stamps", filename)
    if path is not None and path.is_file():
        path.unlink()
    delete_stored(filename)


def store_image(uploaded, *, private=False):
    """يقبل PNG أو JPG، يعيد ترميز الصورة، ويحفظها باسم عشوائي خارج مسارات التنفيذ."""
    content_type = (getattr(uploaded, "content_type", "") or "").split(";")[0].strip().lower()
    name = (getattr(uploaded, "name", "") or "").lower()
    if content_type in {"image/svg+xml", "image/svg"} or name.endswith(".svg"):
        raise ProfileError("صيغة SVG غير مقبولة.")
    if content_type not in {"image/png", "image/jpeg", "image/jpg"}:
        raise ProfileError("يُقبل PNG و JPG فقط.")
    size = getattr(uploaded, "size", None)
    if size is not None and size > MAX_BYTES:
        raise ProfileError("حجم الصورة يتجاوز 2 ميغابايت.")
    raw = uploaded.read()
    if len(raw) > MAX_BYTES:
        raise ProfileError("حجم الصورة يتجاوز 2 ميغابايت.")
    if b"<svg" in raw[:500].lower():
        raise ProfileError("صيغة SVG غير مقبولة.")
    is_png = raw.startswith(PNG_MAGIC)
    is_jpeg = raw.startswith(JPEG_MAGIC)
    if content_type == "image/png" and not is_png:
        raise ProfileError("نوع الملف لا يطابق محتواه.")
    if content_type in {"image/jpeg", "image/jpg"} and not is_jpeg:
        raise ProfileError("نوع الملف لا يطابق محتواه.")
    if not is_png and not is_jpeg:
        raise ProfileError("يُقبل PNG و JPG فقط.")
    try:
        Image.open(BytesIO(raw)).verify()
        image = Image.open(BytesIO(raw))
        image.load()
    except (UnidentifiedImageError, OSError, ValueError):
        raise ProfileError("تعذّر قراءة الصورة.")
    if image.format not in {"PNG", "JPEG"}:
        raise ProfileError("يُقبل PNG و JPG فقط.")
    image.thumbnail((2000, 2000))
    output = BytesIO()
    if image.mode == "RGBA" and is_png:
        image.save(output, format="PNG", optimize=True)
        extension = "png"
    else:
        image.convert("RGB").save(output, format="JPEG", quality=85)
        extension = "jpg"
    filename = f"{secrets.token_hex(16)}.{extension}"
    if private:
        from apps.core.storage import private_path

        target = private_path("stamps", filename)
    else:
        target = _stored_path(filename)
    if target is None:
        raise ProfileError("مسار الحفظ غير مسموح.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(output.getvalue())
    return filename


def clean_text(value, limit):
    return (value or "").strip()[:limit]


def clean_email(value):
    text = (value or "").strip()
    if not text:
        return ""
    try:
        EmailValidator()(text)
    except ValidationError:
        raise ProfileError("البريد الإلكتروني غير صالح.")
    return text


def clean_website(value):
    text = (value or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "https://" + text
    try:
        URLValidator()(text)
    except ValidationError:
        raise ProfileError("عنوان الموقع غير صالح.")
    return text[:200]


def clean_zone(value):
    name = (value or "").strip() or DEFAULT_ZONE
    if name not in ZONES:
        raise ProfileError("المنطقة الزمنية غير مدعومة.")
    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError:
        raise ProfileError("المنطقة الزمنية غير مدعومة.")
    return name
