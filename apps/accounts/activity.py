"""عرض سجل العمليات بأسماء عربية، من غير حمولة السجل."""

from collections import defaultdict
from datetime import timedelta

from django.utils import timezone

from apps.academics.models import AcademicYear, AuditLog, SchoolClass

ROLE_LABELS = {
    "admin": "مدير",
    "finance": "موظف مالي",
    "registrar": "موظف تسجيل",
    "teacher": "معلم",
    "exams_coordinator": "منسق الامتحانات",
}

ACTION_LABELS = {
    "login_success": "دخل إلى المنظومة",
    "login_failure": "فشل الدخول",
    "login_locked": "أُقفل الدخول",
    "create_user": "أنشأ مستخدمًا",
    "staff_roles": "عدّل أدوار موظف",
    "create_guardian": "أنشأ ولي أمر",
    "disable_user": "أوقف حسابًا",
    "enable_user": "فعّل حسابًا",
    "reset_code": "أصدر رمز دخول",
    "unlock_user": "فك قفل الدخول",
    "change_code": "غيّر رمز الدخول",
    "end_session": "أنهى الجلسة",
    "session_timeout": "عدّل مهلة الجلسة",
    "code_settings": "عدّل إعدادات الرمز",
    "security_settings": "عدّل إعدادات الأمان",
    "backup_database": "نسخ قاعدة البيانات",
    "backup_failed": "فشل نسخ قاعدة البيانات",
    "archive_student": "أرشف طالب",
    "restore_student": "استعاد طالب",
    "delete_student": "حذف طالب",
    "enroll_siblings": "سجّل طلابًا",
    "fee_override": "عدّل سعر",
    "add_class": "أضاف صفًا",
    "edit_class": "عدّل صفًا",
    "set_class_fee": "عدّل سعر",
    "clear_class_fee": "أزال سعر صف",
    "add_year": "أضاف سنة",
    "add_rule": "أضاف قاعدة خصم",
    "edit_rule": "عدّل قاعدة خصم",
    "edit_setting": "عدّل إعدادًا",
    "record_payment": "سجّل دفعة",
    "cancel_payment": "ألغى دفعة",
    "cheque_status": "حدّث حالة صك",
    "payment_setting": "عدّل إعداد دفع",
    "create_invoice": "أنشأ فاتورة",
    "add_optional_fee": "أضاف بندًا اختياريًا",
    "reverse_invoice_line": "عكس بند فاتورة",
    "recalculate_invoice": "أعاد احتساب فاتورة",
    "save_fee_type": "حفظ نوع رسم",
    "save_fee_item": "حفظ بند رسم",
    "create_installment_plan": "أنشأ خطة أقساط",
    "add_plan_item": "أضاف قسطًا",
    "set_default_installment_plan": "حدد خطة الأقساط",
    "override_installment_plan": "غيّر خطة طالب",
    "reminder_template": "عدّل قالب التذكير",
    "whatsapp_reminder_opened": "فتح تذكير واتساب",
    "reminder_setting": "عدّل إعداد التذكير",
    "edit_school_profile": "عدّل بيانات المدرسة",
    "attendance_mark": "عدّل الحضور",
    "absence_notice": "علّم إبلاغ الغياب",
    "attendance_settings": "عدّل إعدادات الحضور",
    "record_expense": "سجّل مصروفًا",
    "approve_expense": "اعتمد مصروفًا",
    "cancel_expense": "ألغى مصروفًا",
    "save_expense_category": "حفظ تصنيف مصروف",
    "expense_threshold": "عدّل حد موافقة المصروف",
    "set_opening_balance": "سجّل رصيدًا افتتاحيًا",
    "treasury_adjustment": "سجّل تسوية صندوق",
    "treasury_transfer": "حوّل بين الصندوق والمصرف",
    "close_day": "أقفل الصندوق",
    "reopen_day": "أعاد فتح يوم",
    "overdue_attention": "عدّل حد تنبيه المتأخرات",
    "report_export_limit": "عدّل حد تصدير التقارير",
    "open_rollover": "فتح مسودة سنة",
    "copy_rollover": "نسخ إعدادات السنة",
    "save_promotion": "حفظ قرارات الترفيع",
    "confirm_rollover": "أكّد إغلاق السنة",
    "undo_rollover": "تراجع عن إغلاق السنة",
    "correct_enrollment": "صحّح قيد طالب",
    "save_class_sequence": "رتّب الصفوف",
    "student_reenrolled": "أعاد قيد طالب في سنة",
    "record_student_leave": "سجّل انسحاب أو نقل طالب",
    "arrears_policy": "عدّل سياسة المتأخرات",
    "add_holiday": "أضاف عطلة",
    "add_excuse_reason": "أضاف سبب عذر",
    "open_withdrawal": "فتح ملف انسحاب",
    "save_withdrawal": "عدّل ملف انسحاب",
    "save_settlement_adjustment": "عدّل مبلغ التسوية",
    "mark_settlement_ready": "جهّز التسوية",
    "approve_withdrawal": "وافق على الانسحاب",
    "complete_withdrawal": "أتم الانسحاب",
    "cancel_withdrawal": "ألغى الانسحاب",
    "reinstate_student": "أعاد قيد الطالب",
    "set_family_credit": "ضمّ الرصيد الدائن",
    "record_refund": "طلب سند صرف",
    "approve_refund": "اعتمد سند الصرف",
    "cancel_refund": "ألغى سند الصرف",
    "save_withdrawal_policy": "حفظ سياسة الانسحاب",
    "save_checklist": "حفظ قائمة التخليص",
    "save_program": "حفظ برنامج",
    "save_subject": "حفظ مادة",
    "save_scale": "حفظ سلم تقدير",
    "save_class_subject": "حفظ مادة الصف",
    "copy_grading_structure": "نسخ هيكل التقدير",
    "save_evaluation_item": "حفظ بند تقويم",
    "save_grading_terms": "حفظ الفصول والشهور",
    "close_grading_month": "أغلق شهر تقدير",
    "reopen_grading_month": "أعاد فتح شهر تقدير",
    "save_assignment": "حفظ توزيع معلم",
    "copy_assignment_draft": "نسخ توزيعات كمسودة",
    "confirm_assignment": "أكّد توزيعًا",
    "confirm_assignments": "أكّد كل التوزيعات",
    "reassign_teachers": "نقل توزيعات معلم",
    "save_homeroom": "حفظ معلم الفصل",
    "save_mark": "حفظ درجة",
    "edit_marks": "عدّل درجات",
    "submit_marks": "سلّم درجات",
    "return_marks": "أرجع درجات",
    "approve_marks": "اعتمد درجات",
    "unlock_marks": "فك اعتماد درجات",
    "save_evaluation": "حفظ بند تقويم",
    "submit_evaluations": "سلّم التقويم",
    "return_evaluations": "أرجع التقويم",
    "approve_evaluations": "اعتمد التقويم",
    "unlock_evaluations": "فك اعتماد التقويم",
    "save_mark_settings": "حفظ إعدادات الدرجات",
    "publish_sheets": "نشر الصحيفة",
    "reissue_sheets": "إعادة إصدار الصحيفة",
    "acknowledge_sheet": "اطلاع ولي الأمر",
    "notify_sheet": "إبلاغ الصحيفة",
    "save_report_template": "حفظ قالب الصحيفة",
}

