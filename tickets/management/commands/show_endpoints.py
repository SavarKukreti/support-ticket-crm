"""List every REST endpoint (HTTP method + path) exposed under /api/."""

import re

from django.core.management.base import BaseCommand
from django.urls import URLPattern, URLResolver, get_resolver

HTTP_METHODS = ["get", "post", "put", "patch", "delete"]


def walk(patterns, prefix=""):
    for p in patterns:
        if isinstance(p, URLResolver):
            yield from walk(p.url_patterns, prefix + str(p.pattern))
        elif isinstance(p, URLPattern):
            yield prefix + str(p.pattern), p.callback


class Command(BaseCommand):
    help = "Print and count the REST API endpoints."

    def handle(self, *args, **opts):
        rows = set()
        for route, callback in walk(get_resolver().url_patterns):
            if not route.startswith("api/") or "format" in route or route in {"api/", "api/^$"}:
                continue
            path = "/" + re.sub(r"\(\?P<(\w+)>[^)]+\)", r"{\1}", route).replace("^", "").replace("$", "")
            if getattr(callback, "actions", None):  # ViewSet route
                methods = [m for m in callback.actions if m in HTTP_METHODS]
            elif hasattr(callback, "cls"):  # APIView / @api_view
                methods = [m for m in HTTP_METHODS if hasattr(callback.cls, m)]
            else:
                continue
            for method in methods:
                rows.add((path, method.upper()))
        for path, method in sorted(rows):
            self.stdout.write(f"{method:<7}{path}")
        self.stdout.write(self.style.SUCCESS(f"\n{len(rows)} endpoints"))
