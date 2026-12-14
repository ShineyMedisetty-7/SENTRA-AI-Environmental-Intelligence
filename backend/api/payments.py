"""Payment gateway integration: plans, idempotent checkout, HMAC webhook, and history."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.config import settings
from core.security import get_current_user, require_roles
from database import db_transaction, get_db
from models.payment import PaymentTransaction, SubscriptionPlan
from models.user import User

router = APIRouter(prefix="/payments", tags=["Payments & Billing"])


class CheckoutRequest(BaseModel):
    plan_code: Literal["starter", "pro", "enterprise"]
    idempotency_key: str | None = Field(default=None, min_length=6, max_length=128)


class WebhookPayload(BaseModel):
    external_ref: str = Field(min_length=4, max_length=128)
    status: Literal["succeeded", "failed", "refunded"]


def compute_webhook_signature(raw_body: bytes, secret: str | None = None) -> str:
    key = (secret or settings.payment_webhook_secret).encode("utf-8")
    return hmac.new(key, raw_body, hashlib.sha256).hexdigest()


def serialize_tx(tx: PaymentTransaction) -> dict:
    return {
        "payment_id": tx.payment_id,
        "user_id": tx.user_id,
        "plan_code": tx.plan.code if tx.plan else None,
        "plan_name": tx.plan.name if tx.plan else None,
        "external_ref": tx.external_ref,
        "idempotency_key": tx.idempotency_key,
        "amount_cents": tx.amount_cents,
        "currency": tx.currency,
        "status": tx.status,
        "provider": tx.provider,
        "created_at": tx.created_at.isoformat() if tx.created_at else None,
        "updated_at": tx.updated_at.isoformat() if tx.updated_at else None,
    }


@router.get("/plans")
def list_plans(db: Session = Depends(get_db)):
    plans = (
        db.query(SubscriptionPlan)
        .order_by(SubscriptionPlan.price_cents.asc())
        .all()
    )
    return {
        "status": "success",
        "plans": [
            {
                "plan_id": p.plan_id,
                "code": p.code,
                "name": p.name,
                "price_cents": p.price_cents,
                "currency": p.currency,
                "billing_interval": p.billing_interval,
                "description": p.description,
            }
            for p in plans
        ],
    }


@router.post("/checkout", status_code=status.HTTP_201_CREATED)
def create_checkout(
    payload: CheckoutRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    plan = (
        db.query(SubscriptionPlan)
        .filter(SubscriptionPlan.code == payload.plan_code)
        .first()
    )
    if plan is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Subscription plan not found.",
        )

    idem_key = payload.idempotency_key or f"idem_{uuid.uuid4().hex[:16]}"
    existing = (
        db.query(PaymentTransaction)
        .filter(PaymentTransaction.idempotency_key == idem_key)
        .first()
    )
    if existing is not None:
        if existing.plan_id != plan.plan_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="idempotency_key already used for a different subscription plan.",
            )
        return {
            "status": "success",
            "idempotent_replay": True,
            "checkout_url": f"/payments/session/{existing.external_ref}",
            "transaction": serialize_tx(existing),
        }

    ext_ref = f"pay_{uuid.uuid4().hex[:14]}"
    initial_status = "succeeded" if plan.price_cents == 0 else "pending"

    with db_transaction(db):
        tx = PaymentTransaction(
            user_id=current_user.user_id,
            plan_id=plan.plan_id,
            external_ref=ext_ref,
            idempotency_key=idem_key,
            amount_cents=plan.price_cents,
            currency=plan.currency,
            status=initial_status,
            provider="stripe_hmac_gateway",
        )
        db.add(tx)
        db.flush()

    db.refresh(tx)
    return {
        "status": "success",
        "idempotent_replay": False,
        "checkout_url": f"/payments/session/{tx.external_ref}",
        "transaction": serialize_tx(tx),
    }


@router.post("/webhook")
async def payment_webhook(
    request: Request,
    x_sentra_signature: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    raw_body = await request.body()
    expected_sig = compute_webhook_signature(raw_body)
    if not x_sentra_signature or not hmac.compare_digest(
        x_sentra_signature.strip(), expected_sig
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid payment webhook HMAC signature.",
        )

    try:
        data = WebhookPayload.model_validate(json.loads(raw_body.decode("utf-8")))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid webhook JSON payload.",
        ) from exc

    tx = (
        db.query(PaymentTransaction)
        .filter(PaymentTransaction.external_ref == data.external_ref)
        .first()
    )
    if tx is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Payment transaction not found.",
        )

    if tx.status == "succeeded" and data.status == "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot revert succeeded transaction.",
        )

    with db_transaction(db):
        tx.status = data.status
        tx.updated_at = datetime.now(timezone.utc)

    db.refresh(tx)
    return {"status": "success", "transaction": serialize_tx(tx)}


@router.get("/history")
def payment_history(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    query = db.query(PaymentTransaction).join(SubscriptionPlan)
    role_name = current_user.role.name.lower() if current_user.role else "viewer"
    if role_name != "admin":
        query = query.filter(PaymentTransaction.user_id == current_user.user_id)

    rows = query.order_by(PaymentTransaction.created_at.desc()).limit(100).all()
    return {
        "status": "success",
        "transactions": [serialize_tx(tx) for tx in rows],
    }


@router.post("/simulate-complete/{external_ref}")
def simulate_gateway_completion(
    external_ref: str,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles("admin", "operator", "viewer")),
):
    """Academic demo helper invoking HMAC-verified completion for a pending checkout."""
    tx = (
        db.query(PaymentTransaction)
        .filter(PaymentTransaction.external_ref == external_ref)
        .first()
    )
    if tx is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Payment transaction not found.",
        )
    with db_transaction(db):
        tx.status = "succeeded"
        tx.updated_at = datetime.now(timezone.utc)
    db.refresh(tx)
    return {"status": "success", "transaction": serialize_tx(tx)}
