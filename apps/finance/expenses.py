"""تسجيل المصروف واعتماده وإلغاؤه. الصف نفسه لا يُعدَّل."""

from django.db import transaction
from django.utils import timezone

from apps.academics.audit import write_audit
from apps.academics.profile import school_today
from apps.finance.balances import ZERO, _money
from apps.finance.files import AttachmentError, store_expense_file
from apps.finance.payments import PaymentError, date_problem
from apps.finance.treasury import (
    DayClosed,
    TreasuryError,
    approval_threshold,
    assert_day_open,
)


def _open(day):
    try:
        assert_day_open(day)
    except DayClosed as exc:
        raise TreasuryError(exc.message) from exc


@transaction.atomic
def record_expense(user, data, request):
    from apps.accounts.models import User
    from apps.finance.models import Expense, ExpenseCategory

    if getattr(user, "role", None) not in (User.Role.ADMIN, User.Role.FINANCE):
        raise TreasuryError("تسجيل المصروف للمدير والحسابات.")
    expense_date = data.get("expense_date")
    if expense_date is None:
        raise TreasuryError("تاريخ المصروف مطلوب.")
    if expense_date > school_today():
        raise TreasuryError("تاريخ المصروف لا يكون في المستقبل.")
    problem = date_problem(user, expense_date, data.get("backdate_reason"))
    if problem:
        raise TreasuryError(problem)
    _open(expense_date)
    payee = (data.get("payee") or "").strip()
    description = (data.get("description") or "").strip()
    if not payee or not description:
        raise TreasuryError("الجهة والبيان مطلوبان.")
    method = data.get("method")
    if method not in Expense.Method.values:
        raise TreasuryError("طريقة الدفع غير معروفة.")
    reference = (data.get("reference_number") or "").strip()
    if method in (Expense.Method.TRANSFER, Expense.Method.CHEQUE) and not reference:
        raise TreasuryError("التحويل والصك يحتاجان رقم مرجع.")
    try:
        amount = _money(data.get("amount"))
    except Exception as exc:
        raise TreasuryError("المبلغ غير مفهوم.") from exc
    if amount <= ZERO:
        raise TreasuryError("مبلغ المصروف أكبر من صفر.")
    category = ExpenseCategory.objects.filter(pk=data.get("category_id"), is_active=True).first()
    if category is None:
        raise TreasuryError("اختر تصنيفًا مفعّلًا.")
    attachment = ""
    uploaded = data.get("attachment")
    if uploaded:
        try:
            attachment = store_expense_file(uploaded)
        except AttachmentError as exc:
            raise TreasuryError(exc.message) from exc
    threshold = approval_threshold()
    status = Expense.Status.VALID
    if threshold is not None and amount >= threshold:
        status = Expense.Status.PENDING
    row = Expense(
        expense_date=expense_date,
        amount=amount,
        category=category,
        payee=payee,
        description=description,
        method=method,
        reference_number=reference,
        attachment=attachment,
        recorded_by=user,
        status=status,
        backdate_reason=(data.get("backdate_reason") or "").strip(),
    )
    row.save()
    write_audit(
        user,
        "record_expense",
        "expenses",
        row.pk,
        old_value={},
        new_value={
            "amount": str(amount),
            "category": category.name,
            "date": expense_date.isoformat(),
            "status": status,
            "method": method,
        },
        request=request,
    )
    return row


@transaction.atomic
def approve_expense(user, expense, request):
    from apps.accounts.models import User
    from apps.finance.models import Expense

    if getattr(user, "role", None) != User.Role.ADMIN:
        raise TreasuryError("اعتماد المصروف للمدير فقط.")
    if expense.status != Expense.Status.PENDING:
        raise TreasuryError("هذا المصروف ليس بانتظار الموافقة.")
    _open(expense.expense_date)
    before = {"status": expense.status}
    expense.status = Expense.Status.VALID
    expense.approved_by = user
    expense.approved_at = timezone.now()
    expense.save(transition="approve")
    write_audit(
        user,
        "approve_expense",
        "expenses",
        expense.pk,
        old_value=before,
        new_value={"status": expense.status},
        request=request,
    )
    return expense


@transaction.atomic
def cancel_expense(user, expense, reason, request):
    from apps.accounts.models import User
    from apps.finance.models import Expense

    if getattr(user, "role", None) != User.Role.ADMIN:
        raise TreasuryError("إلغاء المصروف للمدير فقط.")
    reason = (reason or "").strip()
    if not reason:
        raise TreasuryError("الإلغاء يحتاج سببًا.")
    if expense.status == Expense.Status.CANCELLED:
        raise TreasuryError("هذا المصروف ملغى مسبقًا.")
    _open(expense.expense_date)
    before = {"status": expense.status}
    expense.status = Expense.Status.CANCELLED
    expense.cancellation_reason = reason
    expense.cancelled_by = user
    expense.cancelled_at = timezone.now()
    expense.save(transition="cancel")
    write_audit(
        user,
        "cancel_expense",
        "expenses",
        expense.pk,
        old_value=before,
        new_value={"status": expense.status, "reason": reason},
        request=request,
    )
    return expense


def save_category(user, name, is_active, request, category=None):
    from apps.accounts.models import User
    from apps.finance.models import ExpenseCategory

    if getattr(user, "role", None) != User.Role.ADMIN:
        raise TreasuryError("تصنيفات المصروف للمدير فقط.")
    name = (name or "").strip()
    if not name:
        raise TreasuryError("اسم التصنيف مطلوب.")
    old = {}
    if category is None:
        category = ExpenseCategory(name=name, is_active=is_active)
    else:
        old = {"name": category.name, "is_active": category.is_active}
        category.name = name
        category.is_active = is_active
    category.save()
    write_audit(
        user,
        "save_expense_category",
        "expense_categories",
        category.pk,
        old_value=old,
        new_value={"name": category.name, "is_active": category.is_active},
        request=request,
    )
    return category


def payment_error_from_closed(exc):
    return PaymentError(str(exc))
