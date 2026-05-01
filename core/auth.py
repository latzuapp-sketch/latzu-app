"""JWT authentication for Latzu backends.

Flow:
  1. POST /api/auth/login (or /sync) → backend issues a signed JWT (HS256)
  2. Frontend stores the token in the NextAuth session
  3. Apollo Client sends "Authorization: Bearer <token>" on every request
  4. Both GraphQL services call get_context() which verifies the token and
     injects a CurrentUser into the Strawberry resolver context
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from fastapi import HTTPException, Request, status
from starlette.websockets import WebSocket

from core.config import get_settings

_TOKEN_EXPIRE_DAYS = 30
_ALGORITHM = "HS256"


@dataclass
class CurrentUser:
    user_id: str
    role: str
    tenant_id: str


def create_token(user_id: str, role: str = "user", tenant_id: str = "default") -> str:
    """Return a signed HS256 JWT for the given user."""
    settings = get_settings()
    payload = {
        "sub": user_id,
        "role": role,
        "tenant_id": tenant_id,
        "iat": datetime.now(UTC),
        "exp": datetime.now(UTC) + timedelta(days=_TOKEN_EXPIRE_DAYS),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=_ALGORITHM)


def verify_token(token: str) -> CurrentUser:
    """Decode and validate a backend JWT.  Raises HTTP 401 on any failure."""
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token expirado",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except jwt.InvalidTokenError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token inválido",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return CurrentUser(
        user_id=payload["sub"],
        role=payload.get("role", "user"),
        tenant_id=payload.get("tenant_id", "default"),
    )


async def get_current_user(request: Request) -> CurrentUser:
    """FastAPI dependency — extracts and validates the Bearer token."""
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authorization header requerido (Bearer <token>)",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = auth_header.removeprefix("Bearer ").strip()
    return verify_token(token)


async def get_context(request: Request = None) -> dict:  # type: ignore[assignment]
    """Strawberry context_getter — works for HTTP requests and WebSocket subscriptions.

    FastAPI injects `request` for HTTP calls. For WebSocket connections Strawberry
    calls context_getter() with no arguments, so `request` defaults to None and
    we return an anonymous context (subscriptions authenticate via input.user_profile).

    Every GraphQL resolver can access the authenticated user via:
        user: CurrentUser | None = info.context["user"]
    """
    if request is None:
        return {"user": None}

    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return {"user": None, "request": request}

    token = auth_header.removeprefix("Bearer ").strip()
    try:
        user = verify_token(token)
    except HTTPException:
        user = None

    return {"user": user, "request": request}


def require_user(info) -> CurrentUser:
    """Extract the authenticated user from a Strawberry resolver context.
    Raises PermissionError if the request is unauthenticated."""
    user = info.context.get("user")
    if user is None:
        raise PermissionError("Authentication required")
    return user
