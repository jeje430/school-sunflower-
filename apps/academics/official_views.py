"""شاشات إدخال ورقة التقييم ومعاينتها واعتمادها."""

from collections import Counter

from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render

from apps.academics.audit import write_audit
from apps.academics.models import (
    AcademicYear,
    ClassReportSettings,
    ClassSubject,
    GradingMonth,
    GradingTerm,
    Program,
    ReportSnapshot,
    SchoolClass,
    Subject,
)
from apps.academics.official import (
    RATING_WORDS,
    OfficialError,
    class_roster,
    entry_choices,
    entry_lines,
    ensure_year_months,
    official_month,
    paper_for,
    prepare_official,
    publish_class,
    report_types_for,
    save_entry,
    save_final_decision,
    school_lines,
    whatsapp_links,
    year_label,
)
from apps.academics.official_pdf import render_papers
from apps.academics.profile import get_profile, logo_url
from apps.academics.sheets import load_template, programs_for, template_payload
from apps.academics.structure_lock import StructureLockError, require_structure_editable
from apps.accounts.models import User
from apps.finance.billing import current_academic_year
from apps.students.models import Enrollment, Student


def _classes():
    return SchoolClass.objects.filter(is_active=True).order_by("sort_order", "id")


def _years():
    return AcademicYear.objects.order_by("-start_year", "-id")


def _selected_year(raw):
    """السنة المختارة، وإلا السنة الدراسية النشطة."""
    if str(raw or "").isdigit():
        row = AcademicYear.objects.filter(pk=int(raw)).first()
        if row is not None:
            return row
    return current_academic_year()


def _selected_class(year, raw):
    if year is None or not str(raw or "").isdigit():
        return None
    return SchoolClass.objects.filter(pk=int(raw), is_active=True).first()


def _months(year):
    return ensure_year_months(year)


GRADE_FULL_ROLES = (User.Role.ADMIN, User.Role.EXAMS, User.Role.REGISTRAR)


def _visible_choices(user, year, school_class, choices):
    """كل المواد للإدارة، ومواد المعلم المسندة فقط."""
    if year is None or school_class is None or user.has_role(*GRADE_FULL_ROLES):
        return choices
    from apps.academics.models import HomeroomTeacher, TeacherAssignment

    assigned = set(
        TeacherAssignment.objects.filter(
            teacher=user,
            academic_year=year,
            school_class=school_class,
            status=TeacherAssignment.Status.ACTIVE,
        ).values_list("subject_id", flat=True)
    )
    is_homeroom = HomeroomTeacher.objects.filter(
        teacher=user,
        academic_year=year,
        section__school_class=school_class,
    ).exists()
    return [
        item
        for item in choices
        if ("row" in item and item["row"].subject_id in assigned) or ("item" in item and is_homeroom)
    ]


