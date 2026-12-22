from rest_framework.throttling import UserRateThrottle


class ControlThrottle(UserRateThrottle):
    """Stricter scope for endpoints that place, close or approve trades."""
    scope = "control"