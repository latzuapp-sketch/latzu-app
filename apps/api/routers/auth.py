"""
User authentication and profile REST endpoints.

Consumed by NextAuth.js (credentials + Google OAuth) and the Next.js onboarding route.

Endpoints
---------
POST /api/auth/register            — Create a new account (email + password)
POST /api/auth/login               — Authenticate an existing account
POST /api/auth/sync                — Upsert a Google/OAuth user
GET  /api/users/{id}/profile-type  — Return current profileType (NextAuth JWT refresh)
PUT  /api/users/{id}/onboarding    — Save onboarding answers
"""

import hashlib
import re
import uuid
from datetime import UTC, datetime
from typing import Optional

import bcrypt
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from core.auth import create_token
from core.db import run_query, run_write

router = APIRouter(prefix="/api", tags=["auth"])


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _hash_password(password: str) -> str:
    """bcrypt hash with 12 rounds."""
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()


def _verify_password(plain: str, hashed: str) -> bool:
    """Verify a password against a bcrypt or legacy SHA-256 hash."""
    # Support legacy SHA-256 hashes already in the database
    if len(hashed) == 64 and all(c in "0123456789abcdef" for c in hashed):
        return hashlib.sha256(plain.encode()).hexdigest() == hashed
    try:
        return bcrypt.checkpw(plain.encode(), hashed.encode())
    except Exception:
        return False


def _tenant_from_email(email: str) -> str:
    """Derive a simple tenant slug from the email domain."""
    domain = email.split("@")[-1].split(".")[0]
    return domain or "default"


# ─── Pydantic models ──────────────────────────────────────────────────────────

class RegisterRequest(BaseModel):
    name: str
    email: str
    password: str


class LoginRequest(BaseModel):
    email: str
    password: str


class SyncRequest(BaseModel):
    email: str
    name: str
    google_id: Optional[str] = None
    picture: Optional[str] = None
    access_token: Optional[str] = None
    refresh_token: Optional[str] = None
    provider: str = "google"


class OnboardingRequest(BaseModel):
    profileType: str
    experience: Optional[str] = None
    interests: list[str] = []
    goals: list[str] = []
    # Learning context
    learning_style: Optional[str] = None   # visual | auditivo | lectura | kinestesico
    # Student-specific
    country: Optional[str] = None
    university: Optional[str] = None
    career: Optional[str] = None
    semester: Optional[str] = None
    # Professional / employee
    organization: Optional[str] = None
    role_title: Optional[str] = None
    # WhatsApp
    phone_number: Optional[str] = None


# ─── Helpers ──────────────────────────────────────────────────────────────────

async def _get_user_by_email(email: str) -> Optional[dict]:
    rows = await run_query(
        "MATCH (u:User {email: $email}) "
        "RETURN u.id AS id, u.email AS email, u.name AS name, "
        "u.password_hash AS password_hash, u.profile_type AS profile_type, "
        "u.tenant_id AS tenant_id, u.role AS role, u.picture AS picture",
        {"email": email.lower()},
    )
    return rows[0] if rows else None


async def _get_user_by_id(user_id: str) -> Optional[dict]:
    rows = await run_query(
        "MATCH (u:User {id: $id}) "
        "RETURN u.id AS id, u.email AS email, u.name AS name, "
        "u.profile_type AS profile_type, u.tenant_id AS tenant_id, u.role AS role",
        {"id": user_id},
    )
    return rows[0] if rows else None


async def _upsert_user(
    *,
    user_id: str,
    email: str,
    name: str,
    password_hash: Optional[str] = None,
    google_id: Optional[str] = None,
    picture: Optional[str] = None,
    provider: str = "credentials",
) -> dict:
    now = _now()
    tenant_id = _tenant_from_email(email)
    rows = await run_write(
        "MERGE (u:User {email: $email}) "
        "ON CREATE SET "
        "  u.id = $id, u.name = $name, u.password_hash = $password_hash, "
        "  u.google_id = $google_id, u.picture = $picture, u.provider = $provider, "
        "  u.tenant_id = $tenant_id, u.role = 'user', u.profile_type = null, "
        "  u.created_at = $now, u.updated_at = $now "
        "ON MATCH SET "
        "  u.name = COALESCE($name, u.name), "
        "  u.picture = COALESCE($picture, u.picture), "
        "  u.google_id = COALESCE($google_id, u.google_id), "
        "  u.updated_at = $now "
        "RETURN u.id AS id, u.email AS email, u.name AS name, "
        "u.profile_type AS profile_type, u.tenant_id AS tenant_id, u.role AS role",
        {
            "id": user_id,
            "email": email.lower(),
            "name": name,
            "password_hash": password_hash,
            "google_id": google_id,
            "picture": picture,
            "provider": provider,
            "tenant_id": tenant_id,
            "now": now,
        },
    )
    return rows[0]


