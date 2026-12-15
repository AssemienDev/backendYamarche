"""Commerce : commandes, retours, paiements, promos, réglages, liste d'attente."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, Numeric, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, jsonb_dict, jsonb_list


class PromoCode(TimestampMixin, Base):
    __tablename__ = "promo_codes"

    _field_map = {
        "type": "type",
        "value": "value",
        "active": "active",
        "public": "public",
        "userId": "user_id",
        "userName": "user_name",
        "expiresAt": "expires_at",
        "maxUses": "max_uses",
        "usesCount": "uses_count",
        "usedBy": "used_by",
        "applyToProducts": "apply_to_products",
        "applyToDelivery": "apply_to_delivery",
        "applyToPackaging": "apply_to_packaging",
        "createdBy": "created_by",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    type: Mapped[str] = mapped_column(Text, default="percent", nullable=False)
    value: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    public: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    user_id: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    user_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    max_uses: Mapped[int | None] = mapped_column(Integer, nullable=True)
    uses_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    used_by: Mapped[list[Any]] = jsonb_list()
    # Nullable : valeur historique `null` pour applyToProducts = inclus.
    apply_to_products: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    apply_to_delivery: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    apply_to_packaging: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    created_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class ReferralCode(TimestampMixin, Base):
    __tablename__ = "referral_codes"

    _field_map = {"userId": "user_id", "createdAt": "created_at", "updatedAt": "updated_at"}

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[str] = mapped_column(
        Text, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class SettingsDoc(TimestampMixin, Base):
    """Document unique `settings/app` : tout le contenu en JSONB (configuration flexible)."""

    __tablename__ = "settings"

    _field_map = {"data": "data", "createdAt": "created_at", "updatedAt": "updated_at"}

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class Order(TimestampMixin, Base):
    __tablename__ = "orders"
    __table_args__ = (
        Index("ix_orders_status", "status"),
        Index("ix_orders_user_status", "user_id", "status"),
        Index("ix_orders_courier", "courier_id"),
    )

    _field_map = {
        "userId": "user_id",
        "customerName": "customer_name",
        "phone": "phone",
        "status": "status",
        "paymentStatus": "payment_status",
        "paymentMethod": "payment_method",
        "total": "total",
        "subtotal": "subtotal",
        "discount": "discount",
        "deliveryFee": "delivery_fee",
        "packagingFee": "packaging_fee",
        "prepFee": "prep_fee",
        "paymentFee": "payment_fee",
        "promoCode": "promo_code",
        "pointsUsed": "points_used",
        "referralDiscount": "referral_discount",
        "courierId": "courier_id",
        "deliveryStep": "delivery_step",
        "deliverySlot": "delivery_slot",
        "items": "items",
        "deliveryEvents": "delivery_events",
        "statusHistory": "status_history",
        "statusUpdatedAt": "status_updated_at",
        "statusUpdatedBy": "status_updated_by",
        "stockReserved": "stock_reserved",
        "stockRestored": "stock_restored",
        "promoRestored": "promo_restored",
        "jekoKind": "jeko_kind",
        "jekoPaymentRequestId": "jeko_payment_request_id",
        "jekoReference": "jeko_reference",
        "jekoRedirectUrl": "jeko_redirect_url",
        "jekoMethod": "jeko_method",
        "jekoStatus": "jeko_status",
        "jekoAttempts": "jeko_attempts",
        "jekoStartedAtMs": "jeko_started_at_ms",
        "paidAt": "paid_at",
        "paidBy": "paid_by",
        "refundAmount": "refund_amount",
        "refundPaidAt": "refund_paid_at",
        "refundPaidBy": "refund_paid_by",
        "refundMethod": "refund_method",
        "refundRef": "refund_ref",
        "returnStatus": "return_status",
        "deliveredAt": "delivered_at",
        "deliveryVerified": "delivery_verified",
        "deliveryOverride": "delivery_override",
        "deliveryOverrideReason": "delivery_override_reason",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    customer_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    phone: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    status: Mapped[str] = mapped_column(Text, default="pending", nullable=False)
    payment_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    payment_method: Mapped[str | None] = mapped_column(Text, nullable=True)
    total: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    subtotal: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    discount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    delivery_fee: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    packaging_fee: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    prep_fee: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    payment_fee: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    promo_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    points_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    referral_discount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    courier_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    delivery_step: Mapped[str | None] = mapped_column(Text, nullable=True)
    delivery_slot: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    items: Mapped[list[Any]] = jsonb_list()
    delivery_events: Mapped[list[Any]] = jsonb_list()
    status_history: Mapped[list[Any]] = jsonb_list()
    status_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status_updated_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    stock_reserved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    stock_restored: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    promo_restored: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    jeko_kind: Mapped[str | None] = mapped_column(Text, nullable=True)
    jeko_payment_request_id: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    jeko_reference: Mapped[str | None] = mapped_column(Text, nullable=True)
    jeko_redirect_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    jeko_method: Mapped[str | None] = mapped_column(Text, nullable=True)
    jeko_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    jeko_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    jeko_started_at_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paid_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    refund_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    refund_paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    refund_paid_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    refund_method: Mapped[str | None] = mapped_column(Text, nullable=True)
    refund_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    return_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivery_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    delivery_override: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    delivery_override_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class ReturnDoc(TimestampMixin, Base):
    __tablename__ = "returns"

    _field_map = {
        "orderId": "order_id",
        "userId": "user_id",
        "customerName": "customer_name",
        "phone": "phone",
        "paymentMethod": "payment_method",
        "orderTotal": "order_total",
        "pickupFee": "pickup_fee",
        "pickupFeeCharged": "pickup_fee_charged",
        "items": "items",
        "amount": "amount",
        "refundNet": "refund_net",
        "reason": "reason",
        "details": "details",
        "attachments": "attachments",
        "status": "status",
        "staffNote": "staff_note",
        "reviewedBy": "reviewed_by",
        "reviewedAt": "reviewed_at",
        "clientRespondedAt": "client_responded_at",
        "pickupStartedAt": "pickup_started_at",
        "pickupStartedBy": "pickup_started_by",
        "receivedAt": "received_at",
        "receivedBy": "received_by",
        "refundPaidAt": "refund_paid_at",
        "refundPaidBy": "refund_paid_by",
        "refundMethod": "refund_method",
        "refundRef": "refund_ref",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    order_id: Mapped[str] = mapped_column(Text, ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, unique=True)
    user_id: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    customer_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    phone: Mapped[str | None] = mapped_column(Text, nullable=True)
    payment_method: Mapped[str | None] = mapped_column(Text, nullable=True)
    order_total: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    pickup_fee: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    pickup_fee_charged: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    items: Mapped[list[Any]] = jsonb_list()
    amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    refund_net: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    details: Mapped[str | None] = mapped_column(Text, nullable=True)
    attachments: Mapped[list[Any]] = jsonb_list()
    status: Mapped[str] = mapped_column(Text, default="requested", nullable=False, index=True)
    staff_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    client_responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pickup_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pickup_started_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    received_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    refund_paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    refund_paid_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    refund_method: Mapped[str | None] = mapped_column(Text, nullable=True)
    refund_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class JekoLink(TimestampMixin, Base):
    __tablename__ = "jeko_links"

    _field_map = {
        "orderId": "order_id",
        "userId": "user_id",
        "amountCents": "amount_cents",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    order_id: Mapped[str] = mapped_column(Text, ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    amount_cents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class DeliveryCode(TimestampMixin, Base):
    __tablename__ = "delivery_codes"

    _field_map = {
        "orderId": "order_id",
        "userId": "user_id",
        "codeHash": "code_hash",
        "expiresAt": "expires_at",
        "attempts": "attempts",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    order_id: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    user_id: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    code_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class ParcelLabel(TimestampMixin, Base):
    __tablename__ = "parcel_labels"

    _field_map = {
        "orderId": "order_id",
        "data": "data",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    order_id: Mapped[str | None] = mapped_column(Text, ForeignKey("orders.id", ondelete="CASCADE"), nullable=True, index=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class WaitlistEntry(TimestampMixin, Base):
    __tablename__ = "waitlist"

    _field_map = {
        "email": "email",
        "phone": "phone",
        "name": "name",
        "status": "status",
        "answers": "answers",
        "products": "products",
        "source": "source",
        "claimedBy": "claimed_by",
        "claimedAt": "claimed_at",
        "joinedAt": "joined_at",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    email: Mapped[str | None] = mapped_column(Text, nullable=True, unique=True, index=True)
    phone: Mapped[str | None] = mapped_column(Text, nullable=True)
    name: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, default="pending", nullable=False, index=True)
    answers: Mapped[dict[str, Any]] = jsonb_dict()
    products: Mapped[list[Any]] = jsonb_list()
    source: Mapped[str | None] = mapped_column(Text, nullable=True)
    claimed_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    joined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class AllowedEmail(TimestampMixin, Base):
    __tablename__ = "allowed_emails"

    _field_map = {
        "email": "email",
        "claimedBy": "claimed_by",
        "claimedAt": "claimed_at",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    email: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    claimed_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()
