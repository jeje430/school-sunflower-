"""رموز الدخول وأقفال الدخول. الرمز يُحفظ مشفّرًا فقط."""

import secrets
from datetime import timedelta

from django.contrib.auth.password_validation import CommonPasswordValidator
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils import timezone

from .models import LoginLock, User

LOCK_AFTER = 5
LOCK_MINUTES = 15
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
KNOWN_DEFAULTS = (
    "admin123",
    "demo1234",
    "password",
    "password123",
    "1234567890",
    "sunflower",
    "changeme",
)
GENERIC_LOGIN_ERROR = "بيانات الدخول غير صحيحة."
CODE_LENGTH_KEY = "access_code_length"
REQUIRE_CHANGE_KEY = "require_code_change"


def _setting_value(key):
    from apps.academics.models import SchoolSetting

    try:
        row = SchoolSetting.objects.filter(key=key).first()
    except Exception:
        return None
    return None if row is None else row.value


def code_length():
    """طول الرمز. الافتراض 8، والحد الأدنى 6."""
    try:
        length = int(_setting_value(CODE_LENGTH_KEY) or 8)
    except (TypeError, ValueError):
        length = 8
    return min(max(length, 6), 32)


def require_code_change():
    """تغيير الرمز عند أول دخول. مغلق ما لم يفعّله المدير."""
    return _setting_value(REQUIRE_CHANGE_KEY) == "1"


def code_problems(code, email=""):
    errors = []
    length = code_length()
    if code is None or len(code) < length:
        errors.append(f"الرمز {length} أحرف على الأقل.")
    lowered = "" if code is None else code.casefold()
    if email and lowered == email.casefold():
        errors.append("الرمز لا يطابق البريد.")
    if lowered in {item.casefold() for item in KNOWN_DEFAULTS}:
        errors.append("الرمز شائع.")
    if code:
        try:
            CommonPasswordValidator().validate(code)
        except ValidationError:
            if "الرمز شائع." not in errors:
                errors.append("الرمز شائع.")
    return errors


def assert_code(code, email=""):
    errors = code_problems(code, email)
    if errors:
        raise ValidationError(errors[0])


def generate_access_code():
    length = code_length()
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(length))


def find_account(identifier):
    """دخول الموظفين بالبريد. حساب ولي الأمر بالبريد نفسه لا يُفتح من هنا."""
    return _find_email(identifier, guardian=False)


def find_guardian(identifier):
    """دخول ولي الأمر بالبريد. حساب الموظف بالبريد نفسه لا يُفتح من هنا."""
    return _find_email(identifier, guardian=True)


def _find_email(identifier, *, guardian):
    text = (identifier or "").strip()
    if "@" not in text:
        return None
    try:
        validate_email(text)
    except ValidationError:
        return None
    rows = User.objects.filter(email__iexact=text)
    if guardian:
        rows = rows.filter(role=User.Role.GUARDIAN)
    else:
        rows = rows.exclude(role=User.Role.GUARDIAN)
    return rows.first()


def account_key(user):
    email = (user.email or "").casefold()
    if getattr(user, "role", "") == User.Role.GUARDIAN:
        return f"guardian:{email}"
    return email


def _row(kind, key):
    row, _created = LoginLock.objects.get_or_create(kind=kind, key=key)
    return row


def clock():
    return timezone.now()


def locked(kind, key, now=None):
    now = now or clock()
    row = LoginLock.objects.filter(kind=kind, key=key).first()
    if row is None or row.locked_until is None:
        return False
    if row.locked_until <= now:
        row.failures = 0
        row.locked_until = None
        row.save(update_fields=["failures", "locked_until", "updated_at"])
        return False
    return True


def register_failure(kind, key, now=None):
    now = now or clock()
    row = _row(kind, key)
    if row.locked_until and row.locked_until > now:
        return row
    if row.locked_until and row.locked_until <= now:
        row.failures = 0
        row.locked_until = None
    row.failures += 1
    if row.failures >= LOCK_AFTER:
        row.locked_until = now + timedelta(minutes=LOCK_MINUTES)
    row.save(update_fields=["failures", "locked_until", "updated_at"])
    return row


def clear_lock(kind, key):
    LoginLock.objects.filter(kind=kind, key=key).delete()


def clear_account_lock(user):
    clear_lock(LoginLock.Kind.ACCOUNT, account_key(user))
    clear_lock(LoginLock.Kind.ACCOUNT, user.username)


def account_is_locked(user, now=None):
    key = account_key(user)
    return bool(key) and locked(LoginLock.Kind.ACCOUNT, key, now)


def session_timeout_minutes():
    """مهلة الجلسة من الإعدادات. إن غاب الصف تبقى ساعة."""
    from apps.academics.models import SchoolSetting

    row = SchoolSetting.objects.filter(key="session_timeout_minutes").first()
    try:
        minutes = int(row.value) if row is not None else 60
    except (TypeError, ValueError):
        minutes = 60
    return min(max(minutes, 5), 12 * 60)


class SchoolPasswordValidator:
    """يُستدعى من validate_password. التعيين المباشر في الاختبارات لا يمر من هنا."""

    def validate(self, password, user=None):
        email = "" if user is None else getattr(user, "email", "") or ""
        errors = code_problems(password, email)
        if errors:
            raise ValidationError(errors[0])

    def get_help_text(self):
        return "رمز بالطول المحدد، ليس شائعًا، ولا يطابق البريد."


def accounts_for_email(email, role=""):
    """حسابات البريد. staff يعني كل الموظفين، واسم الدور يحدد نوعًا واحدًا."""
    rows = User.objects.filter(email__iexact=(email or "").strip())
    if role == "staff":
        rows = rows.exclude(role=User.Role.GUARDIAN)
    elif role:
        rows = rows.filter(role=role)
    return list(rows.order_by("id")[:3])


def one_account(email, role=""):
    matches = accounts_for_email(email, role)
    if not matches:
        raise AccountLookupError("missing")
    if len(matches) > 1:
        raise AccountLookupError("ambiguous")
    return matches[0]


class AccountLookupError(Exception):
    def __init__(self, code):
        self.code = code


def default_credential_exists():
    """هل يوجد حساب كلمة مروره من كلمات المرور المعروفة."""
    try:
        users = User.objects.all().only("id", "password")
        for user in users.iterator():
            for guess in KNOWN_DEFAULTS:
                if user.check_password(guess):
                    return True
    except Exception:
        return False
    return False
