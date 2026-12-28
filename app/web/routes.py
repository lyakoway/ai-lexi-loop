"""The web client page: ``/`` (the app shell) and ``/static/*``.

No template engine and no build step: ``index.html`` and the ES modules
next to it are served as they are, by the same process as the API. Same
origin matters — the token the page keeps never crosses to another host,
and the Content-Security-Policy allows scripts from this origin only.

The routes stay out of the OpenAPI document: ``/docs`` describes the
API, the page is its client.
"""

from pathlib import Path
from typing import Any

from fastapi import APIRouter
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response

STATIC_DIR = Path(__file__).resolve().parent / "static"

#: The page has no inline script and no inline style (a test keeps it so),
#: so injected markup cannot run with the token in reach.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; base-uri 'none'; form-action 'self'; " "frame-ancestors 'none'"
)

#: ``no-cache`` = revalidate on every load (ETag): after a deploy the
#: browser never keeps running yesterday's ``app.js`` against today's API.
PAGE_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}

router = APIRouter(include_in_schema=False)


class WebStaticFiles(StaticFiles):
    """Static assets that are always revalidated (ETag) before use."""

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response


def static_files() -> WebStaticFiles:
    """The ``/static`` mount of the web client."""
    return WebStaticFiles(directory=STATIC_DIR)


@router.get("/")
async def index() -> FileResponse:
    """The web client shell."""
    return FileResponse(
        STATIC_DIR / "index.html", media_type="text/html", headers=PAGE_HEADERS
    )
