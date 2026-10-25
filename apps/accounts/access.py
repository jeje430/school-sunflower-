"""مصفوفة الصلاحيات. أي مسار غير مذكور مرفوض."""

from apps.accounts.models import User

ADMIN = User.Role.ADMIN
FINANCE = User.Role.FINANCE
REGISTRAR = User.Role.REGISTRAR
TEACHER = User.Role.TEACHER
GUARDIAN = User.Role.GUARDIAN
STAFF = frozenset({ADMIN, FINANCE, REGISTRAR, TEACHER})

# (namespace, url_name) -> roles that may open the path.
MATRIX = {
    ("accounts", "welcome"): STAFF,
    ("accounts", "logout"): STAFF,
    ("accounts", "password_change"): STAFF,
    ("accounts", "users"): frozenset({ADMIN}),
    ("accounts", "user_reveal"): frozenset({ADMIN}),
    ("accounts", "staff_toggle"): frozenset({ADMIN}),
    ("accounts", "user_reset"): frozenset({ADMIN}),
    ("accounts", "user_unlock"): frozenset({ADMIN}),
    ("accounts", "section"): frozenset({ADMIN}),
    ("accounts", "attendance"): frozenset({ADMIN, REGISTRAR}),
    ("accounts", "attendance_absences"): frozenset({ADMIN, REGISTRAR}),
    ("accounts", "attendance_reports"): frozenset({ADMIN, REGISTRAR}),
    ("accounts", "attendance_settings"): frozenset({ADMIN}),
    ("accounts", "activity"): frozenset({ADMIN}),
    ("accounts", "activity_user"): frozenset({ADMIN}),
    ("accounts", "end_session"): frozenset({ADMIN}),
    ("accounts", "activity_disable"): frozenset({ADMIN}),
    ("accounts", "guardians"): frozenset({ADMIN}),
    ("accounts", "guardian_reveal"): frozenset({ADMIN}),
    ("accounts", "guardian_reset"): frozenset({ADMIN}),
    ("accounts", "guardian_toggle"): frozenset({ADMIN}),
    ("students", "list"): frozenset({ADMIN, REGISTRAR}),
    ("students", "create"): frozenset({ADMIN, REGISTRAR}),
    ("students", "sibling_prices"): frozenset({ADMIN, REGISTRAR}),
    ("students", "detail"): frozenset({ADMIN, REGISTRAR}),
    ("students", "update"): frozenset({ADMIN, REGISTRAR}),
    ("students", "archive"): frozenset({ADMIN}),
    ("students", "restore"): frozenset({ADMIN}),
    ("students", "delete"): frozenset({ADMIN}),
    ("academics", "report"): frozenset({ADMIN}),
    ("academics", "years"): frozenset({ADMIN}),
    ("academics", "settings"): frozenset({ADMIN}),
    ("academics", "profile"): frozenset({ADMIN}),
    ("finance", "fees"): frozenset({ADMIN, FINANCE}),
    ("finance", "fee_types"): frozenset({ADMIN}),
    ("finance", "fee_items"): frozenset({ADMIN}),
    ("finance", "plans"): frozenset({ADMIN}),
    ("finance", "optional"): frozenset({ADMIN, REGISTRAR}),
    ("finance", "invoices"): frozenset({ADMIN, FINANCE}),
    ("finance", "invoice"): frozenset({ADMIN, FINANCE}),
    ("finance", "balances"): frozenset({ADMIN, FINANCE}),
    ("finance", "payments"): frozenset({ADMIN, FINANCE}),
    ("finance", "payment_create"): frozenset({ADMIN, FINANCE}),
    ("finance", "payment_preview"): frozenset({ADMIN, FINANCE}),
    ("finance", "receipt"): frozenset({ADMIN, FINANCE}),
    ("finance", "payment_cancel"): frozenset({ADMIN}),
    ("finance", "cheque_action"): frozenset({ADMIN}),
    ("finance", "family"): frozenset({ADMIN, FINANCE}),
    ("finance", "reminders"): frozenset({ADMIN, FINANCE}),
    ("finance", "reminder_queue"): frozenset({ADMIN, FINANCE}),
    ("finance", "reminder_template"): frozenset({ADMIN}),
    ("parents", "home"): frozenset({GUARDIAN}),
    ("parents", "fees"): frozenset({GUARDIAN}),
    ("parents", "receipt"): frozenset({GUARDIAN}),
    ("parents", "reports"): frozenset({GUARDIAN}),
    ("parents", "report"): frozenset({GUARDIAN}),
    ("parents", "password_change"): frozenset({GUARDIAN}),
    ("parents", "logout"): frozenset({GUARDIAN}),
    ("parents", "attendance"): frozenset({GUARDIAN}),
    ("parents", "attendance_student"): frozenset({GUARDIAN}),
}

