"""نشر الصحيفة الشهرية. الأرقام من student_month_summary وattendance_summary فقط."""

from datetime import datetime
from decimal import Decimal
from urllib.parse import quote, urlparse

from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from apps.academics.audit import write_audit
from apps.academics.marks import month_roster, round_for_display, section_ready, student_month_summary
from apps.academics.models import (
    AuditLog,
    ClassSection,
    ClassSubject,
    EvaluationItem,
    EvaluationMark,
    EvaluationSet,
    GradingMonth,
    IssuedReport,
    Mark,
    Program,
    ReportAcknowledgement,
    ReportNotice,
    ReportNoticeTemplate,
    ReportSnapshot,
    ReportTemplate,
    ReportView,
    SchoolSetting,
)
from apps.academics.profile import format_when, get_profile
from apps.accounts.models import User
from apps.students.attendance import attendance_summary
from apps.students.models import Enrollment
from apps.students.phones import normalize_phone

PORTAL_KEY = "report_portal_base_url"
CAP_KEY = "report_batch_row_cap"
BLOCKS = ("programs", "evaluation", "signoff")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class SheetError(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


def _shown(value):
    if value is None:
        return ""
    return format(value, "f")


def _mark_text(detail):
    state = detail.get("state") or ""
    if state == Mark.State.EXEMPT:
        return "معفى"
    if state == Mark.State.ABSENT:
        return "غائب"
    if detail.get("value") is None:
        return "—"
    shown = round_for_display(detail["value"])
    return _shown(detail["value"] if shown is None else shown)


def _grade_text(value):
    if value is None:
        return "—"
    shown = round_for_display(value)
    return _shown(value if shown is None else shown)


def load_template():
    return ReportTemplate.objects.order_by("id").first()


def template_payload(template):
    order = [part for part in (template.block_order or "").split(",") if part in BLOCKS]
    for part in BLOCKS:
        if part not in order:
            order.append(part)
    return {
        "header_lines": [line for line in template.header_lines.splitlines() if line.strip()],
        "title": template.title,
        "subject_heading": template.subject_heading,
        "final_heading": template.final_heading,
        "subject_heading_ltr": template.subject_heading_ltr,
        "final_heading_ltr": template.final_heading_ltr,
        "evaluation_title": template.evaluation_title,
        "show_evaluation": template.show_evaluation,
        "show_signoff": template.show_signoff,
        "signoff_admin": template.signoff_admin,
        "signoff_exams": template.signoff_exams,
        "signoff_homeroom": template.signoff_homeroom,
        "signoff_registrar": template.signoff_registrar,
        "signoff_parent": template.signoff_parent,
        "show_average": template.show_average,
        "show_rank": template.show_rank,
        "block_order": order,
        "version": template.version,
    }


def programs_for(school_class, year):
    ids = ClassSubject.objects.filter(school_class=school_class, academic_year=year).values_list("program_id", flat=True)
    return list(Program.objects.filter(pk__in=ids).order_by("position", "id"))


def _public_base(raw):
    parsed = urlparse((raw or "").strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or not host or host in LOCAL_HOSTS:
        return None
    return parsed.geturl().rstrip("/")


def portal_base():
    raw = (SchoolSetting.objects.filter(key=PORTAL_KEY).values_list("value", flat=True).first() or "").strip()
    return _public_base(raw)


def portal_problem():
    if portal_base() is None:
        return "عنوان بوابة ولي الأمر غير محفوظ أو يشير إلى هذا الجهاز."
    return ""


def batch_cap():
    raw = (SchoolSetting.objects.filter(key=CAP_KEY).values_list("value", flat=True).first() or "").strip()
    if not raw.isdigit() or int(raw) <= 0:
        return None
    return int(raw)


def _person(user):
    if user is None:
        return ""
    return user.get_full_name() or user.username


def approver_for(section, month):
    mark_ids = [str(pk) for pk in MarkSet_ids(section, month)]
    eval_ids = [str(pk) for pk in EvaluationSet.objects.filter(section=section, month=month).values_list("pk", flat=True)]
    row = (
        AuditLog.objects.filter(action__in=("approve_marks", "approve_evaluations"), row_id__in=mark_ids + eval_ids)
        .select_related("actor")
        .order_by("-created_at", "-id")
        .first()
    )
    if row is None:
        return "", None
    return _person(row.actor), row.created_at


def MarkSet_ids(section, month):
    from apps.academics.models import MarkSet

    return MarkSet.objects.filter(section=section, month=month).values_list("pk", flat=True)


def _program_block(student, school_class, month, program, stats):
    summary = student_month_summary(student, month, program)
    rows = list(
        ClassSubject.objects.filter(
            school_class=school_class,
            academic_year=month.academic_year,
            program=program,
        )
        .select_related("subject")
        .order_by("position", "id")
    )
    numeric = [row for row in rows if row.subject.grading_type == Subject_numeric()]
    details = summary["details"]
    paired = {row.pk: details[index] for index, row in enumerate(numeric) if index < len(details)}
    rating_ids = [row.pk for row in rows if row.subject.grading_type != Subject_numeric()]
    labels = {
        mark.class_subject_id: mark
        for mark in Mark.objects.filter(student=student, month=month, class_subject_id__in=rating_ids).select_related("rating_label")
    }
    subjects = []
    missing = False
    for row in rows:
        if row.pk in paired:
            display = _mark_text(paired[row.pk])
        else:
            mark = labels.get(row.pk)
            display = mark.rating_label.text if mark is not None and mark.rating_label_id else "—"
        if display == "—":
            missing = True
        subjects.append(
            {
                "name": row.subject.name,
                "final": _grade_text(row.final_grade),
                "display": display,
            }
        )
    total = None
    if program.show_total and summary["total"] is not None:
        total = {
            "display": _shown(summary["display_total"] if summary["display_total"] is not None else summary["total"]),
            "maximum": _shown(summary["display_maximum"] if summary["display_maximum"] is not None else summary["maximum"]),
            "percentage": ""
            if summary["display_percentage"] is None
            else _shown(summary["display_percentage"]),
        }
    program_stats = stats.get(program.pk, {})
    return {
        "title": program.title,
        "direction": program.direction,
        "show_total": program.show_total,
        "position": program.position,
        "subjects": subjects,
        "total": total,
        "average": program_stats.get("average") or "",
        "rank": "" if program.pk not in stats else str(program_stats.get("ranks", {}).get(student.pk, "")),
        "missing": missing,
    }, summary


def Subject_numeric():
    from apps.academics.models import Subject

    return Subject.GradingType.NUMERIC


def _evaluation_rows(student, section, month):
    items = list(
        EvaluationItem.objects.filter(
            academic_year=month.academic_year,
            school_class=section.school_class,
            show_on_report=True,
        ).order_by("position", "id")
    )
    absence = attendance_summary(student, (month.start_date, month.end_date))
    marks = {
        row.item_id: row
        for row in EvaluationMark.objects.filter(student=student, month=month, item__in=items).select_related("rating_label")
    }
    rows = []
    missing = False
    for item in items:
        if item.source == "absence":
            display = str(absence["absent"])
        else:
            mark = marks.get(item.pk)
            display = mark.rating_label.text if mark is not None and mark.rating_label_id else "—"
            if display == "—":
                missing = True
        rows.append({"name": item.name, "display": display, "source": item.source})
    return rows, missing


def _stats(month, programs, roster, template):
    if not template.show_average and not template.show_rank:
        return {}
    found = {}
    for program in programs:
        pairs = []
        for student in roster:
            summary = student_month_summary(student, month, program)
            if summary["total"] is None:
                continue
            pairs.append((student.pk, summary["total"]))
        average = ""
        if pairs and template.show_average:
            raw = sum((item[1] for item in pairs), Decimal("0")) / Decimal(len(pairs))
            shown = round_for_display(raw)
            average = _shown(raw if shown is None else shown)
        ranks = {}
        if template.show_rank:
            ordered = sorted(pairs, key=lambda item: (-item[1], item[0]))
            for index, item in enumerate(ordered, start=1):
                ranks[item[0]] = index
        found[program.pk] = {"average": average, "ranks": ranks}
    return found


def month_column(student, section, month, template, stats, publisher, approver_name, approver_at):
    profile = get_profile()
    programs = programs_for(section.school_class, month.academic_year)
    blocks = []
    missing = False
    for program in programs:
        block, _summary = _program_block(student, section.school_class, month, program, stats)
        missing = missing or block.pop("missing")
        blocks.append(block)
    evaluation, eval_missing = _evaluation_rows(student, section, month)
    missing = missing or eval_missing
    return {
        "blank": False,
        "student_name": student.full_name,
        "class_name": "" if section.school_class_id is None else section.school_class.name,
        "section_name": section.name,
        "year_name": month.academic_year.name,
        "month_name": month.name,
        "month_id": month.pk,
        "school_name": profile.name_ar,
        "school_name_en": profile.name_en,
        "template": template_payload(template),
        "programs": blocks,
        "evaluation": evaluation,
        "signoff": {
            "admin_name": _person(publisher),
            "admin_at": "" if publisher is None else timezone.now().isoformat(),
            "exams_name": approver_name,
            "exams_at": "" if approver_at is None else approver_at.isoformat(),
        },
        "missing": missing,
    }


def excluded_students(section, month):
    roster_ids = {student.pk for student in month_roster(section, month)}
    rows = Enrollment.objects.filter(section=section).exclude(status=Enrollment.Status.REVERTED).select_related("student")
    found = []
    seen = set()
    for row in rows:
        if row.student_id in roster_ids or row.student_id in seen:
            continue
        ended = row.ended_on is not None and row.ended_on < month.start_date
        if row.status in (Enrollment.Status.WITHDRAWN, Enrollment.Status.TRANSFERRED) or ended:
            seen.add(row.student_id)
            found.append(row.student)
    return found


def preview_section(section, month):
    template = load_template()
    if template is None:
        raise SheetError("قالب الصحيفة غير محفوظ.")
    roster = month_roster(section, month)
    stats = _stats(month, programs_for(section.school_class, month.academic_year), roster, template)
    samples = []
    missing = []
    for student in roster:
        column = month_column(student, section, month, template, stats, None, "", None)
        if column["missing"]:
            missing.append(student)
        if len(samples) < 3:
            samples.append(column)
    return {
        "ready": section_ready(section, month),
        "published": ReportSnapshot.objects.filter(section=section, month=month, is_current=True).exists(),
        "samples": samples,
        "missing": missing,
        "excluded": excluded_students(section, month),
        "roster_count": len(roster),
    }


def _issue(student, section, month, template, stats, user, approver_name, approver_at, reason, version):
    column = month_column(student, section, month, template, stats, user, approver_name, approver_at)
    column.pop("missing", None)
    return ReportSnapshot.objects.create(
        student=student,
        section=section,
        report_type=ReportSnapshot.ReportType.MONTHLY,
        academic_year=month.academic_year,
        month=month,
        version=version,
        is_current=True,
        payload=column,
        template_version=template.version,
        published_by=user,
        reason=reason,
        approver_name=approver_name,
        approver_at=approver_at,
    )


@transaction.atomic
def publish_section(user, section, month, request):
    if not user.has_role(User.Role.ADMIN, User.Role.REGISTRAR, User.Role.EXAMS):
        raise SheetError("نشر الصحيفة للمدير والتسجيل ومنسقة الامتحانات.")
    template = load_template()
    if template is None:
        raise SheetError("قالب الصحيفة غير محفوظ.")
    if not section_ready(section, month):
        raise SheetError("الشعبة ليست جاهزة للنشر.")
    if ReportSnapshot.objects.filter(section=section, month=month, is_current=True).exists():
        raise SheetError("هذا الشهر منشور. التصحيح يكون بإعادة الإصدار.")
    roster = month_roster(section, month)
    programs = programs_for(section.school_class, month.academic_year)
    stats = _stats(month, programs, roster, template)
    approver_name, approver_at = approver_for(section, month)
    IssuedReport.objects.get_or_create(section=section, month=month, defaults={"status": "published"})
    created = []
    for student in roster:
        created.append(_issue(student, section, month, template, stats, user, approver_name, approver_at, "", 1))
    write_audit(
        user,
        "publish_sheets",
        "report_snapshots",
        section.pk,
        new_value={"month": month.pk, "count": len(created)},
        request=request,
    )
    return created


def _next_version(student, month):
    current = ReportSnapshot.objects.select_for_update().filter(student=student, month=month, is_current=True).first()
    if current is None:
        raise SheetError("لا نسخة منشورة لهذا الطالب في هذا الشهر.")
    current.is_current = False
    current.save(update_fields=["is_current"])
    return current.version + 1


@transaction.atomic
def reissue_students(user, students, section, month, reason, request):
    if not user.has_role(User.Role.ADMIN, User.Role.EXAMS):
        raise SheetError("إعادة الإصدار للمدير ومنسق الامتحانات.")
    if not (reason or "").strip():
        raise SheetError("إعادة الإصدار تحتاج سببًا.")
    template = load_template()
    if template is None:
        raise SheetError("قالب الصحيفة غير محفوظ.")
    roster = [student for student in students if student.pk in {row.pk for row in month_roster(section, month)}]
    if not roster:
        raise SheetError("لا طلاب لإعادة إصدار صحفهم.")
    programs = programs_for(section.school_class, month.academic_year)
    stats = _stats(month, programs, month_roster(section, month), template)
    approver_name, approver_at = approver_for(section, month)
    created = []
    for student in roster:
        version = _next_version(student, month)
        created.append(_issue(student, section, month, template, stats, user, approver_name, approver_at, reason.strip(), version))
    write_audit(
        user,
        "reissue_sheets",
        "report_snapshots",
        section.pk,
        new_value={"month": month.pk, "count": len(created), "reason": reason.strip()},
        request=request,
    )
    return created


def current_snapshots(student, report_type=None):
    rows = ReportSnapshot.objects.filter(student=student, is_current=True)
    if report_type is not None:
        rows = rows.filter(report_type=report_type)
    return list(
        rows.select_related("month", "month__academic_year", "section", "section__school_class")
        .order_by("month__start_date", "month_id")
    )


def history_snapshots(student, month):
    return list(
        ReportSnapshot.objects.filter(
            student=student,
            month=month,
            report_type=ReportSnapshot.ReportType.MONTHLY,
            is_current=False,
        )
        .select_related("month")
        .order_by("version")
    )


def yearly_sheet(student):
    current = current_snapshots(student, ReportSnapshot.ReportType.MONTHLY)
    if not current:
        return None
    year = current[0].month.academic_year
    months = list(GradingMonth.objects.filter(academic_year=year).order_by("start_date", "id"))
    by_month = {row.month_id: row for row in current}
    acks = {
        row.snapshot_id: row
        for row in ReportAcknowledgement.objects.filter(snapshot__in=current).order_by("acknowledged_at", "id")
    }
    columns = []
    for month in months:
        snap = by_month.get(month.pk)
        if snap is None:
            columns.append({"blank": True, "month_name": month.name, "month_id": month.pk, "snapshot": None, "ack": None})
            continue
        columns.append({"blank": False, "snapshot": snap, "payload": snap.payload, "ack": acks.get(snap.pk), "month_name": snap.payload.get("month_name") or month.name})
    latest = current[-1].payload
    return {
        "student": student,
        "year_name": year.name,
        "class_name": latest.get("class_name", ""),
        "section_name": latest.get("section_name", ""),
        "school_name": latest.get("school_name", ""),
        "school_name_en": latest.get("school_name_en", ""),
        "template": latest.get("template") or {},
        "columns": columns,
        "revised": any(row.version > 1 for row in current),
    }


def sheet_context(sheet):
    return {
        "sheet": sheet,
        "tables": program_rows(sheet),
        "evaluations": evaluation_rows(sheet),
        "signoffs": signoff_rows(sheet),
    }


def program_rows(sheet):
    """صفوف كل برنامج من لقطات الشهور. عنوان الجدول هو اسم البرنامج."""
    columns = sheet["columns"]
    order = []
    seen = set()
    for column in columns:
        if column["blank"]:
            continue
        for program in column["payload"].get("programs", []):
            if program["title"] in seen:
                continue
            seen.add(program["title"])
            order.append(program)
    tables = []
    for program in order:
        subjects = []
        names = []
        for column in columns:
            if column["blank"]:
                continue
            block = next((row for row in column["payload"].get("programs", []) if row["title"] == program["title"]), None)
            if block is None:
                continue
            for subject in block["subjects"]:
                if subject["name"] not in names:
                    names.append(subject["name"])
                    subjects.append(subject["name"])
        rows = []
        for name in subjects:
            cells = []
            final = "—"
            for column in columns:
                if column["blank"]:
                    cells.append("")
                    continue
                block = next((row for row in column["payload"].get("programs", []) if row["title"] == program["title"]), None)
                found = None if block is None else next((row for row in block["subjects"] if row["name"] == name), None)
                if found is None:
                    cells.append("")
                else:
                    final = found["final"]
                    cells.append(found["display"])
            rows.append({"name": name, "final": final, "cells": cells})
        totals = []
        averages = []
        ranks = []
        for column in columns:
            if column["blank"]:
                totals.append("")
                averages.append("")
                ranks.append("")
                continue
            block = next((row for row in column["payload"].get("programs", []) if row["title"] == program["title"]), None)
            total = None if block is None else block.get("total")
            totals.append("" if not total else total.get("display") or "")
            averages.append("" if block is None else block.get("average") or "")
            ranks.append("" if block is None else block.get("rank") or "")
        tables.append(
            {
                "title": program["title"],
                "direction": program["direction"],
                "show_total": program["show_total"],
                "show_average": bool(sheet["template"].get("show_average")),
                "show_rank": bool(sheet["template"].get("show_rank")),
                "rows": rows,
                "totals": totals,
                "averages": averages,
                "ranks": ranks,
            }
        )
    return tables


def evaluation_rows(sheet):
    columns = sheet["columns"]
    names = []
    for column in columns:
        if column["blank"]:
            continue
        for item in column["payload"].get("evaluation", []):
            if item["name"] not in names:
                names.append(item["name"])
    rows = []
    for name in names:
        cells = []
        for column in columns:
            if column["blank"]:
                cells.append("")
                continue
            found = next((row for row in column["payload"].get("evaluation", []) if row["name"] == name), None)
            cells.append("" if found is None else found["display"])
        rows.append({"name": name, "cells": cells})
    return rows


def signoff_rows(sheet):
    template = sheet["template"]
    columns = sheet["columns"]
    lines = (
        ("homeroom", template.get("signoff_homeroom") or ""),
        ("registrar", template.get("signoff_registrar") or ""),
        ("admin", template.get("signoff_admin") or ""),
        ("exams", template.get("signoff_exams") or ""),
        ("parent", template.get("signoff_parent") or ""),
    )
    rows = []
    for key, title in lines:
        cells = []
        for column in columns:
            if column["blank"]:
                cells.append("")
                continue
            signoff = column["payload"].get("signoff") or {}
            if key == "parent":
                ack = column.get("ack")
                cells.append("" if ack is None else f"{ack.guardian_name} {format_when(ack.acknowledged_at)}")
            elif key in ("homeroom", "registrar"):
                cells.append("")
            elif key == "admin":
                cells.append(_signed(signoff.get("admin_name"), signoff.get("admin_at")))
            else:
                cells.append(_signed(signoff.get("exams_name"), signoff.get("exams_at")))
        rows.append({"title": title, "cells": cells})
    return rows


def _signed(name, moment):
    if not name:
        return ""
    when = ""
    if moment:
        parsed = datetime.fromisoformat(moment)
        if timezone.is_naive(parsed):
            parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
        when = format_when(parsed)
    return f"{name} {when}".strip()


def mark_viewed(guardian, student):
    current = ReportSnapshot.objects.filter(student=student, is_current=True)
    for snapshot in current:
        ReportView.objects.get_or_create(snapshot=snapshot, guardian=guardian)


def acknowledge(guardian, student, name):
    current = list(ReportSnapshot.objects.filter(student=student, is_current=True))
    if not current:
        raise SheetError("لا صحيفة منشورة لهذا الابن.")
    for snapshot in current:
        if ReportAcknowledgement.objects.filter(snapshot=snapshot, guardian=guardian).exists():
            continue
        ReportAcknowledgement.objects.create(snapshot=snapshot, guardian=guardian, guardian_name=name)
    write_audit(guardian, "acknowledge_sheet", "report_acknowledgements", student.pk, new_value={"student": student.pk})


def new_sheet_students(family, guardian):
    students = family.children.all()
    current = ReportSnapshot.objects.filter(student__in=students, is_current=True)
    seen = set(ReportView.objects.filter(guardian=guardian, snapshot__in=current).values_list("snapshot__student_id", flat=True))
    return [student for student in students if student.pk not in seen and current.filter(student=student).exists()]


def sheet_counts():
    ready = 0
    published_pairs = set(
        ReportSnapshot.objects.filter(is_current=True).values_list("section_id", "month_id")
    )
    for month in GradingMonth.objects.all():
        sections = ClassSection.objects.filter(year_id=month.academic_year_id, school_class__isnull=False)
        for section in sections:
            if (section.pk, month.pk) in published_pairs:
                continue
            if section_ready(section, month):
                ready += 1
    published = len(published_pairs)
    unacked = ReportSnapshot.objects.filter(is_current=True).annotate(n=Count("acknowledgements")).filter(n=0).count()
    return {"ready_to_publish": ready, "published_sheets": published, "unacknowledged_sheets": unacked}


def save_template(user, posted, request):
    if user.role != User.Role.ADMIN:
        raise SheetError("قالب الصحيفة للمدير.")
    template = load_template()
    if template is None:
        template = ReportTemplate(version=0)
    fields = (
        "title",
        "subject_heading",
        "final_heading",
        "subject_heading_ltr",
        "final_heading_ltr",
        "evaluation_title",
        "signoff_admin",
        "signoff_exams",
        "signoff_parent",
    )
    for field in fields:
        value = (posted.get(field) or "").strip()
        if not value:
            raise SheetError("حقول القالب مطلوبة.")
        setattr(template, field, value)
    for field in ("signoff_homeroom", "signoff_registrar"):
        value = (posted.get(field) or getattr(template, field, "") or "").strip()
        if value:
            setattr(template, field, value)
    template.header_lines = (posted.get("header_lines") or "").strip()
    template.show_evaluation = posted.get("show_evaluation") == "1"
    template.show_signoff = posted.get("show_signoff") == "1"
    template.show_average = posted.get("show_average") == "1"
    template.show_rank = posted.get("show_rank") == "1"
    order = [part for part in (posted.get("block_order") or "").split(",") if part in BLOCKS]
    if set(order) != set(BLOCKS):
        raise SheetError("ترتيب الأقسام يجب أن يشمل البرامج والتقويم والتوقيع.")
    cap = (posted.get("batch_cap") or "").strip()
    if not cap.isdigit() or int(cap) <= 0:
        raise SheetError("حد الدفعة رقم موجب.")
    portal = (posted.get("portal_base") or "").strip()
    if portal and _public_base(portal) is None:
        raise SheetError("عنوان بوابة ولي الأمر غير محفوظ أو يشير إلى هذا الجهاز.")
    body = (posted.get("notice_body") or "").strip()
    if not body:
        raise SheetError("نص رسالة واتساب مطلوب.")
    template.block_order = ",".join(order)
    template.version = (template.version or 0) + 1
    template.save()
    SchoolSetting.objects.update_or_create(key=CAP_KEY, defaults={"value": cap})
    SchoolSetting.objects.update_or_create(key=PORTAL_KEY, defaults={"value": portal})
    notice = ReportNoticeTemplate.objects.order_by("id").first()
    if notice is None:
        notice = ReportNoticeTemplate(body=body)
    else:
        notice.body = body
    notice.save()
    write_audit(user, "save_report_template", "report_templates", template.pk, new_value={"version": template.version}, request=request)
    return template


def notice_text(student, month):
    base = portal_base()
    if base is None:
        raise SheetError(portal_problem())
    template = ReportNoticeTemplate.objects.order_by("id").first()
    if template is None:
        raise SheetError("نص رسالة الصحيفة غير محفوظ.")
    family = student.family
    text = template.body
    for key, value in (
        ("{family_name}", "" if family is None else family.family_name),
        ("{student_name}", student.full_name),
        ("{month}", month.name),
    ):
        text = text.replace(key, value)
    return text + "\n" + base + "/parents/login/"


def notice_link(student, month):
    number, valid = normalize_phone("" if student.family_id is None else (student.family.whatsapp_number or student.family.father_phone))
    if not valid or not number:
        return ""
    return "https://wa.me/" + number + "?text=" + quote(notice_text(student, month))


def notify_rows(month):
    rows = []
    snapshots = (
        ReportSnapshot.objects.filter(month=month, is_current=True)
        .select_related("student", "student__family", "section", "section__school_class")
        .order_by("student__family_id", "student__given_name", "student_id")
    )
    noticed = set(ReportNotice.objects.filter(month=month).values_list("student_id", flat=True))
    problem = portal_problem()
    for snapshot in snapshots:
        student = snapshot.student
        link = ""
        if not problem and student.family_id:
            try:
                link = notice_link(student, month)
            except SheetError:
                link = ""
        rows.append(
            {
                "student": student,
                "family": student.family,
                "section": snapshot.section,
                "already": student.pk in noticed,
                "link": link,
                "snapshot": snapshot,
            }
        )
    return rows, problem


@transaction.atomic
def mark_notified(user, snapshot, request):
    if not user.has_role(User.Role.ADMIN, User.Role.REGISTRAR):
        raise SheetError("تسجيل الإبلاغ للمدير والتسجيل.")
    if portal_base() is None:
        raise SheetError(portal_problem())
    notice = ReportNotice.objects.create(
        family=snapshot.student.family,
        student=snapshot.student,
        month=snapshot.month,
        snapshot=snapshot,
        notified_by=user,
    )
    write_audit(user, "notify_sheet", "report_notices", notice.pk, new_value={"student": snapshot.student_id, "month": snapshot.month_id}, request=request)
    return notice


def pending_rows(school_class=None, month=None):
    rows = ReportSnapshot.objects.filter(is_current=True).annotate(n=Count("acknowledgements")).filter(n=0)
    rows = rows.select_related("student", "student__family", "section", "section__school_class", "month")
    if school_class is not None:
        rows = rows.filter(section__school_class=school_class)
    if month is not None:
        rows = rows.filter(month=month)
    return rows.order_by("month__start_date", "section_id", "student__given_name")
