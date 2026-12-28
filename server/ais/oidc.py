"""OIDC login (Authlib) behind a config flag. **Stub until configured and not yet
exercised against a real provider.**

Set all of ``AIS_OIDC_ISSUER`` (the issuer URL; its
``/.well-known/openid-configuration`` is fetched), ``AIS_OIDC_CLIENT_ID``,
``AIS_OIDC_CLIENT_SECRET`` and ``AIS_SECRET_KEY`` (signs the login-flow session
cookie) to enable ``GET /api/v1/auth/oidc/login`` → provider → ``…/callback``, which
maps the ID token's ``email`` to a user (auto-provisioned with
``AIS_OIDC_DEFAULT_ROLE``, default ``viewer``, when ``AIS_OIDC_AUTO_PROVISION`` is
``1``) and answers with a session bearer token. Unconfigured, both routes answer 501.

``/login?ui=1`` (the web UI's button) makes the callback answer with a small HTML page
that puts the session into the tab's ``sessionStorage`` (key ``ais.session``, as
``web/src/api.ts`` reads it) and goes to ``/``, instead of the JSON body; the token never
travels in a URL. Like the rest of this module, unverified against a real provider.
"""

from __future__ import annotations

import json
import os
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ais import apimodels as m
from ais import auth
from ais.db import DbSession
from ais.models import Role, User
from ais.openapi import op

router = APIRouter(prefix="/api/v1/auth/oidc")

_REQUIRED = ("AIS_OIDC_ISSUER", "AIS_OIDC_CLIENT_ID", "AIS_OIDC_CLIENT_SECRET", "AIS_SECRET_KEY")


def configured() -> bool:
    return all(os.environ.get(k) for k in _REQUIRED)


_oauth = None


def _client():
    global _oauth
    if _oauth is None:
        try:
            from authlib.integrations.starlette_client import OAuth
        except ImportError as exc:  # pragma: no cover - optional extra
            raise HTTPException(501, "OIDC needs the 'oidc' extra: pip install 'ansible-inventory-system[oidc]'") from exc
        _oauth = OAuth()
        _oauth.register(
            "oidc",
            client_id=os.environ["AIS_OIDC_CLIENT_ID"],
            client_secret=os.environ["AIS_OIDC_CLIENT_SECRET"],
            server_metadata_url=os.environ["AIS_OIDC_ISSUER"].rstrip("/") + "/.well-known/openid-configuration",
            client_kwargs={"scope": "openid email profile"},
        )
    return _oauth.oidc


def _not_configured() -> None:
    if not configured():
        raise HTTPException(501, "OIDC is not configured (set AIS_OIDC_ISSUER, AIS_OIDC_CLIENT_ID, AIS_OIDC_CLIENT_SECRET, AIS_SECRET_KEY)")


def ui_handoff(session_info: dict[str, Any]) -> HTMLResponse:
    """Page that stores the session for the web UI and redirects to it. The JSON is
    escaped so no value can close the script element."""
    payload = json.dumps(session_info, default=str).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    html = (
        "<!doctype html><meta charset=utf-8><title>Signing in</title>"
        f"<script>sessionStorage.setItem('ais.session', JSON.stringify({payload}));location.replace('/');</script>"
        "<noscript>Signing in needs JavaScript.</noscript>"
    )
    return HTMLResponse(html, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.get("/login", **op("oidc_login", "Start single sign-on (redirects)", "Sign in", errors=(501,)))
async def oidc_login(request: Request, ui: bool = False):
    _not_configured()
    request.session["ais_ui"] = ui
    redirect_uri = os.environ.get("AIS_OIDC_REDIRECT_URL") or str(request.url_for("oidc_callback"))
    return await _client().authorize_redirect(request, redirect_uri)


@router.get("/callback", name="oidc_callback", **op("oidc_callback", "Finish single sign-on (called by the identity provider)", "Sign in", m.SessionOut, errors=(401, 403, 501)))
async def oidc_callback(request: Request, session: Session = DbSession):
    _not_configured()
    token = await _client().authorize_access_token(request)
    claims = token.get("userinfo") or {}
    email = (claims.get("email") or "").strip().lower()
    if not email:
        raise HTTPException(401, "OIDC token carries no email claim")
    user = session.scalar(select(User).where(User.email == email))
    if user is None:
        if os.environ.get("AIS_OIDC_AUTO_PROVISION", "0") != "1":
            raise HTTPException(403, "unknown user; auto-provisioning is off")
        role = Role(os.environ.get("AIS_OIDC_DEFAULT_ROLE", "viewer"))
        user = auth.create_user(session, email, role=role, display_name=claims.get("name"), auth_source="oidc")
    if not user.is_active:
        raise HTTPException(403, "user is disabled")
    plaintext, row = auth.create_token(session, user, name="oidc session", kind="session", expires_at=auth._now() + auth.session_ttl())
    out = {"token": plaintext, "expires_at": row.expires_at, "role": user.role.value, "email": user.email}
    if request.session.pop("ais_ui", False):
        return ui_handoff(out)
    return out
