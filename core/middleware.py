from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse


class LoginRateLimitMiddleware:
    """Limits POSTs to the login page per IP. Behind a reverse proxy, REMOTE_ADDR is
    the proxy's address, so configure the proxy to pass the real client address first."""
    PATHS = ("/admin/login/",)

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method == "POST" and request.path in self.PATHS:
            limit = getattr(settings, "LOGIN_RATE_LIMIT", 10)
            window = getattr(settings, "LOGIN_RATE_WINDOW", 600)
            key = f"loginrl:{request.META.get('REMOTE_ADDR', 'unknown')}"
            cache.add(key, 0, window)
            try:
                n = cache.incr(key)
            except ValueError:
                cache.set(key, 1, window)
                n = 1
            if n > limit:
                resp = HttpResponse("Too many login attempts. Try again later.", status=429)
                resp["Retry-After"] = str(window)
                return resp
        return self.get_response(request)