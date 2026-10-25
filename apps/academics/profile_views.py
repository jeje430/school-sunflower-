"""شاشة بيانات المدرسة. المدير فقط."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from apps.academics.audit import write_audit
from apps.academics.models import AcademicYear, SchoolProfile, SchoolSetting
from apps.finance.billing import CURRENT_YEAR_KEY

from .profile import (
    ZONES,
    ProfileError,
    clean_email,
    clean_text,
    clean_website,
    clean_zone,
    delete_stored,
    get_profile,
    delete_stamp,
    store_image,
)


def _year_id():
    row = SchoolSetting.objects.filter(key=CURRENT_YEAR_KEY).first()
    return row.value if row else ""


def _snapshot(row, year_id):
    return {
        "name_ar": row.name_ar,
        "name_en": row.name_en,
        "logo": row.logo or "",
        "stamp": row.stamp or "",
        "address": row.address,
        "phones": row.phones,
        "email": row.email,
        "website": row.website,
        "receipt_footer": row.receipt_footer,
        "timezone": row.timezone,
        "date_format": row.date_format,
        "digits": row.digits,
        "current_academic_year_id": year_id or "",
    }


def _save_year(year_id):
    if year_id:
        SchoolSetting.objects.update_or_create(key=CURRENT_YEAR_KEY, defaults={"value": year_id})
    else:
        SchoolSetting.objects.filter(key=CURRENT_YEAR_KEY).delete()


@login_required
def school_profile(request):
    row = SchoolProfile.objects.first() or get_profile()
    error = ""
    if request.method == "POST":
        before = _snapshot(row, _year_id())
        try:
            name_ar = clean_text(request.POST.get("name_ar"), 120)
            name_en = clean_text(request.POST.get("name_en"), 120)
            if not name_ar or not name_en:
                raise ProfileError("اسم المدرسة بالعربية والإنجليزية مطلوب.")
            year_raw = (request.POST.get("academic_year") or "").strip()
            if year_raw and not AcademicYear.objects.filter(pk=year_raw).exists():
                raise ProfileError("السنة الدراسية غير موجودة.")
            email = clean_email(request.POST.get("email"))
            website = clean_website(request.POST.get("website"))
            zone = clean_zone(request.POST.get("timezone"))
            date_format = request.POST.get("date_format") or SchoolProfile.DateFormat.DMY
            digits = request.POST.get("digits") or SchoolProfile.Digits.WESTERN
            if date_format not in SchoolProfile.DateFormat.values:
                raise ProfileError("صيغة التاريخ غير معروفة.")
            if digits not in SchoolProfile.Digits.values:
                raise ProfileError("إعداد الأرقام غير معروف.")
            logo = request.FILES.get("logo")
            stamp = request.FILES.get("stamp")
            logo_name = store_image(logo) if logo else row.logo
            stamp_name = store_image(stamp, private=True) if stamp else row.stamp
        except ProfileError as exc:
            error = exc.message
        else:
            if not row.pk:
                row = SchoolProfile()
            old_logo = row.logo
            old_stamp = row.stamp
            row.name_ar = name_ar
            row.name_en = name_en
            row.address = clean_text(request.POST.get("address"), 400)
            row.phones = clean_text(request.POST.get("phones"), 200)
            row.email = email
            row.website = website
            row.receipt_footer = clean_text(request.POST.get("receipt_footer"), 400)
            row.timezone = zone
            row.date_format = date_format
            row.digits = digits
            row.logo = logo_name or ""
            row.stamp = stamp_name or ""
            row.save()
            if logo and old_logo and old_logo != row.logo:
                delete_stored(old_logo)
            if stamp and old_stamp and old_stamp != row.stamp:
                delete_stamp(old_stamp)
            _save_year(year_raw)
            write_audit(
                request.user,
                "edit_school_profile",
                "school_profile",
                row.pk,
                old_value=before,
                new_value=_snapshot(row, year_raw),
                request=request,
            )
            messages.success(request, "حُفظت بيانات المدرسة.")
            return redirect("academics:profile")
    return render(
        request,
        "academics/profile.html",
        {
            "active": "profile",
            "profile": row,
            "error": error,
            "years": AcademicYear.objects.order_by("-start_year", "name"),
            "current_year": _year_id(),
            "zones": ZONES,
            "date_formats": SchoolProfile.DateFormat.choices,
            "digit_choices": SchoolProfile.Digits.choices,
        },
    )
