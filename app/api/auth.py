"""The login session flow: /login, /logout.

The rest of the UI trusts nothing here to be logged in; these pages are
the *only* ones served without a session. After a successful login the
browser receives the session cookie and lands where it was heading;
logout clears it.

HTTP-only, SameSite=Lax: the session cookie is not readable from JS and
does not travel on cross-site requests. CSRF for the state-changing
POSTs is handled by the origin check the rest of the app already uses.
CSRF on the login POST itself is covered by the same origin guard.
"""

from __future__ import annotations

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.api.dependencies import check_credentials
from app.api.rate_limit import record_login_failure
from app.services.auth_session import SESSION_TTL, create_session, delete_session

router = APIRouter()

SESSION_COOKIE_NAME = "cronator_session"
# Mirror auth_session's rule here so the cookie outlives nothing the
# server keeps.
SESSION_COOKIE_MAX_AGE = int(SESSION_TTL.total_seconds())


@router.get("/login")
async def login_form(request: Request, error: str | None = None) -> HTMLResponse:
    """The login page itself. No session required — that is its point."""
    resp = _render_login(request, error)
    return resp


@router.post("/login")
async def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
) -> Response:
    """Validate credentials, hand back the session cookie."""
    from app.services.auth_session import purge_expired

    # Reuse the same gate the API's Basic Auth uses, so the lockout and
    # the env fallback behave identically on both paths.
    try:
        await check_credentials(username, password)
    except HTTPException:
        record_login_failure(username)
        return _render_login(request, error="Invalid username or password")

    token = await create_session(username)
    # Housekeeping: expired rows are dead weight once their owner logged
    # in again — but never let a failure here fail the login.
    try:
        await purge_expired()
    except Exception:  # pragma: no cover - defensive
        pass

    redirect_to = request.query_params.get("next") or "/"
    # open-redirect guard: only same-site paths, never a full URL
    if not redirect_to.startswith("/") or redirect_to.startswith("//"):
        redirect_to = "/"

    response = RedirectResponse(redirect_to, status_code=303)
    response.set_cookie(
        SESSION_COOKIE_NAME,
        token,
        max_age=SESSION_COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        # Secure whenever TLS is in play (direct or via the terminating
        # proxy): without it the session token would also travel over
        # any plain-HTTP hop inside the perimeter.
        secure=_request_is_https(request),
    )
    return response


@router.post("/logout")
async def logout(request: Request) -> RedirectResponse:
    """End the session server-side, then drop the cookie."""
    from app.main import logger

    token = request.cookies.get(SESSION_COOKIE_NAME)
    if token:
        await delete_session(token)
        logger.info("session: logged out via /logout")

    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE_NAME, secure=_request_is_https(request))
    return response


def _request_is_https(request: Request) -> bool:
    """True for direct TLS and for TLS terminated at a trusted proxy.

    Mirrors the HSTS decision in SecurityHeadersMiddleware: the app
    itself serves plain HTTP and expects a TLS-terminating proxy in
    front, so X-Forwarded-Proto counts when it says https.
    """
    if request.url.scheme == "https":
        return True
    return request.headers.get("x-forwarded-proto", "").lower() == "https"


def _render_login(request: Request, error: str | None = None) -> HTMLResponse:
    """The login page renders straight from a template, not the basic
    HTML-in-a-string from an early draft: the app already ships Jinja2,
    and escaping an injected error through a hand-built f-string is a
    foot-gun (a user-entered username echoed back in an error message
    would be an XSS).

    Uses the app's shared template environment (request.app.state) rather
    than building a second one: the shared env carries the globals every
    other page gets — `t` and `lang` included — so the login screen
    follows the stored locale instead of silently staying English.
    """
    return request.app.state.templates.TemplateResponse(
        request,
        name="login.html",
        context={"error": error},
    )
