"""كتابة أثر التغيير. الأسعار والقواعد والتعديل اليدوي تمر من هنا."""

import ipaddress

from .models import AuditLog


def client_ip(request):
    """أول عنوان في الترويسة، أو عنوان الاتصال إذا لم تُرسل."""
    if request is None:
        return None
    forwarded = (request.META.get("HTTP_X_FORWARDED_FOR") or "").split(",")[0].strip()
    candidate = forwarded or (request.META.get("REMOTE_ADDR") or "").strip()
    if not candidate:
        return None
    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        return None
    return candidate


def write_audit(actor, action, table_name, row_id, payload=None, *, old_value=None, new_value=None, request=None):
    user = actor if getattr(actor, "is_authenticated", False) else None
    details = payload or {}
    if old_value is None and "before" in details:
        old_value = details["before"]
    if new_value is None and "after" in details:
        new_value = details["after"]
    elif new_value is None and "before" not in details and "after" not in details and details:
        new_value = details
    AuditLog.objects.create(
        actor=user,
        actor_role="" if user is None else getattr(user, "role", "") or "",
        ip_address=client_ip(request),
        action=action,
        table_name=table_name,
        row_id="" if row_id is None else str(row_id),
        old_value=old_value,
        new_value=new_value,
        payload=details,
    )
