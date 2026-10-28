"""قيد السنة ومؤشر الصف. تغيير أحدهما يغيّر الآخر في نفس العملية."""

from datetime import date, timedelta

from django.db import transaction
from django.utils import timezone

from apps.academics.audit import write_audit
from apps.academics.models import AcademicYear, ClassFee, ClassSection, ClassStep, Holiday, SchoolClass, SchoolSetting
from apps.finance.balances import ZERO, family_balance
from apps.finance.billing import CURRENT_YEAR_KEY, DEFAULT_PLAN_KEY, current_academic_year
from apps.finance.models import FeeItem, InstallmentPlan, InstallmentPlanItem

from .models import Enrollment, PromotionDecision, Student, YearRollover

CONFIRM_PHRASE = "أؤكد إغلاق السنة وفتح السنة الجديدة"
ARREARS_POLICY_KEY = "reenrollment_arrears_policy"
STANDARD_CODES = (
    "nursery",
    "pre_kg",
    "kg1",
    "kg2",
    "g1",
    "g2",
    "g3",
    "g4",
    "g5",
    "g6",
    "g7",
    "g8",
    "g9",
    "s1",
    "s2",
    "s3",
)
STUDENT_TO_ENROLLMENT = {
    Student.Status.ACTIVE: Enrollment.Status.ACTIVE,
    Student.Status.ARCHIVED: Enrollment.Status.LEFT,
    Student.Status.GRADUATED: Enrollment.Status.GRADUATED,
    Student.Status.WITHDRAWN: Enrollment.Status.WITHDRAWN,
    Student.Status.TRANSFERRED: Enrollment.Status.TRANSFERRED,
}
ENROLLMENT_TO_STUDENT = {
    Enrollment.Status.ACTIVE: Student.Status.ACTIVE,
    Enrollment.Status.LEFT: Student.Status.ARCHIVED,
    Enrollment.Status.GRADUATED: Student.Status.GRADUATED,
    Enrollment.Status.WITHDRAWN: Student.Status.WITHDRAWN,
    Enrollment.Status.TRANSFERRED: Student.Status.TRANSFERRED,
}


