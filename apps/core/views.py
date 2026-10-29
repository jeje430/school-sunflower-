"""الصفحة الأولى. لا تعرض بيانات طلاب؛ الهيكل فقط إلى أن نبني الدخول."""

from django.shortcuts import render
from django.views.generic import TemplateView


class HomeView(TemplateView):
    template_name = "core/home.html"


def csrf_failure(request, reason=""):
    """صفحة خطأ CSRF مخصصة باللغة العربية."""
    return render(request, "403.html", status=403)