def _build_auth_response(user: dict) -> dict:
    """Build the standard auth response including a signed backend JWT."""
    backend_token = create_token(
        user["id"],
        role=user.get("role", "user"),
        tenant_id=user.get("tenant_id", "default"),
    )
    return {
        "user_id": user["id"],
        "email": user["email"],
        "name": user["name"],
        "profile_type": user.get("profile_type"),
        "tenant_id": user.get("tenant_id", "default"),
        "role": user.get("role", "user"),
        "backend_token": backend_token,
    }


# ─── Routes ───────────────────────────────────────────────────────────────────

@router.post("/auth/register", status_code=status.HTTP_201_CREATED)
async def register(body: RegisterRequest):
    """
    Create a new user account with email and password.
    Returns user data + backend JWT. The client should auto-login after registration.
    """
    email = body.email.lower().strip()
    name = body.name.strip()

    if not name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="El nombre no puede estar vacío",
        )
    if len(body.password) < 6:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="La contraseña debe tener al menos 6 caracteres",
        )

    existing = await _get_user_by_email(email)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Ya existe una cuenta con ese email",
        )

    new_id = str(uuid.uuid4())
    user = await _upsert_user(
        user_id=new_id,
        email=email,
        name=name,
        password_hash=_hash_password(body.password),
        provider="credentials",
    )

    return _build_auth_response(user)


@router.post("/auth/login")
async def login(body: LoginRequest):
    """
    Authenticate an existing user with email and password.
    Returns user data + backend JWT consumed by NextAuth.
    """
    email = body.email.lower().strip()
    user = await _get_user_by_email(email)

    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email o contraseña incorrectos",
        )

    stored_hash = user.get("password_hash")
    if not stored_hash or not _verify_password(body.password, stored_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email o contraseña incorrectos",
        )

    return _build_auth_response(user)


@router.post("/auth/sync")
async def sync_user(body: SyncRequest):
    """
    Upsert a user from an OAuth provider (Google).
    Called from NextAuth's signIn callback.
    """
    email = body.email.lower().strip()

    existing = await _get_user_by_email(email)
    user_id = existing["id"] if existing else str(uuid.uuid4())

    user = await _upsert_user(
        user_id=user_id,
        email=email,
        name=body.name,
        google_id=body.google_id,
        picture=body.picture,
        provider=body.provider,
    )

    return _build_auth_response(user)


@router.get("/users/{user_id}/profile-type")
async def get_profile_type(user_id: str):
    """Return the user's current profileType (for NextAuth JWT refresh)."""
    user = await _get_user_by_id(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return {"profile_type": user.get("profile_type")}


@router.put("/users/{user_id}/onboarding")
async def save_onboarding(user_id: str, body: OnboardingRequest):
    """
    Persist onboarding answers to the User node.
    Called by the Next.js /api/user/onboarding route after the onboarding wizard.
    """
    rows = await run_query(
        "MATCH (u:User {id: $id}) RETURN u.id AS id",
        {"id": user_id},
    )
    if not rows:
        raise HTTPException(status_code=404, detail="User not found")

    # Normalize phone: strip everything except digits and leading +
    phone = None
    if body.phone_number:
        digits = re.sub(r"\D", "", body.phone_number)
        phone = digits if digits else None

    now = _now()
    await run_write(
        "MATCH (u:User {id: $id}) "
        "SET u.profile_type    = $profile_type, "
        "    u.experience      = $experience, "
        "    u.interests       = $interests, "
        "    u.goals           = $goals, "
        "    u.learning_style  = $learning_style, "
        "    u.country         = $country, "
        "    u.university      = $university, "
        "    u.career          = $career, "
        "    u.semester        = $semester, "
        "    u.organization    = $organization, "
        "    u.role_title      = $role_title, "
        "    u.phone_number    = $phone_number, "
        "    u.updated_at      = $now",
        {
            "id": user_id,
            "profile_type":   body.profileType,
            "experience":     body.experience,
            "interests":      body.interests,
            "goals":          body.goals,
            "learning_style": body.learning_style,
            "country":        body.country,
            "university":     body.university,
            "career":         body.career,
            "semester":       body.semester,
            "organization":   body.organization,
            "role_title":     body.role_title,
            "phone_number":   phone,
            "now":            now,
        },
    )

    return {
        "success": True,
        "user_id": user_id,
        "profile_type": body.profileType,
    }
