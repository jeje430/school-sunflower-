from django.db import transaction

from apps.academics.audit import write_audit
from apps.academics.models import Mark, ReportStructureLock
from apps.accounts.models import User


MAX_UNLOCK_ATTEMPTS = 3
CONFIRMATION = "تأكيد"


class StructureLockError(Exception):
    pass


def has_marks(year):
    return year is not None and Mark.objects.filter(month__academic_year=year).exists()


def structure_is_locked(year):
    if year is None:
        return False
    lock = ReportStructureLock.objects.filter(academic_year=year).first()
    if lock is not None:
        return lock.is_locked
    return has_marks(year)


def require_structure_editable(year):
    if structure_is_locked(year):
        raise StructureLockError("هيكل درجات هذه السنة مقفل. فك القفل أولًا من صفحة المواد وتنسيب المعلمين.")


@transaction.atomic
def unlock_structure(user, year, reason, confirmation, request):
    if getattr(user, "role", "") != User.Role.ADMIN:
        raise StructureLockError("فك قفل هيكل الدرجات للمدير فقط.")
    if year is None:
        raise StructureLockError("اختر السنة الدراسية.")
    lock, _created = ReportStructureLock.objects.select_for_update().get_or_create(
        academic_year=year,
        defaults={"is_locked": has_marks(year)},
    )
    if not has_marks(year):
        lock.is_locked = False
        lock.save(update_fields=["is_locked"])
        return lock
    if not lock.is_locked:
        raise StructureLockError("هيكل الدرجات مفتوح بالفعل.")
    if lock.unlock_attempts_used >= MAX_UNLOCK_ATTEMPTS:
        raise StructureLockError("استُنفدت محاولات فك القفل الثلاث لهذه السنة.")
    reason = (reason or "").strip()
    if not reason:
        raise StructureLockError("اكتب سبب فك القفل.")
    if (confirmation or "").strip() != CONFIRMATION:
        raise StructureLockError(f"اكتب كلمة «{CONFIRMATION}» للتأكيد.")
    old_attempts = lock.unlock_attempts_used
    lock.unlock_attempts_used += 1
    lock.is_locked = False
    lock.save(update_fields=["unlock_attempts_used", "is_locked"])
    write_audit(
        user,
        "unlock_report_structure",
        "report_structure_locks",
        lock.pk,
        old_value={"is_locked": True, "unlock_attempts_used": old_attempts},
        new_value={"is_locked": False, "unlock_attempts_used": lock.unlock_attempts_used},
        payload={"academic_year": year.pk, "reason": reason},
        request=request,
    )
    return lock


@transaction.atomic
def relock_structure(user, year, request):
    if getattr(user, "role", "") != User.Role.ADMIN:
        raise StructureLockError("إعادة قفل هيكل الدرجات للمدير فقط.")
    if year is None:
        raise StructureLockError("اختر السنة الدراسية.")
    lock, _created = ReportStructureLock.objects.select_for_update().get_or_create(
        academic_year=year,
        defaults={"is_locked": False},
    )
    old_locked = lock.is_locked
    lock.is_locked = True
    lock.save(update_fields=["is_locked"])
    if not old_locked:
        write_audit(
            user,
            "lock_report_structure",
            "report_structure_locks",
            lock.pk,
            old_value={"is_locked": False},
            new_value={"is_locked": True},
            payload={"academic_year": year.pk},
            request=request,
        )
    return lock


def record_first_mark(year):
    if year is None:
        return
    lock, _created = ReportStructureLock.objects.get_or_create(
        academic_year=year,
        defaults={"is_locked": True},
    )
    if _created or not has_marks(year):
        lock.is_locked = True
        lock.save(update_fields=["is_locked"])
