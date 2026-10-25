"""إنشاء قاعدة تجربة منفصلة وملؤها ببيانات عرض. لا يكتب أبدًا في قاعدة المدرسة."""

import os
import subprocess
import sys
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, transaction
from django.utils import timezone
from psycopg import sql

from apps.accounts.security import generate_access_code, require_code_change


def demo_database_name():
    return getattr(settings, "DEMO_DATABASE_NAME", "sunflower_demo")


def require_development():
    if not settings.DEBUG:
        raise CommandError("هذا الأمر للتطوير فقط، ولا يعمل مع إعدادات الإنتاج.")
    if "development" not in os.environ.get("DJANGO_SETTINGS_MODULE", "config.settings.development"):
        raise CommandError("شغّل الأمر بإعدادات التطوير: config.settings.development.")


def require_demo_database():
    """يرفض الكتابة إذا كانت القاعدة المتصلة ليست قاعدة التجربة المعروفة."""
    name = settings.DATABASES["default"]["NAME"]
    expected = demo_database_name()
    if name != expected or not str(name).endswith("_demo"):
        raise CommandError(
            f"رفض الكتابة: القاعدة المتصلة هي «{name}». "
            f"البيانات التجريبية تُكتب فقط في «{expected}»."
        )


def _maintenance_connection():
    """اتصال لإنشاء القاعدة أو حذفها. لا يُستخدم لأي إدخال بيانات."""
    conf = settings.DATABASES["default"]
    import psycopg

    last_error = None
    for dbname in ("postgres", conf["NAME"]):
        try:
            return psycopg.connect(
                dbname=dbname,
                user=conf["USER"],
                password=conf["PASSWORD"],
                host=conf["HOST"],
                port=conf["PORT"],
                autocommit=True,
            )
        except Exception as exc:
            last_error = exc
    raise CommandError(f"تعذّر الاتصال لإنشاء قاعدة التجربة: {last_error}")


def _database_exists(conn, name):
    with conn.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,))
        return cursor.fetchone() is not None


def ensure_demo_database():
    require_development()
    name = demo_database_name()
    if name == settings.DATABASES["default"]["NAME"]:
        raise CommandError("اسم قاعدة التجربة يطابق القاعدة المتصلة. توقف.")
    if not name.endswith("_demo"):
        raise CommandError("اسم قاعدة التجربة يجب أن ينتهي بـ _demo.")
    with _maintenance_connection() as conn:
        if _database_exists(conn, name):
            return
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))


def recreate_demo_database():
    """يحذف قاعدة التجربة فقط ثم ينشئها فارغة. قاعدة المدرسة لا تُذكر في أمر الحذف."""
    require_development()
    name = demo_database_name()
    school = settings.DATABASES["default"]["NAME"]
    if name == school or not name.endswith("_demo"):
        raise CommandError("رفض حذف القاعدة: الاسم ليس قاعدة تجربة منفصلة.")
    with _maintenance_connection() as conn:
        if _database_exists(conn, name):
            conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                (name,),
            )
            conn.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))