def _sample_paper(year, school_class, report_type, month=None, term=None, selected_months=None):
    template = load_template()
    template_data = (
        template_payload(template)
        if template is not None
        else {
            "header_lines": ["دولة ليبيا", "وزارة التربية والتعليم"],
            "title": "تقرير تقييم شهري",
            "subject_heading": "المواد الدراسية",
            "final_heading": "الدرجة النهائية",
            "subject_heading_ltr": "Subject",
            "final_heading_ltr": "Final Grade",
            "evaluation_title": "التقويم",
            "show_signoff": True,
        }
    )
    arabic, english = school_lines()
    profile = get_profile()
    sample_months = list(selected_months) if selected_months else ([month] if month is not None else [])
    if not sample_months and year is not None:
        sample_months = list(GradingMonth.objects.filter(academic_year=year).order_by("start_date", "id")[:3])
    if report_type == ReportSnapshot.ReportType.FINAL and year is not None:
        columns = [
            t.name for t in GradingTerm.objects.filter(academic_year=year).order_by("position", "id")
        ] or ["الفترة الأولى", "الفترة الثانية"]
    else:
        columns = [m.name for m in sample_months] or ["أكتوبر"]

    program_tables = []
    if school_class is not None and year is not None:
        for program in programs_for(school_class, year):
            rows = []
            for cs in (
                ClassSubject.objects.filter(academic_year=year, school_class=school_class, program=program)
                .select_related("subject")
                .order_by("position", "id")
            ):
                rating = cs.subject.grading_type == Subject.GradingType.RATING
                sample_val = (
                    "ممتاز"
                    if rating
                    else ("—" if cs.final_grade is None else str(cs.final_grade).rstrip("0").rstrip("."))
                )
                rows.append(
                    {
                        "name": cs.subject.name,
                        "final": "" if cs.final_grade is None else str(cs.final_grade).rstrip("0").rstrip("."),
                        "cells": [sample_val for _ in columns],
                        "period_grade": "" if rating else sample_val,
                        "rating": "ممتاز" if not rating else "",
                        "note": "مثال تجريبي",
                    }
                )
            program_tables.append(
                {
                    "title": program.title,
                    "direction": program.direction,
                    "show_total": program.show_total,
                    "rows": rows,
                }
            )

    if not program_tables:
        program_tables = [
            {
                "title": "تقرير المنهج الوزاري (نموذج توضيحي)",
                "direction": Program.Direction.RTL,
                "show_total": True,
                "rows": [
                    {
                        "name": "اللغة العربية",
                        "final": "24",
                        "cells": ["22" for _ in columns],
                        "period_grade": "22",
                        "rating": "ممتاز",
                        "note": "مستوى جيد جداً",
                    },
                    {
                        "name": "الرياضيات",
                        "final": "20",
                        "cells": ["18" for _ in columns],
                        "period_grade": "18",
                        "rating": "جيد جداً",
                        "note": "",
                    },
                ],
            },
            {
                "title": "International Curriculum Report (Sample)",
                "direction": Program.Direction.LTR,
                "show_total": False,
                "rows": [
                    {
                        "name": "English World",
                        "final": "30",
                        "cells": ["28" for _ in columns],
                        "period_grade": "28",
                        "rating": "Excellent",
                        "note": "Good progress",
                    },
                ],
            },
        ]

    month_names = [m.name for m in sample_months] or ["أكتوبر"]
    behavior = [
        {"name": "عدد أيام الغياب", "cells": ["0" for _ in month_names]},
        {"name": "المشاركة في الحصة", "cells": ["ممتاز" for _ in month_names]},
        {"name": "السلوك", "cells": ["ممتاز" for _ in month_names]},
    ]
    type_labels = {
        ReportSnapshot.ReportType.MONTHLY: "شهرية",
        ReportSnapshot.ReportType.MIDTERM: "نصفية",
        ReportSnapshot.ReportType.FINAL: "نهائية",
    }
    return {
        "report_type": report_type,
        "report_type_label": type_labels.get(report_type, "شهرية"),
        "period_label": (
            month.name
            if report_type == ReportSnapshot.ReportType.MONTHLY and month is not None
            else term.name
            if report_type == ReportSnapshot.ReportType.MIDTERM and term is not None
            else "نموذج معاينة"
        ),
        "school_ar": arabic,
        "school_en": english,
        "logo_url": logo_url(profile),
        "header_lines": template_data["header_lines"],
        "title": f"{template_data['title']} — {type_labels.get(report_type, 'شهرية')}",
        "year_label": year_label(year) if year is not None else "2026 / 2027",
        "student_name": "طالب تجريبي (معاينة شكل الصحيفة)",
        "student_number": "0001",
        "guardian_name": "ولي أمر تجريبي",
        "class_name": school_class.name if school_class is not None else "فصل تجريبي",
        "section_name": "أ",
        "template": template_data,
        "columns": columns,
        "month_names": month_names,
        "program_tables": program_tables,
        "behavior_title": template_data["evaluation_title"],
        "behavior": behavior,
        "total": "68 / 74",
        "percentage": "91.89",
        "overall_rating": "ممتاز",
        "attendance": {"present": 20, "absent": 0, "late": 0, "excused": 0},
        "decision": "ناجح" if report_type == ReportSnapshot.ReportType.FINAL else "",
        "decision_value": "",
        "decision_subjects": "",
        "show_evaluation": True if template is None else template.show_evaluation,
        "show_average": False if template is None else template.show_average,
        "show_rank": False if template is None else template.show_rank,
        "signatures": [
            "مربي الصف" if template is None else template.signoff_homeroom,
            "مسجل الطلاب" if template is None else template.signoff_registrar,
            "الإدارة المدرسية" if template is None else template.signoff_admin,
            "ولي الأمر" if template is None else template.signoff_parent,
        ],
        "sign_title": "الاعتمادات والتوقيعات",
    }


