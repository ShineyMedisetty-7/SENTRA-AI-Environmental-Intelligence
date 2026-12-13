"""Authentication, registration, JWT issuance/revocation, and RBAC user management."""

from __future__ import annotations

import re
import time

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from core.redis_client import redis_store
from core.security import (
    bearer_scheme,
    create_access_token,
    decode_access_token,
    get_current_user,
    hash_password,
    require_roles,
    verify_password,
)
from database import db_transaction, get_db
from models.user import Role, User

router = APIRouter(prefix="/auth", tags=["Authentication & RBAC"])

EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=8, max_length=128)
    role: str = Field(default="viewer")

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not EMAIL_REGEX.match(cleaned):
            raise ValueError("Invalid email address format.")
        return cleaned

    @field_validator("password")
    @classmethod
    def validate_password_strength(cls, value: str) -> str:
        if not re.search(r"[A-Za-z]", value) or not re.search(r"\d", value):
            raise ValueError(
                "Password must contain at least one letter and one digit."
            )
        return value

    @field_validator("role")
    @classmethod
    def validate_requested_role(cls, value: str) -> str:
        normalized = value.strip().lower()
        # Self-registration is restricted to non-privileged roles; admin elevation requires an admin.
        if normalized not in {"viewer", "operator"}:
            raise ValueError("Self-registration role must be 'viewer' or 'operator'.")
        return normalized


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1, max_length=128)


class RoleUpdateRequest(BaseModel):
    role: str = Field(min_length=3, max_length=32)

    @field_validator("role")
    @classmethod
    def validate_role(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"admin", "operator", "viewer"}:
            raise ValueError("Role must be one of: admin, operator, viewer.")
        return normalized


def serialize_user(user: User) -> dict:
    return {
        "user_id": user.user_id,
        "username": user.username,
        "email": user.email,
        "role": user.role.name if user.role else "viewer",
        "is_active": user.is_active,
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


@router.post("/register", status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, db: Session = Depends(get_db)):
    existing = (
        db.query(User)
        .filter(
            (User.username == payload.username.strip()) | (User.email == payload.email)
        )
        .first()
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username or email is already registered.",
        )

    role_obj = db.query(Role).filter(Role.name == payload.role).first()
    if role_obj is None:
        role_obj = Role(name=payload.role, description=f"{payload.role} role")
        db.add(role_obj)
        db.flush()

    with db_transaction(db):
        user = User(
            username=payload.username.strip(),
            email=payload.email,
            password_hash=hash_password(payload.password),
            role_id=role_obj.role_id,
            is_active=True,
        )
        db.add(user)
        db.flush()

    db.refresh(user)
    token, claims = create_access_token(user)
    return {
        "status": "success",
        "access_token": token,
        "token_type": "bearer",
        "expires_at": claims["exp"],
        "user": serialize_user(user),
    }


@router.post("/login")
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    identifier = payload.username.strip()
    user = (
        db.query(User)
        .filter((User.username == identifier) | (User.email == identifier.lower()))
        .first()
    )

    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is disabled.",
        )

    token, claims = create_access_token(user)
    return {
        "status": "success",
        "access_token": token,
        "token_type": "bearer",
        "expires_at": claims["exp"],
        "user": serialize_user(user),
    }


@router.post("/logout")
def logout(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    current_user: User = Depends(get_current_user),
):
    if credentials and credentials.credentials:
        claims = decode_access_token(credentials.credentials)
        jti = claims.get("jti")
        exp = int(claims.get("exp", 0))
        ttl = max(60, exp - int(time.time()))
        if jti:
            redis_store.revoke_jti(jti, ttl)
    return {
        "status": "success",
        "message": f"User '{current_user.username}' logged out and token revoked.",
    }


@router.get("/me")
def me(current_user: User = Depends(get_current_user)):
    return {"status": "success", "user": serialize_user(current_user)}


@router.get("/users")
def list_users(
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin")),
):
    users = db.query(User).join(Role).order_by(User.user_id.asc()).all()
    return {
        "status": "success",
        "count": len(users),
        "users": [serialize_user(u) for u in users],
    }


@router.patch("/users/{user_id}/role")
def update_user_role(
    user_id: int,
    payload: RoleUpdateRequest,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin")),
):
    user = db.query(User).filter(User.user_id == user_id).first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User not found."
        )
    role_obj = db.query(Role).filter(Role.name == payload.role).first()
    if role_obj is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Role not found."
        )
    with db_transaction(db):
        user.role_id = role_obj.role_id
    db.refresh(user)
    return {"status": "success", "user": serialize_user(user)}
