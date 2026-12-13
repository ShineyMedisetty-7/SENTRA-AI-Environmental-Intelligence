"""Normalized subscription plans and payment transaction ORM models."""

from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import relationship

from database import Base


class SubscriptionPlan(Base):
    """Available SENTRA monitoring subscription tiers."""

    __tablename__ = "subscription_plans"

    plan_id = Column(Integer, primary_key=True, index=True)
    code = Column(String(32), unique=True, nullable=False, index=True)
    name = Column(String(100), nullable=False)
    price_cents = Column(Integer, nullable=False)
    currency = Column(String(10), nullable=False, default="USD")
    billing_interval = Column(String(20), nullable=False, default="month")
    description = Column(String(255), nullable=True)

    transactions = relationship("PaymentTransaction", back_populates="plan")


class PaymentTransaction(Base):
    """Transactional payment record for gateway checkout and webhook reconciliation."""

    __tablename__ = "payment_transactions"
    __table_args__ = (
        Index("ix_payments_user_status", "user_id", "status"),
        Index("ix_payments_created_at", "created_at"),
    )

    payment_id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.user_id"), nullable=False, index=True)
    plan_id = Column(
        Integer, ForeignKey("subscription_plans.plan_id"), nullable=False, index=True
    )
    external_ref = Column(String(128), unique=True, nullable=False, index=True)
    idempotency_key = Column(String(128), unique=True, nullable=False)
    amount_cents = Column(Integer, nullable=False)
    currency = Column(String(10), nullable=False, default="USD")
    status = Column(String(32), nullable=False, default="pending")
    provider = Column(String(32), nullable=False, default="stripe_sim")
    created_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    user = relationship("User", back_populates="payments")
    plan = relationship("SubscriptionPlan", back_populates="transactions", lazy="joined")
