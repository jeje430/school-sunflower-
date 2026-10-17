"""الصفحة الأولى. لا تعرض بيانات طلاب؛ الهيكل فقط إلى أن نبني الدخول."""

from django.views.generic import TemplateView


class HomeView(TemplateView):
    template_name = "core/home.html"
