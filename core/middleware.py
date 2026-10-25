"""Development-only middleware."""

from __future__ import annotations

from django.conf import settings


class NoStoreHtmlMiddleware:
    """Keep the browser from showing a stale page after a code change.

    The dev server sends no cache validators, so phones and tablets can hang on
    to an old page even after a refresh. Only active while DEBUG is on.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if settings.DEBUG and response.get("Content-Type", "").startswith("text/html"):
            response["Cache-Control"] = "no-store"
        return response
