"""Cookie + CSRF for same-origin UI, bearer for scripts. No implicit LAN access."""

from __future__ import annotations

import asyncio
import ipaddress
import os
import secrets
import time
from dataclasses import dataclass
from typing import Literal

from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pdftrans.config.models import ServerSettings

Role = Literal["member", "admin"]
COOKIE = "pdftrans_session"
READ_ONLY = frozenset({"GET", "HEAD", "OPTIONS"})


def loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _local(request: Request) -> bool:
    return bool(request.client and loopback(request.client.host))


def _origin_ok(request: Request) -> bool:
    return request.headers.get("origin") == f"{request.url.scheme}://{request.url.netloc}"


@dataclass(frozen=True)
class Principal:
    role: Role
    csrf: str = ""
    expires: float = 0


class Auth:
    def __init__(self, settings: ServerSettings):
        self.shared = settings.shared
        self.member = os.environ.get(settings.member_token_env or "")
        self.admin = os.environ.get(settings.admin_token_env or "")
        if not loopback(settings.host) and not settings.shared:
            raise ValueError("Non-loopback bindings require explicit shared mode")
        if settings.shared and not (self.member and self.member.strip()):
            raise ValueError("Shared mode requires a configured member token")
        if settings.admin_token_env and not self.admin:
            raise ValueError("Admin token variable is unset")
        if self.member and self.admin and self.member == self.admin:
            raise ValueError("Use different member and admin tokens")
        self.sessions: dict[str, Principal] = {}

    def identify(self, request: Request, token: str) -> Role:
        local = _local(request)
        if not self.shared and not local:
            raise HTTPException(403, "loopback_only")
        if local and not self.shared and not self.admin and not token:
            return "admin"
        if local and self.admin and secrets.compare_digest(token.encode(), self.admin.encode()):
            return "admin"
        if (
            self.shared
            and self.member
            and secrets.compare_digest(token.encode(), self.member.encode())
        ):
            return "member"
        raise HTTPException(401, "authentication_required")

    def login(self, request: Request, response: Response, token: str) -> Principal:
        if not _origin_ok(request):
            raise HTTPException(403, "origin_required")
        role = self.identify(request, token)
        now = time.time()
        for sid, value in list(self.sessions.items()):
            if value.expires < now:
                self.sessions.pop(sid, None)
        self.logout(request, response)
        sid = secrets.token_urlsafe(32)
        principal = Principal(role, secrets.token_urlsafe(32), now + 12 * 3600)
        self.sessions[sid] = principal
        response.set_cookie(
            COOKIE,
            sid,
            httponly=True,
            secure=request.url.scheme == "https",
            samesite="strict",
            max_age=12 * 3600,
            path=request.scope.get("root_path") or "/",
        )
        return principal

    def logout(self, request: Request, response: Response):
        self.sessions.pop(request.cookies.get(COOKIE, ""), None)
        response.delete_cookie(COOKIE, path=request.scope.get("root_path") or "/")

    def authorize(self, request: Request) -> Principal:
        if not self.shared and (not _local(request) or not loopback(request.url.hostname or "")):
            raise HTTPException(403, "loopback_only")
        header = request.headers.get("authorization")
        if header is not None:
            scheme, _, token = header.partition(" ")
            if scheme.lower() != "bearer" or not token.strip():
                raise HTTPException(401, "invalid_authorization")
            return Principal(self.identify(request, token))
        session = self.sessions.get(request.cookies.get(COOKIE, ""))
        if session and session.expires > time.time():
            if session.role == "admin" and not _local(request):
                raise HTTPException(403, "local_admin_only")
            if request.method not in READ_ONLY:
                if not _origin_ok(request) or not secrets.compare_digest(
                    request.headers.get("x-csrf-token", "").encode(), session.csrf.encode()
                ):
                    raise HTTPException(403, "csrf_required")
            return session
        # A loopback script may omit authentication. Browser writes always use a session.
        if request.method not in READ_ONLY and (
            "origin" in request.headers
            or "sec-fetch-site" in request.headers
            or COOKIE in request.cookies
        ):
            raise HTTPException(403, "csrf_required")
        return Principal(self.identify(request, ""))


class Guard:
    """Authenticate before multipart parsing. Bound uploads and each SSE write."""

    def __init__(self, app: ASGIApp, auth: Auth, body_limit: int, write_timeout: float = 10.0):
        self.app, self.auth = app, auth
        self.body_limit, self.write_timeout = body_limit, write_timeout

    def _check_request(self, request: Request, path: str) -> None:
        if path != "/api/v1/session" or request.method != "POST":
            request.state.principal = self.auth.authorize(request)
        elif not self.auth.shared and (
            not _local(request) or not loopback(request.url.hostname or "")
        ):
            raise HTTPException(403, "loopback_only")
        try:
            length = int(request.headers.get("content-length", "0"))
        except ValueError as exc:
            raise HTTPException(400, "invalid_length") from exc
        if length < 0:
            raise HTTPException(400, "invalid_length")
        if length > self.body_limit:
            raise HTTPException(413, "upload_too_large")

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"].removeprefix(scope.get("root_path", ""))
        if not path.startswith("/api/"):
            await self.app(scope, receive, send)
            return
        try:
            self._check_request(Request(scope), path)
        except HTTPException as exc:
            await JSONResponse({"detail": exc.detail}, status_code=exc.status_code)(
                scope, receive, send
            )
            return

        received = 0

        async def limited() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > self.body_limit:
                raise HTTPException(413, "upload_too_large")
            return message

        async def bounded(message: Message):
            if message["type"] == "http.response.start":
                message["headers"].extend(
                    [(b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff")]
                )
            if path.endswith("/events"):
                try:
                    async with asyncio.timeout(self.write_timeout):
                        await send(message)
                except TimeoutError as exc:
                    raise OSError("SSE write timeout") from exc
            else:
                await send(message)

        await self.app(scope, limited, bounded)
