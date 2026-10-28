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
    from apps.academics.models import (
        AcademicYear,
        ClassFee,
        ClassSection,
        ClassSubject,
        EvaluationItem,
        EvaluationMark,
        EvaluationSet,
        ExcuseReason,
        GradingMonth,
        HomeroomTeacher,
        Mark,
        MarkReminderTemplate,
        MarkSet,
        Program,
        RatingLabel,
        SchoolClass,
        SchoolSetting,
        Subject,
        TeacherAssignment,
    )
    from apps.academics.official import BEHAVIOR_TITLE, MINISTRY_TITLE, prepare_official
    from apps.accounts.models import GuardianProfile, User
    from apps.finance.balances import family_balance
    from apps.finance.billing import CURRENT_YEAR_KEY, DEFAULT_PLAN_KEY, generate_invoices
    from apps.finance.models import (
        FeeItem,
        FeeType,
        InstallmentPlan,
        InstallmentPlanItem,
        Payment,
        Receipt,
    )
    from apps.finance.payments import record_payment
    from apps.students.attendance import is_school_day
    from apps.students.models import AttendanceMark, Family, Student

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
    SchoolSetting.objects.update_or_create(key="count_cheques_only_when_cleared", defaults={"value": "0"})
    for key, value in (
        ("grading_mark_step", "0.5"),
        ("grading_absent_counts_as_zero", "1"),
        ("grading_late_window_days", "3"),
        ("grading_allow_missing_marks", "1"),
        ("grading_decimal_places", "2"),
        ("grading_rounding_mode", "half_up"),
    ):
        SchoolSetting.objects.update_or_create(key=key, defaults={"value": value})
    MarkReminderTemplate.objects.get_or_create(
        body="المعلم {teacher_name}، لم تُسلّم درجات {section_name} في مادة {subject_name} لشهر {month_name}."
    )

    change = require_code_change()
    admin_code = generate_access_code()
    finance_code = generate_access_code()
    registrar_code = generate_access_code()
    teacher_code = generate_access_code()
    teacher_two_code = generate_access_code()
    guardian_code = generate_access_code()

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
    registrar = User.objects.create_user(
        "demo-registrar@example.com",
        "demo-registrar@example.com",
        registrar_code,
        role=User.Role.REGISTRAR,
        first_name="تسجيل",
        last_name="التجربة",
        phone="0911000093",
        must_change_password=change,
    )
    teacher_one = User.objects.create_user(
        "demo-teacher@example.com",
        "demo-teacher@example.com",
        teacher_code,
        role=User.Role.TEACHER,
        first_name="منى",
        last_name="التجربة",
        phone="0911000094",
        must_change_password=change,
    )
    teacher_two = User.objects.create_user(
        "demo-teacher2@example.com",
        "demo-teacher2@example.com",
        teacher_two_code,
        role=User.Role.TEACHER,
        first_name="مراد",
        last_name="التجربة",
        phone="0911000095",
        must_change_password=change,
    )
    guardian = User.objects.create_user(
        "demo-parent",
        "demo-parent@example.com",
        guardian_code,
        role=User.Role.GUARDIAN,
        first_name="سالم",
        last_name="التجريب",
        must_change_password=change,
    )

    classes = {row.legacy_code: row for row in SchoolClass.objects.all()}
    families = {
        "siblings": _family("سالم", "التجريب", "0911000001", "218911000001", "siblings@demo.example"),
        "two": _family("عبدالله", "الأخوين", "0911000002", "218911000002", "two@demo.example"),
        "three": _family("منصور", "الثلاثي", "0911000003", "218911000003", "three@demo.example"),
        "overdue": _family("عمر", "المتأخر", "0911000004", "", "overdue@demo.example"),
        "cheque": _family("فرج", "الصك", "0911000005", "218911000005", "cheque@demo.example"),
        "transfer": _family("كريم", "الإيصال", "0911000006", "", "transfer@demo.example"),
        "flower": _family("نبيل", "الزهرة", "0911000007", "218911000007", "flower@demo.example"),
        "moon": _family("مروان", "القمر", "0911000008", "", "moon@demo.example"),
        "sun": _family("أنور", "الشمس", "0911000009", "218911000009", "sun@demo.example"),
        "star": _family("رامي", "النجمة", "0911000010", "", "star@demo.example"),
        "sea": _family("فؤاد", "البحر", "0911000011", "218911000011", "sea@demo.example"),
        "rose": _family("حاتم", "الوردة", "0911000012", "", "rose@demo.example"),
        "cloud": _family("طلال", "السحاب", "0911000013", "218911000013", "cloud@demo.example"),
        "river": _family("عادل", "النهر", "0911000014", "", "river@demo.example"),
    }
    GuardianProfile.objects.create(
        user=guardian,
        family=families["siblings"],
        full_name="سالم التجريب",
        relation=GuardianProfile.Relation.FATHER,
    )

    # أربع عائلات فيها أكثر من طالب، لفحص خصم الإخوة عمليًا: (٤، ٢، ٣) إخوة.
    plan_rows = (
        ("يوسف", "siblings", "nursery", "2019-04-01", "D-1", Student.Gender.MALE),
        ("سارة", "siblings", "kg2", "2018-09-12", "D-2", Student.Gender.FEMALE),
        ("محمد", "siblings", "g2", "2016-03-05", "D-3", Student.Gender.MALE),
        ("ريم", "siblings", "g4", "2015-07-21", "D-4", Student.Gender.FEMALE),
        ("هيثم", "two", "g1", "2017-05-10", "D-11", Student.Gender.MALE),
        ("مروان", "two", "g3", "2015-05-10", "D-12", Student.Gender.MALE),
        ("أنس", "three", "kg1", "2018-11-02", "D-13", Student.Gender.MALE),
        ("لمى", "three", "g3", "2016-09-19", "D-14", Student.Gender.FEMALE),
        ("جود", "three", "g5", "2014-02-27", "D-15", Student.Gender.FEMALE),
        ("ليلى", "overdue", "g1", "2017-02-03", "D-5", Student.Gender.FEMALE),
        ("خالد", "cheque", "g2", "2016-11-20", "D-6", Student.Gender.MALE),
        ("هدى", "transfer", "g1", "2017-06-15", "D-7", Student.Gender.FEMALE),
        ("عمر", "flower", "g1", "2017-01-09", "D-8", Student.Gender.MALE),
        ("نور", "moon", "kg2", "2018-05-14", "D-9", Student.Gender.FEMALE),
        ("آدم", "sun", "g4", "2015-10-02", "D-10", Student.Gender.MALE),
        ("لينا", "star", "g3", "2015-12-01", "D-16", Student.Gender.FEMALE),
        ("ياسين", "sea", "g6", "2013-08-08", "D-17", Student.Gender.MALE),
        ("رغد", "rose", "kg1", "2018-03-22", "D-18", Student.Gender.FEMALE),
        ("زياد", "cloud", "g5", "2014-06-30", "D-19", Student.Gender.MALE),
        ("تالا", "river", "pre_kg", "2019-01-17", "D-20", Student.Gender.FEMALE),
    )
    students = [
        _student(given, families[key], classes[code], birth, seat, year, gender)
        for given, key, code, birth, seat, gender in plan_rows
    ]
    for family in families.values():
        group = [row for row in students if row.family_id == family.pk]
        if not group:
            continue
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
    record_payment(
        finance, families["flower"], year, Decimal("150.000"), "cash", today, {"notes": "بيانات تجريبية"}, None
    )
    record_payment(
        finance, families["three"], year, Decimal("300.000"), "cash", today, {"notes": "دفعة جزئية تجريبية"}, None
    )

    used_codes = []
    for _given, key, code, _birth, _seat, _gender in plan_rows:
        if code not in used_codes:
            used_codes.append(code)
    for code in used_codes:
        prepare_official(year, classes[code])

    ministry = Program.objects.filter(title=MINISTRY_TITLE).order_by("id").first()
    sections = {
        row.school_class.legacy_code: row
        for row in ClassSection.objects.filter(year=year).select_related("school_class")
    }
    for code in used_codes:
        section = sections[code]
        homeroom = teacher_two if code == "g2" else teacher_one
        HomeroomTeacher.objects.create(academic_year=year, section=section, teacher=homeroom)
        for subject_row in ClassSubject.objects.filter(
            academic_year=year, school_class=section.school_class, program=ministry
        ):
            TeacherAssignment.objects.create(
                academic_year=year,
                school_class=section.school_class,
                section=section,
                subject=subject_row.subject,
                program=ministry,
                teacher=homeroom,
                status=TeacherAssignment.Status.ACTIVE,
            )

    months = list(GradingMonth.objects.filter(academic_year=year).order_by("start_date", "id"))
    first_month = months[0] if months else None
    labels = list(RatingLabel.objects.filter(scale__name=BEHAVIOR_TITLE).order_by("position", "id"))
    if first_month is not None:
        for index, student in enumerate(students):
            subject_rows = list(
                ClassSubject.objects.filter(
                    academic_year=year,
                    school_class=student.school_class,
                    program=ministry,
                    subject__grading_type=Subject.GradingType.NUMERIC,
                    final_grade__isnull=False,
                ).order_by("position", "id")
            )
            for subject_index, subject_row in enumerate(subject_rows):
                units = int((subject_row.final_grade * Decimal("2")).to_integral_value())
                picked = max(1, int(units * (6 + (index + subject_index) % 5) / 10))
                value = (Decimal(picked) / Decimal("2")).quantize(Decimal("0.001"))
                Mark.objects.update_or_create(
                    student=student,
                    class_subject=subject_row,
                    month=first_month,
                    defaults={"state": Mark.State.ENTERED, "value": value, "rating_label": None, "note": ""},
                )
            items = list(
                EvaluationItem.objects.filter(academic_year=year, school_class=student.school_class)
                .exclude(source="absence")
                .order_by("position", "id")
            )
            for item_index, item in enumerate(items):
                if not labels:
                    break
                EvaluationMark.objects.update_or_create(
                    student=student,
                    item=item,
                    month=first_month,
                    defaults={"rating_label": labels[(index + item_index) % len(labels)], "note": ""},
                )
        for code in used_codes:
            section = sections[code]
            for subject_row in ClassSubject.objects.filter(
                academic_year=year, school_class=section.school_class, program=ministry
            ):
                MarkSet.objects.get_or_create(
                    section=section,
                    class_subject=subject_row,
                    month=first_month,
                    defaults={"status": MarkSet.Status.DRAFT, "version": 1},
                )
            if EvaluationItem.objects.filter(academic_year=year, school_class=section.school_class).exclude(
                source="absence"
            ).exists():
                EvaluationSet.objects.get_or_create(
                    section=section,
                    month=first_month,
                    defaults={"status": EvaluationSet.Status.DRAFT, "version": 1},
                )

    excuse, _created = ExcuseReason.objects.get_or_create(name="مرض")
    days = []
    cursor = today
    guard = 0
    while len(days) < 6 and guard < 40:
        if is_school_day(cursor):
            days.append(cursor)
        cursor -= timedelta(days=1)
        guard += 1
    days.reverse()
    for index, student in enumerate(students):
        for position, day in enumerate(days):
            status = AttendanceMark.Status.PRESENT
            note = ""
            reason = None
            if position == 1 and index % 4 == 0:
                status = AttendanceMark.Status.ABSENT
                note = "غياب بيانات تجريبية"
            elif position == 2 and index % 3 == 0:
                status = AttendanceMark.Status.LATE
            elif position == 3 and index % 5 == 0:
                status = AttendanceMark.Status.EXCUSED
                reason = excuse
            AttendanceMark.objects.update_or_create(
                student=student,
                day=day,
                defaults={"status": status, "note": note, "reason": reason, "recorded_by": registrar},
            )

    overdue = family_balance(families["overdue"])
    cheque = family_balance(families["cheque"])
    return {
        "year": year.name,
        "families": Family.objects.count(),
        "students": Student.objects.count(),
        "payments": Payment.objects.count(),
        "receipts": Receipt.objects.count(),
        "attendance": AttendanceMark.objects.count(),
        "marks": Mark.objects.count(),
        "assignments": TeacherAssignment.objects.count(),
        "overdue_name": "عمر المتأخر",
        "overdue_amount": overdue.overdue_amount,
        "cheque_name": "فرج الصك",
        "pending": cheque.pending_cheques,
        "accounts": (
            ("دخول المدير", admin.email, admin_code),
            ("دخول الحسابات", finance.email, finance_code),
            ("دخول التسجيل", registrar.email, registrar_code),
            ("دخول المعلم ١", teacher_one.email, teacher_code),
            ("دخول المعلم ٢", teacher_two.email, teacher_two_code),
            ("دخول ولي الأمر", guardian.email, guardian_code),
        ),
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


def _student(given, family, school_class, birth, seat, year, gender):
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
        gender=gender,
        birth_date=date.fromisoformat(birth),
        seat_number=seat,
        status=Student.Status.ACTIVE,
        annual_fee=Decimal("0.000"),
        has_health_note=False,
        health_details="",
    )
