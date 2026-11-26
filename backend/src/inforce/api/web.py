"""Serve the built workbench (``web/dist``) from the API, for a one-container deployment.

The API and the single-page app then share one origin: no CORS, one service to host. Routes:

* ``/assets/*``: the bundler's hashed files, cached for a year (their names change with content).
* any other path that is not under ``/api``: a file of the build if one exists at that path
  (``favicon.svg``), otherwise ``index.html``, so client-side routes such as
  ``/documents/ecfr:31/1010.230@2016-12-23`` load the app. ``index.html`` is never cached, so a
  deploy is picked up on the next load.
* ``/api/...`` paths the API does not know stay a JSON 404, never the app's HTML.

Only files inside the build directory are served: a path is resolved and must stay inside it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

ASSET_CACHE = "public, max-age=31536000, immutable"
HTML_CACHE = "no-cache"

# The app loads only its own scripts, styles and data. Inline style attributes are allowed
# because React sets element styles (row positions, indentation); no inline script is.
CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "font-src 'self'",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    )
)
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Frame-Options": "DENY",
}
# The interactive API docs load Swagger UI from a CDN; the app's policy would block them.
_NO_CSP_PREFIXES = ("/api/docs",)


class SecurityHeaders(BaseHTTPMiddleware):
    """Security headers on every response; the content security policy on HTML pages."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        is_html = response.headers.get("content-type", "").startswith("text/html")
        if is_html and not request.url.path.startswith(_NO_CSP_PREFIXES):
            response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        return response


class _ImmutableStaticFiles(StaticFiles):
    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = ASSET_CACHE
        return response


def _not_found(path: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "NOT_FOUND", "message": f"no route /{path}"}}, status_code=404
    )


def mount_workbench(app: FastAPI, static_dir: Path) -> None:
    """Serve the build in ``static_dir`` (must hold ``index.html``). Call after the API routes."""
    root = static_dir.resolve()
    index = root / "index.html"
    if not index.is_file():
        raise FileNotFoundError(f"{index} not found: build the workbench first (npm run build)")
    if (root / "assets").is_dir():
        app.mount("/assets", _ImmutableStaticFiles(directory=root / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def workbench(path: str) -> Response:
        if path == "api" or path.startswith("api/"):
            return _not_found(path)
        if path:
            candidate = (root / path).resolve()
            if candidate.is_file() and candidate.is_relative_to(root) and candidate != index:
                return FileResponse(candidate)
        return FileResponse(index, headers={"Cache-Control": HTML_CACHE})