def spawn_against_demo(command_name):
    """يشغّل الأمر من جديد وقد اتصل بقاعدة التجربة، لا بقاعدة المدرسة."""
    env = os.environ.copy()
    env["SUNFLOWER_USE_DEMO"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    completed = subprocess.run(
        [sys.executable, str(settings.BASE_DIR / "manage.py"), command_name, "--apply"],
        cwd=str(settings.BASE_DIR),
        env=env,
        check=False,
    )
    if completed.returncode != 0:
        raise CommandError(f"توقف {command_name} أثناء العمل على قاعدة التجربة.")


def school_counts():
    from apps.finance.models import Payment
    from apps.students.models import Family, Student

    return {
        "families": Family.objects.count(),
        "students": Student.objects.count(),
        "payments": Payment.objects.count(),
    }


def report_school_unchanged(before):
    after = school_counts()
    same = before == after
    text = (
        f"قاعدة المدرسة «{settings.DATABASES['default']['NAME']}» بقيت كما هي: "
        f"عائلات {after['families']}، طلاب {after['students']}، دفعات {after['payments']}."
    )
    if not same:
        raise CommandError("تغيّرت قاعدة المدرسة أثناء أمر التجربة. توقف وافحص الأمر.")
    return text


def migrate_demo():
    require_demo_database()
    call_command("migrate", interactive=False, verbosity=1)


def _as_admin():
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.user_role', %s, false)", ["admin"])


def load_demo_data():
    """يملأ القاعدة المتصلة، بعد التأكد أنها قاعدة التجربة."""
    require_development()
    require_demo_database()
    from apps.students.models import Family

    if Family.objects.exists():
        raise CommandError("قاعدة التجربة فيها بيانات. شغّل reset_demo ثم seed_demo.")
    _as_admin()
    with transaction.atomic():
        _as_admin()
        summary = _build()
    return summary


def _build():
    from apps.academics.models import AcademicYear, ClassFee, SchoolClass, SchoolSetting
    from apps.accounts.models import User
    from apps.finance.balances import family_balance
    from apps.finance.billing import CURRENT_YEAR_KEY, DEFAULT_PLAN_KEY, generate_invoices
    from apps.finance.models import FeeItem, FeeType, InstallmentPlan, InstallmentPlanItem, Receipt
    from apps.finance.payments import record_payment
    from apps.students.models import Family, Student

    today = timezone.localdate()
    start = today.year if today.month >= 9 else today.year - 1
    year = AcademicYear.objects.create(name=f"{start}-{start + 1}", start_year=start)
    past = today - timedelta(days=45)
    upcoming = today + timedelta(days=60)
    later = today + timedelta(days=150)

    tuition, _created = FeeType.objects.get_or_create(
        legacy_tuition=True,
        defaults={
            "name": "رسوم التعليم",
            "pricing_mode": FeeType.Mode.PER_CLASS,
            "is_optional": False,
            "applies_sibling_discount": True,
            "follows_installment_plan": True,
            "is_active": True,
        },
    )
    registration, _created = FeeType.objects.get_or_create(
        name="رسوم التسجيل",
        defaults={
            "pricing_mode": FeeType.Mode.FLAT,
            "is_optional": False,
            "applies_sibling_discount": False,
            "follows_installment_plan": False,
            "is_active": True,
            "legacy_tuition": False,
        },
    )
    FeeItem.objects.create(
        academic_year=year,
        fee_type=registration,
        name="رسوم التسجيل",
        amount=Decimal("50.000"),
        due_date=past,
        is_active=True,
    )
    for school_class in SchoolClass.objects.filter(is_active=True).order_by("sort_order", "id"):
        amount = Decimal(700 + (school_class.sort_order * 25)).quantize(Decimal("0.001"))
        ClassFee.objects.create(school_class=school_class, academic_year=year, tuition_amount=amount)
        FeeItem.objects.create(
            academic_year=year,
            fee_type=tuition,
            name=f"رسوم التعليم — {school_class.name}",
            amount=amount,
            school_class=school_class,
            is_active=True,
        )

    plan = InstallmentPlan.objects.create(name="ثلاثة أقساط", is_active=True)
    InstallmentPlanItem.objects.create(plan=plan, sequence=1, due_date=past, percentage=Decimal("40.000"))
    InstallmentPlanItem.objects.create(plan=plan, sequence=2, due_date=upcoming, percentage=Decimal("30.000"))
    InstallmentPlanItem.objects.create(plan=plan, sequence=3, due_date=later, percentage=Decimal("30.000"))
    SchoolSetting.objects.update_or_create(key=CURRENT_YEAR_KEY, defaults={"value": str(year.pk)})
    SchoolSetting.objects.update_or_create(key=DEFAULT_PLAN_KEY, defaults={"value": str(plan.pk)})
    SchoolSetting.objects.update_or_create(key="count_cheques_only_when_cleared", defaults={"value": "1"})

    admin_code = generate_access_code()
    finance_code = generate_access_code()
    change = require_code_change()
    admin = User.objects.create_superuser(
        username="demo@example.com",
        email="demo@example.com",
        password=admin_code,
        role=User.Role.ADMIN,
        first_name="مدير",
        last_name="التجربة",
        phone="0911000091",
        must_change_password=change,
    )
    finance = User.objects.create_user(
        "demo-finance@example.com",
        "demo-finance@example.com",
        finance_code,
        role=User.Role.FINANCE,
        first_name="حسابات",
        last_name="التجربة",
        phone="0911000092",
        must_change_password=change,
    )

    classes = {row.legacy_code: row for row in SchoolClass.objects.all()}
    families = {
        "siblings": _family("سالم", "التجريب", "0911000001", "218911000001", "siblings@demo.example"),
        "overdue": _family("عمر", "المتأخر", "0911000002", "", "overdue@demo.example"),
        "cheque": _family("فرج", "الصك", "0911000003", "218911000003", "cheque@demo.example"),
        "transfer": _family("كريم", "الإيصال", "0911000004", "", "transfer@demo.example"),
    }
    siblings = [
        _student("يوسف", families["siblings"], classes["nursery"], "2019-04-01", "D-1", year),
        _student("سارة", families["siblings"], classes["g1"], "2017-09-12", "D-2", year),
    ]
    overdue_student = _student("ليلى", families["overdue"], classes["kg1"], "2018-02-03", "D-3", year)
    cheque_student = _student("خالد", families["cheque"], classes["g2"], "2016-11-20", "D-4", year)
    transfer_student = _student("هدى", families["transfer"], classes["nursery"], "2019-06-15", "D-5", year)
    for group in (siblings, [overdue_student], [cheque_student], [transfer_student]):
        problem = generate_invoices(group, year, plan, "", None)
        if problem:
            raise CommandError(problem)

    record_payment(
        finance, families["siblings"], year, Decimal("200.000"), "cash", today, {"notes": "بيانات تجريبية"}, None
    )
    record_payment(
        finance,
        families["transfer"],
        year,
        Decimal("80.000"),
        "bank_transfer",
        today,
        {"reference_number": "DEMO-TR-1", "sender_name": "مصرف التجربة", "notes": "بيانات تجريبية"},
        None,
    )
    record_payment(
        finance,
        families["cheque"],
        year,
        Decimal("100.000"),
        "cheque",
        today,
        {
            "cheque_number": "DEMO-100",
            "cheque_bank": "مصرف التجربة",
            "cheque_date": today,
            "notes": "صك تجريبي بانتظار التحصيل",
        },
        None,
    )

    overdue = family_balance(families["overdue"])
    cheque = family_balance(families["cheque"])
    return {
        "year": year.name,
        "families": Family.objects.count(),
        "students": Student.objects.count(),
        "payments": 3,
        "receipts": Receipt.objects.count(),
        "overdue_name": "عمر المتأخر",
        "overdue_amount": overdue.overdue_amount,
        "cheque_name": "فرج الصك",
        "pending": cheque.pending_cheques,
        "admin": admin.email,
        "finance": finance.email,
        "admin_password": admin_code,
        "finance_password": finance_code,
    }


def _family(father, family_name, phone, whatsapp, email):
    from apps.students.models import Family

    return Family.objects.create(
        father_name=father,
        grandfather_name="علي",
        family_name=family_name,
        mother_name="فاطمة",
        father_phone=phone,
        mother_phone="",
        whatsapp_number=whatsapp,
        address="طرابلس — بيانات تجريبية",
        parent_email=email,
    )


def _student(given, family, school_class, birth, seat, year):
    from datetime import date

    from apps.students.models import Student

    return Student.objects.create(
        given_name=given,
        father_name=family.father_name,
        grandfather_name=family.grandfather_name,
        family_name=family.family_name,
        mother_name=family.mother_name,
        father_phone=family.father_phone,
        mother_phone="",
        second_phone=family.father_phone,
        grade=school_class.legacy_code or "",
        school_class=school_class,
        family=family,
        registration_year=year.start_year,
        nationality="ليبية",
        national_id="",
        address=family.address,
        gender=Student.Gender.MALE if given in ("يوسف", "خالد") else Student.Gender.FEMALE,
        birth_date=date.fromisoformat(birth),
        seat_number=seat,
        status=Student.Status.ACTIVE,
        annual_fee=Decimal("0.000"),
        has_health_note=False,
        health_details="",
    )