def class_subjects_json(request):
    """يرجع مواد الصف كـ JSON للاستخدام في AJAX."""
    year = _selected_year(request.GET.get("year"))
    school_class = _selected_class(year, request.GET.get("school_class"))
    if year is None or school_class is None:
        return JsonResponse({"choices": []})
    current = current_academic_year()
    if current is not None and year.pk == current.pk and request.user.has_role(*GRADE_FULL_ROLES):
        try:
            prepare_official(year, school_class)
        except OfficialError:
            pass
    choices = _visible_choices(request.user, year, school_class, entry_choices(school_class, year))
    return JsonResponse({"choices": [{"key": item["key"], "name": item["name"]} for item in choices]})


def grade_entry(request):
    current = current_academic_year()
    year = _selected_year(request.POST.get("year") or request.GET.get("year"))
    school_class = _selected_class(year, request.POST.get("school_class") or request.GET.get("school_class"))
    error = ""
    if (
        school_class is not None
        and year is not None
        and current is not None
        and year.pk == current.pk
        and request.user.has_role(*GRADE_FULL_ROLES)
    ):
        try:
            prepare_official(year, school_class)
        except OfficialError as exc:
            error = exc.message
    months = _months(year)
    month = official_month(year, request.POST.get("month") or request.GET.get("month"))
    choices = (
        []
        if school_class is None or year is None
        else _visible_choices(request.user, year, school_class, entry_choices(school_class, year))
    )
    selected = (request.POST.get("subject") or request.GET.get("subject") or "").strip()
    choice = next((row for row in choices if row["key"] == selected), None)
    roster = [] if school_class is None or year is None else class_roster(school_class, year)
    if request.method == "POST" and request.POST.get("action") == "save":
        if choice is None or month is None:
            error = error or "اختر الصف والشهر والمادة."
        else:
            posted = [
                (
                    enrollment.student_id,
                    request.POST.get(f"grade-{enrollment.student_id}") or "",
                    request.POST.get(f"note-{enrollment.student_id}") or "",
                )
                for enrollment in roster
            ]
            try:
                save_entry(request.user, roster, month, choice, posted, request)
            except OfficialError as exc:
                error = exc.message
            else:
                return redirect(
                    f"{request.path}?year={year.pk}&school_class={school_class.pk}&month={month.pk}&subject={choice['key']}"
                )
    lines = [] if choice is None or month is None else entry_lines(roster, month, choice)
    return render(
        request,
        "grading/official_entry.html",
        {
            "active": "grade_entry",
            "show_tabs": False,
            "year": year,
            "current_year": current,
            "years": _years(),
            "classes": _classes(),
            "school_class": school_class,
            "months": months,
            "month": month,
            "choices": choices,
            "choice": choice,
            "lines": lines,
            "ratings": (
                choice.get("ratings", [])
                if choice is not None and "row" in choice and choice["kind"] == "rating"
                else [{"value": word, "text": word} for word in RATING_WORDS]
            ),
            "error": error,
        },
    )


