"""مسارات المشروع. الشاشات الداخلية ستُضاف تطبيقًا تطبيقًا."""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

# عناوين لوحة Django المؤقتة. الواجهة العربية الخاصة بالمدرسة تأتي لاحقًا.
admin.site.site_header = settings.SCHOOL_NAME
admin.site.site_title = settings.SCHOOL_NAME
admin.site.index_title = "لوحة الإدارة المؤقتة"

urlpatterns = [
    path("settings/", include("apps.academics.settings_urls")),
    path("", include("apps.accounts.urls")),
    path("students/", include("apps.students.urls")),
    path("withdrawals/", include("apps.students.withdrawal_urls")),
    path("reports/", include("apps.academics.urls")),
    path("grades/", include("apps.academics.grade_urls")),
    path("grading/", include("apps.academics.grading_urls")),
    path("fees/", include("apps.finance.urls")),
    path("parents/", include("apps.accounts.parent_urls")),
    path("admin/", admin.site.urls),
]

# صور الطلاب وغيرها تُخدَّم من جهاز التطوير فقط. على الخادم يخدمها الويب سيرفر.
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
