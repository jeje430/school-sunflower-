from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("", views.SchoolLoginView.as_view(), name="login"),
    path("welcome/", views.welcome, name="welcome"),
    path("welcome/invite/", views.staff_invite, name="invite"),
    path("welcome/accounts/<int:pk>/toggle/", views.staff_toggle, name="staff_toggle"),
    path("section/<slug:key>/", views.section, name="section"),
    path("logout/", views.logout_view, name="logout"),
]