def monthly_sheet(request):
    year = _selected_year(request.POST.get("year") or request.GET.get("year"))
    school_class = _selected_class(year, request.POST.get("school_class") or request.GET.get("school_class"))
    report_type = (
        request.POST.get("report_type")
        or request.GET.get("report_type")
        or ReportSnapshot.ReportType.MONTHLY
    )
    if report_type not in ReportSnapshot.ReportType.values:
        report_type = ReportSnapshot.ReportType.MONTHLY
    term_id = request.POST.get("term") or request.GET.get("term")
    term = (
        GradingTerm.objects.filter(academic_year=year, pk=term_id).first()
        if year is not None and str(term_id or "").isdigit()
        else None
    )
    error = ""
    notice = ""
    if (
        school_class is not None
        and year is not None
        and GradingMonth.objects.filter(academic_year=year).exists()
    ):
        try:
            prepare_official(year, school_class)
        except OfficialError as exc:
            error = exc.message
    months = _months(year)
    month = official_month(year, request.POST.get("month") or request.GET.get("month"))
    roster = [] if school_class is None or year is None else class_roster(school_class, year)

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "save_report_types":
            class_ids = request.POST.getlist("config_classes")
            enabled_types = list(dict.fromkeys(request.POST.getlist("enabled_types")))
            config_classes = list(_classes().filter(pk__in=class_ids))
            if request.user.role != User.Role.ADMIN:
                error = "إعداد أنواع الصحائف للمدير فقط."
            elif year is None or not class_ids or len(config_classes) != len(set(class_ids)):
                error = "اختر السنة وصفًا صحيحًا واحدًا على الأقل."
            elif len(enabled_types) not in (2, 3) or any(
                item not in ReportSnapshot.ReportType.values for item in enabled_types
            ):
                error = "فعّلي نوعين أو الأنواع الثلاثة للصحائف."
            else:
                try:
                    require_structure_editable(year)
                    with transaction.atomic():
                        for item in config_classes:
                            config, _created = ClassReportSettings.objects.update_or_create(
                                academic_year=year,
                                school_class=item,
                                defaults={"enabled_types": enabled_types},
                            )
                            write_audit(
                                request.user,
                                "save_class_report_types",
                                "class_report_settings",
                                config.pk,
                                new_value={
                                    "year": year.pk,
                                    "school_class": item.pk,
                                    "enabled_types": enabled_types,
                                },
                                request=request,
                            )
                except StructureLockError as exc:
                    error = str(exc)
                else:
                    notice = "تم حفظ أنواع الصحائف للصفوف المختارة."
        elif action == "save_final_decision":
            student_id = request.POST.get("student_id") or ""
            student = Student.objects.filter(pk=student_id).first() if student_id.isdigit() else None
            if student is None or school_class is None or year is None:
                error = "الطالب أو الصف أو السنة غير صحيح."
            else:
                try:
                    save_final_decision(
                        request.user,
                        student,
                        school_class,
                        year,
                        request.POST.get("decision"),
                        request.POST.get("second_round_subjects"),
                        request,
                    )
                except OfficialError as exc:
                    error = exc.message
                else:
                    notice = "تم حفظ القرار الإداري للصحيفة النهائية."
        elif action in ("publish", "publish_bulk"):
            class_ids = request.POST.getlist("bulk_classes")
            target_classes = (
                [school_class]
                if action == "publish" and school_class is not None
                else list(_classes().filter(pk__in=class_ids))
            )
            if year is None or not target_classes:
                error = "اختر السنة وصفًا واحدًا على الأقل."
            elif action == "publish_bulk" and len(target_classes) != len(set(class_ids)):
                error = "تحتوي قائمة الصفوف على اختيار غير صالح."
            else:
                try:
                    with transaction.atomic():
                        for target_class in target_classes:
                            publish_class(
                                request.user,
                                target_class,
                                year,
                                month,
                                request,
                                report_type=report_type,
                                term=term,
                            )
                except OfficialError as exc:
                    error = exc.message
                else:
                    notice = "اعتُمدت الصحائف وظهرت في بوابة ولي الأمر."

    print_classes = []
    print_ids = request.GET.getlist("school_classes")
    if print_ids:
        print_classes = list(_classes().filter(pk__in=print_ids))
        if len(print_classes) != len(set(print_ids)):
            error = error or "تحتوي قائمة الطباعة على صف غير صالح."
    elif school_class is not None:
        print_classes = [school_class]

    selected_month_ids = request.GET.getlist("display_months")
    selected_months = (
        sorted(
            GradingMonth.objects.filter(academic_year=year, pk__in=selected_month_ids),
            key=lambda row: (row.start_date.month, row.id),
        )
        if year is not None and selected_month_ids
        else None
    )

    is_sample_preview = request.GET.get("preview") == "sample"
    empty_class_notice = ""
    papers = []
    if is_sample_preview:
        papers = [_sample_paper(year, school_class, report_type, month=month, term=term, selected_months=selected_months)]
    elif year is not None and print_classes:
        try:
            for target_class in print_classes:
                if report_type not in report_types_for(target_class, year):
                    raise OfficialError(f"نوع الصحيفة غير مفعّل لصف {target_class.name}.")
                for enrollment in class_roster(target_class, year):
                    papers.append(
                        paper_for(
                            enrollment.student,
                            target_class,
                            year,
                            report_type=report_type,
                            month=month,
                            term=term,
                            selected_months=selected_months,
                        )
                    )
        except OfficialError as exc:
            error = error or exc.message
            papers = []

    if not is_sample_preview and year is not None and school_class is not None and not roster and not print_ids:
        counts = Counter(
            Enrollment.objects.filter(
                academic_year=year,
                status=Enrollment.Status.ACTIVE,
                student__status=Student.Status.ACTIVE,
                school_class__is_active=True,
            ).values_list("school_class__name", flat=True)
        )
        populated = [f"{name} ({cnt})" for name, cnt in counts.items()]
        hint = f" الصفوف التي بها طلاب حالياً: {'، '.join(populated)}." if populated else " لا يوجد طلاب مسجلون في هذه السنة بعد."
        empty_class_notice = f"صف {school_class.name} لا يوجد به طلاب مسجلون حالياً.{hint}"

    if request.GET.get("export") == "pdf" and papers:
        payload = render_papers(papers)
        response = HttpResponse(payload, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{report_type}-{year.pk if year else "sample"}.pdf"'
        return response

    links = (
        whatsapp_links(roster, month)
        if report_type == ReportSnapshot.ReportType.MONTHLY and month is not None and roster
        else []
    )
    report_configs = (
        [
            {"school_class": item, "enabled_types": report_types_for(item, year)}
            for item in _classes()
        ]
        if year is not None
        else []
    )
    return render(
        request,
        "grading/official_monthly.html",
        {
            "active": "monthly",
            "show_tabs": False,
            "year": year,
            "years": _years(),
            "classes": _classes(),
            "school_class": school_class,
            "months": months,
            "terms": (
                []
                if year is None
                else GradingTerm.objects.filter(academic_year=year).order_by("position", "id")
            ),
            "month": month,
            "term": term,
            "report_type": report_type,
            "report_types": ReportSnapshot.ReportType.choices,
            "enabled_types": (
                [] if school_class is None or year is None else report_types_for(school_class, year)
            ),
            "report_configs": report_configs,
            "selected_print_ids": request.GET.getlist("school_classes"),
            "selected_month_ids": selected_month_ids,
            "papers": papers,
            "is_sample_preview": is_sample_preview,
            "empty_class_notice": empty_class_notice,
            "links": links,
            "error": error,
            "notice": notice,
        },
    )