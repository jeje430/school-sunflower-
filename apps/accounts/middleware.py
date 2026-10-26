"""يثبت دور المستخدم على اتصال قاعدة البيانات، ويمنع أي مسار بلا صلاحية صريحة."""

import time

from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.contrib.auth.views import redirect_to_login
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import connection
from django.http import HttpResponseForbidden
from django.shortcuts import redirect
from django.urls import Resolver404, resolve, reverse
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.utils.http import http_date

from .access import MATRIX, PASSWORD_CHANGE, PUBLIC
from .models import User
from .security import session_timeout_minutes

PARENT_SESSION_COOKIE = "parent_sessionid"


class SplitSessionMiddleware(SessionMiddleware):
    """جلسة الموظفين في sessionid، وجلسة أولياء الأمور في parent_sessionid.

    الصفحة تقرأ جلستها أولًا. إن كانت فارغة وفي المتصفح جلسة الطرف الآخر فقط،
    تُستخدم تلك الجلسة للرفض (403) دون نسخها إلى كعكة الطرف الآخر.
    صفحات الدخول والخروج وتغيير الرمز لا تقرأ جلسة الطرف الآخر.
    """

    def process_request(self, request):
        path = request.path_info or "/"
        own = self._cookie_name(path)
        request.session_cookie_name = own
        request.session_is_fallback = False
        primary = self.SessionStore(request.COOKIES.get(own))
        if self._allow_fallback(path) and not primary.get(SESSION_KEY):
            other = (
                settings.SESSION_COOKIE_NAME
                if own == PARENT_SESSION_COOKIE
                else PARENT_SESSION_COOKIE
            )
            secondary = self.SessionStore(request.COOKIES.get(other))
            if secondary.get(SESSION_KEY):
                request.session = secondary
                request.session_is_fallback = True
                return
        request.session = primary

    def process_response(self, request, response):
        if getattr(request, "session_is_fallback", False):
            patch_vary_headers(response, ("Cookie",))
            return response
        cookie_name = getattr(request, "session_cookie_name", settings.SESSION_COOKIE_NAME)
        try:
            accessed = request.session.accessed
            modified = request.session.modified
            empty = request.session.is_empty()
        except AttributeError:
            return response
        if cookie_name in request.COOKIES and empty:
            response.delete_cookie(
                cookie_name,
                path=settings.SESSION_COOKIE_PATH,
                domain=settings.SESSION_COOKIE_DOMAIN,
                samesite=settings.SESSION_COOKIE_SAMESITE,
            )
            patch_vary_headers(response, ("Cookie",))
        else:
            if accessed:
                patch_vary_headers(response, ("Cookie",))
            if (modified or settings.SESSION_SAVE_EVERY_REQUEST) and not empty:
                if request.session.get_expire_at_browser_close():
                    max_age = None
                    expires = None
                else:
                    max_age = request.session.get_expiry_age()
                    expires = http_date(time.time() + max_age)
                if response.status_code < 500:
                    request.session.save()
                    response.set_cookie(
                        cookie_name,
                        request.session.session_key,
                        max_age=max_age,
                        expires=expires,
                        domain=settings.SESSION_COOKIE_DOMAIN,
                        path=settings.SESSION_COOKIE_PATH,
                        secure=settings.SESSION_COOKIE_SECURE or None,
                        httponly=settings.SESSION_COOKIE_HTTPONLY or None,
                        samesite=settings.SESSION_COOKIE_SAMESITE,
                    )
        return response

    @staticmethod
    def _cookie_name(path):
        if path.startswith("/parents/"):
            return PARENT_SESSION_COOKIE
        return settings.SESSION_COOKIE_NAME

    @staticmethod
    def _allow_fallback(path):
        return path not in {"/", "/parents/login/"}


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
        parent_site = match.namespace == "parents"
        if parent_site:
            if not user.is_authenticated:
                return redirect_to_login(request.get_full_path(), login_url=reverse("parents:login"))
            if user.role != User.Role.GUARDIAN:
                return HttpResponseForbidden("هذه الصفحة غير متاحة لهذا الحساب.")
            if user.must_change_password and key not in {("parents", "password_change"), ("parents", "logout")}:
                return redirect("parents:password_change")
        else:
            if not user.is_authenticated:
                return redirect_to_login(request.get_full_path(), login_url=reverse("accounts:login"))
            if user.role == User.Role.GUARDIAN:
                return HttpResponseForbidden("هذه الصفحة غير متاحة لهذا الحساب.")
            if user.must_change_password and key not in PASSWORD_CHANGE:
                return redirect("accounts:password_change")
        allowed = MATRIX.get(key)
        if allowed is None or not user.has_role(*allowed):
            return HttpResponseForbidden("هذه الصفحة غير متاحة لهذا الحساب.")
        if not getattr(request, "session_is_fallback", False):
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
