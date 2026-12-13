"""Normalized Role and User ORM models for RBAC and JWT authentication."""

from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import relationship

from database import Base


class Role(Base):
    """Authorization role (e.g., admin, operator, viewer)."""

    __tablename__ = "roles"

    role_id = Column(Integer, primary_key=True, index=True)
    name = Column(String(32), unique=True, nullable=False, index=True)
    description = Column(String(200), nullable=True)

    users = relationship("User", back_populates="role")


class User(Base):
    """Registered SENTRA user linked to a normalized Role."""

    __tablename__ = "users"
    __table_args__ = (
        Index("ix_users_role_active", "role_id", "is_active"),
    )

    user_id = Column(Integer, primary_key=True, index=True)
    username = Column(String(64), unique=True, nullable=False, index=True)
    email = Column(String(255), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    role_id = Column(Integer, ForeignKey("roles.role_id"), nullable=False, index=True)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    role = relationship("Role", back_populates="users", lazy="joined")
    payments = relationship("PaymentTransaction", back_populates="user")
