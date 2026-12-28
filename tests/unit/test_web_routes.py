"""The web client page: shell, assets, and the safety rails around them.

The page keeps a personal token in the browser, so these tests pin what
makes that acceptable: scripts and styles from this origin only, no
inline code, no markup built from data, and every referenced asset
actually served.
"""

import re
from collections.abc import AsyncIterator

import pytest_asyncio
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from app.api.app import create_app
from app.web.routes import CONTENT_SECURITY_POLICY, STATIC_DIR
from tests.conftest import UNREACHABLE_DATABASE_URL, make_settings

#: Ways to turn a string into running code or live markup. app.js renders
#: everything through textContent; none of these may come back.
FORBIDDEN_IN_APP_JS = (
    "innerHTML",
    "outerHTML",
    "insertAdjacentHTML",
    "document.write",
    "eval(",
    "new Function(",
)


@pytest_asyncio.fixture
async def client() -> AsyncIterator[AsyncClient]:
    app = create_app(make_settings(database_url=UNREACHABLE_DATABASE_URL))
    async with LifespanManager(app):
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            yield http


def _referenced_assets(html: str) -> list[str]:
    """Local asset URLs the shell references (stylesheets, scripts, icons)."""
    return re.findall(r'(?:href|src)="(/static/[^"]+)"', html)


async def test_index_serves_the_shell_with_security_headers(
    client: AsyncClient,
) -> None:
    response = await client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["cache-control"] == "no-cache"
    assert 'lang="ru"' in response.text
    assert 'id="app"' in response.text


async def test_content_security_policy_trusts_this_origin_only() -> None:
    assert "default-src 'self'" in CONTENT_SECURITY_POLICY
    assert "frame-ancestors 'none'" in CONTENT_SECURITY_POLICY
    for relaxed in ("unsafe-inline", "unsafe-eval", "http:", "https:"):
        assert relaxed not in CONTENT_SECURITY_POLICY


async def test_index_has_no_inline_code(client: AsyncClient) -> None:
    """With a self-only CSP an inline script would be blocked anyway; the
    shell must not drift back towards it when the policy is relaxed."""
    html = (await client.get("/")).text

    script_tags = re.findall(r"<script\b[^>]*>", html)
    assert script_tags, "the shell loads no script at all"
    for tag in script_tags:
        assert 'src="/static/' in tag, tag
        assert 'type="module"' in tag, tag
    assert "<style" not in html
    assert not re.search(r"\son[a-z]+\s*=", html), "inline event handler"


async def test_every_referenced_asset_is_served(client: AsyncClient) -> None:
    html = (await client.get("/")).text
    assets = _referenced_assets(html)
    assert "/static/app.js" in assets
    assert "/static/app.css" in assets

    for asset in assets:
        response = await client.get(asset)
        assert response.status_code == 200, asset
        assert response.headers["cache-control"] == "no-cache", asset
        assert response.headers["x-content-type-options"] == "nosniff", asset
        assert response.content, f"{asset} is empty"


async def test_scripts_are_served_as_javascript(client: AsyncClient) -> None:
    """ES modules only run when the server says the file is JavaScript."""
    for name in ("app.js", "core.js"):
        response = await client.get(f"/static/{name}")
        assert "javascript" in response.headers["content-type"], name


async def test_every_imported_module_exists_on_disk() -> None:
    """A module the shell imports but that is missing is a blank page."""
    app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    imported = re.findall(r'from\s+"(\./[^"]+)"', app_js)

    assert imported, "app.js imports nothing from core.js"
    for path in imported:
        assert (STATIC_DIR / path).is_file(), path


async def test_app_js_never_turns_a_string_into_markup() -> None:
    app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")

    for forbidden in FORBIDDEN_IN_APP_JS:
        assert forbidden not in app_js, forbidden


async def test_page_routes_stay_out_of_the_openapi_document(
    client: AsyncClient,
) -> None:
    paths = (await client.get("/openapi.json")).json()["paths"]

    assert "/" not in paths
    assert not any(path.startswith("/static") for path in paths)


async def test_unknown_paths_are_not_served(client: AsyncClient) -> None:
    assert (await client.get("/nowhere")).status_code == 404
    assert (await client.get("/static/nowhere.js")).status_code == 404


async def test_static_files_cannot_escape_their_directory(
    client: AsyncClient,
) -> None:
    response = await client.get("/static/../pyproject.toml")

    assert response.status_code == 404
    assert "[project]" not in response.text
