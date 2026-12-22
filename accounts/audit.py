from .models import AuditLog


def log_action(request, action, target="", **metadata):
    user = getattr(request, "user", None)
    AuditLog.objects.create(
        user=user if user and user.is_authenticated else None,
        action=action,
        target=target,
        ip_address=request.META.get("REMOTE_ADDR"),
        metadata=metadata,
    )