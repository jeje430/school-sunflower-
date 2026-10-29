"""بيانات مشتركة لكل القوالب، مثل اسم المدرسة وشعارها."""

from django.conf import settings

from apps.academics.profile import NAME_AR, NAME_EN, get_profile, logo_url


def school(request):
    try:
        profile = get_profile()
        return {
            "school_name": profile.name_ar or NAME_AR,
            "school_name_en": profile.name_en or NAME_EN,
            "school_logo_url": logo_url(profile),
            "school_address": profile.address,
            "school_phones": profile.phones,
            "school_email": profile.email,
            "school_website": profile.website,
        }
    except Exception:
        return {
            "school_name": getattr(settings, "SCHOOL_NAME", NAME_AR),
            "school_name_en": NAME_EN,
            "school_logo_url": "",
            "school_address": "",
            "school_phones": "",
            "school_email": "",
            "school_website": "",
        }


# تبويبات مركز التقارير التي تُبنى منها حالة عنصر القائمة الجانبية.
REPORT_TABS = (
    ("academics", "report_students"),
    ("academics", "report_collections"),
    ("academics", "report_staff"),
)

# صفحات الجذر التي تُفتح من القائمة الجانبية: لا يظهر فيها زر الرجوع.
ROOT_VIEWS = frozenset(
    {
        "accounts:welcome",
        "accounts:users",
        "accounts:guardians",
        "accounts:attendance",
        "accounts:section",
        "students:list",
        "academics:reports_center",
        "grading:grading_home",
        "grading:grading_my_classes",
        "finance:invoices",
        "finance:expenses",
        "settings:home",
    }
)


def navigation(request):
    """يُظهر عنصر القائمة فقط إذا كان للدور تبويب مسموح داخله."""
    user = getattr(request, "user", None)
    match = getattr(request, "resolver_match", None)
    is_root_page = bool(match) and match.view_name in ROOT_VIEWS
    if user is None or not getattr(user, "is_authenticated", False):
        return {"nav_reports": False, "nav_expenses": False, "is_root_page": is_root_page}
    from apps.accounts.access import MATRIX

    def allowed(key):
        roles = MATRIX.get(key, frozenset())
        return bool(roles) and user.has_role(*roles)

    return {
        "nav_reports": any(allowed(key) for key in REPORT_TABS),
        "nav_expenses": allowed(("finance", "expenses")),
        "is_root_page": is_root_page,
    }