PUBLIC = frozenset({("accounts", "login"), ("parents", "login")})
PASSWORD_CHANGE = frozenset({("accounts", "password_change"), ("accounts", "logout")})


def matrix_document():
    lines = [
        "# صلاحيات المسارات",
        "",
        "المسار غير المذكور مرفوض. الدخول المجهول يُعاد إلى صفحة الدخول إلا صفحة الدخول نفسها.",
        "",
        "| المسار | الشاشة | الأدوار |",
        "| --- | --- | --- |",
        "| `accounts:login` | تسجيل الدخول | عام |",
        "| `parents:login` | دخول ولي الأمر | عام |",
    ]
    labels = {
        "welcome": "اللوحة",
        "logout": "خروج",
        "password_change": "تغيير الرمز",
        "users": "المستخدمون",
        "user_reveal": "عرض الرمز",
        "staff_toggle": "إيقاف أو تفعيل",
        "user_reset": "إصدار رمز جديد",
        "user_unlock": "فك القفل",
        "section": "قسم قديم",
        "attendance": "الحضور",
        "attendance_absences": "غياب اليوم",
        "attendance_reports": "تقارير الحضور",
        "attendance_settings": "إعدادات الحضور",
        "activity": "نشاط الموظفين",
        "activity_user": "نشاط موظف",
        "end_session": "إنهاء الجلسة",
        "activity_disable": "إيقاف من شاشة النشاط",
        "list": "الطلاب",
        "create": "إضافة طالب",
        "sibling_prices": "أسعار الإخوة",
        "detail": "طالب",
        "update": "تعديل طالب",
        "archive": "أرشفة",
        "restore": "استعادة",
        "delete": "حذف طالب",
        "report": "الصحف",
        "years": "السنوات والصفوف",
        "settings": "الإعدادات",
        "profile": "بيانات المدرسة",
        "fees": "الرسوم",
        "fee_types": "أنواع الرسوم",
        "fee_items": "بنود الرسوم",
        "plans": "خطط الأقساط",
        "optional": "بند اختياري",
        "invoices": "الفواتير",
        "invoice": "فاتورة",
        "balances": "الأرصدة",
        "payments": "الدفعات",
        "payment_create": "تسجيل دفعة",
        "payment_preview": "معاينة التوزيع",
        "receipt": "إيصال",
        "payment_cancel": "إلغاء دفعة",
        "cheque_action": "حالة الصك",
        "family": "صفحة العائلة",
        "reminders": "التذكير",
        "reminder_queue": "طابور التذكير",
        "reminder_template": "قالب التذكير",
        "guardians": "أولياء الأمور",
        "guardian_reveal": "عرض رمز ولي الأمر",
        "guardian_reset": "إصدار رمز ولي الأمر",
        "guardian_toggle": "إيقاف أو تفعيل ولي الأمر",
    }
    parent_labels = {
        "home": "بوابة ولي الأمر",
        "fees": "رسوم العائلة",
        "receipt": "إيصال ولي الأمر",
        "reports": "كشوف ولي الأمر",
        "report": "كشف ولي الأمر",
        "password_change": "تغيير رمز ولي الأمر",
        "logout": "خروج ولي الأمر",
        "attendance": "حضور الأبناء",
        "attendance_student": "حضور ابن",
    }
    for (namespace, name), roles in sorted(MATRIX.items()):
        shown = "، ".join(sorted(roles))
        label = parent_labels[name] if namespace == "parents" else labels.get(name, name)
        lines.append(f"| `{namespace}:{name}` | {label} | {shown} |")
    lines.append("| `admin:` | لوحة Django | admin |")
    lines.append("")
    return "\n".join(lines)