LOGIN_ACTIONS = ("login_success", "login_failure", "login_locked")
PAGE_SIZE = 50
EXPORT_LIMIT = 5000
ONLINE_KEY = "staff_online_minutes"
HISTORY_KEY = "login_history_days"


def action_label(action):
    return ACTION_LABELS.get(action, "إجراء")


def device_summary(request):
    """ملخص قصير للمتصفح والجهاز. النص الخام لا يُحفظ."""
    if request is None:
        return ""
    agent = request.META.get("HTTP_USER_AGENT") or ""
    if "Edg/" in agent:
        browser = "Edge"
    elif "Chrome/" in agent:
        browser = "Chrome"
    elif "Firefox/" in agent:
        browser = "Firefox"
    elif "Safari/" in agent:
        browser = "Safari"
    else:
        browser = "متصفح"
    if "Windows" in agent:
        system = "Windows"
    elif "Android" in agent:
        system = "Android"
    elif "iPhone" in agent or "iPad" in agent:
        system = "iOS"
    elif "Mac OS" in agent:
        system = "Mac"
    elif "Linux" in agent:
        system = "Linux"
    else:
        system = ""
    return f"{browser} على {system}" if system else browser


def _setting_int(key, default, low, high):
    from apps.academics.models import SchoolSetting

    row = SchoolSetting.objects.filter(key=key).first()
    try:
        value = int(row.value) if row is not None else default
    except (TypeError, ValueError):
        value = default
    return min(max(value, low), high)