class RolloverError(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


def open_enrollment(student, year):
    if year is None:
        return None
    return (
        Enrollment.objects.filter(student=student, academic_year=year)
        .exclude(status=Enrollment.Status.REVERTED)
        .select_related("school_class", "section", "academic_year")
        .first()
    )


def current_enrollment(student):
    return open_enrollment(student, current_academic_year())


def year_covering(day):
    if day is None:
        return None
    return (
        AcademicYear.objects.filter(start_date__lte=day, end_date__gte=day)
        .order_by("-start_year", "-id")
        .first()
    )


def enrollment_on(student, day):
    year = year_covering(day)
    if year is None:
        return None
    return open_enrollment(student, year)


def section_label(student, day):
    row = enrollment_on(student, day)
    if row is None:
        row_section = student.section
        row_class = student.school_class
    else:
        row_section = row.section
        row_class = row.school_class
    if row_section is not None:
        return row_section.name
    if row_class is not None:
        return row_class.name
    return "—"


def billing_class(student, year):
    row = Enrollment.objects.filter(
        student=student,
        academic_year=year,
        status=Enrollment.Status.ACTIVE,
    ).select_related("school_class").first()
    if row is not None:
        return row.school_class
    return student.school_class


def active_for_discount(students, year):
    """إخوة السنة النشطون فقط. بلا أي قيد لهذه السنة تبقى المجموعة كما أُرسلت."""
    rows = list(
        Enrollment.objects.filter(academic_year=year, student__in=students).exclude(
            status=Enrollment.Status.REVERTED
        )
    )
    if not rows:
        return list(students)
    active_ids = {row.student_id for row in rows if row.status == Enrollment.Status.ACTIVE}
    return [student for student in students if student.pk in active_ids]


def apply_pointer(student, enrollment):
    """يجعل صف الطالب وشعبته وحالته صورة لقيد السنة الحالية."""
    student.school_class = enrollment.school_class
    student.section = enrollment.section
    mapped = ENROLLMENT_TO_STUDENT.get(enrollment.status)
    if mapped:
        student.status = mapped
    if enrollment.school_class_id and enrollment.school_class.legacy_code:
        student.grade = enrollment.school_class.legacy_code
    student._skip_enrollment_sync = True
    student.save()


def sync_enrollment_from_student(student):
    year = current_academic_year()
    if year is None:
        return None
    status = STUDENT_TO_ENROLLMENT.get(student.status, Enrollment.Status.ACTIVE)
    row = open_enrollment(student, year)
    if row is None:
        from apps.academics.profile import school_today

        return Enrollment.objects.create(
            student=student,
            academic_year=year,
            school_class=student.school_class,
            section=student.section,
            status=status,
            started_on=school_today(),
        )
    if (
        row.school_class_id == student.school_class_id
        and row.section_id == student.section_id
        and row.status == status
    ):
        return row
    row.school_class = student.school_class
    row.section = student.section
    row.status = status
    row.save(update_fields=["school_class", "section", "status"])
    return row


def pointer_mismatches():
    year = current_academic_year()
    rows = []
    students = Student.objects.select_related("school_class", "section")
    for student in students:
        enrollment = open_enrollment(student, year) if year is not None else None
        if enrollment is None:
            if student.school_class_id or student.section_id:
                rows.append(student)
            continue
        expected = ENROLLMENT_TO_STUDENT.get(enrollment.status)
        if (
            student.school_class_id != enrollment.school_class_id
            or student.section_id != enrollment.section_id
            or (expected and student.status != expected)
        ):
            rows.append(student)
    return rows


def backfill_enrollments():
    year = current_academic_year()
    if year is None:
        return 0
    created = 0
    for student in Student.objects.all():
        if open_enrollment(student, year) is not None:
            continue
        if not student.school_class_id and not student.section_id and student.status == Student.Status.ACTIVE:
            continue
        Enrollment.objects.create(
            student=student,
            academic_year=year,
            school_class=student.school_class,
            section=student.section,
            status=STUDENT_TO_ENROLLMENT.get(student.status, Enrollment.Status.ACTIVE),
        )
        created += 1
    return created


def arrears_policy():
    row = SchoolSetting.objects.filter(key=ARREARS_POLICY_KEY).first()
    if row is None or row.value not in ("warn", "block"):
        return "warn"
    return row.value


def save_arrears_policy(user, value, request):
    if value not in ("warn", "block"):
        raise RolloverError("سياسة المتأخرات: تنبيه أو منع.")
    old = SchoolSetting.objects.filter(key=ARREARS_POLICY_KEY).first()
    old_value = old.value if old else ""
    setting, _created = SchoolSetting.objects.update_or_create(
        key=ARREARS_POLICY_KEY,
        defaults={"value": value},
    )
    write_audit(
        user,
        "arrears_policy",
        "school_settings",
        setting.pk,
        old_value={"value": old_value},
        new_value={"value": value},
        request=request,
    )
    return value


def previous_year_balances(family, year):
    """متبقي كل سنة سابقة من تفصيل family_balance، لا من المتأخر فقط."""
    if family is None or year is None:
        return []
    rows = []
    for item in family_balance(family).by_year:
        if item.year is None or item.year_id == year.pk:
            continue
        if item.year.start_year >= year.start_year:
            continue
        rows.append(item)
    return rows


def family_blocks_reenroll(family, year):
    return any(item.remaining > ZERO for item in previous_year_balances(family, year))


def next_step(school_class):
    step = ClassStep.objects.filter(school_class=school_class).first()
    if step is None:
        return None, "missing"
    if step.is_final:
        return None, "final"
    nxt = ClassStep.objects.filter(position__gt=step.position).select_related("school_class").order_by("position").first()
    if nxt is None:
        return None, "missing"
    return nxt.school_class, "next"


def _rows_from_positions(classes, posted):
    rows = []
    seen = set()
    finals = 0
    for item in classes:
        raw = (posted.get(f"position-{item.pk}") or "").strip()
        if not raw.isdigit():
            raise RolloverError(f"ترتيب {item.name} رقم.")
        position = int(raw)
        if position in seen:
            raise RolloverError("ترتيب الصفوف لا يتكرر.")
        seen.add(position)
        is_final = posted.get(f"final-{item.pk}") == "1"
        if is_final:
            finals += 1
        rows.append((item, position, is_final))
    if finals > 1:
        raise RolloverError("صف تخرج واحد فقط.")
    return rows


def _rows_from_next(classes, posted):
    """يبني الترتيب من «الصف التالي» وصف تخرج واحد في آخر السلسلة."""
    by_id = {item.pk: item for item in classes}
    nxt = {}
    finals = []
    for item in classes:
        raw = (posted.get(f"next-{item.pk}") or "").strip()
        if raw == "final":
            finals.append(item)
            nxt[item.pk] = None
            continue
        if not raw.isdigit() or int(raw) not in by_id or int(raw) == item.pk:
            raise RolloverError(f"اختر الصف التالي لـ {item.name}.")
        nxt[item.pk] = int(raw)
    if len(finals) != 1:
        raise RolloverError("صف تخرج واحد فقط.")
    pointed = {target for target in nxt.values() if target}
    starts = [item for item in classes if item.pk not in pointed]
    if len(starts) != 1:
        raise RolloverError("التسلسل يجب أن يبدأ من صف واحد بلا تفرع.")
    order = []
    seen = set()
    current = starts[0].pk
    while current is not None:
        if current in seen:
            raise RolloverError("تسلسل الصفوف يدور على نفسه.")
        seen.add(current)
        order.append(by_id[current])
        current = nxt[current]
    if len(order) != len(classes):
        raise RolloverError("أكمل تسلسل كل الصفوف بلا تفرع.")
    if order[-1].pk != finals[0].pk:
        raise RolloverError("صف التخرج يكون آخر التسلسل.")
    return [(item, index, item.pk == finals[0].pk) for index, item in enumerate(order, start=1)]


def standard_class_order():
    """الحضانة حتى ثالثة ثانوي. آخر صف في السلسلة هو التخرج."""
    classes = list(SchoolClass.objects.filter(is_active=True))
    by_code = {item.legacy_code: item for item in classes if item.legacy_code}
    ordered = [by_code[code] for code in STANDARD_CODES if code in by_code]
    extras = [item for item in classes if item.legacy_code not in STANDARD_CODES]
    extras.sort(key=lambda item: (item.sort_order, item.pk))
    if ordered:
        return ordered[:-1] + extras + [ordered[-1]]
    return extras


def standard_preview():
    ordered = standard_class_order()
    rows = []
    for index, item in enumerate(ordered):
        last = index + 1 == len(ordered)
        rows.append({
            "name": item.name,
            "next_name": "" if last else ordered[index + 1].name,
            "is_final": last,
        })
    return rows


def ensure_standard_sequence(user, request):
    """يكتب التسلسل الثابت مرة واحدة إذا اختلف عن المحفوظ."""
    ordered = standard_class_order()
    if not ordered:
        return
    steps = {step.school_class_id: step for step in ClassStep.objects.all()}
    same = True
    for index, item in enumerate(ordered, start=1):
        step = steps.get(item.pk)
        if step is None or step.position != index or step.is_final != (index == len(ordered)):
            same = False
            break
    if same and len(steps) == len(ordered):
        return
    posted = {}
    for index, item in enumerate(ordered):
        posted[f"next-{item.pk}"] = "final" if index + 1 == len(ordered) else str(ordered[index + 1].pk)
    save_class_sequence(user, posted, request)


def progression_counts():
    promote = 0
    graduate = 0
    students = Student.objects.filter(status=Student.Status.ACTIVE).select_related("school_class")
    for student in students:
        if not student.school_class_id:
            continue
        _nxt, kind = next_step(student.school_class)
        if kind == "final":
            graduate += 1
        elif kind == "next":
            promote += 1
    return promote, graduate


def run_year_rollover(user, name, start_date, end_date, request):
    """ترفيع تلقائي ثم فتح السنة. المتأخرات تبقى على الرصيد ولا تُمسح."""
    ensure_standard_sequence(user, request)
    draft = open_draft()
    if draft is None:
        draft = open_rollover(user, name, start_date, end_date, request)
    copy_year_setup(user, draft, request)
    ensure_decisions(draft)
    for row in draft.decisions.select_related("student", "student__school_class", "target_class"):
        if not row.decision:
            raise RolloverError(f"حدّد قرار {row.student.full_name}.")
        if (
            row.decision in (PromotionDecision.Decision.PROMOTE, PromotionDecision.Decision.REPEAT)
            and row.target_class_id
            and not row.target_section_id
        ):
            section = ClassSection.objects.filter(
                year=draft.target_year,
                school_class_id=row.target_class_id,
            ).order_by("id").first()
            if section is not None:
                row.target_section = section
                row.save(update_fields=["target_section"])
    confirm_rollover(user, draft, CONFIRM_PHRASE, request)
    return draft


def reenroll_student(user, student, year, school_class, note, request):
    """قيد جديد في السنة المختارة. قيود السنوات السابقة تبقى كما هي."""
    if year is None or school_class is None or not school_class.is_active:
        raise RolloverError("اختر السنة والصف.")
    current = open_enrollment(student, year)
    if current is not None and current.status == Enrollment.Status.ACTIVE:
        raise RolloverError("الطالب مقيد في هذه السنة.")
    old_status = student.status
    from apps.academics.profile import school_today
    from apps.finance.billing import generate_invoices

    with transaction.atomic():
        if current is None:
            Enrollment.objects.create(
                student=student,
                academic_year=year,
                school_class=school_class,
                status=Enrollment.Status.ACTIVE,
                started_on=school_today(),
            )
        else:
            current.school_class = school_class
            current.section = None
            current.status = Enrollment.Status.ACTIVE
            current.ended_on = None
            current.save(update_fields=["school_class", "section", "status", "ended_on"])
        student.school_class = school_class
        student.status = Student.Status.ACTIVE
        if school_class.legacy_code:
            student.grade = school_class.legacy_code
        student._skip_enrollment_sync = True
        student.save()
        message = generate_invoices([student], year, None, note or "", request)
        if message:
            raise RolloverError(message)
    write_audit(
        user,
        "student_reenrolled",
        "students",
        student.pk,
        old_value={"status": old_status},
        new_value={
            "status": Student.Status.ACTIVE,
            "class": school_class.pk,
            "year": year.pk,
            "note": (note or "").strip(),
        },
        request=request,
    )


def save_class_sequence(user, posted, request):
    classes = list(SchoolClass.objects.filter(is_active=True).order_by("sort_order", "id"))
    if any(str(key).startswith("next-") for key in posted):
        rows = _rows_from_next(classes, posted)
    else:
        rows = _rows_from_positions(classes, posted)
    with transaction.atomic():
        for item, _position, _final in rows:
            ClassStep.objects.update_or_create(
                school_class=item,
                defaults={"position": 100000 + item.pk, "is_final": False},
            )
        for item, position, is_final in rows:
            ClassStep.objects.filter(school_class=item).update(position=position, is_final=is_final)
    write_audit(
        user,
        "save_class_sequence",
        "class_steps",
        0,
        new_value={"rows": [{"class": item.pk, "position": position, "final": is_final} for item, position, is_final in rows]},
        request=request,
    )


def open_draft():
    return YearRollover.objects.filter(status=YearRollover.Status.DRAFT).select_related("source_year", "target_year").first()


def latest_confirmed():
    return (
        YearRollover.objects.filter(status=YearRollover.Status.CONFIRMED)
        .select_related("source_year", "target_year")
        .order_by("-id")
        .first()
    )


@transaction.atomic
def open_rollover(user, name, start_date, end_date, request):
    if open_draft() is not None:
        raise RolloverError("هناك مسودة سنة مفتوحة.")
    source = current_academic_year()
    if source is None:
        raise RolloverError("حدّد السنة الحالية أولًا.")
    name = (name or "").strip()
    if not name or start_date is None or end_date is None or start_date > end_date:
        raise RolloverError("اسم السنة وبدايتها ونهايتها مطلوبة.")
    if AcademicYear.objects.filter(name=name).exists():
        raise RolloverError("اسم السنة مستخدم.")
    target = AcademicYear.objects.create(
        name=name,
        start_year=start_date.year,
        start_date=start_date,
        end_date=end_date,
    )
    rollover = YearRollover.objects.create(source_year=source, target_year=target, created_by=user)
    write_audit(
        user,
        "open_rollover",
        "year_rollovers",
        rollover.pk,
        new_value={"source": source.pk, "target": target.pk, "name": name},
        request=request,
    )
    return rollover


def _shift_date(value, years):
    if value is None:
        return None
    try:
        return value.replace(year=value.year + years)
    except ValueError:
        return value + timedelta(days=365 * years)


@transaction.atomic
def copy_year_setup(user, rollover, request):
    if rollover.status != YearRollover.Status.DRAFT:
        raise RolloverError("النسخ للمسودة فقط.")
    source = rollover.source_year
    target = rollover.target_year
    years = target.start_year - source.start_year
    if not rollover.fees_copied:
        for item in FeeItem.objects.filter(academic_year=source):
            FeeItem.objects.create(
                academic_year=target,
                fee_type=item.fee_type,
                name=item.name,
                amount=item.amount,
                due_date=_shift_date(item.due_date, years),
                school_class=item.school_class,
                is_active=item.is_active,
            )
        for fee in ClassFee.objects.filter(academic_year=source):
            ClassFee.objects.create(
                school_class=fee.school_class,
                academic_year=target,
                tuition_amount=fee.tuition_amount,
            )
        for section in ClassSection.objects.filter(year=source):
            ClassSection.objects.get_or_create(
                year=target,
                school_class=section.school_class,
                name=section.name,
                defaults={"capacity": section.capacity, "grade": section.grade},
            )
        plan = InstallmentPlan.objects.filter(is_active=True).order_by("id").first()
        from apps.finance.billing import default_plan

        plan = default_plan() or plan
        if plan is not None:
            copy = InstallmentPlan.objects.create(name=f"{plan.name} — {target.name}", is_active=True)
            for item in plan.items.order_by("sequence", "id"):
                InstallmentPlanItem.objects.create(
                    plan=copy,
                    sequence=item.sequence,
                    due_date=_shift_date(item.due_date, years) or target.start_date,
                    percentage=item.percentage,
                )
            rollover.copied_plan = copy
        rollover.fees_copied = True
    if not rollover.holidays_copied:
        span_start = source.start_date or date(source.start_year, 1, 1)
        span_end = source.end_date or date(source.start_year, 12, 31)
        for holiday in Holiday.objects.filter(start_date__lte=span_end, end_date__gte=span_start):
            Holiday.objects.create(
                name=holiday.name,
                start_date=_shift_date(holiday.start_date, years),
                end_date=_shift_date(holiday.end_date, years),
            )
        rollover.holidays_copied = True
    rollover.save(update_fields=["fees_copied", "holidays_copied", "copied_plan"])
    write_audit(
        user,
        "copy_rollover",
        "year_rollovers",
        rollover.pk,
        new_value={"target": target.pk, "plan": rollover.copied_plan_id},
        request=request,
    )


def ensure_decisions(rollover):
    existing = set(rollover.decisions.values_list("student_id", flat=True))
    students = Student.objects.filter(status=Student.Status.ACTIVE).select_related("school_class", "section", "family")
    for student in students:
        if student.pk in existing:
            continue
        target = None
        decision = ""
        if student.school_class_id:
            nxt, kind = next_step(student.school_class)
            if kind == "final":
                decision = PromotionDecision.Decision.GRADUATE
            elif kind == "next":
                decision = PromotionDecision.Decision.PROMOTE
                target = nxt
        section = None
        if target is not None and student.section_id:
            section = ClassSection.objects.filter(
                year=rollover.target_year,
                school_class=target,
                name=student.section.name,
            ).first()
        if decision == PromotionDecision.Decision.REPEAT:
            target = student.school_class
        PromotionDecision.objects.create(
            rollover=rollover,
            student=student,
            decision=decision,
            target_class=target,
            target_section=section,
        )


def save_decisions(user, rollover, posted, request):
    if rollover.status != YearRollover.Status.DRAFT:
        raise RolloverError("القرارات تُعدَّل قبل التأكيد فقط.")
    ensure_decisions(rollover)
    for row in rollover.decisions.select_related("student", "student__school_class", "student__section"):
        if f"decision-{row.pk}" not in posted and f"class-{row.pk}" not in posted:
            continue
        decision = (posted.get(f"decision-{row.pk}") or row.decision).strip()
        if decision and decision not in PromotionDecision.Decision.values:
            raise RolloverError("قرار غير معروف.")
        class_raw = (posted.get(f"class-{row.pk}") or "").strip()
        section_raw = (posted.get(f"section-{row.pk}") or "").strip()
        reason = (posted.get(f"reason-{row.pk}") or "").strip()
        target = SchoolClass.objects.filter(pk=class_raw).first() if class_raw.isdigit() else None
        section = ClassSection.objects.filter(pk=section_raw, year=rollover.target_year).first() if section_raw.isdigit() else None
        if decision == PromotionDecision.Decision.PROMOTE and target is None:
            nxt, kind = next_step(row.student.school_class) if row.student.school_class_id else (None, "missing")
            target = nxt
        if decision == PromotionDecision.Decision.REPEAT:
            target = row.student.school_class
        if section is not None and target is not None and section.school_class_id != target.id:
            raise RolloverError("الشعبة لا تتبع الصف المختار.")
        row.decision = decision
        row.target_class = target if decision in (
            PromotionDecision.Decision.PROMOTE,
            PromotionDecision.Decision.REPEAT,
        ) else row.student.school_class
        row.target_section = section if decision in (
            PromotionDecision.Decision.PROMOTE,
            PromotionDecision.Decision.REPEAT,
        ) else row.student.section
        if reason:
            row.override_reason = reason
        row.save()
    write_audit(
        user,
        "save_promotion",
        "year_rollovers",
        rollover.pk,
        new_value={"count": rollover.decisions.count()},
        request=request,
    )


def apply_bulk(user, rollover, posted, request):
    decision = (posted.get("bulk_decision") or "").strip()
    if decision not in PromotionDecision.Decision.values:
        raise RolloverError("اختر قرارًا جماعيًا.")
    class_id = (posted.get("bulk_class") or "").strip()
    section_id = (posted.get("bulk_section") or "").strip()
    rows = list(rollover.decisions.select_related("student", "student__school_class"))
    if class_id.isdigit():
        rows = [row for row in rows if row.student.school_class_id == int(class_id)]
    if section_id.isdigit():
        rows = [row for row in rows if row.student.section_id == int(section_id)]
    target = None
    if decision == PromotionDecision.Decision.PROMOTE and rows:
        target, _kind = next_step(rows[0].student.school_class)
    payload = {}
    for row in rows:
        chosen = target if decision == PromotionDecision.Decision.PROMOTE else row.student.school_class
        payload[f"decision-{row.pk}"] = decision
        payload[f"class-{row.pk}"] = str(chosen.pk) if chosen is not None else ""
        payload[f"section-{row.pk}"] = ""
    if payload:
        save_decisions(user, rollover, payload, request)


def decision_counts(rollover):
    counts = {key: 0 for key, _label in PromotionDecision.Decision.choices}
    counts[""] = 0
    for decision in rollover.decisions.values_list("decision", flat=True):
        counts[decision] = counts.get(decision, 0) + 1
    return counts


def _blocked_reason(row, year):
    if row.decision not in (PromotionDecision.Decision.PROMOTE, PromotionDecision.Decision.REPEAT):
        return ""
    if arrears_policy() != "block":
        return ""
    if not family_blocks_reenroll(row.student.family, year):
        return ""
    if not (row.override_reason or "").strip():
        return row.student.full_name
    return ""


def _ready_problems(rollover):
    problems = []
    decisions = list(rollover.decisions.select_related("student", "student__school_class", "student__family", "target_class"))
    active_ids = set(Student.objects.filter(status=Student.Status.ACTIVE).values_list("pk", flat=True))
    decided = {row.student_id for row in decisions}
    if active_ids - decided:
        problems.append("كل طالب نشط يحتاج قرارًا.")
    for row in decisions:
        if not row.decision:
            problems.append(f"حدّد قرار {row.student.full_name}.")
        if row.decision == PromotionDecision.Decision.PROMOTE and row.target_class_id is None:
            problems.append(f"ترفيع {row.student.full_name} يحتاج الصف التالي. أكمل ترتيب الصفوف.")
        if row.decision == PromotionDecision.Decision.REPEAT and row.target_class_id is None:
            problems.append(f"إعادة {row.student.full_name} تحتاج صفًا.")
        if row.decision == PromotionDecision.Decision.GRADUATE and not row.student.school_class_id:
            problems.append(f"تخريج {row.student.full_name} يحتاج صفًا، أو اختر لا يعود.")
        if (
            row.decision in (PromotionDecision.Decision.PROMOTE, PromotionDecision.Decision.REPEAT)
            and row.target_class_id
            and not row.target_section_id
            and ClassSection.objects.filter(year=rollover.target_year, school_class_id=row.target_class_id).exists()
        ):
            problems.append(f"شعبة {row.student.full_name} مطلوبة لأن الصف الجديد فيه شعب.")
        blocked = _blocked_reason(row, rollover.target_year)
        if blocked:
            problems.append(f"متبقي سنوات سابقة يمنع إعادة قيد {blocked} بلا سبب تجاوز.")
        if row.student.school_class_id:
            _nxt, kind = next_step(row.student.school_class)
            if kind == "missing" and row.decision == PromotionDecision.Decision.PROMOTE:
                problems.append(f"صف {row.student.school_class.name} بلا ترتيب.")
    return problems


@transaction.atomic
def confirm_rollover(user, rollover, phrase, request):
    if rollover.status != YearRollover.Status.DRAFT:
        raise RolloverError("هذه المسودة ليست مفتوحة.")
    if (phrase or "").strip() != CONFIRM_PHRASE:
        raise RolloverError("اكتب عبارة التأكيد كما هي.")
    ensure_decisions(rollover)
    problems = _ready_problems(rollover)
    if problems:
        raise RolloverError(problems[0])
    for row in rollover.decisions.select_related("student", "target_class", "target_section"):
        if row.decision in (PromotionDecision.Decision.PROMOTE, PromotionDecision.Decision.REPEAT):
            status = Enrollment.Status.ACTIVE
            school_class = row.target_class
            section = row.target_section
        elif row.decision == PromotionDecision.Decision.GRADUATE:
            status = Enrollment.Status.GRADUATED
            school_class = row.student.school_class
            section = row.student.section
        else:
            status = Enrollment.Status.LEFT
            school_class = row.student.school_class
            section = row.student.section
        Enrollment.objects.create(
            student=row.student,
            academic_year=rollover.target_year,
            school_class=school_class,
            section=section,
            status=status,
        )
    setting, _created = SchoolSetting.objects.update_or_create(
        key=CURRENT_YEAR_KEY,
        defaults={"value": str(rollover.target_year_id)},
    )
    if rollover.copied_plan_id:
        SchoolSetting.objects.update_or_create(
            key=DEFAULT_PLAN_KEY,
            defaults={"value": str(rollover.copied_plan_id)},
        )
    for enrollment in Enrollment.objects.filter(academic_year=rollover.target_year).exclude(
        status=Enrollment.Status.REVERTED
    ).select_related("student", "school_class"):
        apply_pointer(enrollment.student, enrollment)
    rollover.status = YearRollover.Status.CONFIRMED
    rollover.confirmed_at = timezone.now()
    rollover.save(update_fields=["status", "confirmed_at"])
    write_audit(
        user,
        "confirm_rollover",
        "year_rollovers",
        rollover.pk,
        new_value={"target": rollover.target_year_id, "setting": setting.pk},
        request=request,
    )


def _new_year_has_records(rollover):
    from apps.finance.models import Invoice, Payment
    from apps.students.models import AttendanceMark

    year = rollover.target_year
    if Invoice.objects.filter(academic_year=year).exists():
        return True
    if Payment.objects.filter(academic_year=year).exists():
        return True
    if year.start_date and AttendanceMark.objects.filter(day__gte=year.start_date, day__lte=year.end_date or year.start_date).exists():
        return True
    return False


@transaction.atomic
def undo_rollover(user, rollover, request):
    if rollover.status != YearRollover.Status.CONFIRMED:
        raise RolloverError("التراجع لإغلاق مؤكد فقط.")
    if _new_year_has_records(rollover):
        raise RolloverError("لا تراجع: في السنة الجديدة فاتورة أو دفعة أو حضور.")
    Enrollment.objects.filter(academic_year=rollover.target_year).exclude(
        status=Enrollment.Status.REVERTED
    ).update(status=Enrollment.Status.REVERTED)
    SchoolSetting.objects.update_or_create(
        key=CURRENT_YEAR_KEY,
        defaults={"value": str(rollover.source_year_id)},
    )
    for enrollment in Enrollment.objects.filter(
        academic_year=rollover.source_year,
        student__in=rollover.decisions.values("student_id"),
    ).exclude(status=Enrollment.Status.REVERTED).select_related("student", "school_class"):
        apply_pointer(enrollment.student, enrollment)
    rollover.status = YearRollover.Status.UNDONE
    rollover.undone_at = timezone.now()
    rollover.save(update_fields=["status", "undone_at"])
    write_audit(
        user,
        "undo_rollover",
        "year_rollovers",
        rollover.pk,
        new_value={"source": rollover.source_year_id},
        request=request,
    )


@transaction.atomic
def correct_enrollment(user, enrollment, school_class, section, reason, request):
    if enrollment.status == Enrollment.Status.REVERTED:
        raise RolloverError("هذا القيد متراجَع.")
    if current_academic_year() is None or enrollment.academic_year_id != current_academic_year().pk:
        raise RolloverError("التصحيح لقيد السنة الحالية بعد التأكيد.")
    reason = (reason or "").strip()
    if not reason:
        raise RolloverError("تصحيح الصف يحتاج سببًا.")
    if school_class is None:
        raise RolloverError("اختر الصف.")
    if section is not None and (section.school_class_id != school_class.id or section.year_id != enrollment.academic_year_id):
        raise RolloverError("الشعبة لا تتبع صف هذه السنة.")
    before = {"class": enrollment.school_class_id, "section": enrollment.section_id}
    enrollment.school_class = school_class
    enrollment.section = section
    enrollment.save(update_fields=["school_class", "section"])
    apply_pointer(enrollment.student, enrollment)
    write_audit(
        user,
        "correct_enrollment",
        "enrollments",
        enrollment.pk,
        old_value=before,
        new_value={"class": school_class.pk, "section": section.pk if section else None, "reason": reason},
        request=request,
    )
    from apps.finance.models import Invoice

    invoice = Invoice.objects.filter(student=enrollment.student, academic_year=enrollment.academic_year).first()
    return invoice
