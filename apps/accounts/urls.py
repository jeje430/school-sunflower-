from django.urls import path

from . import staff_views, views

app_name = "accounts"

urlpatterns = [
    path("", views.SchoolLoginView.as_view(), name="login"),
    path("welcome/", views.welcome, name="welcome"),
    path("users/", staff_views.users_page, name="users"),
    path("users/reveal/", staff_views.user_reveal, name="user_reveal"),
    path("users/<int:pk>/toggle/", staff_views.staff_toggle, name="staff_toggle"),
    path("users/<int:pk>/reset/", staff_views.user_reset, name="user_reset"),
    path("users/<int:pk>/unlock/", staff_views.user_unlock, name="user_unlock"),
    path("password/", staff_views.password_change, name="password_change"),
    path("attendance/", staff_views.attendance, name="attendance"),
    path("section/<slug:key>/", views.section, name="section"),
    path("logout/", views.logout_view, name="logout"),
]
