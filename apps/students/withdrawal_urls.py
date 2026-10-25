from django.urls import path

from . import withdrawal_views

app_name = "withdrawals"

urlpatterns = [
    path("", withdrawal_views.withdrawal_list, name="withdrawal_list"),
    path("new/", withdrawal_views.withdrawal_create, name="withdrawal_create"),
    path("policy/", withdrawal_views.withdrawal_policy, name="withdrawal_policy"),
    path("<int:pk>/", withdrawal_views.withdrawal_case, name="withdrawal_case"),
    path("<int:pk>/save/", withdrawal_views.withdrawal_save, name="withdrawal_save"),
    path("<int:pk>/adjust/", withdrawal_views.withdrawal_adjust, name="withdrawal_adjust"),
    path("<int:pk>/ready/", withdrawal_views.withdrawal_ready, name="withdrawal_ready"),
    path("<int:pk>/approve/", withdrawal_views.withdrawal_approve, name="withdrawal_approve"),
    path("<int:pk>/credit/", withdrawal_views.withdrawal_credit, name="withdrawal_credit"),
    path("<int:pk>/complete/", withdrawal_views.withdrawal_complete, name="withdrawal_complete"),
    path("<int:pk>/cancel/", withdrawal_views.withdrawal_cancel, name="withdrawal_cancel"),
    path("<int:pk>/reinstate/", withdrawal_views.withdrawal_reinstate, name="withdrawal_reinstate"),
    path("<int:pk>/refund/", withdrawal_views.withdrawal_refund, name="withdrawal_refund"),
    path("refunds/<int:pk>/approve/", withdrawal_views.withdrawal_refund_approve, name="withdrawal_refund_approve"),
    path("refunds/<int:pk>/cancel/", withdrawal_views.withdrawal_refund_cancel, name="withdrawal_refund_cancel"),
    path("refunds/<int:pk>/voucher/", withdrawal_views.withdrawal_voucher, name="withdrawal_voucher"),
]
