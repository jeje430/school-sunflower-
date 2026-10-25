"""نقل الصفوف الحالية إلى الجدول مرة واحدة، وزرع قاعدة الإخوة، ثم قفل الكتابة على المدير."""

from django.db import migrations

# هذه الأسماء نسخة واحدة من الصفوف التي كانت محفوظة سابقًا، حتى لا تضيع.
# بعد الترحيل مصدر الأسماء هو جدول classes، والمدير يعدّلها من الإعدادات.
INITIAL_CLASSES = (
    ("nursery", "حضانة", 1),
    ("pre_kg", "pre-KG", 2),
    ("kg1", "KG1", 3),
    ("kg2", "KG2", 4),
    ("g1", "فصل أول", 5),
    ("g2", "فصل ثاني", 6),
    ("g3", "فصل ثالث", 7),
    ("g4", "فصل رابع", 8),
    ("g5", "فصل خامس", 9),
    ("g6", "فصل سادس", 10),
    ("g7", "فصل سابع", 11),
    ("g8", "فصل ثامن", 12),
    ("g9", "فصل تاسع", 13),
    ("s1", "أولى ثانوي", 14),
    ("s2", "ثانية ثانوي", 15),
    ("s3", "ثالثة ثانوي", 16),
)

SETTINGS_TABLES = (
    "academic_years",
    "classes",
    "class_fees",
    "sibling_discount_rules",
    "school_settings",
)


def seed(apps, schema_editor):
    SchoolClass = apps.get_model("academics", "SchoolClass")
    ClassFee = apps.get_model("academics", "ClassFee")
    GradeFee = apps.get_model("academics", "GradeFee")
    ClassSection = apps.get_model("academics", "ClassSection")
    Rule = apps.get_model("academics", "SiblingDiscountRule")
    Setting = apps.get_model("academics", "SchoolSetting")
    Student = apps.get_model("students", "Student")
    Family = apps.get_model("students", "Family")

    by_code = {}
    for code, name, order in INITIAL_CLASSES:
        row, _created = SchoolClass.objects.get_or_create(
            legacy_code=code,
            defaults={"name": name, "sort_order": order, "is_active": True},
        )
        by_code[code] = row

    for fee in GradeFee.objects.exclude(amount=None):
        school_class = by_code.get(fee.grade)
        if school_class is None:
            continue
        ClassFee.objects.get_or_create(
            school_class=school_class,
            academic_year_id=fee.year_id,
            defaults={"tuition_amount": fee.amount},
        )

    for section in ClassSection.objects.filter(school_class__isnull=True):
        school_class = by_code.get(section.grade)
        if school_class is None:
            continue
        section.school_class = school_class
        section.save(update_fields=["school_class"])

    for student in Student.objects.all():
        if student.school_class_id is None:
            school_class = by_code.get(student.grade)
            if school_class is not None:
                student.school_class = school_class
        if student.family_id is None:
            family = Family.objects.create(
                father_name=student.father_name,
                grandfather_name=student.grandfather_name,
                family_name=student.family_name,
                mother_name=student.mother_name or "",
                father_phone=student.father_phone,
                mother_phone=student.mother_phone or "",
                address=student.address,
                parent_email="",
            )
            student.family = family
        student.save()

    Rule.objects.get_or_create(
        rule_type="lowest_class_price",
        min_siblings=2,
        defaults={"value": None, "is_active": True, "priority": 0},
    )
    Setting.objects.get_or_create(key="min_siblings_on_form", defaults={"value": "2"})
    Setting.objects.get_or_create(key="max_siblings_on_form", defaults={"value": "8"})


def _policies(enable):
    statements = []
    for table in SETTINGS_TABLES:
        if enable:
            statements.append(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            statements.append(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
            statements.append(
                f"CREATE POLICY {table}_read ON {table} FOR SELECT USING (true)"
            )
            statements.append(
                f"CREATE POLICY {table}_insert ON {table} FOR INSERT "
                "WITH CHECK (current_setting('app.user_role', true) = 'admin')"
            )
            statements.append(
                f"CREATE POLICY {table}_update ON {table} FOR UPDATE "
                "USING (current_setting('app.user_role', true) = 'admin') "
                "WITH CHECK (current_setting('app.user_role', true) = 'admin')"
            )
            statements.append(
                f"CREATE POLICY {table}_delete ON {table} FOR DELETE "
                "USING (current_setting('app.user_role', true) = 'admin')"
            )
        else:
            for action in ("read", "insert", "update", "delete"):
                statements.append(f"DROP POLICY IF EXISTS {table}_{action} ON {table}")
            statements.append(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
            statements.append(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    return ";\n".join(statements) + ";"


class Migration(migrations.Migration):

    dependencies = [
        ("academics", "0003_auditlog_classfee_schoolclass_schoolsetting_and_more"),
        ("students", "0003_family_student_fee_due_date_student_has_health_note_and_more"),
    ]

    operations = [
        migrations.RunPython(seed, migrations.RunPython.noop),
        migrations.RunSQL(_policies(True), _policies(False)),
    ]
