"""صفحات التذكير. المدير يعدّل القالب، والحسابات ترسل من الأرصدة الجاهزة."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.mail import send_mail
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from apps.academics.audit import write_audit
from apps.academics.models import SchoolClass, SchoolSetting
from apps.academics.profile import get_profile
from apps.accounts.models import User
from apps.students.models import Family

from .models import ReminderLog
from .reminders import (
    DEFAULTS,
    SAMPLE,
    current_template,
    official_reminder_message,
    quiet_days,
    recently_contacted,
    reminder_rows,
    reminder_setting,
    reminders_csv_response,
    reminders_pdf,
    render_message,
    whatsapp_url,
)

QUEUE = "reminder_queue"
SKIPPED = "reminder_skipped"
INDEX = "reminder_index"


def _staff(request):
    if not request.user.has_role(User.Role.ADMIN, User.Role.GENERAL_STAFF, User.Role.FINANCE):
        return HttpResponseForbidden("التذكير للمدير والحسابات فقط.")
    return None


def _params(source):
    return {
        "scope": source.get("scope", ""),
        "class": source.get("class", ""),
        "minimum": source.get("minimum", ""),
        "quiet": source.get("quiet", ""),
        "include_pending": source.get("include_pending", ""),
    }


@login_required
def reminders_page(request):
    blocked = _staff(request)
    if blocked:
        return blocked
    params = _params(request.GET)
    rows = reminder_rows(params)
    if request.GET.get("export") == "csv":
        return reminders_csv_response(rows)
    if request.GET.get("export") == "pdf":
        payload = reminders_pdf(rows)
        response = HttpResponse(payload, content_type="application/pdf")
        response["Content-Disposition"] = 'attachment; filename="reminders.pdf"'
        return response
    return render(
        request,
        "finance/reminders.html",
        {
            "active": "fees",
            "rows": rows,
            "params": params,
            "classes": SchoolClass.objects.filter(is_active=True),
            "quiet_days": quiet_days(),
            "can_edit_template": request.user.role == User.Role.ADMIN,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def reminder_queue(request):
    blocked = _staff(request)
    if blocked:
        return blocked
    if request.method == "POST" and request.POST.get("action") in ("selected", "filtered"):
        params = _params(request.POST)
        rows = reminder_rows(params)
        visible = {row["family"].pk: row for row in rows}
        if request.POST.get("action") == "filtered":
            chosen = list(visible)
        else:
            chosen = []
            for raw in request.POST.getlist("family"):
                if str(raw).isdigit():
                    chosen.append(int(raw))
        ready = []
        skipped = []
        for pk in chosen:
            row = visible.get(pk)
            if row is None or not row["valid"]:
                family = None if row is None else row["family"]
                if family is None:
                    family = Family.objects.filter(pk=pk).first()
                skipped.append(str(pk) if family is None else family.family_name)
                continue
            ready.append(pk)
        request.session[QUEUE] = ready
        request.session[INDEX] = 0
        request.session[SKIPPED] = skipped
        return redirect("finance:reminder_queue")

    ids = request.session.get(QUEUE) or []
    index = int(request.session.get(INDEX) or 0)
    if request.method == "POST":
        action = request.POST.get("action")
        current_id = ids[index] if index < len(ids) else None
        posted = request.POST.get("family")
        if current_id is None or str(posted) != str(current_id):
            messages.error(request, "هذه العائلة لم تعد في الطابور.")
            return redirect("finance:reminder_queue")
        family = get_object_or_404(Family, pk=current_id)
        if action == "sent":
            from .balances import family_balance

            balance = family_balance(family)
            text = official_reminder_message(family, balance)
            ReminderLog.objects.create(
                family=family,
                channel=ReminderLog.Channel.WHATSAPP,
                message=text,
                remaining_amount=balance.remaining,
                contacted_by=request.user,
                status="sent",
            )
            write_audit(
                request.user,
                "whatsapp_reminder_opened",
                "reminder_log",
                family.pk,
                new_value={"family": family.pk, "status": "sent"},
                request=request,
            )
        if action in ("sent", "skip"):
            request.session[INDEX] = index + 1
            request.session.modified = True
        return redirect("finance:reminder_queue")

    skipped = request.session.get(SKIPPED) or []
    if index >= len(ids):
        request.session.pop(QUEUE, None)
        request.session.pop(INDEX, None)
        request.session.pop(SKIPPED, None)
        return render(
            request,
            "finance/reminder_queue.html",
            {"active": "fees", "done": True, "skipped": skipped, "item": None},
        )
    family = get_object_or_404(Family, pk=ids[index])
    from .balances import family_balance

    balance = family_balance(family)
    return render(
        request,
        "finance/reminder_queue.html",
        {
            "active": "fees",
            "done": False,
            "skipped": skipped,
            "item": {
                "family": family,
                "message": official_reminder_message(family, balance),
                "url": whatsapp_url(family, balance),
                "remaining": balance.remaining,
                "prior": balance.prior_remaining,
                "warn": recently_contacted(family),
                "position": index + 1,
                "total": len(ids),
            },
        },
    )


@login_required
def reminder_open(request, pk):
    blocked = _staff(request)
    if blocked:
        return blocked
    family = get_object_or_404(Family, pk=pk)
    from .balances import family_balance

    balance = family_balance(family)
    if balance.remaining <= 0 and balance.overdue_amount <= 0:
        return HttpResponseForbidden("لا رصيد مستحق لهذه العائلة.")
    url = whatsapp_url(family, balance)
    if not url:
        return HttpResponseForbidden("لا رقم واتساب صالح لهذه العائلة.")
    text = official_reminder_message(family, balance)
    ReminderLog.objects.create(
        family=family,
        channel=ReminderLog.Channel.WHATSAPP,
        message=text,
        remaining_amount=balance.remaining,
        contacted_by=request.user,
        status="opened",
    )
    write_audit(
        request.user,
        "whatsapp_reminder_opened",
        "reminder_log",
        family.pk,
        new_value={"family": family.pk, "status": "opened"},
        request=request,
    )
    return redirect(url)


@login_required
@require_http_methods(["GET", "POST"])
def reminder_template(request):
    if request.user.role != User.Role.ADMIN:
        return HttpResponseForbidden("تعديل قالب التذكير للمدير فقط.")
    row = current_template()
    error = ""
    if request.method == "POST" and request.POST.get("action") == "test_email":
        if not request.user.email:
            error = "حسابك بلا بريد، لذلك لا يمكن إرسال التجربة."
        else:
            send_mail(
                f"تجربة تذكير — {get_profile().name_ar}",
                render_message(row.body, SAMPLE),
                None,
                [request.user.email],
                fail_silently=False,
            )
            messages.success(request, "أُرسلت رسالة التجربة إلى بريدك.")
            return redirect("finance:reminder_template")
    if request.method == "POST" and request.POST.get("action") != "test_email":
        body = (request.POST.get("body") or "").strip()
        if not body:
            error = "نص الرسالة مطلوب."
        else:
            before = row.body
            if before != body:
                row.body = body
                row.save(update_fields=["body", "updated_at"])
                write_audit(
                    request.user,
                    "reminder_template",
                    "reminder_templates",
                    row.pk,
                    old_value={"body": before},
                    new_value={"body": body},
                    request=request,
                )
            _save_settings(request)
            messages.success(request, "حُفظ قالب التذكير.")
            return redirect("finance:reminder_template")
    preview_body = request.POST.get("body") if error else row.body
    return render(
        request,
        "finance/reminder_template.html",
        {
            "active": "fees",
            "template": row,
            "preview": render_message(preview_body, SAMPLE),
            "error": error,
            "quiet_days": reminder_setting("reminder_quiet_days"),
            "email_enabled": reminder_setting("reminder_email_enabled") == "1",
            "days_before": reminder_setting("reminder_email_days_before"),
            "days_after": reminder_setting("reminder_email_days_after"),
            "country_code": reminder_setting("whatsapp_country_code"),
        },
    )


def _save_settings(request):
    values = {
        "whatsapp_country_code": (request.POST.get("country_code") or DEFAULTS["whatsapp_country_code"]).strip(),
        "reminder_quiet_days": (request.POST.get("quiet_days") or DEFAULTS["reminder_quiet_days"]).strip(),
        "reminder_email_enabled": "1" if request.POST.get("email_enabled") == "1" else "0",
        "reminder_email_days_before": (request.POST.get("days_before") or DEFAULTS["reminder_email_days_before"]).strip(),
        "reminder_email_days_after": (request.POST.get("days_after") or DEFAULTS["reminder_email_days_after"]).strip(),
    }
    for key, value in values.items():
        if len(value) > 60 or not value:
            continue
        current = SchoolSetting.objects.filter(key=key).first()
        old = None if current is None else current.value
        if old == value:
            continue
        if current is None:
            SchoolSetting.objects.create(key=key, value=value)
        else:
            current.value = value
            current.save(update_fields=["value"])
        write_audit(
            request.user,
            "reminder_setting",
            "school_settings",
            key,
            old_value={"value": old},
            new_value={"value": value},
            request=request,
        )
