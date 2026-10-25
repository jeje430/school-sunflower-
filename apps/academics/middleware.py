"""يفعّل منطقة المدرسة الزمنية على كل طلب."""

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.contrib import admin
from django.utils import timezone

from .profile import DEFAULT_ZONE, get_profile


class SchoolTimezoneMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        name = DEFAULT_ZONE
        try:
            profile = get_profile()
            chosen = (profile.timezone or "").strip() or DEFAULT_ZONE
            ZoneInfo(chosen)
            name = chosen
            if profile.name_ar:
                admin.site.site_header = profile.name_ar
                admin.site.site_title = profile.name_ar
        except (ZoneInfoNotFoundError, Exception):
            name = DEFAULT_ZONE
        timezone.activate(name)
        try:
            return self.get_response(request)
        finally:
            timezone.deactivate()
