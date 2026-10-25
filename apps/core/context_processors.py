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