def online_minutes():
    return _setting_int(ONLINE_KEY, 5, 1, 120)


def login_history_days():
    return _setting_int(HISTORY_KEY, 90, 7, 3650)


def purge_login_history():
    """يحذف دخولًا قديمًا فقط. سجلات الدرجات تبقى."""
    cutoff = timezone.now() - timedelta(days=login_history_days())
    AuditLog.objects.filter(action__in=LOGIN_ACTIONS, created_at__lt=cutoff).delete()


def _names(model, ids, label):
    if not ids:
        return {}
    found = {}
    for row in model.objects.filter(pk__in=ids):
        found[row.pk] = label(row)
    return found


def _payment_name(row):
    try:
        return row.receipt.number
    except Exception:
        return "دفعة"


def object_names(rows):
    """اسم الشيء من السجل الحي. حمولة التدقيق لا تُعرض."""
    grouped = defaultdict(set)
    for row in rows:
        if str(row.row_id).isdigit():
            grouped[row.table_name].add(int(row.row_id))
    names = {}
    from apps.accounts.models import User
    from apps.finance.models import FeeItem, FeeType, InstallmentPlan, Invoice, Payment
    from apps.students.models import Family, Student

    pairs = {
        "students": _names(Student, grouped["students"], lambda row: row.full_name),
        "families": _names(Family, grouped["families"], lambda row: row.family_name),
        "classes": _names(SchoolClass, grouped["classes"], lambda row: row.name),
        "academic_years": _names(AcademicYear, grouped["academic_years"], lambda row: row.name),
        "accounts_user": _names(
            User,
            grouped["accounts_user"],
            lambda row: row.get_full_name() or row.email,
        ),
        "fee_types": _names(FeeType, grouped["fee_types"], lambda row: row.name),
        "fee_items": _names(FeeItem, grouped["fee_items"], lambda row: row.name),
        "installment_plans": _names(InstallmentPlan, grouped["installment_plans"], lambda row: row.name),
        "invoices": _names(
            Invoice,
            grouped["invoices"],
            lambda row: row.student.full_name if row.student_id else "فاتورة",
        ),
        "payments": _names(
            Payment,
            grouped["payments"],
            _payment_name,
        ),
    }
    for table, mapping in pairs.items():
        for pk, label in mapping.items():
            names[(table, str(pk))] = label
    return names


def present(row, names):
    label = names.get((row.table_name, str(row.row_id)))
    if not label:
        label = {
            "school_settings": "إعداد",
            "class_fees": "سعر صف",
            "student_fees": "سعر طالب",
            "reminder_templates": "قالب التذكير",
            "sibling_discount_rules": "قاعدة خصم",
            "login_lock": "قفل دخول",
            "school_profile": "بيانات المدرسة",
        }.get(row.table_name, "سجل")
    return {
        "when": row.created_at,
        "user": row.actor.get_full_name() or row.actor.email if row.actor_id else "—",
        "role": ROLE_LABELS.get(row.actor_role, row.actor_role or "—"),
        "action": action_label(row.action),
        "action_code": row.action,
        "obj": label,
        "ip": row.ip_address or "",
        "device": (row.new_value or {}).get("device", "") if isinstance(row.new_value, dict) else "",
        "ok": row.action == "login_success",
    }
