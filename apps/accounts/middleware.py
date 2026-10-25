"""يثبت دور المستخدم على اتصال قاعدة البيانات، ويمنع أي مسار بلا صلاحية صريحة."""

from django.contrib.auth.views import redirect_to_login
from django.db import connection
from django.http import HttpResponseForbidden
from django.shortcuts import redirect
from django.urls import Resolver404, resolve, reverse

from django.utils import timezone

from .access import MATRIX, PASSWORD_CHANGE, PUBLIC
from .models import User
from .security import session_timeout_minutes


class DatabaseRoleMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        role = ""
        user = getattr(request, "user", None)
        if user is not None and getattr(user, "is_authenticated", False):
            if getattr(user, "role", "") == "admin":
                role = "admin"
        self._set(role)
        try:
            return self.get_response(request)
        finally:
            self._set("")

    def _set(self, role):
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.user_role', %s, false)", [role])


class AccessMiddleware:
    """الرفض هو الأصل. المسار العام الوحيد هو تسجيل الدخول."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path_info or "/"
        if path.startswith("/media/") or path.startswith("/static/"):
            return self.get_response(request)
        if path.startswith("/admin/"):
            return self._admin_site(request)
        try:
            match = resolve(path)
        except Resolver404:
            return self.get_response(request)
        key = (match.namespace, match.url_name)
        if key in PUBLIC:
            return self.get_response(request)
        user = request.user
        if not user.is_authenticated:
            return redirect_to_login(request.get_full_path(), login_url=reverse("accounts:login"))
        if user.must_change_password and key not in PASSWORD_CHANGE:
            return redirect("accounts:password_change")
        allowed = MATRIX.get(key)
        if allowed is None or user.role not in allowed:
            return HttpResponseForbidden("هذه الصفحة غير متاحة لهذا الحساب.")
        request.session.set_expiry(session_timeout_minutes() * 60)
        return self.get_response(request)

    def _admin_site(self, request):
        user = request.user
        if not user.is_authenticated:
            return redirect_to_login(request.get_full_path(), login_url=reverse("accounts:login"))
        if user.role != User.Role.ADMIN:
            return HttpResponseForbidden("لوحة الإدارة للمدير فقط.")
        if user.must_change_password:
            return redirect("accounts:password_change")
        request.session.set_expiry(session_timeout_minutes() * 60)
        return self.get_response(request)


class LastSeenMiddleware:
    """يحدّث آخر نشاط مرة في الدقيقة على الأكثر. وقت آخر كتابة يبقى في الجلسة."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and getattr(user, "is_authenticated", False):
            now = timezone.now()
            mark = request.session.get("last_seen_mark")
            due = True
            if mark:
                try:
                    previous = timezone.datetime.fromisoformat(mark)
                    if timezone.is_naive(previous):
                        previous = timezone.make_aware(previous, timezone.get_current_timezone())
                    due = (now - previous).total_seconds() >= 60
                except (TypeError, ValueError):
                    due = True
            if due:
                User.objects.filter(pk=user.pk).update(last_seen=now)
                request.session["last_seen_mark"] = now.isoformat()
        return self.get_response(request)
