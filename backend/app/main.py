from __future__ import annotations

import asyncio
import base64
import csv
import hashlib
import hmac
import secrets
import io
import json
import logging
import re
import smtplib
import ssl
import threading
import time
from collections import defaultdict
from contextvars import ContextVar
from email.message import EmailMessage
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Annotated, Literal, Optional, Sequence
from urllib.parse import quote, urlparse
import urllib.error
import urllib.request

from fastapi import Cookie, Depends, FastAPI, File, Header, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
import bcrypt
from jose import jwt
from pydantic import AliasChoices, BaseModel, ConfigDict, EmailStr, Field, field_validator
from pydantic_settings import BaseSettings
from sqlalchemy import Date as SA_Date
from sqlalchemy import DateTime
from sqlalchemy import Enum as SAEnum
from sqlalchemy import Boolean, Integer, UniqueConstraint
from sqlalchemy import ForeignKey, Index
from sqlalchemy import String
from sqlalchemy import Text
from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker
from sqlalchemy.types import Numeric


class Settings(BaseSettings):
    ENV: str = "development"
    PORT: int = 8000

    DATABASE_URL: str = "sqlite:///./data/app.db"

    # Fully arbitrary SQL maintenance endpoint token (Bearer). Keep empty to disable endpoint.
    MAINT_TOKEN: str = ""

    JWT_SECRET: str = "change-me-in-production"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_MINUTES: int = 1440
    # Opt-in "Keep me logged in" lifetime. Not extended on later requests.
    KEEP_ME_LOGGED_IN_DAYS: int = 30
    CORS_ORIGINS: str = ""
    # Comma-separated emails with platform-wide admin access (user admin console, cross-family).
    PLATFORM_ADMIN_EMAILS: str = "tracy.zeidler@gmail.com,holt.zeidler@gmail.com"
    # Staging only: when set, only these emails may register, log in, or request password reset.
    # Leave empty on production. Use test addresses (e.g. you+staging@gmail.com), not production accounts.
    STAGING_AUTH_EMAIL_ALLOWLIST: str = ""
    # Staging only: one shared password that replaces the email allowlist. Empty keeps the allowlist.
    # Ignored outside staging. Never commit or log the value.
    STAGING_ACCESS_PASSWORD: str = ""
    # Public URL of the web app (no trailing slash), e.g. https://app.example.com or https://user.github.io/repo
    # Used in family invite emails. If unset, the API uses the Origin header from the browser when the owner sends an invite.
    APP_PUBLIC_BASE_URL: str = ""
    # Neon (or other) host labels used to keep staging off production data.
    # The staging API and staging cron refuse to start unless DATABASE_URL matches
    # STAGING_DATABASE_HOST, and never on PRODUCTION_DATABASE_HOST or a retired staging host.
    # These must match the real Neon endpoints wired in Render (do not swap them):
    #   production API → ep-ancient-union-… (production Neon project)
    #   staging API    → the separate staging Neon project's endpoint
    # STAGING_DATABASE_HOST is the endpoint ID without "-pooler", so pooled and direct URLs both match.
    PRODUCTION_DATABASE_HOST: str = "ep-ancient-union-and21kx9-pooler"
    STAGING_DATABASE_HOST: str = "ep-polished-morning-b5pd52j4"
    # Stripe Billing (Checkout + Customer Portal + webhooks). Leave empty to disable billing routes.
    # Use a restricted key (rk_…) when possible; never commit secrets. Staging and production need separate keys.
    STRIPE_SECRET_KEY: str = ""
    # Webhook signing secret from Dashboard Workbench or `stripe listen` (whsec_…).
    STRIPE_WEBHOOK_SECRET: str = ""
    # Password reset links expire this many minutes after issue (single-use tokens).
    PASSWORD_RESET_TOKEN_MINUTES: int = 45

    # Server-side contact form (SMTP). Leave any of these empty to disable POST /api/public/contact.
    # Microsoft 365 / GoDaddy: host smtp.office365.com, port 587, user support@yourdomain, app password.
    CONTACT_SMTP_HOST: str = ""
    CONTACT_SMTP_PORT: int = 587
    CONTACT_SMTP_USER: str = ""
    CONTACT_SMTP_PASSWORD: str = ""
    CONTACT_EMAIL_TO: str = ""
    # If empty, CONTACT_SMTP_USER is used as the From address (required by most providers).
    CONTACT_EMAIL_FROM: str = ""
    # Per-socket timeout for SMTP (connect + each command). Lower = faster failure if port is blocked.
    CONTACT_SMTP_SOCKET_TIMEOUT_SEC: int = 18
    # Hard cap for the whole send (thread); HTTP returns 502 if exceeded so browsers do not hang.
    CONTACT_SMTP_OVERALL_DEADLINE_SEC: int = 26

    # Optional: Resend (https://resend.com) — HTTPS outbound from Render; avoids flaky SMTP to Microsoft 365.
    # Set RESEND_API_KEY + RESEND_FROM + CONTACT_EMAIL_TO. RESEND_FROM must be allowed in Resend (domain or onboarding@resend.dev for tests).
    RESEND_API_KEY: str = ""
    RESEND_FROM: str = ""
    # Reply-To for transactional mail (not the sending domain). Defaults to the
    # public support mailbox already published on contact / privacy / terms.
    TRANSACTIONAL_REPLY_TO: str = "support@balancewhiz.com"

    @field_validator("DATABASE_URL", mode="after")
    @classmethod
    def normalize_postgres_driver(cls, v: str) -> str:
        # Bare postgresql:// makes SQLAlchemy use psycopg2; we depend on psycopg v3 only.
        if v.startswith("sqlite"):
            return v
        if v.startswith("postgresql+") or v.startswith("postgres+"):
            return v
        if v.startswith("postgresql://"):
            return "postgresql+psycopg://" + v[len("postgresql://") :]
        if v.startswith("postgres://"):
            return "postgresql+psycopg://" + v[len("postgres://") :]
        return v


settings = Settings(_env_file=Path(__file__).resolve().parents[1] / ".env", _env_file_encoding="utf-8")

logger = logging.getLogger(__name__)


def _contact_smtp_configured() -> bool:
    return bool(
        (settings.CONTACT_SMTP_HOST or "").strip()
        and (settings.CONTACT_SMTP_USER or "").strip()
        and (settings.CONTACT_SMTP_PASSWORD or "").strip()
        and (settings.CONTACT_EMAIL_TO or "").strip()
    )


def _contact_resend_configured() -> bool:
    return bool(
        (settings.RESEND_API_KEY or "").strip()
        and (settings.RESEND_FROM or "").strip()
        and (settings.CONTACT_EMAIL_TO or "").strip()
    )


def _contact_email_configured() -> bool:
    return _contact_resend_configured() or _contact_smtp_configured()


class ResendSendError(Exception):
    """Non-fatal wrapper so the contact handler can map to HTTP 502."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _send_contact_via_resend_sync(*, to_addr: str, subject: str, text_body: str, reply_to: str) -> None:
    api_key = (settings.RESEND_API_KEY or "").strip()
    from_line = (settings.RESEND_FROM or "").strip()
    payload = {
        "from": from_line,
        "to": [to_addr],
        "subject": subject,
        "reply_to": reply_to,
        "text": text_body,
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=data,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            # Resend returns 403 / error 1010 if User-Agent is missing (urllib often omits it).
            "User-Agent": "BalanceWhiz/1.0 (+https://balancewhiz.com)",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=22) as resp:
            _ = resp.read()
            code = resp.getcode()
            if int(code) not in (200, 201):
                raise ResendSendError(f"Resend returned HTTP {code}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")[:1200]
        msg = raw
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and parsed.get("message"):
                msg = str(parsed.get("message"))
        except Exception:
            pass
        logger.warning("Resend API HTTP %s: %s", getattr(e, "code", "?"), msg[:500])
        raise ResendSendError(msg[:400]) from None
    except ResendSendError:
        raise
    except OSError as e:
        logger.warning("Resend request failed: %s", type(e).__name__)
        raise ResendSendError("Could not reach Resend (network).") from e


def _send_invite_via_resend_sync(*, to_addr: str, subject: str, text_body: str, reply_to: Optional[str]) -> None:
    api_key = (settings.RESEND_API_KEY or "").strip()
    from_line = (settings.RESEND_FROM or "").strip()
    payload: dict = {
        "from": from_line,
        "to": [to_addr.strip()],
        "subject": subject,
        "text": text_body,
    }
    if reply_to and reply_to.strip():
        payload["reply_to"] = reply_to.strip()
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=data,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "BalanceWhiz/1.0 (+https://balancewhiz.com)",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=22) as resp:
            _ = resp.read()
            code = resp.getcode()
            if int(code) not in (200, 201):
                raise ResendSendError(f"Resend returned HTTP {code}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")[:1200]
        msg = raw
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and parsed.get("message"):
                msg = str(parsed.get("message"))
        except Exception:
            pass
        logger.warning("Resend invite HTTP %s: %s", getattr(e, "code", "?"), msg[:500])
        raise ResendSendError(msg[:400]) from None
    except ResendSendError:
        raise
    except OSError as e:
        logger.warning("Resend invite request failed: %s", type(e).__name__)
        raise ResendSendError("Could not reach Resend (network).") from e


def _send_invite_via_smtp_sync(*, to_addr: str, subject: str, text_body: str, reply_to: Optional[str]) -> None:
    host = settings.CONTACT_SMTP_HOST.strip()
    port = int(settings.CONTACT_SMTP_PORT or 587)
    user = settings.CONTACT_SMTP_USER.strip()
    password = settings.CONTACT_SMTP_PASSWORD
    from_addr = (settings.CONTACT_EMAIL_FROM or user).strip()
    sock_to = max(5, int(settings.CONTACT_SMTP_SOCKET_TIMEOUT_SEC or 18))

    def _send_sync() -> None:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = from_addr
        msg["To"] = to_addr.strip()
        if reply_to and reply_to.strip():
            msg["Reply-To"] = reply_to.strip()
        msg.set_content(text_body)
        ctx = ssl.create_default_context()
        with smtplib.SMTP(host, port, timeout=sock_to) as smtp:
            smtp.ehlo()
            smtp.starttls(context=ctx)
            smtp.ehlo()
            smtp.login(user, password)
            smtp.send_message(msg)

    _send_sync()


def _invite_email_delivery_configured() -> bool:
    return _contact_resend_configured() or _contact_smtp_configured()


def _send_family_invite_email_sync(*, to_addr: str, subject: str, text_body: str, reply_to: Optional[str]) -> None:
    if _contact_resend_configured():
        _send_invite_via_resend_sync(to_addr=to_addr, subject=subject, text_body=text_body, reply_to=reply_to)
        return
    if _contact_smtp_configured():
        _send_invite_via_smtp_sync(to_addr=to_addr, subject=subject, text_body=text_body, reply_to=reply_to)
        return
    raise RuntimeError("Invite email is not configured (need Resend or SMTP like the contact form).")


_contact_rate_bucket: dict[str, list[float]] = {}
_contact_rate_lock = threading.Lock()
CONTACT_RATE_WINDOW_S = 15 * 60
CONTACT_RATE_MAX = 5

_pw_reset_req_by_ip: dict[str, list[float]] = {}
_pw_reset_req_by_email: dict[str, list[float]] = {}
_pw_reset_rate_lock = threading.Lock()
_PW_RESET_WINDOW_S = 60 * 60
_PW_RESET_MAX_PER_IP_PER_HOUR = 20
_PW_RESET_MAX_PER_EMAIL_PER_HOUR = 5


def _client_ip_for_rate_limit(request: Request) -> str:
    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        return (xff.split(",")[0] or "").strip()[:200] or "unknown"
    if request.client and request.client.host:
        return str(request.client.host)[:200]
    return "unknown"


def _allow_contact_submission(ip: str) -> bool:
    now = time.time()
    with _contact_rate_lock:
        lst = _contact_rate_bucket.setdefault(ip, [])
        lst[:] = [t for t in lst if now - t < CONTACT_RATE_WINDOW_S]
        if len(lst) >= CONTACT_RATE_MAX:
            return False
        lst.append(now)
        return True


class Base(DeclarativeBase):
    pass


class TransactionKind(str, Enum):
    income = "income"
    expense = "expense"


class AccountType(str, Enum):
    checking = "checking"
    savings = "savings"
    credit_card = "credit_card"
    cash = "cash"
    other = "other"


class Recurrence(str, Enum):
    once = "once"
    weekly = "weekly"
    biweekly = "biweekly"
    monthly = "monthly"
    twice_monthly = "twice_monthly"  # two fixed days per month (start day + second day)
    quarterly = "quarterly"  # every 3 months
    bimonthly = "bimonthly"  # 15th + last day of month
    semiannual = "semiannual"  # twice yearly / every 6 months
    yearly = "yearly"


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Separate profile names. Nullable so accounts created before these columns still load.
    first_name: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    last_name: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    # Bumped on every password change. New tokens carry this as "sv".
    # A token with no "sv" is generation 0, so sessions already issued stay
    # valid until the next password change. Existing rows default to 0.
    session_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # Set when the address is confirmed. Existing accounts are backfilled at startup.
    # A null value cannot pass get_current_user_id. Signup inserts this with the timestamp.
    email_verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # Set in the same transaction as the starter family so the Welcome email is sent once.
    welcome_email_sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    onboarding_completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    # Platform user type: subscriber (app) | admin (operator console). Family roles are on FamilyMember.
    platform_role: Mapped[str] = mapped_column(String(20), nullable=False, default="subscriber")
    last_login_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    complimentary_access: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    complimentary_access_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # Why the person started using BalanceWhiz. Null means the question was never
    # answered (including every account created before this column). A JSON array
    # of stable ids, possibly empty, means they finished the optional step.
    onboarding_goals: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    onboarding_goal_other: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)

    memberships: Mapped[list[FamilyMember]] = relationship(back_populates="user")


# Default minimum balance cushion for new families (signup); users may override in Settings.
DEFAULT_FAMILY_BALANCE_THRESHOLD_MIN = Decimal("1000")


class Family(Base):
    __tablename__ = "families"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), index=True)
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    # Forecast alert thresholds (USD); NULL means “off” for that side.
    balance_threshold_min: Mapped[Optional[Decimal]] = mapped_column(Numeric(14, 2), nullable=True)
    balance_threshold_max: Mapped[Optional[Decimal]] = mapped_column(Numeric(14, 2), nullable=True)

    memberships: Mapped[list[FamilyMember]] = relationship(back_populates="family")
    accounts: Mapped[list[Account]] = relationship(back_populates="family")
    category_groups: Mapped[list["CategoryGroup"]] = relationship(back_populates="family")
    categories: Mapped[list[Category]] = relationship(back_populates="family")
    transactions: Mapped[list[Transaction]] = relationship(back_populates="family")


class FamilyMember(Base):
    __tablename__ = "family_members"

    family_id: Mapped[int] = mapped_column(ForeignKey("families.id"), nullable=False, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, primary_key=True)
    role: Mapped[str] = mapped_column(String(50), nullable=False, default="member")
    # First account that created this family; has full control and can set collaborator permissions.
    is_family_owner: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Collaborators: "edit" (default) or "view" (read-only). Owners ignore this (always full access).
    access_mode: Mapped[str] = mapped_column(String(10), nullable=False, default="edit")

    family: Mapped[Family] = relationship(back_populates="memberships")
    user: Mapped[User] = relationship(back_populates="memberships")


class BillingCustomer(Base):
    """Stripe Customer linked to a BalanceWhiz user (usually the family owner)."""

    __tablename__ = "billing_customers"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    stripe_customer_id: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())


class BillingSubscription(Base):
    """Cash Forecast subscription entitlement for a family (server source of truth)."""

    __tablename__ = "billing_subscriptions"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    family_id: Mapped[int] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    billing_customer_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("billing_customers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    stripe_subscription_id: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="incomplete", index=True)
    lookup_key: Mapped[Optional[str]] = mapped_column(String(80), nullable=True, index=True)
    stripe_price_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    current_period_end: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    pending_lookup_key: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    pending_change_on: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    trial_end: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())


class LifecycleEmailSend(Base):
    """One successful lifecycle send.

    trial_end_key is the trial end for the 3-day and 1-day reminders, the Stripe renewal
    timestamp for the annual reminder, the invoice id for a failed payment, or the
    Stripe cancellation time for a scheduled cancel, or the trial end for the
    trial-expired note, the ended Stripe subscription id after unpaid retries, or the
    resume/restore event, or the day and payment method ids for a saved card
    replacement. Kind analytics_purchase stores the first paid invoice id and
    plan letter (in_…|m or in_…|y) and is not an email. A second run for the
    same key does not send again.
    """

    __tablename__ = "lifecycle_email_sends"
    __table_args__ = (
        UniqueConstraint("family_id", "kind", "trial_end_key", name="uq_lifecycle_email_trial"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    family_id: Mapped[int] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    trial_end_key: Mapped[str] = mapped_column(String(40), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())


class StripeWebhookEvent(Base):
    """Idempotency log for processed Stripe webhook events."""

    __tablename__ = "stripe_webhook_events"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    event_type: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    processed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())


class PlatformAdminAuditLog(Base):
    """Operator actions on user accounts (platform admin console)."""

    __tablename__ = "platform_admin_audit_log"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    actor_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    target_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")


class PasswordResetToken(Base):
    """Single-use password reset tokens (raw token never stored; SHA-256 hex only)."""

    __tablename__ = "password_reset_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class EmailVerification(Base):
    """Pending signup. The raw confirmation token and change token are never stored."""

    __tablename__ = "email_verifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email_normalized: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    first_name: Mapped[str] = mapped_column(String(80), nullable=False)
    last_name: Mapped[str] = mapped_column(String(80), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    change_token_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    consumed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class FamilyInvite(Base):
    __tablename__ = "family_invites"

    id: Mapped[int] = mapped_column(primary_key=True)
    family_id: Mapped[int] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    email_normalized: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    access_mode: Mapped[str] = mapped_column(String(10), nullable=False, default="view")
    invited_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(nullable=False)
    accepted_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(nullable=True)


class CategoryGroup(Base):
    __tablename__ = "category_groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    family_id: Mapped[int] = mapped_column(ForeignKey("families.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    family: Mapped[Family] = relationship(back_populates="category_groups")
    categories: Mapped[list["Category"]] = relationship(back_populates="group")


class Category(Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(primary_key=True)
    family_id: Mapped[int] = mapped_column(ForeignKey("families.id"), nullable=False, index=True)
    group_id: Mapped[Optional[int]] = mapped_column(ForeignKey("category_groups.id", ondelete="SET NULL"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    fg_color: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    bg_color: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    # Soft-delete flag. Archived categories disappear from pickers and
    # the live tree but stay attached to historical transactions so the
    # ledger keeps reading correctly.
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")

    family: Mapped[Family] = relationship(back_populates="categories")
    group: Mapped[Optional[CategoryGroup]] = relationship(back_populates="categories")


class Transaction(Base):
    __tablename__ = "transactions"

    id: Mapped[int] = mapped_column(primary_key=True)
    family_id: Mapped[int] = mapped_column(ForeignKey("families.id"), nullable=False, index=True)

    date: Mapped[date] = mapped_column(SA_Date, nullable=False, index=True)
    description: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    notes: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    kind: Mapped[TransactionKind] = mapped_column(SAEnum(TransactionKind), nullable=False, default=TransactionKind.expense)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    reimbursable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    category_id: Mapped[Optional[int]] = mapped_column(ForeignKey("categories.id"), nullable=True, index=True)
    fg_color: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    bg_color: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    # Optional create-retry key; see _find_by_client_request_id.
    client_request_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    family: Mapped[Family] = relationship(back_populates="transactions")

    __table_args__ = (Index("uq_transactions_family_request_id", "family_id", "client_request_id", unique=True),)


class Reimbursement(Base):
    __tablename__ = "reimbursements"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    date: Mapped[date] = mapped_column(SA_Date, nullable=False, index=True)
    vendor: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    category: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="Needs Review", index=True)
    notes: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    source_type: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    linked_transaction_id: Mapped[Optional[int]] = mapped_column(ForeignKey("transactions.id"), nullable=True, index=True)
    is_recurring: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    frequency: Mapped[Optional[str]] = mapped_column(String(20), nullable=True, index=True)
    series_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True, index=True)
    start_date: Mapped[Optional[date]] = mapped_column(SA_Date, nullable=True, index=True)
    end_date: Mapped[Optional[date]] = mapped_column(SA_Date, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now(), onupdate=func.now())


class VendorCategoryMapping(Base):
    __tablename__ = "vendor_category_mappings"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    normalized_vendor: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    display_vendor: Mapped[str] = mapped_column(String(255), nullable=False)
    category: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now(), onupdate=func.now())
    last_used_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    usage_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    family_id: Mapped[int] = mapped_column(ForeignKey("families.id"), nullable=False, index=True)

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    type: Mapped[AccountType] = mapped_column(SAEnum(AccountType), nullable=False, default=AccountType.checking)
    starting_balance: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    starting_balance_date: Mapped[date] = mapped_column(SA_Date, nullable=False, default=date.today)

    client_request_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())

    family: Mapped[Family] = relationship(back_populates="accounts")

    __table_args__ = (Index("uq_accounts_family_request_id", "family_id", "client_request_id", unique=True),)


FAVORITE_TRANSACTION_LIMIT = 30


class FavoriteTransaction(Base):
    """Reusable Add Transaction template. Saving, editing, or deleting one does not create a transaction."""

    __tablename__ = "favorite_transactions"

    id: Mapped[int] = mapped_column(primary_key=True)
    family_id: Mapped[int] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    # Stored as the enum value (income/expense), not a second Postgres enum type.
    kind: Mapped[TransactionKind] = mapped_column(SAEnum(TransactionKind, native_enum=False, length=20), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    category_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL"), nullable=True, index=True
    )
    account_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    notes: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())


class ExpectedTransaction(Base):
    __tablename__ = "expected_transactions"

    id: Mapped[int] = mapped_column(primary_key=True)
    family_id: Mapped[int] = mapped_column(ForeignKey("families.id"), nullable=False, index=True)

    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), nullable=False, index=True)
    created_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)

    start_date: Mapped[date] = mapped_column(SA_Date, nullable=False, index=True)
    end_date: Mapped[Optional[date]] = mapped_column(SA_Date, nullable=True, index=True)
    # When set, the series ends after N scheduled occurrences (start_date occurrence counts as 1).
    end_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    recurrence: Mapped[Recurrence] = mapped_column(SAEnum(Recurrence), nullable=False, default=Recurrence.once)
    # First recurrence day (1–31). Null means start_date.day, so older rows keep their meaning.
    # Set when the series becomes effective on a clamped date, such as February 28 for a 31st rule.
    day_of_month: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # twice_monthly: second day-of-month (1–31); semiannual (twice yearly): second day with second_occurrence_month.
    second_day_of_month: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    second_occurrence_month: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    description: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    notes: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    kind: Mapped[TransactionKind] = mapped_column(SAEnum(TransactionKind), nullable=False, default=TransactionKind.expense)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    reimbursable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    variable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    category_id: Mapped[Optional[int]] = mapped_column(ForeignKey("categories.id"), nullable=True, index=True)
    fg_color: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    bg_color: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    client_request_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)

    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())

    __table_args__ = (
        Index("uq_expected_transactions_family_request_id", "family_id", "client_request_id", unique=True),
    )


class ExpectedTransactionOverride(Base):
    __tablename__ = "expected_transaction_overrides"

    id: Mapped[int] = mapped_column(primary_key=True)
    expected_transaction_id: Mapped[int] = mapped_column(
        ForeignKey("expected_transactions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    occurrence_date: Mapped[date] = mapped_column(SA_Date, nullable=False, index=True)

    # If cancelled=True, the base expected instance is removed from effective schedule.
    cancelled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Effective values when cancelled=False; if a field is NULL, we fall back to the base expected transaction.
    account_id: Mapped[Optional[int]] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"), nullable=True, index=True)
    kind: Mapped[Optional[TransactionKind]] = mapped_column(SAEnum(TransactionKind), nullable=True)
    amount: Mapped[Optional[Decimal]] = mapped_column(Numeric(12, 2), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    reimbursable: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    moved_to_date: Mapped[Optional[date]] = mapped_column(SA_Date, nullable=True, index=True)
    category_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("categories.id", ondelete="CASCADE"), nullable=True, index=True
    )
    # When set, overrides series `variable` (estimate / italic) for this occurrence only.
    variable: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    fg_color: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    bg_color: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)

    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())

    __table_args__ = (UniqueConstraint("expected_transaction_id", "occurrence_date", name="uq_expected_instance"),)


class ReconciledDay(Base):
    __tablename__ = "reconciled_days"

    id: Mapped[int] = mapped_column(primary_key=True)
    family_id: Mapped[int] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    date: Mapped[date] = mapped_column(SA_Date, nullable=False, index=True)
    reconciled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    updated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (UniqueConstraint("family_id", "date", name="uq_reconciled_day"),)


class VerifiedBalance(Base):
    """Manual bank-balance checkpoint: anchors forecast forward without rewriting history."""

    __tablename__ = "verified_balances"

    id: Mapped[int] = mapped_column(primary_key=True)
    family_id: Mapped[int] = mapped_column(ForeignKey("families.id", ondelete="CASCADE"), nullable=False, index=True)
    date: Mapped[date] = mapped_column(SA_Date, nullable=False, index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    projected_amount: Mapped[Optional[Decimal]] = mapped_column(Numeric(12, 2), nullable=True)
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    __table_args__ = (UniqueConstraint("family_id", "date", name="uq_verified_balance_day"),)


class Feedback(Base):
    """In-app feedback / bug reports / quick reactions / beta pulse responses.

    Stored as a single table differentiated by `kind`:
      * "bug"      — long-form bug or feedback from the floating button
      * "reaction" — thumbs up/down on a specific surface (report card, etc.)
      * "pulse"    — onboarding milestone prompt ("clear"/"confusing" + comment)

    Screenshots are stored inline as base64 (cap enforced server-side).
    """

    __tablename__ = "feedback"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now(), index=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    family_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)

    kind: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    category: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="new", index=True)

    route: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    view: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    forecast_month: Mapped[Optional[str]] = mapped_column(String(8), nullable=True)
    browser_ua: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    viewport: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)

    what_trying: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    what_happened: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    contact_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    # Stored without the `data:image/...;base64,` prefix; mime kept separately.
    # Use TEXT (unbounded on Postgres / SQLite) — size is enforced server-side
    # in submit_feedback to keep rows reasonable.
    screenshot_b64: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    screenshot_mime: Mapped[Optional[str]] = mapped_column(String(48), nullable=True)

    rating: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    comment: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    prompt_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    context_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)

    admin_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


engine = create_engine(
    settings.DATABASE_URL,
    connect_args={"check_same_thread": False, "timeout": 5} if settings.DATABASE_URL.startswith("sqlite") else {},
    pool_pre_ping=True,
    pool_recycle=240,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

# Per-request state set by touch_user_last_seen: the request's DB session (so the token check
# reuses its connection) and the user id whose session was already found current.
_request_auth: ContextVar[Optional[dict]] = ContextVar("request_auth", default=None)


def get_db():
    db = SessionLocal()
    shared = _request_auth.get()
    if shared is not None:
        shared.setdefault("db", db)
    try:
        yield db
    finally:
        if shared is not None and shared.get("db") is db:
            del shared["db"]
        db.close()


def hash_password(password: str) -> str:
    hashed = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt())
    return hashed.decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))


_PW_RESET_TIMING_DUMMY_HASH: Optional[str] = None


def _pw_reset_dummy_hash() -> str:
    global _PW_RESET_TIMING_DUMMY_HASH
    if _PW_RESET_TIMING_DUMMY_HASH is None:
        _PW_RESET_TIMING_DUMMY_HASH = hash_password("__pw_reset_timing_dummy__")
    return _PW_RESET_TIMING_DUMMY_HASH


def _allow_password_reset_request(*, ip: str, email_key: str) -> bool:
    now = time.time()
    with _pw_reset_rate_lock:
        lip = _pw_reset_req_by_ip.setdefault(ip, [])
        lip[:] = [t for t in lip if now - t < _PW_RESET_WINDOW_S]
        if len(lip) >= _PW_RESET_MAX_PER_IP_PER_HOUR:
            return False
        lem = _pw_reset_req_by_email.setdefault(email_key, [])
        lem[:] = [t for t in lem if now - t < _PW_RESET_WINDOW_S]
        if len(lem) >= _PW_RESET_MAX_PER_EMAIL_PER_HOUR:
            return False
        lip.append(now)
        lem.append(now)
        return True


_VERIFY_MAX_PER_IP_PER_HOUR = 20
_VERIFY_MAX_PER_EMAIL_PER_HOUR = 5
_VERIFY_WINDOW_S = 60 * 60
_VERIFY_RESEND_COOLDOWN_S = 60
_VERIFY_TOKEN_MINUTES = 60
_verify_rate_lock = threading.Lock()
_verify_hits_by_ip: dict[str, list[float]] = defaultdict(list)
_verify_hits_by_email: dict[str, list[float]] = defaultdict(list)
_verify_last_send_at: dict[str, float] = {}


def _reset_verification_rate_limits() -> None:
    """Clear in-memory signup limits. Tests call this. It is not an HTTP route."""
    with _verify_rate_lock:
        _verify_hits_by_ip.clear()
        _verify_hits_by_email.clear()
        _verify_last_send_at.clear()


def _allow_verification_request(*, ip: str, email_key: str) -> bool:
    now = time.time()
    with _verify_rate_lock:
        by_ip = _verify_hits_by_ip[ip]
        by_ip[:] = [stamp for stamp in by_ip if now - stamp < _VERIFY_WINDOW_S]
        if len(by_ip) >= _VERIFY_MAX_PER_IP_PER_HOUR:
            return False
        by_email = _verify_hits_by_email[email_key]
        by_email[:] = [stamp for stamp in by_email if now - stamp < _VERIFY_WINDOW_S]
        if len(by_email) >= _VERIFY_MAX_PER_EMAIL_PER_HOUR:
            return False
        by_ip.append(now)
        by_email.append(now)
        return True


def _verification_send_on_cooldown(email_key: str) -> bool:
    now = time.time()
    with _verify_rate_lock:
        last = _verify_last_send_at.get(email_key, 0.0)
    return (now - last) < _VERIFY_RESEND_COOLDOWN_S


def _mark_verification_sent(email_key: str) -> None:
    with _verify_rate_lock:
        _verify_last_send_at[email_key] = time.time()


def create_access_token(*, user_id: int, session_version: int, minutes: Optional[int] = None) -> str:
    now = datetime.utcnow()
    lifetime = settings.ACCESS_TOKEN_MINUTES if minutes is None else int(minutes)
    exp = now + timedelta(minutes=lifetime)
    payload = {
        "sub": str(user_id),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "sv": int(session_version),
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def _invalidate_user_sessions(user: User) -> None:
    """End this user's outstanding sessions. Other users are left unchanged."""
    user.session_version = int(getattr(user, "session_version", 0) or 0) + 1


def _auth_cookie_flags() -> dict:
    return {
        "httponly": True,
        "samesite": "none" if settings.ENV == "production" else "lax",
        "secure": settings.ENV == "production",
        "path": "/",
    }


def _set_access_cookie(response: Response, token: str, *, persistent: bool) -> None:
    flags = _auth_cookie_flags()
    if persistent:
        flags["max_age"] = int(settings.KEEP_ME_LOGGED_IN_DAYS) * 24 * 60 * 60
    response.set_cookie(key="access_token", value=token, **flags)


def _clear_access_cookie(response: Response) -> None:
    flags = _auth_cookie_flags()
    response.delete_cookie(key="access_token", **flags)


def _read_access_token_from_cookie_or_authorization(
    authorization: Annotated[Optional[str], Header()] = None,
    cookie_token: Annotated[Optional[str], Cookie(alias="access_token")] = None,
) -> Optional[str]:
    """
    Prefer HttpOnly cookie; fall back to Authorization: Bearer for static hosts (e.g. GitHub Pages)
    where cross-site session cookies may not stick even with SameSite=None.
    """
    if cookie_token and str(cookie_token).strip():
        return str(cookie_token).strip()
    if not authorization:
        return None
    parts = authorization.split()
    if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
        return parts[1].strip()
    return None


def get_current_user_id(access_token: Optional[str]) -> int:
    _require_staging_access_pass()
    if not access_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    claims = _access_token_claims(access_token)
    if claims is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session")
    user_id = _user_id_from_claims(claims)
    token_version = _session_version_from_claims(claims)
    if user_id is None or token_version is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session")
    _require_token_session_current(user_id, token_version)
    shared = _request_auth.get()
    if shared is not None and shared.get("token") == access_token:
        shared["user_id"] = user_id
    if _is_staging_deployment():
        _require_staging_session_allowed(user_id)
    return user_id


def _access_token_claims(access_token: Optional[str]) -> Optional[dict]:
    if not access_token:
        return None
    try:
        payload = jwt.decode(access_token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    return payload


def _user_id_from_claims(payload: dict) -> Optional[int]:
    sub = payload.get("sub")
    if sub is None:
        return None
    try:
        return int(sub)
    except (TypeError, ValueError):
        return None


def _session_version_from_claims(payload: dict) -> Optional[int]:
    """Session generation carried by the token.

    Tokens issued before "sv" existed are generation 0. A present but unreadable
    value is rejected so an old token cannot skip the check.
    """
    if "sv" not in payload or payload.get("sv") is None:
        return 0
    try:
        return int(payload.get("sv"))
    except (TypeError, ValueError):
        return None


def _require_token_session_current(user_id: int, token_version: int) -> None:
    """Reject a token issued before this user's latest password change."""
    stmt = select(User.session_version, User.email_verified_at).where(User.id == int(user_id))
    shared = _request_auth.get()
    request_db = shared.get("db") if shared is not None else None
    if request_db is not None:
        row = request_db.execute(stmt).one_or_none()
    else:
        with SessionLocal() as db:
            row = db.execute(stmt).one_or_none()
    if row is None or int(row[0]) != int(token_version) or row[1] is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session")


def _decode_user_id_from_token_optional(access_token: Optional[str]) -> Optional[int]:
    """User id for activity tracking when the token's session is still current.

    A missing, expired, or revoked token returns None. This does not authorize
    the request, and a lookup failure must not block it.
    """
    claims = _access_token_claims(access_token)
    if claims is None:
        return None
    user_id = _user_id_from_claims(claims)
    token_version = _session_version_from_claims(claims)
    if user_id is None or token_version is None:
        return None
    try:
        _require_token_session_current(user_id, token_version)
    except Exception:
        return None
    return user_id


def _read_access_token_from_request(request: Request) -> Optional[str]:
    cookie_token = request.cookies.get("access_token")
    if cookie_token and str(cookie_token).strip():
        return str(cookie_token).strip()
    authorization = request.headers.get("authorization")
    if not authorization:
        return None
    parts = authorization.split()
    if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
        return parts[1].strip()
    return None


_LAST_SEEN_TOUCHED: dict[int, float] = {}
_LAST_SEEN_LOCK = threading.Lock()
_LAST_SEEN_MIN_INTERVAL_SEC = 300


def _touch_last_seen_async(user_id: int) -> None:
    """Update last_seen_at at most once per user every few minutes (background thread)."""
    now = time.time()
    with _LAST_SEEN_LOCK:
        prev = _LAST_SEEN_TOUCHED.get(user_id, 0.0)
        if now - prev < _LAST_SEEN_MIN_INTERVAL_SEC:
            return
        _LAST_SEEN_TOUCHED[user_id] = now

    def _write() -> None:
        try:
            with SessionLocal() as db:
                db.execute(update(User).where(User.id == user_id).values(last_seen_at=datetime.utcnow()))
                db.commit()
        except Exception:
            pass

    threading.Thread(target=_write, daemon=True).start()


def _as_utc_naive(dt: Optional[datetime]) -> Optional[datetime]:
    """Normalize DB timestamps (often TZ-aware on Postgres) for naive-UTC comparisons."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _max_optional_datetime(*values: Optional[datetime]) -> Optional[datetime]:
    present = [_as_utc_naive(v) for v in values if v is not None]
    return max(present) if present else None


def _date_to_utc_datetime(d: Optional[date]) -> Optional[datetime]:
    if d is None:
        return None
    return datetime.combine(d, datetime.min.time())


def _platform_admin_email_set() -> set[str]:
    raw = (settings.PLATFORM_ADMIN_EMAILS or "").lower()
    return {x.strip() for x in raw.split(",") if x.strip()}


def _staging_auth_email_allowlist() -> set[str]:
    raw = (settings.STAGING_AUTH_EMAIL_ALLOWLIST or "").lower()
    return {x.strip() for x in raw.split(",") if x.strip()}


def _staging_auth_allowlist_enforced() -> bool:
    return _is_staging_deployment() or bool(_staging_auth_email_allowlist())


def _staging_auth_email_allowed(email: str) -> bool:
    """Staging fails closed: an empty allowlist admits no one. Elsewhere an empty list admits everyone.

    In staging password mode any address is admitted; the staging pass is the gate.
    """
    if _staging_password_mode():
        return True
    allow = _staging_auth_email_allowlist()
    key = _email_lookup_key(email)
    if _is_staging_deployment():
        return key in allow
    return not allow or key in allow


def _staging_email_recipient_allowed(email: str) -> bool:
    """Whether a staging lifecycle email may go to this address. Callers check staging first."""
    if _staging_password_mode():
        return True
    allow = _staging_auth_email_allowlist()
    return bool(allow) and _email_lookup_key(email) in allow


_STAGING_PASS_TYPE = "staging_access"
_STAGING_PASS_DAYS = 30
_STAGING_PASS_HEADER = "x-staging-access"
_STAGING_ACCESS_REQUIRED_DETAIL = "Enter the BalanceWhiz Staging password to continue."
_STAGING_ACCESS_WRONG_DETAIL = "That password isn't right."
_STAGING_ACCESS_WINDOW_S = 15 * 60
_STAGING_ACCESS_MAX_FAILURES_PER_IP = 10
# X-Forwarded-For can be spoofed, so a cap across all clients bounds guessing.
_STAGING_ACCESS_MAX_FAILURES_TOTAL = 100
_staging_access_rate_lock = threading.Lock()
_staging_access_failures_by_ip: dict[str, list[float]] = defaultdict(list)
_staging_access_failures_total: list[float] = []
_staging_access_pass_ok: ContextVar[bool] = ContextVar("staging_access_pass_ok", default=False)


def _staging_access_password() -> str:
    return (settings.STAGING_ACCESS_PASSWORD or "").strip()


def _staging_password_mode() -> bool:
    """Staging with a shared password set. Otherwise staging keeps the email allowlist."""
    return _is_staging_deployment() and bool(_staging_access_password())


def _staging_pass_signing_key() -> str:
    """Bound to the password, so changing the password ends every existing pass."""
    material = b"bw-staging-access\x00" + _staging_access_password().encode("utf-8")
    return hmac.new(settings.JWT_SECRET.encode("utf-8"), material, hashlib.sha256).hexdigest()


def _issue_staging_pass() -> tuple[str, datetime]:
    now = int(time.time())
    exp = now + _STAGING_PASS_DAYS * 24 * 60 * 60
    token = jwt.encode(
        {"typ": _STAGING_PASS_TYPE, "iat": now, "exp": exp},
        _staging_pass_signing_key(),
        algorithm="HS256",
    )
    return token, datetime.fromtimestamp(exp, tz=timezone.utc)


def _staging_pass_valid(token: Optional[str]) -> bool:
    if not token or not _staging_password_mode():
        return False
    try:
        payload = jwt.decode(str(token).strip(), _staging_pass_signing_key(), algorithms=["HS256"])
    except Exception:
        return False
    return isinstance(payload, dict) and payload.get("typ") == _STAGING_PASS_TYPE


def _staging_access_password_matches(candidate: str) -> bool:
    expected = hashlib.sha256(_staging_access_password().encode("utf-8")).digest()
    given = hashlib.sha256((candidate or "").strip().encode("utf-8")).digest()
    return hmac.compare_digest(given, expected)


def _staging_access_attempt_blocked(ip: str) -> bool:
    now = time.time()
    with _staging_access_rate_lock:
        by_ip = _staging_access_failures_by_ip[ip]
        by_ip[:] = [t for t in by_ip if now - t < _STAGING_ACCESS_WINDOW_S]
        _staging_access_failures_total[:] = [t for t in _staging_access_failures_total if now - t < _STAGING_ACCESS_WINDOW_S]
        return (
            len(by_ip) >= _STAGING_ACCESS_MAX_FAILURES_PER_IP
            or len(_staging_access_failures_total) >= _STAGING_ACCESS_MAX_FAILURES_TOTAL
        )


def _record_staging_access_failure(ip: str) -> None:
    now = time.time()
    with _staging_access_rate_lock:
        _staging_access_failures_by_ip[ip].append(now)
        _staging_access_failures_total.append(now)


def _reset_staging_access_rate_limits() -> None:
    """Clear in-memory password attempt limits. Tests call this. It is not an HTTP route."""
    with _staging_access_rate_lock:
        _staging_access_failures_by_ip.clear()
        _staging_access_failures_total.clear()


def _require_staging_access_pass() -> None:
    """In staging password mode, refuse requests without a valid staging pass.

    403 rather than 401 so the browser keeps its BalanceWhiz session while it unlocks staging.
    """
    if _staging_password_mode() and not _staging_access_pass_ok.get():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=_STAGING_ACCESS_REQUIRED_DETAIL)


_STAGING_AUTH_DENIED_DETAIL = (
    "This account cannot sign in on the staging site. "
    "Use balancewhiz.com for your main account, or register a dedicated staging test address."
)


def _require_staging_auth_email_allowed(email: str) -> None:
    _require_staging_access_pass()
    if not _staging_auth_email_allowed(email):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=_STAGING_AUTH_DENIED_DETAIL)


def _require_staging_session_allowed(user_id: int) -> None:
    """Sessions issued before an address left the allowlist stop working on staging."""
    with SessionLocal() as db:
        email = db.execute(select(User.email).where(User.id == int(user_id))).scalar_one_or_none()
    if email is None or not _staging_auth_email_allowed(str(email)):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=_STAGING_AUTH_DENIED_DETAIL)


def _is_staging_deployment() -> bool:
    """True when this API is wired to the staging site (not production)."""
    blob = f"{settings.APP_PUBLIC_BASE_URL or ''} {settings.CORS_ORIGINS or ''}".lower()
    return any(
        token in blob
        for token in (
            "staging.balancewhiz.com",
            "family-cash-flow-web-staging",
            "family-cash-flow-api-staging",
        )
    )


def _database_identity() -> dict[str, str]:
    """Host/name only — never userinfo or the full URL."""
    raw = (settings.DATABASE_URL or "").strip()
    if raw.startswith("sqlite"):
        name = raw.rsplit("/", 1)[-1] or "app.db"
        return {"engine": "sqlite", "database": name, "host_kind": "sqlite", "host_hint": "local"}
    normalized = raw.replace("postgresql+psycopg://", "postgresql://", 1)
    normalized = normalized.replace("postgresql+psycopg2://", "postgresql://", 1)
    if normalized.startswith("postgres://"):
        normalized = "postgresql://" + normalized[len("postgres://") :]
    parsed = urlparse(normalized)
    dbname = (parsed.path or "").lstrip("/").split("?")[0]
    host = (parsed.hostname or "").lower()
    if "neon.tech" in host:
        host_kind = "neon"
    elif "render.com" in host:
        host_kind = "render-postgres"
    else:
        host_kind = "postgres"
    first = host.split(".")[0] if host else ""
    return {
        "engine": "postgres",
        "database": dbname,
        "host_kind": host_kind,
        "host_hint": first[:48],
    }


def _host_label_matches(expected: str, ident: dict[str, str]) -> bool:
    exp = (expected or "").strip().lower()
    if not exp:
        return False
    hint = (ident.get("host_hint") or "").lower()
    raw = (settings.DATABASE_URL or "").lower()
    return exp in hint or exp in raw


# The first staging database was a Neon branch of production and held real
# customer data. Staging must never use it again, even if a stale setting names it.
_RETIRED_STAGING_DATABASE_HOSTS = ("ep-polished-boat-ando6x8y",)


def _endpoint_label(label: str) -> str:
    """Neon endpoint ID without -pooler, so pooled and direct hosts both match."""
    value = (label or "").strip().lower()
    return value[: -len("-pooler")] if value.endswith("-pooler") else value


def _database_is_unsafe_for_staging(ident: dict[str, str]) -> bool:
    return any(
        _host_label_matches(_endpoint_label(label), ident)
        for label in (settings.PRODUCTION_DATABASE_HOST, *_RETIRED_STAGING_DATABASE_HOSTS)
    )


def _database_looks_like_staging() -> bool:
    """True when DATABASE_URL is the staging database (or another staging-named DB).

    Production and retired staging hosts are refused first, so a swapped or stale
    STAGING_DATABASE_HOST cannot make them look like staging.
    """
    ident = _database_identity()
    if _database_is_unsafe_for_staging(ident):
        return False
    if _host_label_matches(_endpoint_label(settings.STAGING_DATABASE_HOST), ident):
        return True
    blob = f"{ident.get('database', '')} {ident.get('host_hint', '')}".lower()
    return "staging" in blob


def _stripe_secret_mode() -> str:
    k = (settings.STRIPE_SECRET_KEY or "").strip()
    if not k:
        return "none"
    if k.startswith(("sk_live", "rk_live")):
        return "live"
    if k.startswith(("sk_test", "rk_test")):
        return "test"
    return "unknown"


def _staging_db_writes_allowed() -> bool:
    if not _is_staging_deployment():
        return True
    return _database_looks_like_staging()


_STAGING_DATABASE_REFUSED = (
    "Staging refused to start: DATABASE_URL is not the staging database. It matches production "
    "or a retired staging host, or it does not match STAGING_DATABASE_HOST. Point DATABASE_URL at "
    "the staging Neon project and set STAGING_DATABASE_HOST to its endpoint ID."
)


def assert_staging_database_isolated() -> None:
    """Stop a staging process before it reads, migrates, or serves a non-staging database."""
    if not _staging_db_writes_allowed():
        raise RuntimeError(_STAGING_DATABASE_REFUSED)


_STAGING_SHARED_DB_DETAIL = (
    "This staging API is not connected to the staging database. Writes are blocked. "
    "On Render → family-cash-flow-api-staging → Environment, set DATABASE_URL to the "
    "staging Neon project and STAGING_DATABASE_HOST to its endpoint ID, never production (ep-ancient-union-…)."
)
_STAGING_LIVE_STRIPE_DETAIL = (
    "Staging is using a live Stripe key. Billing changes are blocked so live subscriptions "
    "cannot be changed. Set STRIPE_SECRET_KEY on family-cash-flow-api-staging to a test-mode key (sk_test_…)."
)
_STAGING_UNSAFE_DB_ALLOWED_WRITE_PATHS = frozenset(
    {
        "/api/auth/login",
        "/api/auth/logout",
        # Does not write the database; still gated to staging + platform admin.
        "/api/platform/email-test",
    }
)
_STAGING_STRIPE_MUTATION_PATHS = frozenset(
    {
        "/create-checkout-session",
        "/preview-billing-interval",
        "/switch-billing-interval",
        "/schedule-subscription-cancel",
        "/resume-subscription",
        "/create-portal-session",
        "/webhook",
    }
)


def _normalize_platform_role_value(raw: str) -> str:
    """Map stored/legacy values to subscriber | admin."""
    r = (raw or "subscriber").strip().lower()
    if r in ("admin", "support"):
        return "admin"
    if r in ("subscriber", "none", ""):
        return "subscriber"
    return "subscriber"


def _stored_platform_role(user: User) -> str:
    return _normalize_platform_role_value(getattr(user, "platform_role", None) or "subscriber")


def effective_platform_role(*, user: User) -> str:
    """Resolved platform user type (legacy allowlist emails count as admin)."""
    stored = _stored_platform_role(user)
    if stored == "admin":
        return "admin"
    if str(user.email).lower().strip() in _platform_admin_email_set():
        return "admin"
    return "subscriber"


def has_platform_console_access(*, db, user_id: int) -> bool:
    user = db.execute(select(User).where(User.id == user_id)).scalar_one_or_none()
    if user is None:
        return False
    return effective_platform_role(user=user) == "admin"


def is_platform_super_admin(*, db, user_id: int) -> bool:
    """Full platform admin (destructive ops, grant admin role)."""
    return has_platform_console_access(db=db, user_id=user_id)


def is_platform_admin(*, db, user_id: int) -> bool:
    """Can access the platform operator console."""
    return has_platform_console_access(db=db, user_id=user_id)


def require_platform_admin(*, db, user_id: int) -> None:
    if not is_platform_admin(db=db, user_id=user_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Platform admin required")


def require_platform_super_admin(*, db, user_id: int) -> None:
    if not is_platform_super_admin(db=db, user_id=user_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Platform super admin required")


def _platform_audit_log(
    *,
    db,
    actor_user_id: int,
    target_user_id: Optional[int],
    action: str,
    detail: str,
) -> None:
    db.add(
        PlatformAdminAuditLog(
            actor_user_id=int(actor_user_id),
            target_user_id=int(target_user_id) if target_user_id is not None else None,
            action=str(action)[:64],
            detail=str(detail or "")[:4000],
        )
    )


def _family_role_label(*, is_family_owner: bool, access_mode: str) -> str:
    if is_family_owner:
        return "Owner"
    if (access_mode or "edit").strip().lower() == "view":
        return "View only"
    return "Can edit"


def _user_account_status(*, memberships: Sequence) -> str:
    return "no_family" if not memberships else "active"


class _PlatformUserEngagementStats:
    __slots__ = ("transaction_count", "account_count", "last_data_at")

    def __init__(
        self,
        *,
        transaction_count: int = 0,
        account_count: int = 0,
        last_data_at: Optional[datetime] = None,
    ) -> None:
        self.transaction_count = transaction_count
        self.account_count = account_count
        self.last_data_at = last_data_at


def _platform_engagement_by_user_id(*, db, user_ids: list[int]) -> dict[int, _PlatformUserEngagementStats]:
    if not user_ids:
        return {}
    uid_set = {int(x) for x in user_ids}
    member_rows = db.execute(
        select(FamilyMember.user_id, FamilyMember.family_id).where(FamilyMember.user_id.in_(uid_set))
    ).all()
    user_family_ids: dict[int, set[int]] = defaultdict(set)
    all_family_ids: set[int] = set()
    for uid, fid in member_rows:
        user_family_ids[int(uid)].add(int(fid))
        all_family_ids.add(int(fid))

    tx_by_family: dict[int, tuple[int, Optional[date]]] = {}
    acct_by_family: dict[int, tuple[int, Optional[datetime]]] = {}
    if all_family_ids:
        for fid, cnt, max_date in db.execute(
            select(Transaction.family_id, func.count(), func.max(Transaction.date))
            .where(Transaction.family_id.in_(all_family_ids))
            .group_by(Transaction.family_id)
        ).all():
            tx_by_family[int(fid)] = (int(cnt or 0), max_date)
        for fid, cnt, max_created in db.execute(
            select(Account.family_id, func.count(), func.max(Account.created_at))
            .where(Account.family_id.in_(all_family_ids))
            .group_by(Account.family_id)
        ).all():
            acct_by_family[int(fid)] = (int(cnt or 0), max_created)

    user_max_et: dict[int, datetime] = {
        int(uid): ts
        for uid, ts in db.execute(
            select(ExpectedTransaction.created_by_user_id, func.max(ExpectedTransaction.created_at))
            .where(ExpectedTransaction.created_by_user_id.in_(uid_set))
            .group_by(ExpectedTransaction.created_by_user_id)
        ).all()
        if ts is not None
    }
    user_max_vb: dict[int, datetime] = {
        int(uid): ts
        for uid, ts in db.execute(
            select(VerifiedBalance.created_by_user_id, func.max(VerifiedBalance.created_at))
            .where(VerifiedBalance.created_by_user_id.in_(uid_set))
            .group_by(VerifiedBalance.created_by_user_id)
        ).all()
        if uid is not None and ts is not None
    }
    user_max_fb: dict[int, datetime] = {
        int(uid): ts
        for uid, ts in db.execute(
            select(Feedback.user_id, func.max(Feedback.created_at))
            .where(Feedback.user_id.in_(uid_set))
            .group_by(Feedback.user_id)
        ).all()
        if uid is not None and ts is not None
    }

    out: dict[int, _PlatformUserEngagementStats] = {}
    for uid in uid_set:
        tx_total = 0
        acct_total = 0
        data_times: list[datetime] = []
        for fid in user_family_ids.get(uid, set()):
            tx_cnt, tx_max = tx_by_family.get(fid, (0, None))
            tx_total += tx_cnt
            tx_dt = _date_to_utc_datetime(tx_max)
            if tx_dt is not None:
                data_times.append(tx_dt)
            acct_cnt, acct_max = acct_by_family.get(fid, (0, None))
            acct_total += acct_cnt
            if acct_max is not None:
                acct_dt = _as_utc_naive(acct_max)
                if acct_dt is not None:
                    data_times.append(acct_dt)
        for src in (user_max_et.get(uid), user_max_vb.get(uid), user_max_fb.get(uid)):
            src_dt = _as_utc_naive(src)
            if src_dt is not None:
                data_times.append(src_dt)
        out[uid] = _PlatformUserEngagementStats(
            transaction_count=tx_total,
            account_count=acct_total,
            last_data_at=max(data_times) if data_times else None,
        )
    return out


def _platform_user_row_out(
    *,
    u: User,
    memberships: list[PlatformAdminFamilyMembershipOut],
    engagement: Optional[_PlatformUserEngagementStats] = None,
) -> "PlatformAdminUserOut":
    primary_name: Optional[str] = None
    primary_role: Optional[str] = None
    if memberships:
        primary_name = memberships[0].family_name
        primary_role = _family_role_label(
            is_family_owner=memberships[0].is_family_owner,
            access_mode=memberships[0].access_mode,
        )
    eng = engagement or _PlatformUserEngagementStats()
    last_login_at = _as_utc_naive(getattr(u, "last_login_at", None))
    last_seen_at = _as_utc_naive(getattr(u, "last_seen_at", None))
    last_data_at = _as_utc_naive(eng.last_data_at)
    from .billing_entitlement import complimentary_access_is_active

    exp = _as_utc_naive(getattr(u, "complimentary_access_expires_at", None))
    return PlatformAdminUserOut(
        id=int(u.id),
        email=u.email,
        name=u.name,
        created_at=u.created_at,
        last_login_at=last_login_at,
        last_seen_at=last_seen_at,
        last_data_at=last_data_at,
        last_active_at=_max_optional_datetime(last_login_at, last_seen_at, last_data_at),
        transaction_count=int(eng.transaction_count),
        account_count=int(eng.account_count),
        platform_role=effective_platform_role(user=u),
        status=_user_account_status(memberships=memberships),
        primary_family_name=primary_name,
        primary_family_role=primary_role,
        memberships=memberships,
        complimentary_access=bool(getattr(u, "complimentary_access", False)),
        complimentary_access_active=complimentary_access_is_active(u),
        complimentary_access_expires_at=exp,
    )


def _parse_complimentary_expiration(raw: Optional[str]) -> Optional[datetime]:
    s = str(raw or "").strip()
    if not s:
        return None
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        y, m, d = (int(p) for p in s.split("-"))
        return datetime(y, m, d, 23, 59, 59)
    from .billing_entitlement import _as_naive_utc

    parsed = _as_naive_utc(s)
    if parsed is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid complimentary expiration date.")
    return parsed


def _paid_stripe_families_for_user(db, user_id: int) -> list[PlatformPaidFamilyWarningOut]:
    owner_ids = db.execute(
        select(FamilyMember.family_id).where(
            FamilyMember.user_id == int(user_id),
            FamilyMember.is_family_owner.is_(True),
        )
    ).scalars().all()
    out: list[PlatformPaidFamilyWarningOut] = []
    for fid in owner_ids:
        fam = db.get(Family, int(fid))
        if fam is None:
            continue
        sub = db.execute(
            select(BillingSubscription).where(BillingSubscription.family_id == int(fid))
        ).scalar_one_or_none()
        if sub is None:
            continue
        st = str(getattr(sub, "status", None) or "").strip().lower()
        if st not in ("active", "trialing", "past_due"):
            continue
        out.append(
            PlatformPaidFamilyWarningOut(
                family_id=int(fid),
                family_name=str(fam.name),
                stripe_status=st,
                lookup_key=(getattr(sub, "lookup_key", None) or None),
            )
        )
    return out


def require_family_member(*, db, family_id: int, user_id: int, write: bool = False) -> None:
    membership = db.execute(
        select(FamilyMember).where(FamilyMember.family_id == family_id, FamilyMember.user_id == user_id)
    ).scalar_one_or_none()
    if membership is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not a family member")
    if not write:
        return
    if bool(getattr(membership, "is_family_owner", False)):
        return
    mode = (getattr(membership, "access_mode", None) or "edit").strip().lower()
    if mode == "view":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="View-only access for this family. Ask the family owner to grant edit access.",
        )


def require_family_write(*, db, family_id: int, user_id: int) -> None:
    require_family_member(db=db, family_id=family_id, user_id=user_id, write=True)
    from .billing_entitlement import assert_family_entitled

    assert_family_entitled(db, int(family_id))


def require_family_owner(*, db, family_id: int, user_id: int) -> None:
    membership = db.execute(
        select(FamilyMember).where(FamilyMember.family_id == family_id, FamilyMember.user_id == user_id)
    ).scalar_one_or_none()
    if membership is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not a family member")
    if not bool(getattr(membership, "is_family_owner", False)):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Family owner access required")


def require_family_admin(*, db, family_id: int, user_id: int) -> None:
    membership = db.execute(
        select(FamilyMember).where(FamilyMember.family_id == family_id, FamilyMember.user_id == user_id)
    ).scalar_one_or_none()
    if membership is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not a family member")
    if str(getattr(membership, "role", "") or "").lower() != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")


def require_family_household_manager(*, db, family_id: int, user_id: int) -> None:
    """Household settings (e.g. collaborators list): member with family role `admin` and edit access."""
    require_family_admin(db=db, family_id=family_id, user_id=user_id)
    membership = db.execute(
        select(FamilyMember).where(FamilyMember.family_id == family_id, FamilyMember.user_id == user_id)
    ).scalar_one_or_none()
    if membership is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not a family member")
    if str(getattr(membership, "access_mode", None) or "edit").strip().lower() == "view":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="View-only access for this family. Ask the family owner to grant edit access.",
        )


def _family_member_row_to_out(*, db, row: FamilyMember) -> FamilyMemberOut:
    u = db.execute(select(User).where(User.id == row.user_id)).scalar_one()
    return FamilyMemberOut(
        user_id=int(row.user_id),
        email=u.email,
        name=u.name,
        role=str(row.role or "member"),
        is_family_owner=bool(getattr(row, "is_family_owner", False)),
        access_mode=str(getattr(row, "access_mode", None) or "edit"),
    )


def _add_family_member_for_email(*, db, family_id: int, email: str, access_mode: str) -> FamilyMember:
    key = email.strip().lower()
    user = db.execute(select(User).where(func.lower(User.email) == key)).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No user registered with that email")
    exists = db.execute(
        select(FamilyMember).where(FamilyMember.family_id == family_id, FamilyMember.user_id == user.id)
    ).scalar_one_or_none()
    if exists is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="That user is already in this family")
    mode = (access_mode or "view").strip().lower()
    if mode not in ("edit", "view"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="access_mode must be edit or view")
    m = FamilyMember(
        family_id=family_id,
        user_id=int(user.id),
        role="member",
        is_family_owner=False,
        access_mode=mode,
    )
    db.add(m)
    db.commit()
    db.refresh(m)
    return m


def _apply_family_membership_update(*, db, family_id: int, member_user_id: int, payload: FamilyMemberUpdateIn) -> FamilyMember:
    member = db.execute(
        select(FamilyMember).where(FamilyMember.family_id == family_id, FamilyMember.user_id == member_user_id)
    ).scalar_one_or_none()
    if member is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Member not found in this family")

    if payload.role is not None:
        r = (payload.role or "").strip()[:50]
        if not r:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="role cannot be empty")
        member.role = r

    if payload.access_mode is not None:
        mode = payload.access_mode.strip().lower()
        if mode not in ("edit", "view"):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="access_mode must be edit or view")
        if bool(getattr(member, "is_family_owner", False)) and mode == "view":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Family owner must have edit access",
            )
        member.access_mode = mode

    if payload.is_family_owner is True:
        for m in db.execute(select(FamilyMember).where(FamilyMember.family_id == family_id)).scalars().all():
            m.is_family_owner = int(m.user_id) == int(member_user_id)
        member = db.execute(
            select(FamilyMember).where(FamilyMember.family_id == family_id, FamilyMember.user_id == member_user_id)
        ).scalar_one()
        member.access_mode = "edit"
    elif payload.is_family_owner is False:
        if bool(getattr(member, "is_family_owner", False)):
            all_m = list(
                db.execute(select(FamilyMember).where(FamilyMember.family_id == family_id)).scalars().all()
            )
            if sum(1 for m in all_m if bool(getattr(m, "is_family_owner", False))) <= 1:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cannot remove the only family owner. Promote another member to owner first.",
                )
            member.is_family_owner = False

    db.commit()
    db.refresh(member)
    return member


_invite_send_rate: dict[int, list[float]] = {}
_INVITE_SEND_RATE_WINDOW_S = 3600
_INVITE_SEND_MAX_PER_FAMILY_PER_HOUR = 20
_invite_rate_lock = threading.Lock()


def _hash_invite_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _allow_family_invite_send(family_id: int) -> bool:
    now = time.time()
    with _invite_rate_lock:
        lst = _invite_send_rate.setdefault(int(family_id), [])
        lst[:] = [t for t in lst if now - t < _INVITE_SEND_RATE_WINDOW_S]
        if len(lst) >= _INVITE_SEND_MAX_PER_FAMILY_PER_HOUR:
            return False
        lst.append(now)
        return True


def _public_app_base_url(*, request: Optional[Request]) -> str:
    configured = (settings.APP_PUBLIC_BASE_URL or "").strip().rstrip("/")
    if configured:
        return configured
    if request is not None:
        origin = (request.headers.get("origin") or "").strip().rstrip("/")
        if origin:
            return origin
    return ""


def _invite_accept_url(*, token: str, request: Optional[Request]) -> str:
    base = _public_app_base_url(request=request)
    path_suffix = "invite/?token=" + quote(token, safe="")
    if base:
        return f"{base}/{path_suffix}"
    return f"./{path_suffix}"


def _login_password_reset_url(*, token: str, request: Optional[Request]) -> str:
    base = _public_app_base_url(request=request).rstrip("/")
    tail = "login.html?reset=" + quote(token, safe="")
    if base:
        return f"{base}/{tail}"
    return f"./{tail}"


def _send_signup_welcome_email(*, user: User, family: Family) -> None:
    """One Welcome email when the starter family and its trial are created."""
    from .billing_entitlement import trial_ends_at
    from .email_service import send_welcome_email
    from .email_templates import resolve_app_url

    if not (settings.RESEND_API_KEY or "").strip():
        logger.warning("Welcome email skipped: RESEND_API_KEY is not set")
        return
    if _is_staging_deployment() and not _staging_auth_email_allowed(str(user.email)):
        logger.info("Welcome email skipped; staging allowlist user id=%s", getattr(user, "id", None))
        return
    trial_end = trial_ends_at(getattr(family, "created_at", None))
    if trial_end is None:
        logger.warning("Welcome email skipped: trial end date is unknown for user id=%s", getattr(user, "id", None))
        return
    send_welcome_email(
        api_key=settings.RESEND_API_KEY,
        to_addr=str(user.email),
        app_url=resolve_app_url(
            is_staging_deployment=_is_staging_deployment(),
            app_public_base_url=settings.APP_PUBLIC_BASE_URL,
        ),
        first_name=str(getattr(user, "first_name", "") or ""),
        reply_to=(settings.TRANSACTIONAL_REPLY_TO or "").strip() or None,
        trial_ends_on=trial_end,
    )


def _send_password_reset_email_sync(*, to_addr: str, subject: str, text_body: str) -> None:
    """Transactional email to the account owner (same delivery stack as invites)."""
    if _contact_resend_configured():
        _send_invite_via_resend_sync(to_addr=to_addr, subject=subject, text_body=text_body, reply_to=None)
        return
    if _contact_smtp_configured():
        _send_invite_via_smtp_sync(to_addr=to_addr, subject=subject, text_body=text_body, reply_to=None)
        return
    raise RuntimeError("Password reset email is not configured (need Resend or SMTP).")


class RegisterIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    email: EmailStr
    password: str = Field(min_length=8, max_length=200)
    # Kept optional so older clients are not required to send it. New signups store
    # first_name and last_name; name is derived for existing display and Stripe.
    name: Optional[str] = None
    first_name: str = Field(
        min_length=1,
        max_length=80,
        validation_alias=AliasChoices("first_name", "firstName"),
    )
    last_name: str = Field(
        min_length=1,
        max_length=80,
        validation_alias=AliasChoices("last_name", "lastName"),
    )
    # Omitted by older clients. Present (including []) only when this signup
    # showed the optional "what matters most" step.
    onboarding_goals: Optional[list[str]] = None
    onboarding_goal_other: Optional[str] = Field(default=None, max_length=80)

    @field_validator("onboarding_goals")
    @classmethod
    def _normalize_goals(cls, v: object) -> object:
        if v is None:
            return None
        if not isinstance(v, list):
            raise ValueError("Goals must be a list")
        return _normalize_onboarding_goals(v)

    @field_validator("onboarding_goal_other", mode="before")
    @classmethod
    def _clean_goal_other(cls, v: object) -> object:
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("Other goal contains invalid characters")
        text = " ".join(v.split())
        if not text:
            return None
        if len(text) > 80:
            raise ValueError("Other goal is too long")
        if any(ch in text for ch in "<>") or any(ord(ch) < 32 for ch in text):
            raise ValueError("Other goal contains invalid characters")
        return text

    @field_validator("first_name", "last_name", mode="before")
    @classmethod
    def _clean_person_name(cls, v: object) -> object:
        if not isinstance(v, str):
            return v
        text = " ".join(v.split())
        if any(ch in text for ch in "<>") or any(ord(ch) < 32 for ch in text):
            raise ValueError("Name contains invalid characters")
        return text


class LoginIn(BaseModel):
    email: EmailStr
    password: str
    keep_me_logged_in: bool = False


class PasswordResetRequestIn(BaseModel):
    email: EmailStr


class PasswordResetCompleteIn(BaseModel):
    token: str = Field(min_length=24, max_length=500)
    new_password: str = Field(min_length=8, max_length=200)


class CheckEmailIn(BaseModel):
    email: EmailStr


class EmailExistsOut(BaseModel):
    exists: bool


class ContactIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: EmailStr
    subject: str = Field(min_length=1, max_length=200)
    message: str = Field(min_length=1, max_length=10000)

    @field_validator("name", "subject", "message", mode="before")
    @classmethod
    def _strip_text(cls, v: object) -> object:
        if isinstance(v, str):
            return v.strip()
        return v


class UserOut(BaseModel):
    id: int
    email: EmailStr
    name: Optional[str] = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    # Null when the optional onboarding question was never saved. Empty list when
    # they continued without choosing. Not included on public or operator lists.
    onboarding_goals: Optional[list[str]] = None
    onboarding_goal_other: Optional[str] = None


class ProfileUpdateIn(BaseModel):
    """Name-only profile update. Email stays the login identity and is not accepted here."""

    model_config = ConfigDict(populate_by_name=True)

    first_name: Optional[str] = Field(default=None, validation_alias=AliasChoices("first_name", "firstName"))
    last_name: Optional[str] = Field(default=None, validation_alias=AliasChoices("last_name", "lastName"))

    @field_validator("first_name", "last_name", mode="before")
    @classmethod
    def _clean_name(cls, v: object) -> object:
        if v is None:
            return None
        return _clean_profile_name(v) or ""


class AuthMeOut(BaseModel):
    user: UserOut
    is_platform_admin: bool = False
    platform_role: Literal["subscriber", "admin"] = "subscriber"
    # True only while setup has not been finished. Existing customers are marked
    # finished once at startup, so a null timestamp is not enough on its own.
    needs_onboarding: bool = False


class MaintenanceUserOut(BaseModel):
    """User row for operator maintenance UI (no password hash)."""

    id: int
    email: EmailStr
    name: Optional[str] = None
    created_at: datetime


class RegisterOut(BaseModel):
    user: UserOut
    # Same JWT as Set-Cookie; used when the browser does not persist cross-site cookies (e.g. some GitHub Pages + API setups).
    access_token: str
    # True only when the starter family was created. That family's created_at is the trial start.
    trial_started: bool = False
    # The one family for this onboarding. Setup must save into this id.
    family_id: Optional[int] = None


class FamilyCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)


class FamilyOut(BaseModel):
    id: int
    name: str
    role: str
    is_family_owner: bool = False
    access_mode: str = "edit"
    balance_threshold_min: Optional[float] = None
    balance_threshold_max: Optional[float] = None


class FamilyForecastThresholdsPatch(BaseModel):
    balance_threshold_min: Optional[float] = None
    balance_threshold_max: Optional[float] = None


class BillingStatusOut(BaseModel):
    product_code: str
    product_name: str
    entitled: bool
    phase: str
    trial_days: int
    trial_days_remaining: Optional[int] = None
    trial_ends_on: Optional[str] = None
    trial_ends_at: Optional[str] = None
    first_charge_on: Optional[str] = None
    first_charge_at: Optional[str] = None
    in_app_trial: bool = False
    status: str
    lookup_key: Optional[str] = None
    current_period_end: Optional[str] = None
    cancel_at_period_end: bool = False
    last_payment_failed_on: Optional[str] = None
    next_payment_attempt_on: Optional[str] = None
    pending_lookup_key: Optional[str] = None
    pending_change_on: Optional[str] = None
    portal_available: bool = False
    stripe_subscription_id: Optional[str] = None
    complimentary_access: bool = False
    complimentary_access_active: bool = False
    complimentary_access_expires_at: Optional[str] = None


class FamilyMemberOut(BaseModel):
    user_id: int
    email: EmailStr
    name: Optional[str] = None
    role: str
    is_family_owner: bool
    access_mode: str


class FamilyMemberAddIn(BaseModel):
    email: EmailStr
    access_mode: Literal["edit", "view"] = "view"


class FamilyMemberUpdateIn(BaseModel):
    access_mode: Optional[Literal["edit", "view"]] = None
    role: Optional[str] = Field(default=None, max_length=50)
    is_family_owner: Optional[bool] = None


class FamilyInviteCreateIn(BaseModel):
    email: EmailStr
    access_mode: Literal["edit", "view"] = "view"


class FamilyInviteCreatedOut(BaseModel):
    id: int
    email: EmailStr
    access_mode: str
    expires_at: datetime
    email_sent: bool
    accept_url: str


class FamilyInvitePendingOut(BaseModel):
    id: int
    email: EmailStr
    access_mode: str
    created_at: datetime
    expires_at: datetime


class PublicInviteDetailsOut(BaseModel):
    ok: bool
    family_name: str
    invitee_email: EmailStr
    access_mode: str
    expires_at: datetime


class InviteAcceptIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)


class InviteAcceptOut(BaseModel):
    ok: bool
    family_id: int
    already_member: bool = False


class PlatformAdminFamilyMembershipOut(BaseModel):
    family_id: int
    family_name: str
    role: str
    is_family_owner: bool
    access_mode: str


class PlatformAdminUserOut(BaseModel):
    id: int
    email: EmailStr
    name: Optional[str] = None
    created_at: datetime
    last_login_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None
    last_data_at: Optional[datetime] = None
    last_active_at: Optional[datetime] = None
    transaction_count: int = 0
    account_count: int = 0
    platform_role: Literal["subscriber", "admin"]
    status: Literal["active", "no_family"]
    primary_family_name: Optional[str] = None
    primary_family_role: Optional[str] = None
    memberships: list[PlatformAdminFamilyMembershipOut]
    complimentary_access: bool = False
    complimentary_access_active: bool = False
    complimentary_access_expires_at: Optional[datetime] = None


class PlatformAdminAuditEntryOut(BaseModel):
    id: int
    created_at: datetime
    actor_user_id: int
    actor_email: Optional[str] = None
    target_user_id: Optional[int] = None
    action: str
    detail: str


class PlatformAdminUserDetailOut(PlatformAdminUserOut):
    recent_audit: list[PlatformAdminAuditEntryOut] = Field(default_factory=list)
    paid_subscription_warning: bool = False
    paid_families: list["PlatformPaidFamilyWarningOut"] = Field(default_factory=list)


class PlatformPaidFamilyWarningOut(BaseModel):
    family_id: int
    family_name: str
    stripe_status: str
    lookup_key: Optional[str] = None


class PlatformComplimentaryAccessIn(BaseModel):
    complimentary_access: bool
    complimentary_access_expires_at: Optional[str] = None


class PlatformComplimentaryAccessOut(BaseModel):
    complimentary_access: bool
    complimentary_access_active: bool
    complimentary_access_expires_at: Optional[datetime] = None
    paid_subscription_warning: bool = False
    paid_families: list[PlatformPaidFamilyWarningOut] = Field(default_factory=list)


class PlatformUserPlatformRoleIn(BaseModel):
    platform_role: Literal["subscriber", "admin"]


class PlatformFamilyMembershipRoleIn(BaseModel):
    family_role: Literal["owner", "edit", "view"]


class PlatformUserInviteIn(BaseModel):
    email: EmailStr
    family_id: int
    family_role: Literal["owner", "edit", "view"] = "view"


class PlatformFamilySummaryOut(BaseModel):
    id: int
    name: str


class PlatformPasswordIn(BaseModel):
    new_password: str = Field(min_length=8, max_length=200)


class PlatformUserPurgeOut(BaseModel):
    ok: bool
    deleted_user_id: int
    deleted_email: EmailStr
    deleted_memberships: int
    deleted_invites: int
    deleted_expected_transactions: int
    deleted_expected_overrides: int


class PlatformOverviewOut(BaseModel):
    message: str
    deployment: str = "unknown"
    database_name: str = ""
    database_host_kind: str = ""
    database_host_hint: str = ""
    isolated_from_production: bool = True
    stripe_mode: str = "none"
    writes_enabled: bool = True
    staging_auth_restricted: bool = False
    staging_access_mode: str = ""


class PlatformEmailTestOut(BaseModel):
    ok: bool = True
    id: str = ""
    to: str = ""
    template: str = ""


class CategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    group_id: Optional[int] = None


class CategoryOut(BaseModel):
    id: int
    name: str
    sort_order: int = 0
    group_id: Optional[int] = None
    group_name: Optional[str] = None
    fg_color: Optional[str] = None
    bg_color: Optional[str] = None
    archived: bool = False


class CategoryUpdateIn(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=255)
    fg_color: Optional[str] = Field(default=None, max_length=20)
    bg_color: Optional[str] = Field(default=None, max_length=20)
    sort_order: Optional[int] = None
    group_id: Optional[int] = None
    archived: Optional[bool] = None


class CategoryReorderIn(BaseModel):
    ordered_ids: list[int] = Field(min_length=1, description="Category IDs in desired display order")


class CategoryGroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)


class CategoryGroupOut(BaseModel):
    id: int
    name: str
    sort_order: int = 0


class CategoryGroupTreeOut(CategoryGroupOut):
    categories: list[CategoryOut]


class CategoriesTreeOut(BaseModel):
    groups: list[CategoryGroupTreeOut]


class CategoryTreeGroupLayoutIn(BaseModel):
    id: Optional[int] = None
    name: str = Field(min_length=1, max_length=255)
    category_ids: list[int] = Field(default_factory=list)


class CategoryTreeLayoutIn(BaseModel):
    groups: list[CategoryTreeGroupLayoutIn] = Field(min_length=1)


class CategoryUsageSummaryOut(BaseModel):
    """Rollups for category manager UI (assignments + uncategorized safety)."""

    by_category_id: dict[str, int] = Field(default_factory=dict)
    uncategorized_transactions: int = 0
    uncategorized_expected: int = 0


class CategorySeedDefaultsIn(BaseModel):
    force: bool = False


def _default_category_blueprint_rows() -> list[tuple[str, str, Optional[str]]]:
    """Return (group_name, new_category_name, map_old_name_or_none) from bundled CSV."""
    path = Path(__file__).resolve().parent / "default_categories.csv"
    raw = path.read_text(encoding="utf-8")
    reader = csv.reader(io.StringIO(raw))
    next(reader, None)  # header
    current_group: Optional[str] = None
    out: list[tuple[str, str, Optional[str]]] = []
    for parts in reader:
        if not parts:
            continue
        while len(parts) < 4:
            parts.append("")
        g = (parts[1] or "").strip()
        c = (parts[2] or "").strip()
        m = (parts[3] or "").strip()
        if g:
            current_group = g
        if not c:
            continue
        if not current_group:
            continue
        out.append((current_group, c, m or None))
    return out


class ReconciledDaysOut(BaseModel):
    month: str
    dates: list[date]


class ReconciledDayUpsertIn(BaseModel):
    date: date
    reconciled: bool = True


class VerifiedBalanceItemOut(BaseModel):
    date: date
    amount: Decimal
    projected_amount: Optional[Decimal] = None
    unexplained_difference: Optional[Decimal] = None


class VerifiedBalancesOut(BaseModel):
    month: str
    items: list[VerifiedBalanceItemOut]


class VerifiedBalanceUpsertIn(BaseModel):
    date: date
    amount: Decimal = Field(..., ge=Decimal("-999999999"), le=Decimal("999999999"))
    # Optional: when sent, the reconciled flag for this date is written in the same commit.
    reconciled: Optional[bool] = None


class VerifiedBalancePreviewOut(BaseModel):
    date: date
    amount: Decimal
    projected_amount: Optional[Decimal] = None
    unexplained_difference: Optional[Decimal] = None
    gap_start: Optional[date] = None
    gap_end: Optional[date] = None


class VerifiedBalanceCatchUpOut(BaseModel):
    show_prompt: bool = False
    days_behind: int = 0
    last_activity_date: Optional[date] = None


class ForecastConfidenceOut(BaseModel):
    last_confirmed_balance_date: Optional[date] = None
    days_since_confirmed: Optional[int] = None
    confidence_level: str = "unknown"  # high | medium | low | very_low | unknown
    show_verify_cta: bool = False


class LowBalanceFirstHitOut(BaseModel):
    threshold: Decimal
    start: date
    days: int
    mode: str
    hit_date: Optional[date] = None
    hit_balance: Optional[Decimal] = None


class HighBalanceFirstHitOut(BaseModel):
    ceiling: Decimal
    start: date
    days: int
    mode: str
    hit_date: Optional[date] = None
    hit_balance: Optional[Decimal] = None


CLIENT_REQUEST_ID_PATTERN = r"^[A-Za-z0-9_-]{16,64}$"


class TransactionIn(BaseModel):
    date: date
    description: str = Field(default="", max_length=500)
    notes: Optional[str] = Field(default=None, max_length=500)
    kind: TransactionKind
    amount: Decimal = Field(gt=0)
    category_id: Optional[int] = None
    fg_color: Optional[str] = Field(default=None, max_length=20)
    bg_color: Optional[str] = Field(default=None, max_length=20)
    reimbursable: bool = False
    client_request_id: Optional[str] = Field(default=None, max_length=64, pattern=CLIENT_REQUEST_ID_PATTERN)


class TransactionOut(BaseModel):
    id: int
    date: date
    description: str
    notes: Optional[str] = None
    kind: TransactionKind
    amount: Decimal
    category: Optional[str] = None
    category_id: Optional[int] = None
    fg_color: Optional[str] = None
    bg_color: Optional[str] = None
    reimbursable: bool = False


class TransactionsListOut(BaseModel):
    items: list[TransactionOut]
    totals: dict[str, Decimal]


def _favorite_name(value: str) -> str:
    cleaned = str(value).strip()
    if not cleaned:
        raise ValueError("Favorite name is required")
    if len(cleaned) > 120:
        raise ValueError("Favorite name is too long")
    return cleaned


def _favorite_amount(value: Decimal) -> Decimal:
    amount = Decimal(value)
    quantized = amount.quantize(Decimal("0.01"))
    if amount != quantized:
        raise ValueError("Amount can have at most two decimal places")
    if quantized > Decimal("9999999999.99"):
        raise ValueError("Amount is too large")
    return quantized


def _favorite_notes(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = str(value).strip()
    if len(cleaned) > 500:
        raise ValueError("Notes are too long")
    return cleaned or None


class FavoriteTransactionIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: TransactionKind
    amount: Decimal = Field(gt=0)
    category_id: Optional[int] = None
    account_id: Optional[int] = None
    notes: Optional[str] = Field(default=None, max_length=500)

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        return _favorite_name(value)

    @field_validator("amount")
    @classmethod
    def _clean_amount(cls, value: Decimal) -> Decimal:
        return _favorite_amount(value)

    @field_validator("notes")
    @classmethod
    def _clean_notes(cls, value: Optional[str]) -> Optional[str]:
        return _favorite_notes(value)


class FavoriteTransactionUpdateIn(BaseModel):
    name: Optional[str] = Field(default=None, max_length=120)
    kind: Optional[TransactionKind] = None
    amount: Optional[Decimal] = Field(default=None, gt=0)
    category_id: Optional[int] = None
    account_id: Optional[int] = None
    notes: Optional[str] = Field(default=None, max_length=500)

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return _favorite_name(value)

    @field_validator("amount")
    @classmethod
    def _clean_amount(cls, value: Optional[Decimal]) -> Optional[Decimal]:
        if value is None:
            return None
        return _favorite_amount(value)

    @field_validator("notes")
    @classmethod
    def _clean_notes(cls, value: Optional[str]) -> Optional[str]:
        return _favorite_notes(value)


class FavoriteTransactionOut(BaseModel):
    id: int
    name: str
    kind: TransactionKind
    amount: Decimal
    category_id: Optional[int] = None
    account_id: Optional[int] = None
    notes: Optional[str] = None
    created_at: datetime
    updated_at: datetime

class TransactionsPurgeAfterOut(BaseModel):
    deleted: int

class TransactionsPurgeImportedOut(BaseModel):
    deleted: int
    used_markers: list[str] = Field(default_factory=list, description="Which columns were used to identify imported rows.")

class ReimbursementIn(BaseModel):
    date: date
    vendor: str = Field(min_length=1, max_length=255)
    description: Optional[str] = Field(default=None, max_length=500)
    amount: Decimal = Field(gt=0)
    category: str = Field(min_length=1, max_length=120)
    status: Literal[
        "Needs Review",
        "Ready to Submit",
        "Submitted",
        "Partially Reimbursed",
        "Fully Reimbursed",
        "Not Reimbursable",
    ] = "Needs Review"
    notes: Optional[str] = Field(default=None, max_length=1000)
    source_type: Optional[str] = Field(default=None, max_length=80)
    linked_transaction_id: Optional[int] = None
    is_recurring: bool = False
    frequency: Optional[Literal["monthly", "quarterly", "semiannual", "annual"]] = None
    series_id: Optional[str] = Field(default=None, max_length=40)
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    auto_create_future: bool = True
    apply_scope: Literal["this", "future"] = "future"


class ReimbursementStatusIn(BaseModel):
    status: Literal[
        "Needs Review",
        "Ready to Submit",
        "Submitted",
        "Partially Reimbursed",
        "Fully Reimbursed",
        "Not Reimbursable",
    ]


class ReimbursementOut(BaseModel):
    id: int
    user_id: int
    date: date
    vendor: str
    description: Optional[str] = None
    amount: Decimal
    category: str
    status: str
    notes: Optional[str] = None
    source_type: Optional[str] = None
    linked_transaction_id: Optional[int] = None
    is_recurring: bool = False
    frequency: Optional[str] = None
    series_id: Optional[str] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    created_at: datetime
    updated_at: datetime


class ReimbursementImportRowIn(BaseModel):
    date: date
    vendor: str = Field(min_length=1, max_length=255)
    amount: Decimal = Field(gt=0)
    category: str = Field(default="Other", min_length=1, max_length=120)
    status: Literal[
        "Needs Review",
        "Ready to Submit",
        "Submitted",
        "Partially Reimbursed",
        "Fully Reimbursed",
        "Not Reimbursable",
    ] = "Needs Review"
    notes: Optional[str] = Field(default=None, max_length=1000)


class ReimbursementImportSaveIn(BaseModel):
    rows: list[ReimbursementImportRowIn] = Field(default_factory=list)


class ReimbursementPasteImportIn(BaseModel):
    text: str = Field(min_length=1, max_length=50000)


class ReimbursementImportDraftRowOut(BaseModel):
    include: bool = True
    date: Optional[date] = None
    vendor: str = ""
    normalized_vendor: str
    amount: Optional[Decimal] = None
    suggested_category: str = "Other"
    status: str = "Needs Review"
    notes: Optional[str] = None
    possible_duplicate: bool = False


class ReimbursementImportDraftOut(BaseModel):
    rows: list[ReimbursementImportDraftRowOut] = Field(default_factory=list)
    found: int = 0
    message: Optional[str] = None


class ReimbursementImportSaveOut(BaseModel):
    created: int
    items: list[ReimbursementOut] = Field(default_factory=list)

class MaintenanceSqlIn(BaseModel):
    sql: str = Field(min_length=1, description="Single SQL statement to execute.")

class MaintenanceSqlOut(BaseModel):
    statement_type: str
    rowcount: Optional[int] = None
    rows: Optional[list[dict[str, object]]] = None


class AccountIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    type: AccountType = AccountType.checking
    starting_balance: Decimal
    starting_balance_date: date
    client_request_id: Optional[str] = Field(default=None, max_length=64, pattern=CLIENT_REQUEST_ID_PATTERN)


class AccountUpdateIn(BaseModel):
    starting_balance: Decimal
    starting_balance_date: date


class AccountOut(BaseModel):
    id: int
    name: str
    type: AccountType
    starting_balance: Decimal
    starting_balance_date: date


class ExpectedTransactionIn(BaseModel):
    account_id: int
    start_date: date
    end_date: Optional[date] = None
    end_count: Optional[int] = Field(default=None, ge=1, le=10000)
    recurrence: Recurrence = Recurrence.monthly
    # First recurrence day. Null means start_date.day.
    day_of_month: Optional[int] = Field(default=None, ge=1, le=31)
    # twice_monthly: second day of month (1–31). semiannual: second calendar month (1–12) + day.
    second_day_of_month: Optional[int] = Field(default=None, ge=1, le=31)
    second_occurrence_month: Optional[int] = Field(default=None, ge=1, le=12)

    description: str = Field(default="", max_length=500)
    notes: Optional[str] = Field(default=None, max_length=500)
    kind: TransactionKind = TransactionKind.expense
    amount: Decimal = Field(gt=0)
    reimbursable: bool = False
    variable: bool = False

    category_id: Optional[int] = None
    fg_color: Optional[str] = Field(default=None, max_length=20)
    bg_color: Optional[str] = Field(default=None, max_length=20)
    client_request_id: Optional[str] = Field(default=None, max_length=64, pattern=CLIENT_REQUEST_ID_PATTERN)
    # Create only: delete this one-time transaction in the same commit (convert one-time to recurring).
    replace_transaction_id: Optional[int] = Field(default=None, ge=1)


class ExpectedTransactionOut(BaseModel):
    id: int
    account: str
    account_id: int
    start_date: date
    end_date: Optional[date]
    end_count: Optional[int] = None
    recurrence: Recurrence
    day_of_month: Optional[int] = None
    second_day_of_month: Optional[int] = None
    second_occurrence_month: Optional[int] = None
    description: str
    notes: Optional[str] = None
    kind: TransactionKind
    amount: Decimal
    reimbursable: bool = False
    variable: bool = False
    category: Optional[str]
    category_id: Optional[int] = None
    fg_color: Optional[str] = None
    bg_color: Optional[str] = None
    created_by: int
    # First display/cash-flow date on or after "today", same rules as expected-calendar (cancels + moved_to_date).
    next_occurrence_date: Optional[date] = None
    # Scheduled series date for that row, before a one-date move. Editors must
    # target this occurrence, not the display date.
    next_occurrence_scheduled_date: Optional[date] = None
    # Effective values for that next calendar occurrence (override-aware; matches expected-calendar).
    next_occurrence_amount: Optional[Decimal] = None
    next_occurrence_variable: Optional[bool] = None
    next_occurrence_kind: Optional[TransactionKind] = None
    next_occurrence_description: Optional[str] = None


def _validate_expected_transaction_recurrence(payload: ExpectedTransactionIn) -> None:
    if payload.end_count is not None and payload.end_date is not None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Provide only one of end_date or end_count")
    if payload.recurrence == Recurrence.once and payload.end_count is not None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="end_count is only valid for recurring series")
    rule_day = _resolved_recurrence_day(payload.start_date, payload.day_of_month)
    if payload.recurrence == Recurrence.twice_monthly:
        if payload.second_day_of_month is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="second_day_of_month is required for twice monthly recurrence",
            )
        if payload.second_day_of_month == rule_day:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Second day of month must differ from the start date's day of month",
            )
        if payload.second_occurrence_month is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="second_occurrence_month is not valid when recurrence is twice monthly",
            )
    elif payload.recurrence == Recurrence.semiannual:
        if payload.second_day_of_month is None or payload.second_occurrence_month is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="second_occurrence_month and second_day_of_month are required for twice yearly recurrence",
            )
        if (
            payload.second_occurrence_month == payload.start_date.month
            and payload.second_day_of_month == rule_day
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Second yearly date must differ from the start date",
            )
    elif payload.recurrence == Recurrence.bimonthly:
        # Fixed schedule (15th + last day); no extra parameters allowed.
        if payload.second_day_of_month is not None or payload.second_occurrence_month is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="second occurrence fields are not valid when recurrence is bimonthly",
            )
    elif payload.second_day_of_month is not None or payload.second_occurrence_month is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="second occurrence fields are only valid for twice monthly or twice yearly recurrence",
        )


class ExpectedInstanceOverrideIn(BaseModel):
    # Cancel removes this occurrence from the effective schedule.
    action: Literal["cancel", "update"] = "update"

    account_id: Optional[int] = None
    kind: Optional[TransactionKind] = None
    amount: Optional[Decimal] = None
    description: Optional[str] = None
    reimbursable: Optional[bool] = None
    moved_to_date: Optional[date] = None
    category_id: Optional[int] = None
    variable: Optional[bool] = None
    fg_color: Optional[str] = Field(default=None, max_length=20)
    bg_color: Optional[str] = Field(default=None, max_length=20)


class ApplyFromOccurrenceIn(BaseModel):
    account_id: int
    kind: TransactionKind
    amount: Decimal = Field(gt=0)
    description: str = Field(default="", max_length=500)
    reimbursable: Optional[bool] = None
    category_id: Optional[int] = None
    notes: Optional[str] = Field(default=None, max_length=500)
    recurrence: Optional[Recurrence] = None
    second_day_of_month: Optional[int] = Field(default=None, ge=1, le=31)
    second_occurrence_month: Optional[int] = Field(default=None, ge=1, le=12)
    variable: bool = False
    fg_color: Optional[str] = Field(default=None, max_length=20)
    bg_color: Optional[str] = Field(default=None, max_length=20)
    # When rescheduling "this and future", set the future series start to this date (may be
    # before occurrence_date when moving occurrences earlier).
    effective_start_date: Optional[date] = None


class ApplyFromOccurrenceOut(BaseModel):
    mode: Literal["updated_in_place", "split"]
    future_series_id: int
    ended_series_id: Optional[int] = None


class EndFromOccurrenceOut(BaseModel):
    mode: Literal["ended", "deleted"]
    expected_id: Optional[int] = None
    ended_at: Optional[date] = None


class ExpectedCalendarItemOut(BaseModel):
    expected_transaction_id: int
    date: date
    # For moved occurrences, this is the original scheduled date used to key overrides.
    # For normal occurrences, occurrence_date == date.
    occurrence_date: date
    account_id: int
    account: str
    kind: TransactionKind
    amount: Decimal
    description: str
    notes: Optional[str] = None
    reimbursable: bool = False
    category_id: Optional[int] = None
    category: Optional[str] = None
    variable: bool = False
    fg_color: Optional[str] = None
    bg_color: Optional[str] = None


class ExpectedCalendarOut(BaseModel):
    month: str
    items: list[ExpectedCalendarItemOut]


# Open-ended recurring series have no natural end. Expand upcoming occurrences
# through today + this many years. Returned in every ledger response so clients
# (and operators) see the bound — it is not a silent omit of older history.
OPEN_SERIES_FORWARD_YEARS = 10
LEDGER_CHUNK_DAYS = 366
LEDGER_DEFAULT_LIMIT = 50
LEDGER_MAX_LIMIT = 100


class TransactionLedgerItemOut(BaseModel):
    row_type: Literal["actual", "expected"]
    date: date
    occurrence_date: Optional[date] = None
    id: Optional[int] = None
    expected_transaction_id: Optional[int] = None
    account_id: Optional[int] = None
    account: Optional[str] = None
    kind: TransactionKind
    amount: Decimal
    description: str
    notes: Optional[str] = None
    category_id: Optional[int] = None
    category: Optional[str] = None
    recurrence: Optional[Recurrence] = None
    variable: bool = False
    reimbursable: bool = False
    fg_color: Optional[str] = None
    bg_color: Optional[str] = None
    # Day-level balance check-in context — not proof that this row was paid.
    day_reconciled: bool = False
    day_adjusted: bool = False


class TransactionLedgerOut(BaseModel):
    items: list[TransactionLedgerItemOut]
    next_cursor: Optional[str] = None
    history_start: date
    horizon_end: date
    open_series_horizon_years: int = OPEN_SERIES_FORWARD_YEARS
    today: date


class CategoryTotalsLineOut(BaseModel):
    category_id: Optional[int] = None
    category_name: str
    income_actual: Decimal = Decimal("0")
    expense_actual: Decimal = Decimal("0")
    income_estimated: Decimal = Decimal("0")
    expense_estimated: Decimal = Decimal("0")


class CategoryTotalsReportOut(BaseModel):
    start_date: date
    end_date: date
    mode: Literal["actual", "actual_plus_estimated"]
    as_of: date
    lines: list[CategoryTotalsLineOut]
    sum_income_actual: Decimal = Decimal("0")
    sum_expense_actual: Decimal = Decimal("0")
    sum_income_estimated: Decimal = Decimal("0")
    sum_expense_estimated: Decimal = Decimal("0")
    verified_balance_warnings: list[str] = Field(default_factory=list)


class ProjectionDailyOut(BaseModel):
    date: date
    net_cashflow: Decimal
    total_balance: Decimal

    # Present only when requested via query parameter.
    account_cashflow: Optional[dict[int, Decimal]] = None
    account_balance: Optional[dict[int, Decimal]] = None


class ProjectionOut(BaseModel):
    start: date
    days: int
    accounts: list[AccountOut]
    daily: list[ProjectionDailyOut]


class CalendarDayBalanceOut(BaseModel):
    date: date
    start: Optional[str] = None
    tx_net: Optional[str] = None
    end: Optional[str] = None
    verified: bool = False
    verified_amount: Optional[str] = None
    projected_end: Optional[str] = None


class CalendarMonthDailyOut(BaseModel):
    month: str
    mode: str
    days: list[CalendarDayBalanceOut]


def _parse_cors_origins(raw: str) -> list[str]:
    """Split comma-separated origins; normalize full URLs to scheme+host (GitHub Pages Origin has no path)."""
    out: list[str] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        parsed = urlparse(part)
        if parsed.scheme and parsed.netloc:
            out.append(f"{parsed.scheme}://{parsed.netloc}")
        else:
            out.append(part)
    return out


app = FastAPI(title="BalanceWhiz")

from .stripe_billing import register_stripe_routes  # noqa: E402
from .billing_catalog import PRODUCT_CODE, TRIAL_DAYS  # noqa: E402

register_stripe_routes(app, settings, logger, session_factory=SessionLocal)

if settings.CORS_ORIGINS:
    origins = _parse_cors_origins(settings.CORS_ORIGINS)
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )


@app.middleware("http")
async def touch_user_last_seen(request: Request, call_next):
    path = request.url.path
    token = None
    if path.startswith("/api/") and path not in ("/api/health", "/api/debug/public-config"):
        if not path.startswith("/api/auth/login") and not path.startswith("/api/auth/register"):
            token = _read_access_token_from_request(request)
    shared = {"token": token}
    marker = _request_auth.set(shared)
    try:
        response = await call_next(request)
    finally:
        _request_auth.reset(marker)
    if token:
        # Routes that authenticate record the checked user; others still get the full check here.
        user_id = shared.get("user_id")
        if user_id is None:
            user_id = _decode_user_id_from_token_optional(token)
        if user_id is not None:
            _touch_last_seen_async(user_id)
    return response


@app.middleware("http")
async def protect_staging_from_production_data(request: Request, call_next):
    """Refuse writes when the staging site is pointed at a non-staging database or live Stripe."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return await call_next(request)
    if not _is_staging_deployment():
        return await call_next(request)
    path = request.url.path
    if not _database_looks_like_staging() and path not in _STAGING_UNSAFE_DB_ALLOWED_WRITE_PATHS:
        return JSONResponse(status_code=409, content={"detail": _STAGING_SHARED_DB_DETAIL})
    if _stripe_secret_mode() == "live" and path in _STAGING_STRIPE_MUTATION_PATHS:
        return JSONResponse(status_code=409, content={"detail": _STAGING_LIVE_STRIPE_DETAIL})
    return await call_next(request)


@app.middleware("http")
async def read_staging_access_pass(request: Request, call_next):
    """Record whether this request carries a valid staging pass. Never answers the request itself."""
    ok = _staging_pass_valid(request.headers.get(_STAGING_PASS_HEADER))
    marker = _staging_access_pass_ok.set(ok)
    try:
        return await call_next(request)
    finally:
        _staging_access_pass_ok.reset(marker)


@app.get("/api/staging/access", include_in_schema=False)
def staging_access_status():
    """Which staging gate is active, and whether this browser's pass is valid. Staging only."""
    if not _is_staging_deployment():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    mode = "password" if _staging_password_mode() else "allowlist"
    return {"mode": mode, "pass_valid": mode == "password" and _staging_access_pass_ok.get()}


@app.post("/api/staging/access", include_in_schema=False)
async def staging_access_unlock(request: Request):
    """Exchange the shared staging password for a signed pass. The password is never echoed or logged."""
    if not _is_staging_deployment():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    if not _staging_password_mode():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Staging password access is not turned on.")
    ip = _client_ip_for_rate_limit(request)
    if _staging_access_attempt_blocked(ip):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many attempts. Wait 15 minutes and try again.",
        )
    try:
        body = await request.json()
    except Exception:
        body = None
    candidate = body.get("password") if isinstance(body, dict) else None
    if not isinstance(candidate, str) or len(candidate) > 512 or not _staging_access_password_matches(candidate):
        _record_staging_access_failure(ip)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=_STAGING_ACCESS_WRONG_DETAIL)
    token, expires_at = _issue_staging_pass()
    return {"pass": token, "expires_at": expires_at.isoformat().replace("+00:00", "Z")}


@app.get("/api/health", include_in_schema=False)
def health():
    """Lightweight liveness probe (no DB) — used to wake Render before login."""
    return {"ok": True}


@app.get("/api/debug/public-config", include_in_schema=False)
def public_debug_config():
    """
    Safe diagnostics for GitHub Pages + Render cookie/CORS issues.
    Does not expose secrets.
    """
    raw = settings.CORS_ORIGINS or ""
    parsed = _parse_cors_origins(raw) if raw.strip() else []
    contact_ok = _contact_email_configured()
    resend_on = _contact_resend_configured()
    smtp_on = _contact_smtp_configured()
    cors_ok = bool(raw.strip() and parsed)
    if contact_ok:
        if resend_on:
            c_hint = "Resend (HTTPS) is configured — reliable from Render. Contact form uses it first if both Resend and SMTP are set."
        elif smtp_on:
            c_hint = (
                "SMTP to Microsoft 365 is configured. If sends time out from Render, add RESEND_API_KEY + "
                "RESEND_FROM (see backend/.env.example) and redeploy — HTTPS mail avoids blocked SMTP."
            )
        else:
            c_hint = "Contact delivery is configured."
    else:
        c_hint = (
            "Set either Resend (RESEND_API_KEY + RESEND_FROM + CONTACT_EMAIL_TO) or full SMTP "
            "(CONTACT_SMTP_* + CONTACT_EMAIL_TO) on the server, then redeploy."
        )
    return {
        "env": settings.ENV,
        "cors_middleware_enabled": cors_ok,
        "cors_allow_origins": parsed,
        "cors_origins_configured": bool(raw.strip()),
        "cors_hint": (
            "Browsers on your GitHub Pages site can call this API."
            if cors_ok
            else "Set CORS_ORIGINS on the server to your GitHub Pages origin (e.g. https://YOURNAME.github.io) or the contact form and app will fail from the browser."
        ),
        "auth_cookie_samesite": "none" if settings.ENV == "production" else "lax",
        "auth_cookie_secure": settings.ENV == "production",
        "contact_form_enabled": contact_ok,
        "contact_form_delivery": ("resend" if resend_on else ("smtp" if smtp_on else "none")),
        "contact_form_hint": c_hint,
        "family_invite_email_configured": _invite_email_delivery_configured(),
        "password_reset_email_configured": _invite_email_delivery_configured(),
        "app_public_base_url_configured": bool((settings.APP_PUBLIC_BASE_URL or "").strip()),
        "stripe_billing_configured": bool((settings.STRIPE_SECRET_KEY or "").strip()),
        "stripe_webhook_configured": bool((settings.STRIPE_WEBHOOK_SECRET or "").strip()),
        "billing_product_code": PRODUCT_CODE,
        "billing_trial_days": TRIAL_DAYS,
        "staging_auth_restricted": _staging_auth_allowlist_enforced(),
        "staging_auth_allowlist_configured": bool(_staging_auth_email_allowlist()),
        "deployment": "staging" if _is_staging_deployment() else settings.ENV,
        "database_name": _database_identity().get("database") or "",
        "database_host_kind": _database_identity().get("host_kind") or "",
        "isolated_from_production": (not _is_staging_deployment()) or _database_looks_like_staging(),
        "stripe_mode": _stripe_secret_mode(),
        "writes_enabled": _staging_db_writes_allowed(),
        "note": "GitHub Pages -> Render: ENV=production for SameSite=None; Secure cookies. Register/login also return access_token for Authorization: Bearer when cookies are blocked.",
    }


@app.post("/api/public/contact", include_in_schema=False)
async def public_contact(payload: ContactIn, request: Request):
    """
    Send a contact message to CONTACT_EMAIL_TO via Resend (preferred) or SMTP (e.g. Microsoft 365).
    """
    _require_staging_access_pass()
    if not _contact_email_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Contact form is not configured on this server.",
        )
    ip = _client_ip_for_rate_limit(request)
    if not _allow_contact_submission(ip):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many submissions; please try again later.",
        )

    to_addr = settings.CONTACT_EMAIL_TO.strip()
    subj = f"BalanceWhiz: {payload.subject}"
    body = f"Name: {payload.name}\nEmail: {payload.email}\n\n{payload.message}\n"
    reply_to = str(payload.email)

    if _contact_resend_configured():
        def _resend_job() -> None:
            _send_contact_via_resend_sync(
                to_addr=to_addr, subject=subj, text_body=body, reply_to=reply_to
            )

        try:
            await asyncio.wait_for(asyncio.to_thread(_resend_job), timeout=25.0)
        except asyncio.TimeoutError:
            logger.warning("Contact form Resend exceeded deadline")
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Mail provider did not answer in time. Try again shortly.",
            ) from None
        except ResendSendError as e:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Could not send via Resend: {e.message}",
            ) from None
        except Exception:
            logger.exception("Contact form Resend send failed")
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Could not deliver your message; please try again later.",
            ) from None
        return {"ok": True}

    if not _contact_smtp_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Contact form is not configured on this server.",
        )

    host = settings.CONTACT_SMTP_HOST.strip()
    port = int(settings.CONTACT_SMTP_PORT or 587)
    user = settings.CONTACT_SMTP_USER.strip()
    password = settings.CONTACT_SMTP_PASSWORD
    from_addr = (settings.CONTACT_EMAIL_FROM or user).strip()

    sock_to = max(5, int(settings.CONTACT_SMTP_SOCKET_TIMEOUT_SEC or 18))
    deadline = max(float(sock_to) + 2.0, float(settings.CONTACT_SMTP_OVERALL_DEADLINE_SEC or 26))

    def _send_sync() -> None:
        msg = EmailMessage()
        msg["Subject"] = subj
        msg["From"] = from_addr
        msg["To"] = to_addr
        msg["Reply-To"] = reply_to
        msg.set_content(body)
        ctx = ssl.create_default_context()
        with smtplib.SMTP(host, port, timeout=sock_to) as smtp:
            smtp.ehlo()
            smtp.starttls(context=ctx)
            smtp.ehlo()
            smtp.login(user, password)
            smtp.send_message(msg)

    try:
        await asyncio.wait_for(asyncio.to_thread(_send_sync), timeout=deadline)
    except asyncio.TimeoutError:
        logger.warning("Contact form SMTP exceeded %.0fs overall deadline (host=%s)", deadline, host)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "The email server did not finish in time from this host (common if the host blocks or throttles "
                "outbound SMTP, or Microsoft 365 is slow). Add Resend (RESEND_API_KEY + RESEND_FROM on the server) "
                "to send over HTTPS instead, or send via your own email app."
            ),
        ) from None
    except smtplib.SMTPAuthenticationError:
        logger.exception("Contact form SMTP authentication failed")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not deliver your message (mail sign-in failed). Please try again later.",
        ) from None
    except (OSError, smtplib.SMTPException) as e:
        logger.warning("Contact form SMTP error: %s", type(e).__name__)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not deliver your message; please try again later.",
        ) from None
    except Exception:
        logger.exception("Contact form SMTP send failed")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not deliver your message; please try again later.",
        ) from None

    return {"ok": True}


# ---------------------------------------------------------------------------
# In-app feedback: bug reports, quick reactions, beta pulse responses.
# ---------------------------------------------------------------------------


_FEEDBACK_KINDS = {"bug", "reaction", "pulse"}
_FEEDBACK_STATUSES = {"new", "in_progress", "resolved"}
_FEEDBACK_CATEGORIES = {"Bug", "UX confusion", "Feature request", "Praise"}
# Cap raw base64 payload at ~700 KB. A 500 KB PNG encodes to ~683 KB base64.
_FEEDBACK_SCREENSHOT_MAX_B64 = 700_000


class FeedbackIn(BaseModel):
    kind: Literal["bug", "reaction", "pulse"]
    what_trying: Optional[str] = None
    what_happened: Optional[str] = None
    contact_email: Optional[str] = None
    # Screenshot may arrive as a data URL or raw base64.
    screenshot: Optional[str] = None
    rating: Optional[str] = None
    comment: Optional[str] = None
    prompt_id: Optional[str] = None
    context_key: Optional[str] = None
    family_id: Optional[int] = None
    route: Optional[str] = None
    view: Optional[str] = None
    forecast_month: Optional[str] = None
    browser_ua: Optional[str] = None
    viewport: Optional[str] = None


class FeedbackOut(BaseModel):
    id: int
    kind: str
    status: str
    created_at: datetime


def _split_screenshot_data_url(payload: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """Accept either a `data:image/...;base64,xxx` URL or raw base64.

    Returns (base64_payload, mime_type) or (None, None) when absent/invalid.
    """
    if not payload:
        return None, None
    raw = str(payload).strip()
    if not raw:
        return None, None
    mime = "image/png"
    if raw.startswith("data:"):
        try:
            head, b64 = raw.split(",", 1)
        except ValueError:
            return None, None
        if "base64" not in head.lower():
            return None, None
        # head looks like "data:image/png;base64"
        try:
            mime = head[5:].split(";", 1)[0].strip() or "image/png"
        except Exception:
            mime = "image/png"
        b64 = b64.strip()
    else:
        b64 = raw
    if not b64:
        return None, None
    if len(b64) > _FEEDBACK_SCREENSHOT_MAX_B64:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Screenshot too large (max ~500 KB).",
        )
    return b64, mime[:48]


def _trim(value: Optional[str], limit: int) -> Optional[str]:
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    return s[:limit]


@app.post("/api/feedback", response_model=FeedbackOut)
def submit_feedback(
    payload: FeedbackIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)

    if payload.kind not in _FEEDBACK_KINDS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid kind.")

    # Per-kind minimum content checks so we never persist empty rows.
    if payload.kind == "bug":
        if not (payload.what_trying or payload.what_happened):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Please describe what you were trying to do or what happened.",
            )
    elif payload.kind == "reaction":
        if payload.rating not in {"up", "down"}:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Reaction rating must be up or down.")
        if not payload.context_key:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Reaction context is required.")
    elif payload.kind == "pulse":
        if not payload.prompt_id:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Pulse prompt id is required.")
        if not (payload.rating or payload.comment):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Pulse response needs a rating or comment.",
            )

    b64, mime = _split_screenshot_data_url(payload.screenshot)

    row = Feedback(
        user_id=int(user_id),
        family_id=int(payload.family_id) if payload.family_id else None,
        kind=str(payload.kind),
        category=("Bug" if payload.kind == "bug" else None),
        status="new",
        route=_trim(payload.route, 255),
        view=_trim(payload.view, 64),
        forecast_month=_trim(payload.forecast_month, 8),
        browser_ua=_trim(payload.browser_ua, 500),
        viewport=_trim(payload.viewport, 32),
        what_trying=_trim(payload.what_trying, 2000),
        what_happened=_trim(payload.what_happened, 2000),
        contact_email=_trim(payload.contact_email, 255),
        screenshot_b64=b64,
        screenshot_mime=mime,
        rating=_trim(payload.rating, 16),
        comment=_trim(payload.comment, 2000),
        prompt_id=_trim(payload.prompt_id, 64),
        context_key=_trim(payload.context_key, 128),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return FeedbackOut(id=int(row.id), kind=row.kind, status=row.status, created_at=row.created_at)


class FeedbackAdminListItem(BaseModel):
    id: int
    created_at: datetime
    kind: str
    category: Optional[str]
    status: str
    route: Optional[str]
    view: Optional[str]
    forecast_month: Optional[str]
    viewport: Optional[str]
    browser_ua: Optional[str]
    user_id: Optional[int]
    user_email: Optional[str]
    user_name: Optional[str]
    family_id: Optional[int]
    contact_email: Optional[str]
    what_trying: Optional[str]
    what_happened: Optional[str]
    rating: Optional[str]
    comment: Optional[str]
    prompt_id: Optional[str]
    context_key: Optional[str]
    has_screenshot: bool
    admin_notes: Optional[str]


class FeedbackAdminListOut(BaseModel):
    items: list[FeedbackAdminListItem]
    total: int


class FeedbackAdminUpdateIn(BaseModel):
    status: Optional[str] = None
    category: Optional[str] = None
    admin_notes: Optional[str] = None


def _feedback_row_to_admin(row: Feedback, user: Optional[User]) -> FeedbackAdminListItem:
    return FeedbackAdminListItem(
        id=int(row.id),
        created_at=row.created_at,
        kind=str(row.kind),
        category=row.category,
        status=str(row.status or "new"),
        route=row.route,
        view=row.view,
        forecast_month=row.forecast_month,
        viewport=row.viewport,
        browser_ua=row.browser_ua,
        user_id=row.user_id,
        user_email=(str(user.email) if user else None),
        user_name=(str(user.name) if user and user.name else None),
        family_id=row.family_id,
        contact_email=row.contact_email,
        what_trying=row.what_trying,
        what_happened=row.what_happened,
        rating=row.rating,
        comment=row.comment,
        prompt_id=row.prompt_id,
        context_key=row.context_key,
        has_screenshot=bool(row.screenshot_b64),
        admin_notes=row.admin_notes,
    )


@app.get("/api/admin/feedback", response_model=FeedbackAdminListOut)
def list_feedback_admin(
    kind: Optional[str] = Query(None),
    status_: Optional[str] = Query(None, alias="status"),
    category: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_platform_admin(db=db, user_id=user_id)

    base = select(Feedback)
    count_base = select(func.count(Feedback.id))

    conds = []
    if kind and kind in _FEEDBACK_KINDS:
        conds.append(Feedback.kind == kind)
    if status_ and status_ in _FEEDBACK_STATUSES:
        conds.append(Feedback.status == status_)
    if category and category in _FEEDBACK_CATEGORIES:
        conds.append(Feedback.category == category)
    if q:
        like = f"%{q.strip()}%"
        conds.append(
            or_(
                Feedback.what_trying.like(like),
                Feedback.what_happened.like(like),
                Feedback.comment.like(like),
                Feedback.route.like(like),
                Feedback.view.like(like),
                Feedback.context_key.like(like),
                Feedback.prompt_id.like(like),
            )
        )
    for c in conds:
        base = base.where(c)
        count_base = count_base.where(c)

    total = int(db.execute(count_base).scalar_one() or 0)

    rows = (
        db.execute(base.order_by(Feedback.created_at.desc(), Feedback.id.desc()).limit(limit).offset(offset))
        .scalars()
        .all()
    )

    user_ids = sorted({int(r.user_id) for r in rows if r.user_id})
    users_by_id: dict[int, User] = {}
    if user_ids:
        for u in db.execute(select(User).where(User.id.in_(user_ids))).scalars().all():
            users_by_id[int(u.id)] = u

    items = [_feedback_row_to_admin(r, users_by_id.get(int(r.user_id)) if r.user_id else None) for r in rows]
    return FeedbackAdminListOut(items=items, total=total)


@app.patch("/api/admin/feedback/{feedback_id}", response_model=FeedbackAdminListItem)
def update_feedback_admin(
    feedback_id: int,
    payload: FeedbackAdminUpdateIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_platform_admin(db=db, user_id=user_id)

    row = db.execute(select(Feedback).where(Feedback.id == feedback_id)).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Feedback not found")

    if payload.status is not None:
        if payload.status not in _FEEDBACK_STATUSES:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid status.")
        row.status = payload.status
    if payload.category is not None:
        if payload.category == "":
            row.category = None
        elif payload.category in _FEEDBACK_CATEGORIES:
            row.category = payload.category
        else:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid category.")
    if payload.admin_notes is not None:
        row.admin_notes = _trim(payload.admin_notes, 2000)

    db.commit()
    db.refresh(row)

    user = None
    if row.user_id:
        user = db.execute(select(User).where(User.id == row.user_id)).scalar_one_or_none()
    return _feedback_row_to_admin(row, user)


@app.get("/api/admin/feedback/{feedback_id}/screenshot")
def get_feedback_screenshot_admin(
    feedback_id: int,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    import base64 as _b64

    user_id = get_current_user_id(access_token)
    require_platform_admin(db=db, user_id=user_id)

    row = db.execute(select(Feedback).where(Feedback.id == feedback_id)).scalar_one_or_none()
    if row is None or not row.screenshot_b64:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No screenshot")

    try:
        raw = _b64.b64decode(row.screenshot_b64, validate=False)
    except Exception:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Decode failed") from None
    mime = row.screenshot_mime or "image/png"
    return Response(content=raw, media_type=mime)


@app.on_event("startup")
def startup_populate_schema():
    # Fail before opening the database or accepting traffic. The message names
    # the setting and does not include the configured value. The reminder cron
    # imports this module but does not run this startup hook.
    from .production_security import assert_production_secrets

    assert_production_secrets(
        env=settings.ENV,
        jwt_secret=settings.JWT_SECRET,
        webhook_secret=settings.STRIPE_WEBHOOK_SECRET,
    )
    assert_staging_database_isolated()
    # For a starter app we create tables on startup.
    # In a production app you'd typically use migrations (Alembic).
    if settings.DATABASE_URL.startswith("sqlite"):
        # Supports sqlite:///./data/app.db style.
        db_path = settings.DATABASE_URL.split("sqlite:///")[-1]
        if db_path:
            Path(db_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
    from .transaction_history import ensure_transaction_history_table

    Base.metadata.create_all(bind=engine)
    ensure_transaction_history_table()
    _ensure_account_starting_balance_date_column()
    _ensure_notes_columns()
    _ensure_expected_second_day_column()
    _ensure_expected_day_of_month_column()
    _ensure_expected_second_occurrence_month_column()
    _ensure_recurrence_enum_extensions_postgres()
    _ensure_category_color_columns()
    _ensure_transaction_color_columns()
    _ensure_reimbursable_columns()
    _ensure_expected_variable_column()
    _ensure_expected_moved_to_date_column()
    _ensure_expected_override_variable_column()
    _ensure_expected_end_count_column()
    _ensure_client_request_id_columns()
    _ensure_category_sort_order_column()
    _ensure_category_group_sort_order_column()
    _ensure_category_group_id_column()
    _ensure_category_archived_column()
    _ensure_family_balance_threshold_columns()
    _backfill_category_groups_for_existing_families()
    _cleanup_new_group_placeholders()
    _ensure_reconciled_days_table()
    _ensure_verified_balances_table()
    _ensure_feedback_table()
    _ensure_family_member_rbac_columns()
    _backfill_family_member_owners()
    _ensure_family_invites_table()
    _ensure_user_platform_columns()
    _ensure_user_session_version_column()
    _ensure_user_email_verification_columns()
    _migrate_platform_roles_subscriber_admin()
    _ensure_user_complimentary_columns()
    _ensure_user_name_part_columns()
    _ensure_user_onboarding_goal_columns()
    _ensure_platform_admin_audit_table()
    _ensure_reimbursements_table()
    _ensure_vendor_category_mappings_table()
    _ensure_favorite_transactions_table()
    _ensure_billing_tables()
    _ensure_onboarding_completion_backfill()
    _sync_legacy_platform_admin_roles()


def _ensure_billing_tables() -> None:
    """Create billing_customers, billing_subscriptions, stripe_webhook_events if missing."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS billing_customers ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "user_id INTEGER NOT NULL UNIQUE, "
                    "stripe_customer_id VARCHAR(255) NOT NULL UNIQUE, "
                    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                    "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                    "FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE"
                    ")"
                )
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_billing_customers_user_id ON billing_customers (user_id)")
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_billing_customers_stripe_customer_id "
                    "ON billing_customers (stripe_customer_id)"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS billing_subscriptions ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "family_id INTEGER NOT NULL UNIQUE, "
                    "billing_customer_id INTEGER, "
                    "stripe_subscription_id VARCHAR(255) NOT NULL UNIQUE, "
                    "status VARCHAR(40) NOT NULL DEFAULT 'incomplete', "
                    "lookup_key VARCHAR(80), "
                    "stripe_price_id VARCHAR(255), "
                    "current_period_end DATETIME, "
                    "cancel_at_period_end BOOLEAN NOT NULL DEFAULT 0, "
                    "trial_end DATETIME, "
                    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                    "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                    "FOREIGN KEY(family_id) REFERENCES families(id) ON DELETE CASCADE, "
                    "FOREIGN KEY(billing_customer_id) REFERENCES billing_customers(id) ON DELETE SET NULL"
                    ")"
                )
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_billing_subscriptions_family_id ON billing_subscriptions (family_id)")
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_billing_subscriptions_stripe_subscription_id "
                    "ON billing_subscriptions (stripe_subscription_id)"
                )
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_billing_subscriptions_status ON billing_subscriptions (status)")
            )
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS stripe_webhook_events ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "event_id VARCHAR(255) NOT NULL UNIQUE, "
                    "event_type VARCHAR(120) NOT NULL, "
                    "processed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP"
                    ")"
                )
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_stripe_webhook_events_event_id ON stripe_webhook_events (event_id)")
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_stripe_webhook_events_event_type ON stripe_webhook_events (event_type)"
                )
            )
        else:
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS billing_customers ("
                    "id SERIAL PRIMARY KEY, "
                    "user_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE, "
                    "stripe_customer_id VARCHAR(255) NOT NULL UNIQUE, "
                    "created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(), "
                    "updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW()"
                    ")"
                )
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_billing_customers_user_id ON billing_customers (user_id)")
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_billing_customers_stripe_customer_id "
                    "ON billing_customers (stripe_customer_id)"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS billing_subscriptions ("
                    "id SERIAL PRIMARY KEY, "
                    "family_id INTEGER NOT NULL UNIQUE REFERENCES families(id) ON DELETE CASCADE, "
                    "billing_customer_id INTEGER REFERENCES billing_customers(id) ON DELETE SET NULL, "
                    "stripe_subscription_id VARCHAR(255) NOT NULL UNIQUE, "
                    "status VARCHAR(40) NOT NULL DEFAULT 'incomplete', "
                    "lookup_key VARCHAR(80), "
                    "stripe_price_id VARCHAR(255), "
                    "current_period_end TIMESTAMP WITHOUT TIME ZONE, "
                    "cancel_at_period_end BOOLEAN NOT NULL DEFAULT FALSE, "
                    "trial_end TIMESTAMP WITHOUT TIME ZONE, "
                    "created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(), "
                    "updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW()"
                    ")"
                )
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_billing_subscriptions_family_id ON billing_subscriptions (family_id)")
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_billing_subscriptions_stripe_subscription_id "
                    "ON billing_subscriptions (stripe_subscription_id)"
                )
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_billing_subscriptions_status ON billing_subscriptions (status)")
            )
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS stripe_webhook_events ("
                    "id SERIAL PRIMARY KEY, "
                    "event_id VARCHAR(255) NOT NULL UNIQUE, "
                    "event_type VARCHAR(120) NOT NULL, "
                    "processed_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW()"
                    ")"
                )
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_stripe_webhook_events_event_id ON stripe_webhook_events (event_id)")
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_stripe_webhook_events_event_type ON stripe_webhook_events (event_type)"
                )
            )
        _ensure_billing_pending_interval_columns(conn)


def _ensure_billing_pending_interval_columns(conn) -> None:
    """Persist a scheduled monthly/annual switch so Billing can paint it without Stripe sync."""
    if settings.DATABASE_URL.startswith("sqlite"):
        cols = {str(row[1]) for row in conn.execute(text("PRAGMA table_info(billing_subscriptions)")).fetchall()}
        if "pending_lookup_key" not in cols:
            conn.execute(text("ALTER TABLE billing_subscriptions ADD COLUMN pending_lookup_key VARCHAR(80)"))
        if "pending_change_on" not in cols:
            conn.execute(text("ALTER TABLE billing_subscriptions ADD COLUMN pending_change_on DATETIME"))
        return
    conn.execute(text("ALTER TABLE billing_subscriptions ADD COLUMN IF NOT EXISTS pending_lookup_key VARCHAR(80)"))
    conn.execute(
        text("ALTER TABLE billing_subscriptions ADD COLUMN IF NOT EXISTS pending_change_on TIMESTAMP WITHOUT TIME ZONE")
    )


def _ensure_transaction_color_columns() -> None:
    """Lightweight startup migration: per-transaction and per-series color styling."""
    with engine.begin() as conn:
        for table in ("transactions", "expected_transactions", "expected_transaction_overrides"):
            if settings.DATABASE_URL.startswith("sqlite"):
                cols = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
                has_fg = any(str(row[1]) == "fg_color" for row in cols)
                has_bg = any(str(row[1]) == "bg_color" for row in cols)
                if not has_fg:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN fg_color VARCHAR(20)"))
                if not has_bg:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN bg_color VARCHAR(20)"))
            else:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS fg_color VARCHAR(20)"))
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS bg_color VARCHAR(20)"))


FORBIDDEN_GROUP_NAMES = {"new group"}


def _is_forbidden_group_name(name: str) -> bool:
    return str(name or "").strip().lower() in FORBIDDEN_GROUP_NAMES


def _cleanup_new_group_placeholders() -> None:
    """Lightweight startup migration: remove placeholder 'New group' groups."""
    with SessionLocal() as db:
        fam_ids = [int(x) for x in db.execute(select(Family.id)).scalars().all()]
        for fam_id in fam_ids:
            groups = (
                db.execute(
                    select(CategoryGroup)
                    .where(CategoryGroup.family_id == fam_id)
                    .order_by(CategoryGroup.sort_order.asc(), CategoryGroup.id.asc())
                )
                .scalars()
                .all()
            )
            bad = [g for g in groups if _is_forbidden_group_name(str(g.name))]
            if not bad:
                continue

            target = next((g for g in groups if not _is_forbidden_group_name(str(g.name))), None)
            if target is None:
                # If all groups are placeholders, keep the first one (rename it) and delete the rest.
                target = groups[0] if groups else None
                if target is None:
                    continue
                target.name = "Categories"
                bad = [g for g in bad if int(g.id) != int(target.id)]

            max_sort = int(
                db.execute(
                    select(func.coalesce(func.max(Category.sort_order), 0)).where(
                        Category.family_id == fam_id, Category.group_id == int(target.id)
                    )
                ).scalar_one()
                or 0
            )

            moved = 0
            for grp in bad:
                cats = (
                    db.execute(
                        select(Category)
                        .where(Category.family_id == fam_id, Category.group_id == int(grp.id))
                        .order_by(Category.sort_order.asc(), Category.id.asc())
                    )
                    .scalars()
                    .all()
                )
                for i, c in enumerate(cats):
                    c.group_id = int(target.id)
                    c.sort_order = max_sort + moved + 1 + i
                moved += len(cats)
                db.execute(delete(CategoryGroup).where(CategoryGroup.id == int(grp.id), CategoryGroup.family_id == fam_id))
            db.commit()


def _ensure_expected_end_count_column() -> None:
    """Lightweight startup migration: support ending a recurring series after N occurrences."""
    with engine.begin() as conn:
        table = "expected_transactions"
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
            has_col = any(str(row[1]) == "end_count" for row in cols)
            if not has_col:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN end_count INTEGER"))
        else:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS end_count INTEGER"))


def _ensure_client_request_id_columns() -> None:
    """Additive startup migration: optional create-retry key per family.

    Nullable column with no default (no rewrite). Existing rows keep NULL and NULLs never
    conflict in the unique index, so pre-existing data cannot violate it.
    """
    with engine.begin() as conn:
        for table in ("transactions", "expected_transactions", "accounts"):
            if settings.DATABASE_URL.startswith("sqlite"):
                cols = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
                if not any(str(row[1]) == "client_request_id" for row in cols):
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN client_request_id VARCHAR(64)"))
            else:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS client_request_id VARCHAR(64)"))
            conn.execute(
                text(
                    f"CREATE UNIQUE INDEX IF NOT EXISTS uq_{table}_family_request_id "
                    f"ON {table} (family_id, client_request_id)"
                )
            )


def _find_by_client_request_id(db, model, family_id: int, key: Optional[str]):
    """Return the family's row created with this key, or None. Always scoped to the family."""
    if not key:
        return None
    return db.execute(
        select(model).where(model.family_id == family_id, model.client_request_id == key)
    ).scalar_one_or_none()


def _money2(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"))


def _require_same_create_payload(same: bool) -> None:
    if not same:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This entry changed after it was first submitted. Please review it and submit again.",
        )


def _ensure_expected_moved_to_date_column() -> None:
    """Lightweight startup migration: allow moving a single expected occurrence to a new date."""
    with engine.begin() as conn:
        table = "expected_transaction_overrides"
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
            has_col = any(str(row[1]) == "moved_to_date" for row in cols)
            if not has_col:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN moved_to_date DATE"))
        else:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS moved_to_date DATE"))


def _ensure_expected_override_variable_column() -> None:
    """Lightweight startup migration: per-occurrence variable (estimate) override."""
    with engine.begin() as conn:
        table = "expected_transaction_overrides"
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
            has_col = any(str(row[1]) == "variable" for row in cols)
            if not has_col:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN variable BOOLEAN"))
        else:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS variable BOOLEAN"))


def _ensure_reconciled_days_table() -> None:
    """Lightweight startup migration: create reconciled_days table if missing."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS reconciled_days ("
                    "id INTEGER PRIMARY KEY, "
                    "family_id INTEGER NOT NULL, "
                    "date DATE NOT NULL, "
                    "reconciled BOOLEAN NOT NULL DEFAULT 1, "
                    "updated_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
                    "CONSTRAINT uq_reconciled_day UNIQUE (family_id, date)"
                    ")"
                )
            )
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reconciled_days_family_id ON reconciled_days (family_id)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reconciled_days_date ON reconciled_days (date)"))
        else:
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS reconciled_days ("
                    "id SERIAL PRIMARY KEY, "
                    "family_id INTEGER NOT NULL REFERENCES families(id) ON DELETE CASCADE, "
                    "date DATE NOT NULL, "
                    "reconciled BOOLEAN NOT NULL DEFAULT TRUE, "
                    "updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), "
                    "CONSTRAINT uq_reconciled_day UNIQUE (family_id, date)"
                    ")"
                )
            )
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reconciled_days_family_id ON reconciled_days (family_id)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reconciled_days_date ON reconciled_days (date)"))


def _ensure_verified_balances_table() -> None:
    """Lightweight startup migration: create verified_balances table if missing."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS verified_balances ("
                    "id INTEGER PRIMARY KEY, "
                    "family_id INTEGER NOT NULL, "
                    "date DATE NOT NULL, "
                    "amount NUMERIC(12,2) NOT NULL, "
                    "projected_amount NUMERIC(12,2), "
                    "created_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
                    "created_by_user_id INTEGER, "
                    "CONSTRAINT uq_verified_balance_day UNIQUE (family_id, date)"
                    ")"
                )
            )
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_verified_balances_family_id ON verified_balances (family_id)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_verified_balances_date ON verified_balances (date)"))
        else:
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS verified_balances ("
                    "id SERIAL PRIMARY KEY, "
                    "family_id INTEGER NOT NULL REFERENCES families(id) ON DELETE CASCADE, "
                    "date DATE NOT NULL, "
                    "amount NUMERIC(12,2) NOT NULL, "
                    "projected_amount NUMERIC(12,2), "
                    "created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), "
                    "created_by_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL, "
                    "CONSTRAINT uq_verified_balance_day UNIQUE (family_id, date)"
                    ")"
                )
            )
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_verified_balances_family_id ON verified_balances (family_id)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_verified_balances_date ON verified_balances (date)"))


def _ensure_feedback_table() -> None:
    """Lightweight startup migration: create feedback table if missing.

    The table is used by all in-app feedback surfaces (bug button, quick
    reactions, beta pulse prompts). Storage is intentionally one wide table
    differentiated by `kind` so admin review can show everything in one list.
    """
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS feedback ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "created_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
                    "user_id INTEGER, "
                    "family_id INTEGER, "
                    "kind VARCHAR(16) NOT NULL, "
                    "category VARCHAR(32), "
                    "status VARCHAR(16) NOT NULL DEFAULT 'new', "
                    "route VARCHAR(255), "
                    "view VARCHAR(64), "
                    "forecast_month VARCHAR(8), "
                    "browser_ua VARCHAR(500), "
                    "viewport VARCHAR(32), "
                    "what_trying TEXT, "
                    "what_happened TEXT, "
                    "contact_email VARCHAR(255), "
                    "screenshot_b64 TEXT, "
                    "screenshot_mime VARCHAR(48), "
                    "rating VARCHAR(16), "
                    "comment TEXT, "
                    "prompt_id VARCHAR(64), "
                    "context_key VARCHAR(128), "
                    "admin_notes TEXT"
                    ")"
                )
            )
            cols = conn.execute(text("PRAGMA table_info(feedback)")).fetchall()
            names = {str(row[1]) for row in cols}
            # Older deployed builds created narrower versions of this table.
            # Keep the startup repair exhaustive so inserts do not fail when a
            # later code path starts writing additional fields.
            sqlite_additions = {
                "family_id": "ALTER TABLE feedback ADD COLUMN family_id INTEGER",
                "category": "ALTER TABLE feedback ADD COLUMN category VARCHAR(32)",
                "status": "ALTER TABLE feedback ADD COLUMN status VARCHAR(16) NOT NULL DEFAULT 'new'",
                "route": "ALTER TABLE feedback ADD COLUMN route VARCHAR(255)",
                "view": "ALTER TABLE feedback ADD COLUMN view VARCHAR(64)",
                "forecast_month": "ALTER TABLE feedback ADD COLUMN forecast_month VARCHAR(8)",
                "browser_ua": "ALTER TABLE feedback ADD COLUMN browser_ua VARCHAR(500)",
                "viewport": "ALTER TABLE feedback ADD COLUMN viewport VARCHAR(32)",
                "what_trying": "ALTER TABLE feedback ADD COLUMN what_trying TEXT",
                "what_happened": "ALTER TABLE feedback ADD COLUMN what_happened TEXT",
                "contact_email": "ALTER TABLE feedback ADD COLUMN contact_email VARCHAR(255)",
                "screenshot_b64": "ALTER TABLE feedback ADD COLUMN screenshot_b64 TEXT",
                "screenshot_mime": "ALTER TABLE feedback ADD COLUMN screenshot_mime VARCHAR(48)",
                "rating": "ALTER TABLE feedback ADD COLUMN rating VARCHAR(16)",
                "comment": "ALTER TABLE feedback ADD COLUMN comment TEXT",
                "prompt_id": "ALTER TABLE feedback ADD COLUMN prompt_id VARCHAR(64)",
                "context_key": "ALTER TABLE feedback ADD COLUMN context_key VARCHAR(128)",
                "admin_notes": "ALTER TABLE feedback ADD COLUMN admin_notes TEXT",
            }
            for col, stmt in sqlite_additions.items():
                if col not in names:
                    conn.execute(text(stmt))
        else:
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS feedback ("
                    "id SERIAL PRIMARY KEY, "
                    "created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), "
                    "user_id INTEGER REFERENCES users(id), "
                    "family_id INTEGER, "
                    "kind VARCHAR(16) NOT NULL, "
                    "category VARCHAR(32), "
                    "status VARCHAR(16) NOT NULL DEFAULT 'new', "
                    "route VARCHAR(255), "
                    "view VARCHAR(64), "
                    "forecast_month VARCHAR(8), "
                    "browser_ua VARCHAR(500), "
                    "viewport VARCHAR(32), "
                    "what_trying TEXT, "
                    "what_happened TEXT, "
                    "contact_email VARCHAR(255), "
                    "screenshot_b64 TEXT, "
                    "screenshot_mime VARCHAR(48), "
                    "rating VARCHAR(16), "
                    "comment TEXT, "
                    "prompt_id VARCHAR(64), "
                    "context_key VARCHAR(128), "
                    "admin_notes TEXT"
                    ")"
                )
            )
            postgres_additions = [
                "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS family_id INTEGER",
                "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS category VARCHAR(32)",
                "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS status VARCHAR(16) NOT NULL DEFAULT 'new'",
                "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS route VARCHAR(255)",
                "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS view VARCHAR(64)",
                "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS forecast_month VARCHAR(8)",
                "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS browser_ua VARCHAR(500)",
                "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS viewport VARCHAR(32)",
                "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS what_trying TEXT",
                "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS what_happened TEXT",
                "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS contact_email VARCHAR(255)",
                "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS screenshot_b64 TEXT",
                "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS screenshot_mime VARCHAR(48)",
                "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS rating VARCHAR(16)",
                "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS comment TEXT",
                "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS prompt_id VARCHAR(64)",
                "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS context_key VARCHAR(128)",
                "ALTER TABLE feedback ADD COLUMN IF NOT EXISTS admin_notes TEXT",
            ]
            for stmt in postgres_additions:
                conn.execute(text(stmt))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_feedback_created_at ON feedback (created_at)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_feedback_kind ON feedback (kind)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_feedback_status ON feedback (status)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_feedback_user_id ON feedback (user_id)"))


def _ensure_family_member_rbac_columns() -> None:
    """Add is_family_owner + access_mode for owner vs collaborator permissions."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text("PRAGMA table_info(family_members)")).fetchall()
            names = {str(row[1]) for row in cols}
            if "is_family_owner" not in names:
                conn.execute(text("ALTER TABLE family_members ADD COLUMN is_family_owner BOOLEAN"))
            if "access_mode" not in names:
                conn.execute(text("ALTER TABLE family_members ADD COLUMN access_mode VARCHAR(10)"))
            conn.execute(text("UPDATE family_members SET is_family_owner = COALESCE(is_family_owner, 0)"))
            conn.execute(text("UPDATE family_members SET access_mode = COALESCE(NULLIF(TRIM(access_mode), ''), 'edit')"))
        else:
            conn.execute(
                text("ALTER TABLE family_members ADD COLUMN IF NOT EXISTS is_family_owner BOOLEAN NOT NULL DEFAULT FALSE")
            )
            conn.execute(
                text("ALTER TABLE family_members ADD COLUMN IF NOT EXISTS access_mode VARCHAR(10) NOT NULL DEFAULT 'edit'")
            )
            conn.execute(text("UPDATE family_members SET access_mode = COALESCE(NULLIF(TRIM(access_mode), ''), 'edit')"))


def _backfill_family_member_owners() -> None:
    """Exactly one family owner per family (first admin member by user id if none marked)."""
    with SessionLocal() as db:
        fam_ids = db.execute(select(Family.id)).scalars().all()
        for fid in fam_ids:
            members = list(db.execute(select(FamilyMember).where(FamilyMember.family_id == fid)).scalars().all())
            if not members:
                continue
            if any(bool(getattr(m, "is_family_owner", False)) for m in members):
                continue
            members.sort(key=lambda m: (0 if str(getattr(m, "role", "") or "").lower() == "admin" else 1, int(m.user_id)))
            owner = members[0]
            owner.is_family_owner = True
            owner.access_mode = "edit"
        db.commit()


def _ensure_family_invites_table() -> None:
    """Pending email invites to join a family (token stored as SHA-256 hex)."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS family_invites ("
                    "id INTEGER PRIMARY KEY, "
                    "family_id INTEGER NOT NULL, "
                    "email_normalized VARCHAR(255) NOT NULL, "
                    "token_hash VARCHAR(64) NOT NULL, "
                    "access_mode VARCHAR(10) NOT NULL DEFAULT 'view', "
                    "invited_by_user_id INTEGER NOT NULL, "
                    "created_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
                    "expires_at DATETIME NOT NULL, "
                    "accepted_at DATETIME, "
                    "revoked_at DATETIME, "
                    "CONSTRAINT uq_family_invites_token UNIQUE (token_hash), "
                    "FOREIGN KEY (family_id) REFERENCES families(id) ON DELETE CASCADE, "
                    "FOREIGN KEY (invited_by_user_id) REFERENCES users(id)"
                    ")"
                )
            )
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_family_invites_family ON family_invites (family_id)"))
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_family_invites_family_email ON family_invites (family_id, email_normalized)")
            )
        else:
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS family_invites ("
                    "id SERIAL PRIMARY KEY, "
                    "family_id INTEGER NOT NULL REFERENCES families(id) ON DELETE CASCADE, "
                    "email_normalized VARCHAR(255) NOT NULL, "
                    "token_hash VARCHAR(64) NOT NULL, "
                    "access_mode VARCHAR(10) NOT NULL DEFAULT 'view', "
                    "invited_by_user_id INTEGER NOT NULL REFERENCES users(id), "
                    "created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), "
                    "expires_at TIMESTAMPTZ NOT NULL, "
                    "accepted_at TIMESTAMPTZ, "
                    "revoked_at TIMESTAMPTZ, "
                    "CONSTRAINT uq_family_invites_token UNIQUE (token_hash)"
                    ")"
                )
            )
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_family_invites_family ON family_invites (family_id)"))
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_family_invites_family_email ON family_invites (family_id, email_normalized)")
            )


def _ensure_user_platform_columns() -> None:
    """Platform console role + last login timestamp on users."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text("PRAGMA table_info(users)")).fetchall()
            names = {str(row[1]) for row in cols}
            if "platform_role" not in names:
                conn.execute(text("ALTER TABLE users ADD COLUMN platform_role VARCHAR(20) NOT NULL DEFAULT 'subscriber'"))
            if "last_login_at" not in names:
                conn.execute(text("ALTER TABLE users ADD COLUMN last_login_at DATETIME"))
            if "last_seen_at" not in names:
                conn.execute(text("ALTER TABLE users ADD COLUMN last_seen_at DATETIME"))
            conn.execute(text("UPDATE users SET platform_role = COALESCE(NULLIF(TRIM(platform_role), ''), 'subscriber')"))
        else:
            conn.execute(
                text("ALTER TABLE users ADD COLUMN IF NOT EXISTS platform_role VARCHAR(20) NOT NULL DEFAULT 'subscriber'")
            )
            conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_login_at TIMESTAMPTZ"))
            conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_seen_at TIMESTAMPTZ"))
            conn.execute(text("UPDATE users SET platform_role = COALESCE(NULLIF(TRIM(platform_role), ''), 'subscriber')"))


def _ensure_user_session_version_column() -> None:
    """Add users.session_version on databases created before session invalidation.

    Default 0 matches tokens that have no "sv" claim, so this does not sign
    existing accounts out. A later password change moves that user to 1.
    """
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text("PRAGMA table_info(users)")).fetchall()
            names = {str(row[1]) for row in cols}
            if "session_version" not in names:
                conn.execute(text("ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0"))
        else:
            conn.execute(
                text("ALTER TABLE users ADD COLUMN IF NOT EXISTS session_version INTEGER NOT NULL DEFAULT 0")
            )


_EMAIL_VERIFIED_BACKFILL_KEY = "users.email_verified_at.backfill_v1"
# Stable lock so two API processes cannot run this migration at the same time.
_EMAIL_VERIFIED_BACKFILL_LOCK = 872431501


def _user_column_names(conn) -> set[str]:
    if settings.DATABASE_URL.startswith("sqlite"):
        cols = conn.execute(text("PRAGMA table_info(users)")).fetchall()
        return {str(row[1]) for row in cols}
    rows = conn.execute(
        text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'users' AND table_schema = current_schema()"
        )
    ).fetchall()
    return {str(row[0]) for row in rows}


def _ensure_user_email_verification_columns() -> None:
    """Add verification timestamps and confirm accounts that already exist, once.

    The column changes, the one-time update, and the app_meta marker commit
    together. A second process waits, then sees the marker and does not update
    anyone again. The marker is never removed.

    After the marker exists, an insert that omits email_verified_at — the old
    registration statement — receives the column default instead of NULL.
    A later startup still leaves an explicit NULL alone, so a restart cannot
    confirm an account that has not used its link. session_version is unchanged.
    """
    with engine.begin() as conn:
        sqlite = settings.DATABASE_URL.startswith("sqlite")
        if not sqlite:
            conn.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": _EMAIL_VERIFIED_BACKFILL_LOCK})
        if sqlite:
            conn.execute(text("CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"))
            remember = "INSERT OR IGNORE INTO app_meta (key, value) VALUES (:key, :value)"
        else:
            conn.execute(
                text("CREATE TABLE IF NOT EXISTS app_meta (key VARCHAR(128) PRIMARY KEY, value TEXT NOT NULL)")
            )
            remember = "INSERT INTO app_meta (key, value) VALUES (:key, :value) ON CONFLICT (key) DO NOTHING"
        names = _user_column_names(conn)
        if sqlite:
            if "email_verified_at" not in names:
                conn.execute(text("ALTER TABLE users ADD COLUMN email_verified_at DATETIME"))
            if "welcome_email_sent_at" not in names:
                conn.execute(text("ALTER TABLE users ADD COLUMN welcome_email_sent_at DATETIME"))
            if "onboarding_completed_at" not in names:
                conn.execute(text("ALTER TABLE users ADD COLUMN onboarding_completed_at DATETIME"))
        else:
            conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified_at TIMESTAMP"))
            conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS welcome_email_sent_at TIMESTAMP"))
            conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS onboarding_completed_at TIMESTAMP"))
            # Hold off inserts until this transaction commits, then the default covers them.
            conn.execute(text("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE"))
            conn.execute(text("ALTER TABLE users ALTER COLUMN email_verified_at SET DEFAULT CURRENT_TIMESTAMP"))
        pending = conn.execute(
            text("SELECT 1 FROM app_meta WHERE key = :key"),
            {"key": _EMAIL_VERIFIED_BACKFILL_KEY},
        ).first()
        if pending is not None:
            return
        conn.execute(
            text(
                "UPDATE users SET email_verified_at = COALESCE(created_at, CURRENT_TIMESTAMP) "
                "WHERE email_verified_at IS NULL"
            )
        )
        conn.execute(
            text(remember),
            {"key": _EMAIL_VERIFIED_BACKFILL_KEY, "value": "1"},
        )


_ONBOARDING_COMPLETED_BACKFILL_KEY = "users.onboarding_completed_at.backfill_v1"
_ONBOARDING_COMPLETED_BACKFILL_LOCK = 872431502
# Email verification reached production main at this moment (PR #7, 2026-10-22 17:05:17 UTC).
_ONBOARDING_COMPLETED_BACKFILL_BEFORE = "2026-10-22 17:05:17"


def _ensure_onboarding_completion_backfill() -> None:
    """Mark existing customers finished, once, without touching their forecast.

    onboarding_completed_at was added empty. Treating every null as unfinished
    would send current customers back through setup. This sets the timestamp
    only when it is still null and the person already owns a family that either
    existed before email verification or already has an account, transaction,
    expected transaction, or subscription.

    A verified person whose only family is empty and was created after that
    release stays null, so they can resume setup and reuse that family. The
    family's created_at is the trial clock and is not changed. Memberships,
    billing rows, and balances are not changed. The email-verification marker
    is not changed. This marker is never removed, so a later startup does not
    reclassify anyone.
    """
    with engine.begin() as conn:
        sqlite = settings.DATABASE_URL.startswith("sqlite")
        if not sqlite:
            conn.execute(
                text("SELECT pg_advisory_xact_lock(:lock_id)"),
                {"lock_id": _ONBOARDING_COMPLETED_BACKFILL_LOCK},
            )
        if sqlite:
            conn.execute(text("CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"))
            remember = "INSERT OR IGNORE INTO app_meta (key, value) VALUES (:key, :value)"
            owner = "fm.is_family_owner = 1"
            before_cmp = "datetime(f.created_at) < datetime(:before)"
        else:
            conn.execute(
                text("CREATE TABLE IF NOT EXISTS app_meta (key VARCHAR(128) PRIMARY KEY, value TEXT NOT NULL)")
            )
            remember = "INSERT INTO app_meta (key, value) VALUES (:key, :value) ON CONFLICT (key) DO NOTHING"
            owner = "fm.is_family_owner IS TRUE"
            before_cmp = "f.created_at < CAST(:before AS TIMESTAMP)"
        if "onboarding_completed_at" not in _user_column_names(conn):
            return
        pending = conn.execute(
            text("SELECT 1 FROM app_meta WHERE key = :key"),
            {"key": _ONBOARDING_COMPLETED_BACKFILL_KEY},
        ).first()
        if pending is not None:
            return
        conn.execute(
            text(
                "UPDATE users SET onboarding_completed_at = ("
                "SELECT MIN(f.created_at) FROM families f "
                "JOIN family_members fm ON fm.family_id = f.id "
                f"WHERE fm.user_id = users.id AND {owner}"
                ") "
                "WHERE onboarding_completed_at IS NULL "
                "AND EXISTS ("
                "SELECT 1 FROM families f "
                "JOIN family_members fm ON fm.family_id = f.id "
                f"WHERE fm.user_id = users.id AND {owner} AND ("
                f"{before_cmp} "
                "OR EXISTS (SELECT 1 FROM accounts a WHERE a.family_id = f.id) "
                "OR EXISTS (SELECT 1 FROM transactions t WHERE t.family_id = f.id) "
                "OR EXISTS (SELECT 1 FROM expected_transactions e WHERE e.family_id = f.id) "
                "OR EXISTS (SELECT 1 FROM billing_subscriptions b WHERE b.family_id = f.id)"
                "))"
            ),
            {"before": _ONBOARDING_COMPLETED_BACKFILL_BEFORE},
        )
        conn.execute(
            text(remember),
            {"key": _ONBOARDING_COMPLETED_BACKFILL_KEY, "value": "1"},
        )


def _ensure_user_complimentary_columns() -> None:
    """Internal complimentary Cash Forecast access on users (not a Stripe plan)."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text("PRAGMA table_info(users)")).fetchall()
            names = {str(row[1]) for row in cols}
            if "complimentary_access" not in names:
                conn.execute(text("ALTER TABLE users ADD COLUMN complimentary_access BOOLEAN NOT NULL DEFAULT 0"))
            if "complimentary_access_expires_at" not in names:
                conn.execute(text("ALTER TABLE users ADD COLUMN complimentary_access_expires_at DATETIME"))
        else:
            conn.execute(
                text("ALTER TABLE users ADD COLUMN IF NOT EXISTS complimentary_access BOOLEAN NOT NULL DEFAULT FALSE")
            )
            conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS complimentary_access_expires_at TIMESTAMPTZ"))


def _ensure_user_name_part_columns() -> None:
    """Add nullable first_name and last_name. Existing rows stay null."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text("PRAGMA table_info(users)")).fetchall()
            names = {str(row[1]) for row in cols}
            if "first_name" not in names:
                conn.execute(text("ALTER TABLE users ADD COLUMN first_name VARCHAR(80)"))
            if "last_name" not in names:
                conn.execute(text("ALTER TABLE users ADD COLUMN last_name VARCHAR(80)"))
        else:
            conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS first_name VARCHAR(80)"))
            conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_name VARCHAR(80)"))


def _ensure_user_onboarding_goal_columns() -> None:
    """Add nullable goal columns. Existing rows stay null; nothing is backfilled."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text("PRAGMA table_info(users)")).fetchall()
            names = {str(row[1]) for row in cols}
            if "onboarding_goals" not in names:
                conn.execute(text("ALTER TABLE users ADD COLUMN onboarding_goals TEXT"))
            if "onboarding_goal_other" not in names:
                conn.execute(text("ALTER TABLE users ADD COLUMN onboarding_goal_other VARCHAR(80)"))
        else:
            conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS onboarding_goals TEXT"))
            conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS onboarding_goal_other VARCHAR(80)"))


ONBOARDING_GOAL_IDS = (
    "avoid_overdrafts",
    "safe_to_move",
    "upcoming_bills",
    "money_anxiety",
    "keep_in_savings",
    "other",
)
_ONBOARDING_GOAL_ALIASES = {
    "safe_to_spend": "safe_to_move",
    "prepare_bills": "upcoming_bills",
    "reduce_anxiety": "money_anxiety",
    "maximize_interest": "keep_in_savings",
}


def _normalize_onboarding_goals(values: list) -> list[str]:
    """Stable ids only. Older draft ids map forward. Unknown values are rejected."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in values:
        if not isinstance(raw, str):
            raise ValueError("Goal must be a known identifier")
        key = _ONBOARDING_GOAL_ALIASES.get(raw.strip(), raw.strip())
        if key not in ONBOARDING_GOAL_IDS:
            raise ValueError("Goal must be a known identifier")
        if key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out


def _onboarding_goals_from_stored(raw: object) -> Optional[list[str]]:
    """Null stays null. A stored list is returned even when empty. Bad data does not raise."""
    if raw is None:
        return None
    raw_text = str(raw).strip()
    if not raw_text:
        return None
    try:
        parsed = json.loads(raw_text)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, list):
        return None
    out: list[str] = []
    seen: set[str] = set()
    for item in parsed:
        if not isinstance(item, str):
            continue
        key = _ONBOARDING_GOAL_ALIASES.get(item.strip(), item.strip())
        if key not in ONBOARDING_GOAL_IDS or key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out


def _account_display_name(first_name: str, last_name: str) -> Optional[str]:
    """Combined label for existing name consumers (admin, Stripe). Not the stored identity."""
    parts = [p for p in ((first_name or "").strip(), (last_name or "").strip()) if p]
    if not parts:
        return None
    return " ".join(parts)[:255]


def _clean_profile_name(value: object) -> Optional[str]:
    """Blank is allowed so existing users can leave a name empty. Signup still requires both."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Name contains invalid characters")
    text = " ".join(value.split())
    if not text:
        return None
    if len(text) > 80:
        raise ValueError("Name is too long")
    if any(ch in text for ch in "<>") or any(ord(ch) < 32 for ch in text):
        raise ValueError("Name contains invalid characters")
    return text


def _user_out(user: User) -> UserOut:
    return UserOut(
        id=user.id,
        email=user.email,
        name=user.name,
        first_name=getattr(user, "first_name", None),
        last_name=getattr(user, "last_name", None),
        onboarding_goals=_onboarding_goals_from_stored(getattr(user, "onboarding_goals", None)),
        onboarding_goal_other=getattr(user, "onboarding_goal_other", None) or None,
    )


def _migrate_platform_roles_subscriber_admin() -> None:
    """none → subscriber; support → admin; keep admin."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE users SET platform_role = 'subscriber' "
                "WHERE LOWER(TRIM(platform_role)) IN ('none', '') OR platform_role IS NULL"
            )
        )
        conn.execute(text("UPDATE users SET platform_role = 'admin' WHERE LOWER(TRIM(platform_role)) = 'support'"))


def _ensure_platform_admin_audit_table() -> None:
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS platform_admin_audit_log ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "created_at DATETIME DEFAULT CURRENT_TIMESTAMP, "
                    "actor_user_id INTEGER NOT NULL, "
                    "target_user_id INTEGER, "
                    "action VARCHAR(64) NOT NULL, "
                    "detail TEXT NOT NULL DEFAULT '', "
                    "FOREIGN KEY (actor_user_id) REFERENCES users(id), "
                    "FOREIGN KEY (target_user_id) REFERENCES users(id)"
                    ")"
                )
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_platform_admin_audit_target ON platform_admin_audit_log (target_user_id)")
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_platform_admin_audit_created ON platform_admin_audit_log (created_at)")
            )
        else:
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS platform_admin_audit_log ("
                    "id SERIAL PRIMARY KEY, "
                    "created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), "
                    "actor_user_id INTEGER NOT NULL REFERENCES users(id), "
                    "target_user_id INTEGER REFERENCES users(id), "
                    "action VARCHAR(64) NOT NULL, "
                    "detail TEXT NOT NULL DEFAULT ''"
                    ")"
                )
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_platform_admin_audit_target ON platform_admin_audit_log (target_user_id)")
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_platform_admin_audit_created ON platform_admin_audit_log (created_at)")
            )


def _sync_legacy_platform_admin_roles() -> None:
    """Persist admin role for env allowlist emails (backward compatible)."""
    allow = _platform_admin_email_set()
    if not allow:
        return
    with SessionLocal() as db:
        users = db.execute(select(User)).scalars().all()
        changed = False
        for u in users:
            if str(u.email).lower().strip() not in allow:
                continue
            if _stored_platform_role(u) != "admin":
                u.platform_role = "admin"
                changed = True
        if changed:
            db.commit()


def _membership_out(m: FamilyMember, fam: Family) -> PlatformAdminFamilyMembershipOut:
    return PlatformAdminFamilyMembershipOut(
        family_id=int(fam.id),
        family_name=str(fam.name),
        role=str(m.role or "member"),
        is_family_owner=bool(getattr(m, "is_family_owner", False)),
        access_mode=str(getattr(m, "access_mode", None) or "edit"),
    )


def _platform_memberships_by_user_ids(*, db, user_ids: Sequence[int]) -> dict[int, list[PlatformAdminFamilyMembershipOut]]:
    out: dict[int, list[PlatformAdminFamilyMembershipOut]] = defaultdict(list)
    ids = [int(x) for x in user_ids]
    if not ids:
        return out
    rows = db.execute(
        select(FamilyMember, Family)
        .join(Family, Family.id == FamilyMember.family_id)
        .where(FamilyMember.user_id.in_(ids))
        .order_by(Family.id.asc())
    ).all()
    for m, fam in rows:
        out[int(m.user_id)].append(_membership_out(m, fam))
    return out


def _platform_memberships_for_user(*, db, user_id: int) -> list[PlatformAdminFamilyMembershipOut]:
    return _platform_memberships_by_user_ids(db=db, user_ids=[user_id]).get(int(user_id), [])


def _family_role_to_member_update(role: str) -> FamilyMemberUpdateIn:
    r = (role or "").strip().lower()
    if r == "owner":
        return FamilyMemberUpdateIn(is_family_owner=True)
    if r == "view":
        return FamilyMemberUpdateIn(access_mode="view", is_family_owner=False)
    return FamilyMemberUpdateIn(access_mode="edit", is_family_owner=False)


def _audit_entries_for_user(*, db, user_id: int, limit: int = 40) -> list[PlatformAdminAuditEntryOut]:
    rows = (
        db.execute(
            select(PlatformAdminAuditLog)
            .where(PlatformAdminAuditLog.target_user_id == int(user_id))
            .order_by(PlatformAdminAuditLog.created_at.desc(), PlatformAdminAuditLog.id.desc())
            .limit(max(1, min(int(limit), 100)))
        )
        .scalars()
        .all()
    )
    actor_ids = {int(r.actor_user_id) for r in rows}
    actor_emails: dict[int, str] = {}
    if actor_ids:
        for au in db.execute(select(User).where(User.id.in_(list(actor_ids)))).scalars().all():
            actor_emails[int(au.id)] = str(au.email)
    return [
        PlatformAdminAuditEntryOut(
            id=int(r.id),
            created_at=r.created_at,
            actor_user_id=int(r.actor_user_id),
            actor_email=actor_emails.get(int(r.actor_user_id)),
            target_user_id=int(r.target_user_id) if r.target_user_id is not None else None,
            action=str(r.action),
            detail=str(r.detail or ""),
        )
        for r in rows
    ]


def _ensure_family_balance_threshold_columns() -> None:
    """Persist low-balance / ceiling forecast thresholds per family (server-side)."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text("PRAGMA table_info(families)")).fetchall()
            names = {str(row[1]) for row in cols}
            if "balance_threshold_min" not in names:
                conn.execute(text("ALTER TABLE families ADD COLUMN balance_threshold_min NUMERIC(14, 2)"))
            if "balance_threshold_max" not in names:
                conn.execute(text("ALTER TABLE families ADD COLUMN balance_threshold_max NUMERIC(14, 2)"))
        else:
            conn.execute(text("ALTER TABLE families ADD COLUMN IF NOT EXISTS balance_threshold_min NUMERIC(14, 2)"))
            conn.execute(text("ALTER TABLE families ADD COLUMN IF NOT EXISTS balance_threshold_max NUMERIC(14, 2)"))


def _ensure_account_starting_balance_date_column():
    """
    Lightweight startup migration for existing deployments.
    """
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text("PRAGMA table_info(accounts)")).fetchall()
            has_col = any(str(row[1]) == "starting_balance_date" for row in cols)
            if not has_col:
                conn.execute(text("ALTER TABLE accounts ADD COLUMN starting_balance_date DATE"))
        else:
            conn.execute(text("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS starting_balance_date DATE"))

        conn.execute(
            text(
                "UPDATE accounts "
                "SET starting_balance_date = COALESCE(starting_balance_date, DATE(created_at), CURRENT_DATE) "
                "WHERE starting_balance_date IS NULL"
            )
        )


def _ensure_notes_columns() -> None:
    """Lightweight startup migration: optional notes on transactions and expected_transactions."""
    with engine.begin() as conn:
        for table in ("transactions", "expected_transactions"):
            if settings.DATABASE_URL.startswith("sqlite"):
                cols = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
                has_notes = any(str(row[1]) == "notes" for row in cols)
                if not has_notes:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN notes VARCHAR(500)"))
            else:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS notes VARCHAR(500)"))


def _ensure_expected_second_day_column() -> None:
    """Add second_day_of_month for twice_monthly recurrence."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text("PRAGMA table_info(expected_transactions)")).fetchall()
            has_col = any(str(row[1]) == "second_day_of_month" for row in cols)
            if not has_col:
                conn.execute(text("ALTER TABLE expected_transactions ADD COLUMN second_day_of_month INTEGER"))
        else:
            conn.execute(text("ALTER TABLE expected_transactions ADD COLUMN IF NOT EXISTS second_day_of_month INTEGER"))


def _ensure_expected_day_of_month_column() -> None:
    """Add the nullable first recurrence day. Null keeps the historical start_date.day rule."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text("PRAGMA table_info(expected_transactions)")).fetchall()
            has_col = any(str(row[1]) == "day_of_month" for row in cols)
            if not has_col:
                conn.execute(text("ALTER TABLE expected_transactions ADD COLUMN day_of_month INTEGER"))
        else:
            conn.execute(text("ALTER TABLE expected_transactions ADD COLUMN IF NOT EXISTS day_of_month INTEGER"))


def _ensure_expected_second_occurrence_month_column() -> None:
    """Add second_occurrence_month for twice yearly (semiannual) recurrence."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text("PRAGMA table_info(expected_transactions)")).fetchall()
            has_col = any(str(row[1]) == "second_occurrence_month" for row in cols)
            if not has_col:
                conn.execute(text("ALTER TABLE expected_transactions ADD COLUMN second_occurrence_month INTEGER"))
        else:
            conn.execute(text("ALTER TABLE expected_transactions ADD COLUMN IF NOT EXISTS second_occurrence_month INTEGER"))


def _ensure_recurrence_enum_extensions_postgres() -> None:
    """Add new recurrence enum labels on PostgreSQL if the DB predates them."""
    if not settings.DATABASE_URL.startswith("postgresql"):
        return
    log = logging.getLogger(__name__)
    with engine.begin() as conn:
        row = conn.execute(
            text(
                "SELECT t.typname FROM pg_type t "
                "JOIN pg_enum e ON t.oid = e.enumtypid "
                "WHERE e.enumlabel = 'monthly' LIMIT 1"
            )
        ).fetchone()
        if not row:
            return
        typname = row[0]
        for label in ("weekly", "twice_monthly", "biweekly", "quarterly", "bimonthly"):
            exists = conn.execute(
                text(
                    "SELECT 1 FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
                    "WHERE t.typname = :tn AND e.enumlabel = :lb"
                ),
                {"tn": typname, "lb": label},
            ).fetchone()
            if exists:
                continue
            try:
                conn.execute(text(f'ALTER TYPE "{typname}" ADD VALUE \'{label}\''))
            except Exception:
                try:
                    conn.execute(text(f"ALTER TYPE {typname} ADD VALUE '{label}'"))
                except Exception:
                    log.warning(
                        "Could not ALTER TYPE to add %s recurrence; Postgres may reject inserts until fixed.",
                        label,
                    )


def _ensure_category_color_columns() -> None:
    """Lightweight startup migration for per-category label styling."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text("PRAGMA table_info(categories)")).fetchall()
            has_fg = any(str(row[1]) == "fg_color" for row in cols)
            has_bg = any(str(row[1]) == "bg_color" for row in cols)
            if not has_fg:
                conn.execute(text("ALTER TABLE categories ADD COLUMN fg_color VARCHAR(20)"))
            if not has_bg:
                conn.execute(text("ALTER TABLE categories ADD COLUMN bg_color VARCHAR(20)"))
        else:
            conn.execute(text("ALTER TABLE categories ADD COLUMN IF NOT EXISTS fg_color VARCHAR(20)"))
            conn.execute(text("ALTER TABLE categories ADD COLUMN IF NOT EXISTS bg_color VARCHAR(20)"))


def _ensure_category_sort_order_column() -> None:
    """Lightweight startup migration: add sort_order for draggable category ordering."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text("PRAGMA table_info(categories)")).fetchall()
            has_col = any(str(row[1]) == "sort_order" for row in cols)
            if not has_col:
                conn.execute(text("ALTER TABLE categories ADD COLUMN sort_order INTEGER"))
            conn.execute(text("UPDATE categories SET sort_order = COALESCE(sort_order, 0)"))
        else:
            conn.execute(text("ALTER TABLE categories ADD COLUMN IF NOT EXISTS sort_order INTEGER NOT NULL DEFAULT 0"))
            conn.execute(text("UPDATE categories SET sort_order = COALESCE(sort_order, 0)"))


def _ensure_category_group_sort_order_column() -> None:
    """Lightweight startup migration: add sort_order for category group ordering."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text("PRAGMA table_info(category_groups)")).fetchall()
            has_col = any(str(row[1]) == "sort_order" for row in cols)
            if not has_col:
                conn.execute(text("ALTER TABLE category_groups ADD COLUMN sort_order INTEGER"))
            conn.execute(text("UPDATE category_groups SET sort_order = COALESCE(sort_order, 0)"))
        else:
            conn.execute(text("ALTER TABLE category_groups ADD COLUMN IF NOT EXISTS sort_order INTEGER NOT NULL DEFAULT 0"))
            conn.execute(text("UPDATE category_groups SET sort_order = COALESCE(sort_order, 0)"))


def _ensure_category_group_id_column() -> None:
    """Add category_groups + categories.group_id for grouped category navigation."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text("PRAGMA table_info(categories)")).fetchall()
            has_col = any(str(row[1]) == "group_id" for row in cols)
            if not has_col:
                conn.execute(text("ALTER TABLE categories ADD COLUMN group_id INTEGER"))
        else:
            conn.execute(text("ALTER TABLE categories ADD COLUMN IF NOT EXISTS group_id INTEGER"))


def _ensure_category_archived_column() -> None:
    """Lightweight startup migration: soft-delete flag for categories.

    Archived categories are hidden from pickers and the live tree but
    remain attached to historical transactions so the ledger keeps
    reading correctly.
    """
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text("PRAGMA table_info(categories)")).fetchall()
            has_col = any(str(row[1]) == "archived" for row in cols)
            if not has_col:
                conn.execute(text("ALTER TABLE categories ADD COLUMN archived BOOLEAN NOT NULL DEFAULT 0"))
            conn.execute(text("UPDATE categories SET archived = COALESCE(archived, 0)"))
        else:
            conn.execute(text("ALTER TABLE categories ADD COLUMN IF NOT EXISTS archived BOOLEAN NOT NULL DEFAULT FALSE"))
            conn.execute(text("UPDATE categories SET archived = COALESCE(archived, FALSE)"))


def _ensure_reimbursable_columns() -> None:
    """Lightweight startup migration: add reimbursable flags to transactions and schedules."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            for table in ("transactions", "expected_transactions", "expected_transaction_overrides"):
                cols = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
                has_col = any(str(row[1]) == "reimbursable" for row in cols)
                if not has_col:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN reimbursable BOOLEAN"))
                conn.execute(text(f"UPDATE {table} SET reimbursable = COALESCE(reimbursable, 0)"))
            return

        conn.execute(text("ALTER TABLE transactions ADD COLUMN IF NOT EXISTS reimbursable BOOLEAN NOT NULL DEFAULT FALSE"))
        conn.execute(text("ALTER TABLE expected_transactions ADD COLUMN IF NOT EXISTS reimbursable BOOLEAN NOT NULL DEFAULT FALSE"))
        conn.execute(text("ALTER TABLE expected_transaction_overrides ADD COLUMN IF NOT EXISTS reimbursable BOOLEAN"))
        conn.execute(text("UPDATE transactions SET reimbursable = COALESCE(reimbursable, FALSE)"))
        conn.execute(text("UPDATE expected_transactions SET reimbursable = COALESCE(reimbursable, FALSE)"))


def _ensure_reimbursements_table() -> None:
    """Lightweight startup migration: user-owned reimbursement tracking records."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS reimbursements ("
                    "id INTEGER PRIMARY KEY, "
                    "user_id INTEGER NOT NULL, "
                    "date DATE NOT NULL, "
                    "vendor VARCHAR(255) NOT NULL, "
                    "description VARCHAR(500), "
                    "amount NUMERIC(12, 2) NOT NULL, "
                    "category VARCHAR(120) NOT NULL, "
                    "status VARCHAR(40) NOT NULL DEFAULT 'Needs Review', "
                    "notes VARCHAR(1000), "
                    "source_type VARCHAR(80), "
                    "linked_transaction_id INTEGER, "
                    "is_recurring BOOLEAN NOT NULL DEFAULT 0, "
                    "frequency VARCHAR(20), "
                    "series_id VARCHAR(40), "
                    "start_date DATE, "
                    "end_date DATE, "
                    "created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, "
                    "updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, "
                    "FOREIGN KEY (user_id) REFERENCES users(id), "
                    "FOREIGN KEY (linked_transaction_id) REFERENCES transactions(id)"
                    ")"
                )
            )
            cols = conn.execute(text("PRAGMA table_info(reimbursements)")).fetchall()
            names = {str(row[1]) for row in cols}
            sqlite_additions = {
                "is_recurring": "BOOLEAN NOT NULL DEFAULT 0",
                "frequency": "VARCHAR(20)",
                "series_id": "VARCHAR(40)",
                "start_date": "DATE",
                "end_date": "DATE",
            }
            for name, ddl in sqlite_additions.items():
                if name not in names:
                    conn.execute(text(f"ALTER TABLE reimbursements ADD COLUMN {name} {ddl}"))
            conn.execute(text("UPDATE reimbursements SET is_recurring = COALESCE(is_recurring, 0)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reimbursements_user_id ON reimbursements (user_id)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reimbursements_date ON reimbursements (date)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reimbursements_status ON reimbursements (status)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reimbursements_category ON reimbursements (category)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reimbursements_frequency ON reimbursements (frequency)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reimbursements_series_id ON reimbursements (series_id)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reimbursements_start_date ON reimbursements (start_date)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reimbursements_end_date ON reimbursements (end_date)"))
            return

        conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS reimbursements ("
                "id SERIAL PRIMARY KEY, "
                "user_id INTEGER NOT NULL REFERENCES users(id), "
                "date DATE NOT NULL, "
                "vendor VARCHAR(255) NOT NULL, "
                "description VARCHAR(500), "
                "amount NUMERIC(12, 2) NOT NULL, "
                "category VARCHAR(120) NOT NULL, "
                "status VARCHAR(40) NOT NULL DEFAULT 'Needs Review', "
                "notes VARCHAR(1000), "
                "source_type VARCHAR(80), "
                "linked_transaction_id INTEGER REFERENCES transactions(id), "
                "is_recurring BOOLEAN NOT NULL DEFAULT FALSE, "
                "frequency VARCHAR(20), "
                "series_id VARCHAR(40), "
                "start_date DATE, "
                "end_date DATE, "
                "created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), "
                "updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()"
                ")"
            )
        )
        conn.execute(text("ALTER TABLE reimbursements ADD COLUMN IF NOT EXISTS is_recurring BOOLEAN NOT NULL DEFAULT FALSE"))
        conn.execute(text("ALTER TABLE reimbursements ADD COLUMN IF NOT EXISTS frequency VARCHAR(20)"))
        conn.execute(text("ALTER TABLE reimbursements ADD COLUMN IF NOT EXISTS series_id VARCHAR(40)"))
        conn.execute(text("ALTER TABLE reimbursements ADD COLUMN IF NOT EXISTS start_date DATE"))
        conn.execute(text("ALTER TABLE reimbursements ADD COLUMN IF NOT EXISTS end_date DATE"))
        conn.execute(text("UPDATE reimbursements SET is_recurring = COALESCE(is_recurring, FALSE)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reimbursements_user_id ON reimbursements (user_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reimbursements_date ON reimbursements (date)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reimbursements_status ON reimbursements (status)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reimbursements_category ON reimbursements (category)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reimbursements_frequency ON reimbursements (frequency)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reimbursements_series_id ON reimbursements (series_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reimbursements_start_date ON reimbursements (start_date)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_reimbursements_end_date ON reimbursements (end_date)"))


def _ensure_vendor_category_mappings_table() -> None:
    """Lightweight startup migration: remember selected reimbursement categories by vendor."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS vendor_category_mappings ("
                    "id INTEGER PRIMARY KEY, "
                    "user_id INTEGER NOT NULL, "
                    "normalized_vendor VARCHAR(255) NOT NULL, "
                    "display_vendor VARCHAR(255) NOT NULL, "
                    "category VARCHAR(120) NOT NULL, "
                    "created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, "
                    "updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, "
                    "last_used_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, "
                    "usage_count INTEGER NOT NULL DEFAULT 0, "
                    "FOREIGN KEY (user_id) REFERENCES users(id)"
                    ")"
                )
            )
        else:
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS vendor_category_mappings ("
                    "id SERIAL PRIMARY KEY, "
                    "user_id INTEGER NOT NULL REFERENCES users(id), "
                    "normalized_vendor VARCHAR(255) NOT NULL, "
                    "display_vendor VARCHAR(255) NOT NULL, "
                    "category VARCHAR(120) NOT NULL, "
                    "created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), "
                    "updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), "
                    "last_used_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), "
                    "usage_count INTEGER NOT NULL DEFAULT 0"
                    ")"
                )
            )
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_vendor_category_mappings_user_id ON vendor_category_mappings (user_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_vendor_category_mappings_normalized_vendor ON vendor_category_mappings (normalized_vendor)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_vendor_category_mappings_category ON vendor_category_mappings (category)"))


def _ensure_favorite_transactions_table() -> None:
    """Family-scoped templates. create_all also creates this; the SQL covers databases started before the model existed."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS favorite_transactions ("
                    "id INTEGER PRIMARY KEY, "
                    "family_id INTEGER NOT NULL, "
                    "name VARCHAR(120) NOT NULL, "
                    "kind VARCHAR(20) NOT NULL, "
                    "amount NUMERIC(12, 2) NOT NULL, "
                    "category_id INTEGER, "
                    "account_id INTEGER, "
                    "notes VARCHAR(500), "
                    "created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, "
                    "updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL, "
                    "FOREIGN KEY (family_id) REFERENCES families(id) ON DELETE CASCADE, "
                    "FOREIGN KEY (category_id) REFERENCES categories(id) ON DELETE SET NULL, "
                    "FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE SET NULL"
                    ")"
                )
            )
        else:
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS favorite_transactions ("
                    "id SERIAL PRIMARY KEY, "
                    "family_id INTEGER NOT NULL REFERENCES families(id) ON DELETE CASCADE, "
                    "name VARCHAR(120) NOT NULL, "
                    "kind VARCHAR(20) NOT NULL, "
                    "amount NUMERIC(12, 2) NOT NULL, "
                    "category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL, "
                    "account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL, "
                    "notes VARCHAR(500), "
                    "created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), "
                    "updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()"
                    ")"
                )
            )
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_favorite_transactions_family_id ON favorite_transactions (family_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_favorite_transactions_category_id ON favorite_transactions (category_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_favorite_transactions_account_id ON favorite_transactions (account_id)"))


def _ensure_expected_variable_column() -> None:
    """Lightweight startup migration: variable (estimate) flag on recurring series."""
    with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            cols = conn.execute(text("PRAGMA table_info(expected_transactions)")).fetchall()
            has_col = any(str(row[1]) == "variable" for row in cols)
            if not has_col:
                conn.execute(text("ALTER TABLE expected_transactions ADD COLUMN variable BOOLEAN"))
            conn.execute(text("UPDATE expected_transactions SET variable = COALESCE(variable, 0)"))
        else:
            conn.execute(text("ALTER TABLE expected_transactions ADD COLUMN IF NOT EXISTS variable BOOLEAN NOT NULL DEFAULT FALSE"))
            conn.execute(text("UPDATE expected_transactions SET variable = COALESCE(variable, FALSE)"))


def _email_lookup_key(email: str) -> str:
    return str(email).strip().lower()


@app.post("/api/auth/check-email", response_model=EmailExistsOut)
def check_email_registered(payload: CheckEmailIn, db=Depends(get_db)):
    """Return whether an account already uses this email (case-insensitive). Used before signup."""
    _require_staging_access_pass()
    key = _email_lookup_key(payload.email)
    if _is_staging_deployment() and not _staging_auth_email_allowed(key):
        return EmailExistsOut(exists=False)
    existing = db.execute(select(User).where(func.lower(User.email) == key)).scalar_one_or_none()
    return EmailExistsOut(exists=existing is not None)


_VERIFY_SEND_FAILED = "We couldn't send the confirmation email. Please try again. No account was created."
_VERIFY_INVALID = "This confirmation link is not valid. Request a new one."
_VERIFY_EXPIRED = "This confirmation link has expired. Request a new one."
_VERIFY_USED = "This confirmation link has already been used. Sign in to continue."
_VERIFY_EXISTS = "This email already has an account. Sign in to continue."


class VerificationStartIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=200)
    first_name: str = Field(min_length=1, max_length=80)
    last_name: str = Field(min_length=1, max_length=80)
    previous_email: Optional[EmailStr] = None
    change_token: Optional[str] = Field(default=None, max_length=500)

    @field_validator("first_name", "last_name", mode="before")
    @classmethod
    def _clean_person_name(cls, v: object) -> object:
        return RegisterIn._clean_person_name(v)


class VerificationStartOut(BaseModel):
    ok: bool = True
    change_token: str


class VerificationResendIn(BaseModel):
    email: EmailStr
    change_token: str = Field(min_length=1, max_length=500)


class VerifyEmailIn(BaseModel):
    token: str = Field(min_length=20, max_length=500)


class OnboardingCompleteIn(BaseModel):
    onboarding_goals: Optional[list[str]] = None
    onboarding_goal_other: Optional[str] = Field(default=None, max_length=80)

    @field_validator("onboarding_goals")
    @classmethod
    def _normalize_goals(cls, v: object) -> object:
        return RegisterIn._normalize_goals(v)

    @field_validator("onboarding_goal_other", mode="before")
    @classmethod
    def _clean_goal_other(cls, v: object) -> object:
        return RegisterIn._clean_goal_other(v)


def _verification_link(*, token: str, request: Optional[Request]) -> str:
    base = _public_app_base_url(request=request)
    path = "account-setup/?verify=" + quote(token, safe="")
    if base:
        return f"{base}/{path}"
    return f"./{path}"


def _deliver_account_email(*, to_addr: str, kind: str, confirm_url: str, first_name: str) -> str:
    """Send one signup email. Failures raise so the caller can roll the pending row back."""
    from .email_service import send_email_verification_email, send_existing_account_notice
    from .email_templates import resolve_app_url

    api_key = (settings.RESEND_API_KEY or "").strip()
    if not api_key:
        raise RuntimeError("confirmation email is not configured")
    app_url = resolve_app_url(
        is_staging_deployment=_is_staging_deployment(),
        app_public_base_url=settings.APP_PUBLIC_BASE_URL,
    )
    reply_to = (settings.TRANSACTIONAL_REPLY_TO or "").strip() or None
    if kind == "existing":
        return send_existing_account_notice(
            api_key=api_key,
            to_addr=to_addr,
            app_url=app_url,
            reply_to=reply_to,
        )
    return send_email_verification_email(
        api_key=api_key,
        to_addr=to_addr,
        app_url=app_url,
        confirm_url=confirm_url,
        first_name=first_name,
        reply_to=reply_to,
    )


def _verification_row_is_recent(created_at: Optional[datetime]) -> bool:
    created = _as_utc_naive(created_at)
    if created is None:
        return False
    return datetime.utcnow() - created < timedelta(seconds=_VERIFY_RESEND_COOLDOWN_S)


def _pending_verification(db, email_key: str) -> Optional[EmailVerification]:
    return db.execute(
        select(EmailVerification)
        .where(
            EmailVerification.email_normalized == email_key,
            EmailVerification.consumed_at.is_(None),
        )
        .order_by(EmailVerification.id.desc())
    ).scalars().first()


def _consume_changed_email(db, previous_email: Optional[str], change_token: Optional[str], now: datetime) -> None:
    """Retire the previous pending signup only when this browser presents its change token."""
    raw = (change_token or "").strip()
    if not previous_email or len(raw) < 20:
        return
    db.execute(
        update(EmailVerification)
        .where(
            EmailVerification.email_normalized == _email_lookup_key(previous_email),
            EmailVerification.change_token_hash == _hash_invite_token(raw),
            EmailVerification.consumed_at.is_(None),
        )
        .values(consumed_at=now, password_hash="")
    )


def _verification_failure_for_hash(db, token_hash: str) -> HTTPException:
    row = db.execute(select(EmailVerification).where(EmailVerification.token_hash == token_hash)).scalar_one_or_none()
    if row is not None and row.consumed_at is not None:
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_VERIFY_USED)
    if row is not None and _as_utc_naive(row.expires_at) <= datetime.utcnow():
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_VERIFY_EXPIRED)
    if row is None:
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_VERIFY_INVALID)
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_VERIFY_USED)


def _earliest_owned_family(db, user_id: int) -> Optional[Family]:
    return db.execute(
        select(Family)
        .join(FamilyMember, FamilyMember.family_id == Family.id)
        .where(FamilyMember.user_id == int(user_id), FamilyMember.is_family_owner.is_(True))
        .order_by(Family.created_at.asc(), Family.id.asc())
    ).scalars().first()


def _apply_onboarding_goals(user: User, payload: OnboardingCompleteIn) -> None:
    if payload.onboarding_goals is None:
        return
    user.onboarding_goals = json.dumps(payload.onboarding_goals)
    user.onboarding_goal_other = payload.onboarding_goal_other if "other" in payload.onboarding_goals else None


def _onboarding_session(response: Response, user: User, *, trial_started: bool, family_id: int) -> dict:
    token = create_access_token(user_id=int(user.id), session_version=int(user.session_version or 0))
    _set_access_cookie(response, token, persistent=False)
    return {
        "user": _user_out(user),
        "access_token": token,
        "trial_started": trial_started,
        "family_id": int(family_id),
    }


@app.post("/api/auth/verification/start", response_model=VerificationStartOut)
def start_email_verification(payload: VerificationStartIn, request: Request, db=Depends(get_db)):
    """Start signup. The response is the same whether or not the address already has an account."""
    _require_staging_auth_email_allowed(payload.email)
    key = _email_lookup_key(payload.email)
    if not _allow_verification_request(ip=_client_ip_for_rate_limit(request), email_key=key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Please try again later.",
        )
    now = datetime.utcnow()
    pending = _pending_verification(db, key)
    if _verification_send_on_cooldown(key) or (
        pending is not None and _verification_row_is_recent(pending.created_at)
    ):
        echoed = (payload.change_token or "").strip()
        if (
            pending is not None
            and len(echoed) >= 20
            and _hash_invite_token(echoed) == pending.change_token_hash
        ):
            return {"ok": True, "change_token": echoed}
        return {"ok": True, "change_token": secrets.token_urlsafe(32)}

    existing = db.execute(select(User).where(func.lower(User.email) == key)).scalar_one_or_none()
    _consume_changed_email(db, str(payload.previous_email) if payload.previous_email else None, payload.change_token, now)
    if existing is not None:
        try:
            _deliver_account_email(to_addr=key, kind="existing", confirm_url="", first_name=payload.first_name)
        except Exception:
            db.rollback()
            logger.error("Confirmation email was not sent")
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_VERIFY_SEND_FAILED)
        db.commit()
        _mark_verification_sent(key)
        return {"ok": True, "change_token": secrets.token_urlsafe(32)}

    db.execute(
        update(EmailVerification)
        .where(EmailVerification.email_normalized == key, EmailVerification.consumed_at.is_(None))
        .values(consumed_at=now, password_hash="")
    )
    raw_token = secrets.token_urlsafe(32)
    change_token = secrets.token_urlsafe(32)
    db.add(
        EmailVerification(
            email_normalized=key,
            password_hash=hash_password(payload.password),
            first_name=payload.first_name,
            last_name=payload.last_name,
            token_hash=_hash_invite_token(raw_token),
            change_token_hash=_hash_invite_token(change_token),
            created_at=now,
            expires_at=now + timedelta(minutes=_VERIFY_TOKEN_MINUTES),
        )
    )
    try:
        db.flush()
        _deliver_account_email(
            to_addr=key,
            kind="confirm",
            confirm_url=_verification_link(token=raw_token, request=request),
            first_name=payload.first_name,
        )
    except Exception:
        db.rollback()
        logger.error("Confirmation email was not sent")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_VERIFY_SEND_FAILED)
    db.commit()
    _mark_verification_sent(key)
    return {"ok": True, "change_token": change_token}


@app.post("/api/auth/verification/resend")
def resend_email_verification(payload: VerificationResendIn, request: Request, db=Depends(get_db)):
    """Send a fresh link when this browser still holds the change token. Same response otherwise."""
    _require_staging_auth_email_allowed(payload.email)
    key = _email_lookup_key(payload.email)
    if not _allow_verification_request(ip=_client_ip_for_rate_limit(request), email_key=key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Please try again later.",
        )
    if _verification_send_on_cooldown(key):
        return {"ok": True}
    now = datetime.utcnow()
    raw_change = payload.change_token.strip()
    row = None
    if len(raw_change) >= 20:
        row = db.execute(
            select(EmailVerification)
            .where(
                EmailVerification.email_normalized == key,
                EmailVerification.change_token_hash == _hash_invite_token(raw_change),
                EmailVerification.consumed_at.is_(None),
            )
            .order_by(EmailVerification.id.desc())
        ).scalars().first()
    if row is None or _verification_row_is_recent(row.created_at):
        return {"ok": True}
    raw_token = secrets.token_urlsafe(32)
    row.token_hash = _hash_invite_token(raw_token)
    row.created_at = now
    row.expires_at = now + timedelta(minutes=_VERIFY_TOKEN_MINUTES)
    try:
        db.flush()
        _deliver_account_email(
            to_addr=key,
            kind="confirm",
            confirm_url=_verification_link(token=raw_token, request=request),
            first_name=row.first_name,
        )
    except Exception:
        db.rollback()
        logger.error("Confirmation email was not sent")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_VERIFY_SEND_FAILED)
    db.commit()
    _mark_verification_sent(key)
    return {"ok": True}


@app.post("/api/auth/verify-email", response_model=RegisterOut)
def verify_email(payload: VerifyEmailIn, response: Response, db=Depends(get_db)):
    """Create the user and session from a single-use link. The family and trial come later."""
    from sqlalchemy.exc import IntegrityError

    _require_staging_access_pass()
    now = datetime.utcnow()
    token_hash = _hash_invite_token(payload.token.strip())
    row = db.execute(select(EmailVerification).where(EmailVerification.token_hash == token_hash)).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_VERIFY_INVALID)
    if row.consumed_at is not None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_VERIFY_USED)
    if _as_utc_naive(row.expires_at) <= now:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_VERIFY_EXPIRED)
    password_hash = row.password_hash
    email = row.email_normalized
    first_name = row.first_name
    last_name = row.last_name
    if not password_hash:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_VERIFY_INVALID)
    consumed = db.execute(
        update(EmailVerification)
        .where(
            EmailVerification.id == int(row.id),
            EmailVerification.consumed_at.is_(None),
            EmailVerification.expires_at > now,
        )
        .values(consumed_at=now, password_hash="")
    )
    if int(consumed.rowcount or 0) != 1:
        db.rollback()
        raise _verification_failure_for_hash(db, token_hash)
    existing = db.execute(select(User).where(func.lower(User.email) == email)).scalar_one_or_none()
    if existing is not None:
        db.commit()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_VERIFY_EXISTS)
    user = User(
        email=email,
        name=_account_display_name(first_name, last_name),
        first_name=first_name,
        last_name=last_name,
        password_hash=password_hash,
        platform_role="subscriber",
        email_verified_at=now,
        session_version=0,
        last_login_at=now,
        last_seen_at=now,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_VERIFY_EXISTS)
    db.refresh(user)
    token = create_access_token(user_id=int(user.id), session_version=int(user.session_version or 0))
    _set_access_cookie(response, token, persistent=False)
    return {"user": _user_out(user), "access_token": token, "trial_started": False}


@app.post("/api/auth/onboarding/complete", response_model=RegisterOut)
def complete_onboarding(
    response: Response,
    payload: OnboardingCompleteIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """Create the starter family, start the one trial, and send the Welcome email once."""
    user_id = get_current_user_id(access_token)
    now = datetime.utcnow()
    user = db.get(User, int(user_id))
    if user is None or user.email_verified_at is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session")
    owned = _earliest_owned_family(db, user_id)
    if owned is not None:
        _apply_onboarding_goals(user, payload)
        if user.onboarding_completed_at is None:
            user.onboarding_completed_at = now
        db.commit()
        db.refresh(user)
        return _onboarding_session(response, user, trial_started=False, family_id=int(owned.id))

    claimed = db.execute(
        update(User)
        .where(User.id == int(user_id), User.onboarding_completed_at.is_(None))
        .values(onboarding_completed_at=now)
    )
    if int(claimed.rowcount or 0) != 1:
        db.rollback()
        owned = None
        for _ in range(20):
            owned = _earliest_owned_family(db, user_id)
            if owned is not None:
                break
            time.sleep(0.05)
        if owned is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Onboarding is already finishing. Please try again.",
            )
        user = db.get(User, int(user_id))
        if user is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session")
        _apply_onboarding_goals(user, payload)
        db.commit()
        db.refresh(user)
        return _onboarding_session(response, user, trial_started=False, family_id=int(owned.id))

    fam = Family(name="My Family", balance_threshold_min=DEFAULT_FAMILY_BALANCE_THRESHOLD_MIN)
    db.add(fam)
    try:
        db.flush()
        db.add(
            FamilyMember(
                family_id=int(fam.id),
                user_id=int(user_id),
                role="member",
                is_family_owner=True,
                access_mode="edit",
            )
        )
        user.welcome_email_sent_at = now
        _apply_onboarding_goals(user, payload)
        db.commit()
    except Exception:
        db.rollback()
        logger.error("Starter family was not created for user id=%s", int(user_id))
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="We couldn't finish setup. Please try again.")
    try:
        db.refresh(fam)
        db.refresh(user)
    except Exception:
        pass
    try:
        apply_default_category_seed(db=db, family_id=int(fam.id), force=False)
    except Exception:
        pass
    try:
        _send_signup_welcome_email(user=user, family=fam)
    except Exception:
        logger.error("Welcome email was not sent for user id=%s", int(user_id))
    return _onboarding_session(response, user, trial_started=True, family_id=int(fam.id))


@app.post("/api/auth/register")
def register(payload: RegisterIn):
    """Registration no longer creates an account. Confirm the email first."""
    del payload
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Confirm your email before creating an account.",
    )


@app.post("/api/auth/login")
def login(payload: LoginIn, db=Depends(get_db)):
    _require_staging_auth_email_allowed(payload.email)
    key = _email_lookup_key(payload.email)
    user = db.execute(select(User).where(func.lower(User.email) == key)).scalar_one_or_none()
    if not user or not verify_password(payload.password, user.password_hash) or user.email_verified_at is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    now = datetime.utcnow()
    user.last_login_at = now
    user.last_seen_at = now
    db.commit()
    persistent = bool(payload.keep_me_logged_in)
    token = create_access_token(
        user_id=user.id,
        session_version=int(user.session_version or 0),
        minutes=int(settings.KEEP_ME_LOGGED_IN_DAYS) * 24 * 60 if persistent else None,
    )
    resp = JSONResponse(content={"ok": True, "access_token": token}, status_code=status.HTTP_200_OK)
    _set_access_cookie(resp, token, persistent=persistent)
    return resp


@app.post("/api/auth/logout")
def logout(response: Response):
    _clear_access_cookie(response)
    return {"ok": True}


_INVALID_PW_RESET_MSG = "This reset link has expired or has already been used."


@app.post("/api/public/password-reset/request")
def password_reset_request(payload: PasswordResetRequestIn, request: Request, db=Depends(get_db)):
    """Same response whether or not the email is registered; does not reveal account existence."""
    _require_staging_access_pass()
    ip = _client_ip_for_rate_limit(request)
    email_key = str(payload.email).strip().lower()
    if not _allow_password_reset_request(ip=ip, email_key=email_key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Please try again later.",
        )
    user = db.execute(select(User).where(func.lower(User.email) == email_key)).scalar_one_or_none()
    if user is None:
        verify_password("not-the-password", _pw_reset_dummy_hash())
        return {"ok": True}
    if not _staging_auth_email_allowed(email_key):
        verify_password("not-the-password", _pw_reset_dummy_hash())
        return {"ok": True}
    db.execute(delete(PasswordResetToken).where(PasswordResetToken.user_id == int(user.id)))
    raw = secrets.token_urlsafe(32)
    th = _hash_invite_token(raw)
    mins = max(15, min(120, int(settings.PASSWORD_RESET_TOKEN_MINUTES or 45)))
    exp = datetime.utcnow() + timedelta(minutes=mins)
    db.add(PasswordResetToken(user_id=int(user.id), token_hash=th, expires_at=exp))
    db.commit()
    if not _invite_email_delivery_configured():
        logger.warning("Password reset requested for %s but email delivery is not configured", email_key)
        return {"ok": True}
    try:
        link = _login_password_reset_url(token=raw, request=request)
        subj = "Reset your BalanceWhiz password"
        body = (
            "We received a request to reset the password for your BalanceWhiz account.\n\n"
            f"Open this link within {mins} minutes. It can only be used once:\n{link}\n\n"
            "If you did not request a reset, you can ignore this email."
        )
        _send_password_reset_email_sync(to_addr=str(user.email), subject=subj, text_body=body)
    except Exception:
        logger.exception("Password reset email failed for user id=%s", user.id)
    return {"ok": True}


@app.get("/api/public/password-reset/validate")
def password_reset_validate(
    token: str = Query(..., min_length=24, max_length=500),
    db=Depends(get_db),
):
    _require_staging_access_pass()
    raw = str(token).strip()
    th = _hash_invite_token(raw)
    row = db.execute(select(PasswordResetToken).where(PasswordResetToken.token_hash == th)).scalar_one_or_none()
    now = datetime.utcnow()
    if row is None or row.expires_at <= now:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_INVALID_PW_RESET_MSG)
    return {"ok": True}


@app.post("/api/public/password-reset/complete")
def password_reset_complete(payload: PasswordResetCompleteIn, db=Depends(get_db)):
    _require_staging_access_pass()
    raw = str(payload.token).strip()
    th = _hash_invite_token(raw)
    row = db.execute(select(PasswordResetToken).where(PasswordResetToken.token_hash == th)).scalar_one_or_none()
    if row is None or row.expires_at <= datetime.utcnow():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_INVALID_PW_RESET_MSG)
    user = db.execute(select(User).where(User.id == int(row.user_id))).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_INVALID_PW_RESET_MSG)
    user.password_hash = hash_password(payload.new_password)
    _invalidate_user_sessions(user)
    db.execute(delete(PasswordResetToken).where(PasswordResetToken.user_id == int(user.id)))
    db.add(user)
    db.commit()
    return {"ok": True}


@app.patch("/api/auth/me", response_model=UserOut)
def update_me(
    payload: ProfileUpdateIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """Update the signed-in user's first and last name. Does not change the login email."""
    user_id = get_current_user_id(access_token)
    user = db.execute(select(User).where(User.id == user_id)).scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    first_name = _clean_profile_name(payload.first_name)
    last_name = _clean_profile_name(payload.last_name)
    user.first_name = first_name
    user.last_name = last_name
    user.name = _account_display_name(first_name or "", last_name or "")
    db.add(user)
    db.commit()
    db.refresh(user)
    return _user_out(user)


@app.get("/api/auth/me", response_model=AuthMeOut)
def me(access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization), db=Depends(get_db)):
    user_id = get_current_user_id(access_token)
    user = db.execute(select(User).where(User.id == user_id)).scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    role = effective_platform_role(user=user)
    return AuthMeOut(
        user=_user_out(user),
        is_platform_admin=role == "admin",
        platform_role=role,
        needs_onboarding=user.onboarding_completed_at is None,
    )


@app.get("/api/families", response_model=list[FamilyOut])
def list_families(access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization), db=Depends(get_db)):
    user_id = get_current_user_id(access_token)
    stmt = (
        select(Family, FamilyMember.role, FamilyMember.is_family_owner, FamilyMember.access_mode)
        .join(FamilyMember, FamilyMember.family_id == Family.id)
        .where(FamilyMember.user_id == user_id)
        .order_by(Family.created_at.desc())
    )
    rows = db.execute(stmt).all()
    return [
        FamilyOut(
            id=row[0].id,
            name=row[0].name,
            role=row[1],
            is_family_owner=bool(row[2]),
            access_mode=str(row[3] or "edit"),
            balance_threshold_min=float(row[0].balance_threshold_min)
            if getattr(row[0], "balance_threshold_min", None) is not None
            else None,
            balance_threshold_max=float(row[0].balance_threshold_max)
            if getattr(row[0], "balance_threshold_max", None) is not None
            else None,
        )
        for row in rows
    ]


@app.get("/api/families/{family_id}/billing-status", response_model=BillingStatusOut)
def family_billing_status(
    family_id: int,
    sync: int = 0,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """Server entitlement for Cash Forecast (app trial + Stripe subscription).

    By default returns DB state only (fast). Pass sync=1 after portal/checkout return
    to refresh from Stripe with a hard timeout.
    """
    from .billing_entitlement import apply_complimentary_entitlement, build_billing_status, family_owner_user

    try:
        user_id = get_current_user_id(access_token)
        require_family_member(db=db, family_id=family_id, user_id=user_id)
        fam = db.get(Family, family_id)
        if fam is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Family not found")
        sub = db.execute(
            select(BillingSubscription).where(BillingSubscription.family_id == family_id)
        ).scalar_one_or_none()

        has_customer = db.execute(
            select(BillingCustomer.id).where(BillingCustomer.user_id == user_id)
        ).scalar_one_or_none() is not None

        payload = build_billing_status(
            family=fam,
            subscription=sub,
            has_stripe_customer=bool(has_customer),
        )
        healed_lookup = (payload.get("lookup_key") or "").strip()
        stored_lookup = ((getattr(sub, "lookup_key", None) or "").strip() if sub is not None else "")
        if sub is not None and healed_lookup and healed_lookup != stored_lookup:
            sub.lookup_key = healed_lookup
            db.add(sub)
            db.commit()

        # Optional Stripe refresh — never required to paint Billing.
        want_sync = bool(int(sync or 0))
        stripe_key = (settings.STRIPE_SECRET_KEY or "").strip()
        if want_sync and stripe_key:
            from .billing_entitlement import (
                apply_live_stripe_subscription_fields,
                refresh_subscription_row_from_stripe,
                stripe_customer_id_for_family,
                _run_with_timeout,
            )

            live_stripe_sub = None
            sub_id = (getattr(sub, "stripe_subscription_id", None) or "").strip() if sub is not None else ""
            try:
                if not sub_id:
                    import stripe as stripe_mod

                    cust = stripe_customer_id_for_family(db, family_id=int(family_id))
                    if not cust:
                        owner_cust = db.execute(
                            select(BillingCustomer).where(BillingCustomer.user_id == int(user_id))
                        ).scalar_one_or_none()
                        cust = (owner_cust.stripe_customer_id or "").strip() if owner_cust else None
                    if cust:
                        stripe_mod.api_key = stripe_key

                        def _list_subs():
                            return stripe_mod.Subscription.list(customer=cust, status="all", limit=5)

                        listed = _run_with_timeout(
                            _list_subs,
                            timeout_seconds=2.5,
                            label=f"Stripe subscription list family_id={family_id}",
                        )
                        data = (getattr(listed, "data", None) or []) if listed is not None else []
                        for candidate in data:
                            st = (getattr(candidate, "status", None) or "").strip().lower()
                            if st in ("active", "past_due", "trialing", "unpaid"):
                                sub_id = (getattr(candidate, "id", None) or "").strip()
                                live_stripe_sub = candidate
                                break
                        if not sub_id and data:
                            live_stripe_sub = data[0]
                            sub_id = (getattr(live_stripe_sub, "id", None) or "").strip()

                if sub_id:
                    refreshed, live_from_refresh = refresh_subscription_row_from_stripe(
                        db,
                        stripe_subscription_id=str(sub_id),
                        api_key=stripe_key,
                        timeout_seconds=2.5,
                    )
                    if live_from_refresh is not None:
                        live_stripe_sub = live_from_refresh
                    if refreshed is not None:
                        db.commit()
                        db.refresh(refreshed)
                        payload = build_billing_status(
                            family=fam,
                            subscription=refreshed,
                            has_stripe_customer=bool(has_customer),
                        )
                if live_stripe_sub is not None:
                    payload = apply_live_stripe_subscription_fields(payload, live_stripe_sub)
            except Exception:
                logger.exception("billing-status optional Stripe sync failed for family_id=%s", family_id)
                try:
                    db.rollback()
                except Exception:
                    pass

        payload = apply_complimentary_entitlement(payload, family_owner_user(db, int(family_id)))
        return BillingStatusOut(**payload)
    except HTTPException:
        raise
    except Exception:
        logger.exception("billing-status failed for family_id=%s", family_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Could not load billing status.",
        )


@app.patch("/api/families/{family_id}/forecast-thresholds", response_model=FamilyOut)
def patch_family_forecast_thresholds(
    family_id: int,
    payload: FamilyForecastThresholdsPatch,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)
    fam = db.get(Family, family_id)
    if fam is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Family not found")
    patch = payload.model_dump(exclude_unset=True)
    if "balance_threshold_min" in patch:
        v = patch["balance_threshold_min"]
        fam.balance_threshold_min = None if v is None else Decimal(str(v))
    if "balance_threshold_max" in patch:
        v = patch["balance_threshold_max"]
        fam.balance_threshold_max = None if v is None else Decimal(str(v))
    db.commit()
    db.refresh(fam)
    member = db.execute(
        select(FamilyMember).where(FamilyMember.family_id == family_id, FamilyMember.user_id == user_id)
    ).scalar_one_or_none()
    if member is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not a family member")
    return FamilyOut(
        id=fam.id,
        name=fam.name,
        role=str(member.role or "member"),
        is_family_owner=bool(member.is_family_owner),
        access_mode=str(member.access_mode or "edit"),
        balance_threshold_min=float(fam.balance_threshold_min) if fam.balance_threshold_min is not None else None,
        balance_threshold_max=float(fam.balance_threshold_max) if fam.balance_threshold_max is not None else None,
    )


@app.post("/api/families", response_model=FamilyOut)
def create_family(payload: FamilyCreateIn, access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization), db=Depends(get_db)):
    user_id = get_current_user_id(access_token)
    # One 14-day trial per owner. A later family keeps the earliest owned
    # family's created_at, which is the existing trial clock. No new column.
    # Families that already exist are left alone.
    trial_anchor = db.execute(
        select(Family.created_at)
        .join(FamilyMember, FamilyMember.family_id == Family.id)
        .where(
            FamilyMember.user_id == user_id,
            FamilyMember.is_family_owner.is_(True),
        )
        .order_by(Family.created_at.asc(), Family.id.asc())
    ).scalars().first()
    family = Family(name=payload.name, balance_threshold_min=DEFAULT_FAMILY_BALANCE_THRESHOLD_MIN)
    if trial_anchor is not None:
        family.created_at = trial_anchor
    db.add(family)
    db.flush()
    member = FamilyMember(
        family_id=family.id,
        user_id=user_id,
        role="admin",
        is_family_owner=True,
        access_mode="edit",
    )
    db.add(member)
    db.commit()
    db.refresh(family)
    # Seed default category groups/categories for new families.
    try:
        apply_default_category_seed(db=db, family_id=int(family.id), force=False)
    except Exception:
        # Best-effort: avoid blocking family creation if seeding fails.
        pass
    return FamilyOut(
        id=family.id,
        name=family.name,
        role=member.role,
        is_family_owner=bool(member.is_family_owner),
        access_mode=str(member.access_mode or "edit"),
        balance_threshold_min=float(DEFAULT_FAMILY_BALANCE_THRESHOLD_MIN),
        balance_threshold_max=None,
    )


@app.get("/api/families/{family_id}/members", response_model=list[FamilyMemberOut])
def list_family_members(
    family_id: int,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_household_manager(db=db, family_id=family_id, user_id=user_id)
    rows = (
        db.execute(
            select(FamilyMember)
            .where(FamilyMember.family_id == family_id)
            .order_by(FamilyMember.user_id.asc())
        )
        .scalars()
        .all()
    )
    return [_family_member_row_to_out(db=db, row=r) for r in rows]


@app.post("/api/families/{family_id}/members", response_model=FamilyMemberOut, status_code=status.HTTP_201_CREATED)
def add_family_member(
    family_id: int,
    payload: FamilyMemberAddIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """Customer sharing is not offered. Platform-admin routes still add members."""
    del family_id, payload, access_token, db
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


@app.patch("/api/families/{family_id}/members/{member_user_id}", response_model=FamilyMemberOut)
def patch_family_member(
    family_id: int,
    member_user_id: int,
    payload: FamilyMemberUpdateIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """Customer permission changes and ownership transfer are not offered."""
    del family_id, member_user_id, payload, access_token, db
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


@app.get("/api/public/invites/by-token/{token}", response_model=PublicInviteDetailsOut)
def public_invite_details(token: str, db=Depends(get_db)):
    """Invitation links are not offered."""
    del token, db
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


@app.post("/api/families/{family_id}/invites", response_model=FamilyInviteCreatedOut)
async def create_family_invite(
    family_id: int,
    payload: FamilyInviteCreateIn,
    request: Request,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """Customer invitations are not offered."""
    del family_id, payload, request, access_token, db
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


@app.get("/api/families/{family_id}/invites", response_model=list[FamilyInvitePendingOut])
def list_family_invites(
    family_id: int,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """Customer invitation lists are not offered."""
    del family_id, access_token, db
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


@app.delete("/api/families/{family_id}/invites/{invite_id}")
def revoke_family_invite(
    family_id: int,
    invite_id: int,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """Customer invitation revocation is not offered."""
    del family_id, invite_id, access_token, db
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


@app.post("/api/invites/accept", response_model=InviteAcceptOut)
def accept_family_invite(
    payload: InviteAcceptIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """Customer invitation acceptance is not offered."""
    del payload, access_token, db
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


@app.get("/api/platform/overview", response_model=PlatformOverviewOut)
def platform_overview(
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_platform_admin(db=db, user_id=user_id)
    ident = _database_identity()
    staging = _is_staging_deployment()
    isolated = (not staging) or _database_looks_like_staging()
    if staging and not isolated:
        message = (
            "This staging site is not connected to the staging database. "
            "Writes are blocked. In Render, set family-cash-flow-api-staging DATABASE_URL to the "
            "staging Neon project, never production (ep-ancient-union-…)."
        )
    elif staging:
        message = (
            "This is staging. Changes here do not update balancewhiz.com. "
            "The staging database is a separate Neon project with test accounts only. "
            "If you recognize a production customer here, stop and report it."
        )
    else:
        message = (
            "Operator console. User and family management is available from the sidebar. "
            "Billing, add-on features, and per-tenant feature flags will plug in here as the product grows."
        )
    return PlatformOverviewOut(
        message=message,
        deployment="staging" if staging else "production",
        database_name=ident.get("database") or "",
        database_host_kind=ident.get("host_kind") or "",
        database_host_hint=ident.get("host_hint") or "",
        isolated_from_production=isolated,
        stripe_mode=_stripe_secret_mode(),
        writes_enabled=_staging_db_writes_allowed(),
        staging_auth_restricted=_staging_auth_allowlist_enforced(),
        staging_access_mode=("password" if _staging_password_mode() else "allowlist") if staging else "",
    )


@app.post("/api/platform/email-test", response_model=PlatformEmailTestOut, include_in_schema=False)
def platform_send_email_test(
    template: Literal[
        "welcome",
        "design",
        "trial-ending",
        "plan-monthly",
        "plan-annual",
        "annual-renewal",
        "payment-failed-monthly",
        "payment-failed-annual",
        "cancel-monthly",
        "cancel-annual",
        "trial-expired",
        "subscription-ended",
        "reactivate-resumed",
        "reactivate-restored",
        "payment-method-updated",
    ] = Query("welcome"),
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """Staging/dev + platform admin only. Preview a transactional template.

    Recipient is fixed server-side (tracy@balancewhiz.com) — never taken from the request.
    Pass template=welcome (default), template=trial-ending, template=plan-monthly,
    template=plan-annual, template=annual-renewal, template=payment-failed-monthly,
    template=payment-failed-annual, template=cancel-monthly, template=cancel-annual,
    template=trial-expired, template=subscription-ended,     template=reactivate-resumed,
    template=reactivate-restored, template=payment-method-updated, or template=design.
    This route never runs the lifecycle job and never emails other users.
    """
    from .email_service import (
        TEST_TO,
        EmailNotConfigured,
        EmailSendError,
        send_staging_test_email,
        transactional_email_allowed,
    )

    user_id = get_current_user_id(access_token)
    require_platform_admin(db=db, user_id=user_id)
    if not transactional_email_allowed(
        env=settings.ENV,
        is_staging_deployment=_is_staging_deployment(),
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    try:
        email_id = send_staging_test_email(
            api_key=settings.RESEND_API_KEY,
            template=template,
            reply_to=(settings.TRANSACTIONAL_REPLY_TO or "").strip() or None,
        )
    except EmailNotConfigured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RESEND_API_KEY is not set on this server.",
        )
    except EmailSendError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc)[:400] or "Resend send failed",
        )
    return PlatformEmailTestOut(ok=True, id=email_id, to=TEST_TO, template=template)


@app.get("/api/platform/families", response_model=list[PlatformFamilySummaryOut])
def platform_list_families(
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_platform_admin(db=db, user_id=user_id)
    rows = db.execute(select(Family).order_by(Family.id.asc())).scalars().all()
    return [PlatformFamilySummaryOut(id=int(f.id), name=str(f.name)) for f in rows]


@app.get("/api/platform/users", response_model=list[PlatformAdminUserOut])
def platform_list_users(
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_platform_admin(db=db, user_id=user_id)
    users = db.execute(select(User).order_by(User.id.asc())).scalars().all()
    user_ids = [int(u.id) for u in users]
    memberships_by_id = _platform_memberships_by_user_ids(db=db, user_ids=user_ids)
    # Skip transaction/account aggregates on the list — they scan every family's
    # transactions and make this endpoint feel hung on staging. User detail still
    # includes them.
    return [
        _platform_user_row_out(
            u=u,
            memberships=memberships_by_id.get(int(u.id), []),
        )
        for u in users
    ]


@app.get("/api/platform/users/{target_user_id}", response_model=PlatformAdminUserDetailOut)
def platform_get_user(
    target_user_id: int,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_platform_admin(db=db, user_id=user_id)
    u = db.execute(select(User).where(User.id == target_user_id)).scalar_one_or_none()
    if u is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    mems = _platform_memberships_for_user(db=db, user_id=int(u.id))
    engagement = _platform_engagement_by_user_id(db=db, user_ids=[int(u.id)]).get(int(u.id))
    base = _platform_user_row_out(u=u, memberships=mems, engagement=engagement)
    paid_families = _paid_stripe_families_for_user(db, int(u.id))
    return PlatformAdminUserDetailOut(
        **base.model_dump(),
        recent_audit=_audit_entries_for_user(db=db, user_id=int(u.id)),
        paid_subscription_warning=bool(paid_families),
        paid_families=paid_families,
    )


@app.patch("/api/platform/users/{target_user_id}/complimentary-access", response_model=PlatformComplimentaryAccessOut)
def platform_set_complimentary_access(
    target_user_id: int,
    payload: PlatformComplimentaryAccessIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """Grant or revoke internal complimentary access. Never creates or cancels Stripe subscriptions."""
    from .billing_entitlement import complimentary_access_is_active

    actor_id = get_current_user_id(access_token)
    require_platform_admin(db=db, user_id=actor_id)
    u = db.execute(select(User).where(User.id == target_user_id)).scalar_one_or_none()
    if u is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    enabled = bool(payload.complimentary_access)
    expires_at = _parse_complimentary_expiration(payload.complimentary_access_expires_at) if enabled else None
    prev_on = bool(getattr(u, "complimentary_access", False))
    u.complimentary_access = enabled
    u.complimentary_access_expires_at = expires_at
    db.add(u)
    paid_families = _paid_stripe_families_for_user(db, int(u.id))
    detail = "revoked"
    if enabled:
        detail = "indefinite" if expires_at is None else f"expires {expires_at.date().isoformat()}"
        if paid_families:
            names = ", ".join(f"{p.family_name} ({p.stripe_status})" for p in paid_families)
            detail += f"; paid Stripe still active: {names}"
    _platform_audit_log(
        db=db,
        actor_user_id=actor_id,
        target_user_id=int(u.id),
        action="complimentary_access_changed",
        detail=f"{'on' if prev_on else 'off'} → {'on' if enabled else 'off'} ({detail})",
    )
    db.commit()
    db.refresh(u)
    return PlatformComplimentaryAccessOut(
        complimentary_access=bool(u.complimentary_access),
        complimentary_access_active=complimentary_access_is_active(u),
        complimentary_access_expires_at=u.complimentary_access_expires_at,
        paid_subscription_warning=bool(paid_families),
        paid_families=paid_families,
    )


@app.patch("/api/platform/users/{target_user_id}", response_model=PlatformAdminUserOut)
def platform_patch_user(
    target_user_id: int,
    payload: PlatformUserPlatformRoleIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    actor_id = get_current_user_id(access_token)
    require_platform_admin(db=db, user_id=actor_id)
    u = db.execute(select(User).where(User.id == target_user_id)).scalar_one_or_none()
    if u is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    new_role = payload.platform_role
    if new_role == "admin" and not is_platform_super_admin(db=db, user_id=actor_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only platform admins can grant admin access",
        )

    prev = effective_platform_role(user=u)
    if prev == "admin" and new_role != "admin":
        if int(u.id) == int(actor_id):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot remove your own admin access")
        require_platform_super_admin(db=db, user_id=actor_id)

    u.platform_role = new_role
    _platform_audit_log(
        db=db,
        actor_user_id=actor_id,
        target_user_id=int(u.id),
        action="platform_role_changed",
        detail=f"{prev} → {new_role}",
    )
    db.commit()
    db.refresh(u)
    engagement = _platform_engagement_by_user_id(db=db, user_ids=[int(u.id)]).get(int(u.id))
    return _platform_user_row_out(
        u=u,
        memberships=_platform_memberships_for_user(db=db, user_id=int(u.id)),
        engagement=engagement,
    )


@app.patch(
    "/api/platform/families/{family_id}/members/{member_user_id}/family-role",
    response_model=FamilyMemberOut,
)
def platform_set_family_member_role(
    family_id: int,
    member_user_id: int,
    payload: PlatformFamilyMembershipRoleIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    actor_id = get_current_user_id(access_token)
    require_platform_admin(db=db, user_id=actor_id)
    fam = db.execute(select(Family).where(Family.id == family_id)).scalar_one_or_none()
    if fam is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Family not found")
    target = db.execute(select(User).where(User.id == member_user_id)).scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    before = db.execute(
        select(FamilyMember).where(FamilyMember.family_id == family_id, FamilyMember.user_id == member_user_id)
    ).scalar_one_or_none()
    prev_label = (
        _family_role_label(
            is_family_owner=bool(getattr(before, "is_family_owner", False)),
            access_mode=str(getattr(before, "access_mode", None) or "edit"),
        )
        if before is not None
        else "—"
    )

    m = _apply_family_membership_update(
        db=db,
        family_id=family_id,
        member_user_id=member_user_id,
        payload=_family_role_to_member_update(payload.family_role),
    )
    new_label = _family_role_label(
        is_family_owner=bool(getattr(m, "is_family_owner", False)),
        access_mode=str(getattr(m, "access_mode", None) or "edit"),
    )
    _platform_audit_log(
        db=db,
        actor_user_id=actor_id,
        target_user_id=int(member_user_id),
        action="family_role_changed",
        detail=f'{fam.name} (#{family_id}): {prev_label} → {new_label}',
    )
    db.commit()
    return _family_member_row_to_out(db=db, row=m)


@app.post("/api/platform/users/invite", response_model=FamilyMemberOut, status_code=status.HTTP_201_CREATED)
def platform_invite_user_to_family(
    payload: PlatformUserInviteIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    actor_id = get_current_user_id(access_token)
    require_platform_admin(db=db, user_id=actor_id)
    fam = db.execute(select(Family).where(Family.id == payload.family_id)).scalar_one_or_none()
    if fam is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Family not found")

    access_mode = "view" if payload.family_role == "view" else "edit"
    m = _add_family_member_for_email(db=db, family_id=int(payload.family_id), email=str(payload.email), access_mode=access_mode)
    if payload.family_role == "owner":
        m = _apply_family_membership_update(
            db=db,
            family_id=int(payload.family_id),
            member_user_id=int(m.user_id),
            payload=_family_role_to_member_update("owner"),
        )

    _platform_audit_log(
        db=db,
        actor_user_id=actor_id,
        target_user_id=int(m.user_id),
        action="user_invited_to_family",
        detail=f'{payload.email} → {fam.name} (#{payload.family_id}) as {_family_role_label(is_family_owner=bool(m.is_family_owner), access_mode=str(m.access_mode))}',
    )
    db.commit()
    return _family_member_row_to_out(db=db, row=m)


@app.post("/api/platform/users/{target_user_id}/password")
def platform_set_user_password(
    target_user_id: int,
    payload: PlatformPasswordIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    actor_id = get_current_user_id(access_token)
    require_platform_admin(db=db, user_id=actor_id)
    u = db.execute(select(User).where(User.id == target_user_id)).scalar_one_or_none()
    if u is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    u.password_hash = hash_password(payload.new_password)
    _invalidate_user_sessions(u)
    _platform_audit_log(
        db=db,
        actor_user_id=actor_id,
        target_user_id=int(u.id),
        action="password_reset",
        detail=f"Password reset by platform admin for {u.email}",
    )
    db.commit()
    return {"ok": True}


@app.delete("/api/platform/users/{target_user_id}")
def platform_delete_user(
    target_user_id: int,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    actor_id = get_current_user_id(access_token)
    require_platform_admin(db=db, user_id=actor_id)
    if int(target_user_id) == int(actor_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot delete your own account")

    target = db.execute(select(User).where(User.id == target_user_id)).scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if effective_platform_role(user=target) == "admin":
        require_platform_super_admin(db=db, user_id=actor_id)
        if int(target.id) == int(actor_id):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot delete your own account")

    deleted_email = str(target.email)
    _platform_audit_log(
        db=db,
        actor_user_id=actor_id,
        target_user_id=int(target.id),
        action="user_deleted",
        detail=f"Deleted user {deleted_email}",
    )
    db.commit()
    out = _platform_purge_user(db=db, target_user_id=int(target_user_id))
    return out.model_dump()


def _platform_purge_user(*, db, target_user_id: int) -> PlatformUserPurgeOut:
    """Hard-delete a user and dependent rows (platform-admin only)."""
    target = db.execute(select(User).where(User.id == target_user_id)).scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    # Delete rows that reference this user, then delete the user.
    # (No cascade is configured on most FKs; handle explicitly.)
    deleted_memberships = int(db.execute(delete(FamilyMember).where(FamilyMember.user_id == target_user_id)).rowcount or 0)
    deleted_invites = int(
        db.execute(delete(FamilyInvite).where(FamilyInvite.invited_by_user_id == target_user_id)).rowcount or 0
    )

    exp_ids = (
        db.execute(select(ExpectedTransaction.id).where(ExpectedTransaction.created_by_user_id == target_user_id))
        .scalars()
        .all()
    )
    deleted_overrides = 0
    deleted_expected = 0
    if exp_ids:
        deleted_overrides = int(
            db.execute(
                delete(ExpectedTransactionOverride).where(ExpectedTransactionOverride.expected_transaction_id.in_(list(exp_ids)))
            ).rowcount
            or 0
        )
        deleted_expected = int(
            db.execute(delete(ExpectedTransaction).where(ExpectedTransaction.id.in_(list(exp_ids)))).rowcount or 0
        )

    deleted_email = str(target.email)
    db.execute(delete(User).where(User.id == target_user_id))
    db.commit()
    return PlatformUserPurgeOut(
        ok=True,
        deleted_user_id=int(target_user_id),
        deleted_email=deleted_email,
        deleted_memberships=deleted_memberships,
        deleted_invites=deleted_invites,
        deleted_expected_transactions=deleted_expected,
        deleted_expected_overrides=deleted_overrides,
    )


@app.delete("/api/platform/users/purge", response_model=PlatformUserPurgeOut)
def platform_purge_user_by_email(
    email: Annotated[str, Query(description="Email to purge (case-insensitive).")],
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_platform_admin(db=db, user_id=user_id)

    key = str(email or "").strip().lower()
    if not key or "@" not in key:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Valid email is required")

    target = db.execute(select(User).where(func.lower(User.email) == key)).scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if int(target.id) == int(user_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot delete your own account")
    # Prevent removing the operator/admin allowlisted accounts (avoid locking out admin access).
    if effective_platform_role(user=target) == "admin":
        require_platform_super_admin(db=db, user_id=user_id)

    deleted_email = str(target.email)
    _platform_audit_log(
        db=db,
        actor_user_id=user_id,
        target_user_id=int(target.id),
        action="user_deleted",
        detail=f"Deleted user {deleted_email}",
    )
    db.commit()
    return _platform_purge_user(db=db, target_user_id=int(target.id))


@app.post(
    "/api/platform/families/{family_id}/members",
    response_model=FamilyMemberOut,
    status_code=status.HTTP_201_CREATED,
)
def platform_add_family_member(
    family_id: int,
    payload: FamilyMemberAddIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_platform_admin(db=db, user_id=user_id)
    fam = db.execute(select(Family).where(Family.id == family_id)).scalar_one_or_none()
    if fam is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Family not found")
    m = _add_family_member_for_email(db=db, family_id=family_id, email=str(payload.email), access_mode=payload.access_mode)
    return _family_member_row_to_out(db=db, row=m)


@app.patch("/api/platform/families/{family_id}/members/{member_user_id}", response_model=FamilyMemberOut)
def platform_patch_family_member(
    family_id: int,
    member_user_id: int,
    payload: FamilyMemberUpdateIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_platform_admin(db=db, user_id=user_id)
    fam = db.execute(select(Family).where(Family.id == family_id)).scalar_one_or_none()
    if fam is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Family not found")
    before = db.execute(
        select(FamilyMember).where(FamilyMember.family_id == family_id, FamilyMember.user_id == member_user_id)
    ).scalar_one_or_none()
    prev_label = (
        _family_role_label(
            is_family_owner=bool(getattr(before, "is_family_owner", False)),
            access_mode=str(getattr(before, "access_mode", None) or "edit"),
        )
        if before is not None
        else "—"
    )
    m = _apply_family_membership_update(db=db, family_id=family_id, member_user_id=member_user_id, payload=payload)
    fam = db.execute(select(Family).where(Family.id == family_id)).scalar_one_or_none()
    fam_name = str(fam.name) if fam else f"#{family_id}"
    new_label = _family_role_label(
        is_family_owner=bool(getattr(m, "is_family_owner", False)),
        access_mode=str(getattr(m, "access_mode", None) or "edit"),
    )
    parts = []
    if payload.access_mode is not None:
        parts.append(f"access_mode={payload.access_mode}")
    if payload.is_family_owner is not None:
        parts.append(f"is_family_owner={payload.is_family_owner}")
    if payload.role is not None:
        parts.append(f"role={payload.role}")
    detail = f"{fam_name} (#{family_id}): {prev_label} → {new_label}"
    if parts:
        detail += f" ({', '.join(parts)})"
    _platform_audit_log(
        db=db,
        actor_user_id=user_id,
        target_user_id=int(member_user_id),
        action="family_role_changed",
        detail=detail,
    )
    db.commit()
    return _family_member_row_to_out(db=db, row=m)


def _category_out_from_model(*, cat: Category, group_name: Optional[str] = None) -> CategoryOut:
    return CategoryOut(
        id=cat.id,
        name=cat.name,
        sort_order=int(cat.sort_order or 0),
        group_id=cat.group_id,
        group_name=group_name,
        fg_color=cat.fg_color,
        bg_color=cat.bg_color,
        archived=bool(getattr(cat, "archived", False)),
    )


def _default_category_group_id(*, db, family_id: int) -> int:
    g = (
        db.execute(
            select(CategoryGroup)
            .where(CategoryGroup.family_id == family_id)
            .order_by(CategoryGroup.sort_order.asc(), CategoryGroup.id.asc())
            .limit(1)
        )
        .scalar_one_or_none()
    )
    if g is None:
        g = CategoryGroup(family_id=family_id, name="Categories", sort_order=0)
        db.add(g)
        db.flush()
    return int(g.id)


def get_categories_tree(*, db, family_id: int, include_archived: bool = False) -> CategoriesTreeOut:
    groups = (
        db.execute(
            select(CategoryGroup)
            .where(CategoryGroup.family_id == family_id)
            .order_by(CategoryGroup.sort_order.asc(), CategoryGroup.id.asc())
        )
        .scalars()
        .all()
    )
    cat_query = select(Category).where(Category.family_id == family_id)
    if not include_archived:
        cat_query = cat_query.where(Category.archived.is_(False))
    cats = (
        db.execute(
            cat_query.order_by(Category.sort_order.asc(), Category.name.asc(), Category.id.asc())
        )
        .scalars()
        .all()
    )
    by_gid: dict[int, list[Category]] = defaultdict(list)
    orphans: list[Category] = []
    for c in cats:
        if c.group_id is None:
            orphans.append(c)
        else:
            by_gid[int(c.group_id)].append(c)
    out_groups: list[CategoryGroupTreeOut] = []
    for g in groups:
        bucket = by_gid.get(int(g.id), [])
        bucket.sort(key=lambda x: (int(x.sort_order or 0), str(x.name or ""), int(x.id)))
        out_groups.append(
            CategoryGroupTreeOut(
                id=int(g.id),
                name=str(g.name),
                sort_order=int(g.sort_order or 0),
                categories=[_category_out_from_model(cat=c, group_name=str(g.name)) for c in bucket],
            )
        )
    if orphans:
        orphans.sort(key=lambda x: (int(x.sort_order or 0), str(x.name or ""), int(x.id)))
        if out_groups:
            g0 = out_groups[0]
            extra = [_category_out_from_model(cat=c, group_name=g0.name) for c in orphans]
            out_groups[0] = CategoryGroupTreeOut(
                id=int(g0.id),
                name=str(g0.name),
                sort_order=int(g0.sort_order or 0),
                categories=[*g0.categories, *extra],
            )
    return CategoriesTreeOut(groups=out_groups)


def apply_category_tree_layout(*, db, family_id: int, payload: CategoryTreeLayoutIn) -> CategoriesTreeOut:
    all_cat_ids: list[int] = []
    for g in payload.groups:
        all_cat_ids.extend(int(x) for x in g.category_ids)
    if len(all_cat_ids) != len(set(all_cat_ids)):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Duplicate category ids in layout payload")

    cats_by_id: dict[int, Category] = {}
    if all_cat_ids:
        rows = db.execute(select(Category).where(Category.family_id == family_id, Category.id.in_(all_cat_ids))).scalars().all()
        if len(rows) != len(set(all_cat_ids)):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="One or more category ids are invalid for this family")
        cats_by_id = {int(c.id): c for c in rows}

    resolved: list[tuple[CategoryGroup, list[int]]] = []
    for gi, g in enumerate(payload.groups):
        name = g.name.strip()
        if not name:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Group name is required")
        if _is_forbidden_group_name(name):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='Group name cannot be "New group"')
        if g.id is None:
            grp = CategoryGroup(family_id=family_id, name=name, sort_order=gi)
            db.add(grp)
            db.flush()
        else:
            grp = db.execute(
                select(CategoryGroup).where(CategoryGroup.id == int(g.id), CategoryGroup.family_id == family_id)
            ).scalar_one_or_none()
            if grp is None:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown group id {g.id}")
            grp.name = name
            grp.sort_order = gi
        resolved.append((grp, [int(x) for x in g.category_ids]))

    for grp, ids in resolved:
        for j, cid in enumerate(ids):
            cat = cats_by_id.get(cid)
            if cat is None:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Missing category id {cid}")
            cat.group_id = int(grp.id)
            cat.sort_order = j

    db.commit()
    return get_categories_tree(db=db, family_id=family_id)


def _backfill_category_groups_for_existing_families() -> None:
    with SessionLocal() as db:
        family_ids = [int(fam_id) for fam_id in db.execute(select(Family.id)).scalars().all()]
        for fam_id in family_ids:
            ngrp = int(
                db.execute(select(func.count()).select_from(CategoryGroup).where(CategoryGroup.family_id == fam_id)).scalar_one() or 0
            )
            if ngrp == 0:
                g = CategoryGroup(family_id=fam_id, name="Categories", sort_order=0)
                db.add(g)
                db.flush()
                cats = list(db.execute(select(Category).where(Category.family_id == fam_id)).scalars().all())
                cats.sort(key=lambda c: (int(c.sort_order or 0), str(c.name or ""), int(c.id)))
                for idx, c in enumerate(cats):
                    c.group_id = int(g.id)
                    c.sort_order = idx
            else:
                g0 = (
                    db.execute(
                        select(CategoryGroup)
                        .where(CategoryGroup.family_id == fam_id)
                        .order_by(CategoryGroup.sort_order.asc(), CategoryGroup.id.asc())
                        .limit(1)
                    ).scalar_one()
                )
                orphans = list(
                    db.execute(select(Category).where(Category.family_id == fam_id, Category.group_id.is_(None))).scalars().all()
                )
                if orphans:
                    max_sort = int(
                        db.execute(
                            select(func.coalesce(func.max(Category.sort_order), 0)).where(
                                Category.family_id == fam_id, Category.group_id == int(g0.id)
                            )
                        ).scalar_one()
                        or 0
                    )
                    orphans.sort(key=lambda c: (int(c.sort_order or 0), str(c.name or ""), int(c.id)))
                    for i, c in enumerate(orphans):
                        c.group_id = int(g0.id)
                        c.sort_order = max_sort + 1 + i
        db.commit()


def apply_default_category_seed(*, db, family_id: int, force: bool) -> CategoriesTreeOut:
    """Add the starter list only when this family has no category groups yet.

    ``force`` is still accepted so an older page does not fail validation.
    It does not rename, delete, or reorganize categories that already exist.
    """
    del force
    existing = int(
        db.execute(select(func.count()).select_from(CategoryGroup).where(CategoryGroup.family_id == family_id)).scalar_one() or 0
    )
    if existing > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Category groups already exist for this family. Existing categories were not changed.",
        )

    blueprint = _default_category_blueprint_rows()
    order_names: list[str] = []
    for gname, _, _ in blueprint:
        if gname not in order_names:
            order_names.append(gname)

    name_to_group: dict[str, CategoryGroup] = {}
    for i, gname in enumerate(order_names):
        grp = CategoryGroup(family_id=family_id, name=gname, sort_order=i)
        db.add(grp)
        db.flush()
        name_to_group[gname] = grp

    per_group_ids: dict[int, list[int]] = defaultdict(list)

    def _find_category_by_name(name: str) -> Optional[Category]:
        nm = name.strip().lower()
        rows = db.execute(select(Category).where(Category.family_id == family_id)).scalars().all()
        for c in rows:
            if str(c.name).strip().lower() == nm:
                return c
        return None

    for gname, cname, map_from in blueprint:
        grp = name_to_group[gname]
        cname_clean = cname.strip()
        map_key = (map_from or "").strip()

        cat: Optional[Category] = None
        if map_key:
            old = _find_category_by_name(map_key)
            if old is None:
                cat = Category(family_id=family_id, name=cname_clean, group_id=int(grp.id), sort_order=10_000)
                db.add(cat)
                db.flush()
            else:
                old.name = cname_clean
                old.group_id = int(grp.id)
                cat = old
        else:
            existing_row = db.execute(
                select(Category).where(
                    Category.family_id == family_id,
                    Category.group_id == int(grp.id),
                    Category.name == cname_clean,
                )
            ).scalar_one_or_none()
            if existing_row is None:
                cat = Category(family_id=family_id, name=cname_clean, group_id=int(grp.id), sort_order=10_000)
                db.add(cat)
                db.flush()
            else:
                cat = existing_row
                cat.group_id = int(grp.id)

        if cat is not None:
            per_group_ids[int(grp.id)].append(int(cat.id))

    for gid, ids in per_group_ids.items():
        for j, cid in enumerate(ids):
            c = db.execute(select(Category).where(Category.id == cid, Category.family_id == family_id)).scalar_one_or_none()
            if c is None:
                continue
            c.sort_order = j

    db.commit()
    return get_categories_tree(db=db, family_id=family_id)


@app.get("/api/families/{family_id}/categories", response_model=list[CategoryOut])
def list_categories(
    family_id: int,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)
    tree = get_categories_tree(db=db, family_id=family_id)
    flat: list[CategoryOut] = []
    for g in tree.groups:
        for c in g.categories:
            flat.append(c)
    return flat


@app.post("/api/families/{family_id}/categories", response_model=CategoryOut)
def create_category(
    family_id: int,
    payload: CategoryIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)

    gid = int(payload.group_id) if payload.group_id is not None else _default_category_group_id(db=db, family_id=family_id)
    grp = db.execute(select(CategoryGroup).where(CategoryGroup.id == gid, CategoryGroup.family_id == family_id)).scalar_one_or_none()
    if grp is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid group_id")

    name = payload.name.strip()
    existing = db.execute(
        select(Category).where(
            Category.family_id == family_id,
            Category.group_id == gid,
            func.lower(Category.name) == name.lower(),
        )
    ).scalar_one_or_none()
    if existing is not None and not bool(getattr(existing, "archived", False)):
        return _category_out_from_model(cat=existing, group_name=str(grp.name))

    max_sort = db.execute(
        select(func.coalesce(func.max(Category.sort_order), 0)).where(Category.family_id == family_id, Category.group_id == gid)
    ).scalar_one()
    category = Category(family_id=family_id, name=name, group_id=gid, sort_order=int(max_sort) + 1)
    db.add(category)
    db.commit()
    db.refresh(category)
    return _category_out_from_model(cat=category, group_name=str(grp.name))


@app.put("/api/families/{family_id}/categories/tree", response_model=CategoriesTreeOut)
def put_categories_tree(
    family_id: int,
    payload: CategoryTreeLayoutIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    # Registered before /categories/{category_id} so "tree" is not parsed as an id.
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)
    return apply_category_tree_layout(db=db, family_id=family_id, payload=payload)


@app.put("/api/families/{family_id}/categories/{category_id}", response_model=CategoryOut)
def update_category(
    family_id: int,
    category_id: int,
    payload: CategoryUpdateIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)

    cat = db.execute(select(Category).where(Category.id == category_id, Category.family_id == family_id)).scalar_one_or_none()
    if cat is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Category not found")

    if payload.name is not None:
        cat.name = payload.name.strip()

    if payload.fg_color is not None:
        v = payload.fg_color.strip()
        cat.fg_color = v if v else None
    if payload.bg_color is not None:
        v = payload.bg_color.strip()
        cat.bg_color = v if v else None

    if payload.sort_order is not None:
        cat.sort_order = int(payload.sort_order)

    if payload.group_id is not None:
        gid = int(payload.group_id)
        grp = db.execute(select(CategoryGroup).where(CategoryGroup.id == gid, CategoryGroup.family_id == family_id)).scalar_one_or_none()
        if grp is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid group_id")
        cat.group_id = gid

    if payload.archived is not None:
        cat.archived = bool(payload.archived)

    db.commit()
    db.refresh(cat)
    gname: Optional[str] = None
    if cat.group_id is not None:
        gg = db.execute(select(CategoryGroup).where(CategoryGroup.id == int(cat.group_id))).scalar_one_or_none()
        gname = str(gg.name) if gg is not None else None
    return _category_out_from_model(cat=cat, group_name=gname)


@app.get("/api/families/{family_id}/categories/usage-summary", response_model=CategoryUsageSummaryOut)
def category_usage_summary(
    family_id: int,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)

    by_id: dict[str, int] = defaultdict(int)
    for cid, n in db.execute(
        select(Transaction.category_id, func.count(Transaction.id))
        .where(Transaction.family_id == family_id, Transaction.category_id.is_not(None))
        .group_by(Transaction.category_id)
    ).all():
        if cid is not None:
            by_id[str(int(cid))] += int(n or 0)
    for cid, n in db.execute(
        select(ExpectedTransaction.category_id, func.count(ExpectedTransaction.id))
        .where(ExpectedTransaction.family_id == family_id, ExpectedTransaction.category_id.is_not(None))
        .group_by(ExpectedTransaction.category_id)
    ).all():
        if cid is not None:
            by_id[str(int(cid))] += int(n or 0)
    for cid, n in db.execute(
        select(ExpectedTransactionOverride.category_id, func.count(ExpectedTransactionOverride.id))
        .join(ExpectedTransaction, ExpectedTransaction.id == ExpectedTransactionOverride.expected_transaction_id)
        .where(ExpectedTransaction.family_id == family_id, ExpectedTransactionOverride.category_id.is_not(None))
        .group_by(ExpectedTransactionOverride.category_id)
    ).all():
        if cid is not None:
            by_id[str(int(cid))] += int(n or 0)

    uncat_tx = int(
        db.execute(
            select(func.count(Transaction.id)).where(Transaction.family_id == family_id, Transaction.category_id.is_(None))
        ).scalar_one()
        or 0
    )
    uncat_exp = int(
        db.execute(
            select(func.count(ExpectedTransaction.id)).where(
                ExpectedTransaction.family_id == family_id, ExpectedTransaction.category_id.is_(None)
            )
        ).scalar_one()
        or 0
    )

    return CategoryUsageSummaryOut(
        by_category_id=dict(by_id),
        uncategorized_transactions=uncat_tx,
        uncategorized_expected=uncat_exp,
    )


@app.delete("/api/families/{family_id}/categories/{category_id}")
def delete_category(
    family_id: int,
    category_id: int,
    reassign_to: Optional[int] = Query(None, description="When the category is in use, move all references to this category id, then delete."),
    uncategorize_refs: bool = Query(
        False,
        description="When references exist, clear category_id on those rows (uncategorize), then delete the category.",
    ),
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """Hard-delete a category when unused, or after reassigning references.

    If any transaction / expected row / override still references this category,
    pass ``reassign_to`` with another category id in the same family, **or**
    pass ``uncategorize_refs=true`` to drop the category from those rows.
    Omitting both when references exist returns HTTP 400 with structured detail.

    Favorite transactions are templates, not forecast entries, so they do not
    count as references and do not block deletion. Their category is cleared.
    """
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)

    cat = db.execute(select(Category).where(Category.id == category_id, Category.family_id == family_id)).scalar_one_or_none()
    if cat is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Category not found")

    has_tx = db.execute(
        select(func.count(Transaction.id))
        .where(Transaction.family_id == family_id, Transaction.category_id == category_id)
    ).scalar_one() or 0
    has_exp = db.execute(
        select(func.count(ExpectedTransaction.id))
        .where(ExpectedTransaction.family_id == family_id, ExpectedTransaction.category_id == category_id)
    ).scalar_one() or 0
    has_ovr = db.execute(
        select(func.count(ExpectedTransactionOverride.id))
        .select_from(ExpectedTransactionOverride)
        .join(ExpectedTransaction, ExpectedTransaction.id == ExpectedTransactionOverride.expected_transaction_id)
        .where(ExpectedTransaction.family_id == family_id, ExpectedTransactionOverride.category_id == category_id)
    ).scalar_one() or 0

    total_refs = int(has_tx) + int(has_exp) + int(has_ovr)
    if total_refs > 0:
        if uncategorize_refs and reassign_to is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Choose either uncategorize_refs or reassign_to, not both.",
            )
        if uncategorize_refs:
            db.execute(
                update(Transaction)
                .where(Transaction.family_id == family_id, Transaction.category_id == category_id)
                .values(category_id=None)
            )
            db.execute(
                update(ExpectedTransaction)
                .where(ExpectedTransaction.family_id == family_id, ExpectedTransaction.category_id == category_id)
                .values(category_id=None)
            )
            db.execute(
                update(ExpectedTransactionOverride)
                .where(
                    ExpectedTransactionOverride.category_id == category_id,
                    ExpectedTransactionOverride.expected_transaction_id.in_(
                        select(ExpectedTransaction.id).where(ExpectedTransaction.family_id == family_id)
                    ),
                )
                .values(category_id=None)
            )
        elif reassign_to is not None:
            rid = int(reassign_to)
            if rid == int(category_id):
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Replacement category must be different from the one being deleted")
            rep = db.execute(
                select(Category).where(Category.id == rid, Category.family_id == family_id, Category.archived.is_(False))
            ).scalar_one_or_none()
            if rep is None:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Replacement category not found or is archived")

            db.execute(
                update(Transaction)
                .where(Transaction.family_id == family_id, Transaction.category_id == category_id)
                .values(category_id=rid)
            )
            db.execute(
                update(ExpectedTransaction)
                .where(ExpectedTransaction.family_id == family_id, ExpectedTransaction.category_id == category_id)
                .values(category_id=rid)
            )
            db.execute(
                update(ExpectedTransactionOverride)
                .where(
                    ExpectedTransactionOverride.category_id == category_id,
                    ExpectedTransactionOverride.expected_transaction_id.in_(
                        select(ExpectedTransaction.id).where(ExpectedTransaction.family_id == family_id)
                    ),
                )
                .values(category_id=rid)
            )
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "category_in_use",
                    "message": (
                        f"This category is used by {total_refs} "
                        f"{'entry' if total_refs == 1 else 'entries'} (transactions, scheduled items, or overrides). "
                        "Choose a replacement category before deleting."
                    ),
                    "transaction_count": int(has_tx),
                    "expected_count": int(has_exp),
                    "override_count": int(has_ovr),
                    "total": total_refs,
                },
            )

    db.execute(
        update(FavoriteTransaction)
        .where(FavoriteTransaction.family_id == family_id, FavoriteTransaction.category_id == category_id)
        .values(category_id=None)
    )
    db.execute(delete(Category).where(Category.id == category_id, Category.family_id == family_id))
    db.commit()
    return {"ok": True, "archived": False}


@app.post("/api/families/{family_id}/categories/reorder", response_model=list[CategoryOut])
def reorder_categories(
    family_id: int,
    payload: CategoryReorderIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)

    # Ensure all provided IDs belong to this family.
    ids = [int(x) for x in payload.ordered_ids]
    if len(ids) != len(set(ids)):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Duplicate category ids in payload")

    rows = db.execute(select(Category).where(Category.family_id == family_id, Category.id.in_(ids))).scalars().all()
    cats_by_id = {c.id: c for c in rows}
    if len(cats_by_id) != len(ids):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="One or more category ids are invalid for this family")

    for idx, cid in enumerate(ids):
        cats_by_id[cid].sort_order = idx

    db.commit()
    return list_categories(family_id=family_id, access_token=access_token, db=db)


@app.get("/api/families/{family_id}/categories/tree", response_model=CategoriesTreeOut)
def get_categories_tree_endpoint(
    family_id: int,
    include_archived: bool = False,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)
    return get_categories_tree(db=db, family_id=family_id, include_archived=include_archived)


@app.post("/api/families/{family_id}/category-groups", response_model=CategoryGroupOut)
def create_category_group(
    family_id: int,
    payload: CategoryGroupIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)
    max_sort = db.execute(
        select(func.coalesce(func.max(CategoryGroup.sort_order), 0)).where(CategoryGroup.family_id == family_id)
    ).scalar_one()
    nm = payload.name.strip()
    if not nm:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Group name is required")
    if _is_forbidden_group_name(nm):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='Group name cannot be "New group"')
    grp = CategoryGroup(family_id=family_id, name=nm, sort_order=int(max_sort) + 1)
    db.add(grp)
    db.commit()
    db.refresh(grp)
    return CategoryGroupOut(id=int(grp.id), name=str(grp.name), sort_order=int(grp.sort_order or 0))


@app.delete("/api/families/{family_id}/category-groups/{group_id}")
def delete_category_group(
    family_id: int,
    group_id: int,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)

    grp = db.execute(select(CategoryGroup).where(CategoryGroup.id == group_id, CategoryGroup.family_id == family_id)).scalar_one_or_none()
    if grp is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found")

    # Find another group to move categories into.
    target = (
        db.execute(
            select(CategoryGroup)
            .where(CategoryGroup.family_id == family_id, CategoryGroup.id != group_id)
            .order_by(CategoryGroup.sort_order.asc(), CategoryGroup.id.asc())
            .limit(1)
        ).scalar_one_or_none()
    )
    if target is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cannot delete the last remaining group")

    # Move categories to target group (append after existing).
    max_sort = int(
        db.execute(
            select(func.coalesce(func.max(Category.sort_order), 0)).where(
                Category.family_id == family_id, Category.group_id == int(target.id)
            )
        ).scalar_one()
        or 0
    )
    moving = list(
        db.execute(select(Category).where(Category.family_id == family_id, Category.group_id == group_id).order_by(Category.sort_order.asc(), Category.id.asc()))
        .scalars()
        .all()
    )
    for i, c in enumerate(moving):
        c.group_id = int(target.id)
        c.sort_order = max_sort + 1 + i

    db.execute(delete(CategoryGroup).where(CategoryGroup.id == group_id, CategoryGroup.family_id == family_id))
    db.commit()
    return {"ok": True}


@app.post("/api/families/{family_id}/categories/seed-defaults", response_model=CategoriesTreeOut)
def seed_default_categories(
    family_id: int,
    force: bool = False,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)
    return apply_default_category_seed(db=db, family_id=family_id, force=bool(force))


@app.get("/api/families/{family_id}/reconciled-days", response_model=ReconciledDaysOut)
def list_reconciled_days(
    family_id: int,
    month: str,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)

    start, end = _month_range(month)
    rows = (
        db.execute(
            select(ReconciledDay)
            .where(
                ReconciledDay.family_id == family_id,
                ReconciledDay.date >= start,
                ReconciledDay.date < end,
                ReconciledDay.reconciled == True,  # noqa: E712
            )
            .order_by(ReconciledDay.date.asc())
        )
        .scalars()
        .all()
    )
    return ReconciledDaysOut(month=month, dates=[r.date for r in rows])


def _set_reconciled_day(db, *, family_id: int, day: date, reconciled: bool) -> None:
    """Upsert the reconciled flag for one date without committing; the caller owns the commit."""
    existing = db.execute(
        select(ReconciledDay).where(ReconciledDay.family_id == family_id, ReconciledDay.date == day)
    ).scalar_one_or_none()
    if existing is None:
        db.add(ReconciledDay(family_id=family_id, date=day, reconciled=reconciled))
    else:
        existing.reconciled = reconciled


@app.post("/api/families/{family_id}/reconciled-days", response_model=ReconciledDaysOut)
def upsert_reconciled_day(
    family_id: int,
    payload: ReconciledDayUpsertIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)

    _set_reconciled_day(db, family_id=family_id, day=payload.date, reconciled=bool(payload.reconciled))
    db.commit()

    month = f"{payload.date.year:04d}-{payload.date.month:02d}"
    return list_reconciled_days(family_id=family_id, month=month, access_token=access_token, db=db)


def _verified_balance_item_out(row: VerifiedBalance) -> VerifiedBalanceItemOut:
    projected = row.projected_amount
    diff = None
    if projected is not None:
        diff = row.amount - projected
    return VerifiedBalanceItemOut(
        date=row.date,
        amount=row.amount,
        projected_amount=projected,
        unexplained_difference=diff,
    )


@app.get("/api/families/{family_id}/verified-balances", response_model=VerifiedBalancesOut)
def list_verified_balances(
    family_id: int,
    month: str,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)

    start, end = _month_range(month)
    rows = (
        db.execute(
            select(VerifiedBalance)
            .where(
                VerifiedBalance.family_id == family_id,
                VerifiedBalance.date >= start,
                VerifiedBalance.date < end,
            )
            .order_by(VerifiedBalance.date.asc())
        )
        .scalars()
        .all()
    )
    return VerifiedBalancesOut(month=month, items=[_verified_balance_item_out(r) for r in rows])


@app.get("/api/families/{family_id}/verified-balances/preview", response_model=VerifiedBalancePreviewOut)
def preview_verified_balance(
    family_id: int,
    date: Annotated[date, Query(alias="date")],
    amount: Annotated[Decimal, Query()],
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)

    balance_start = _family_balance_start_date(db, family_id)
    if balance_start is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Add an account first")
    if date < balance_start:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Date is before your account starting balance")

    projected = _projected_balance_on_date(db=db, family_id=family_id, target_date=date, mode="both")
    diff = amount - projected if projected is not None else None
    gap_start, gap_end = _verified_balance_gap_bounds(db, family_id, date)
    return VerifiedBalancePreviewOut(
        date=date,
        amount=amount,
        projected_amount=projected,
        unexplained_difference=diff,
        gap_start=gap_start,
        gap_end=gap_end,
    )


@app.get("/api/families/{family_id}/verified-balances/catch-up-status", response_model=VerifiedBalanceCatchUpOut)
def verified_balance_catch_up_status(
    family_id: int,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """Deprecated: use forecast-confidence. Kept for older clients."""
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)
    conf = _forecast_confidence_for_family(db, family_id)
    days = conf.days_since_confirmed or 0
    return VerifiedBalanceCatchUpOut(
        show_prompt=conf.show_verify_cta,
        days_behind=days,
        last_activity_date=conf.last_confirmed_balance_date,
    )


def _forecast_confidence_for_family(db, family_id: int) -> ForecastConfidenceOut:
    today = datetime.utcnow().date()
    last_reconciled = db.execute(
        select(func.max(ReconciledDay.date)).where(
            ReconciledDay.family_id == family_id,
            ReconciledDay.reconciled == True,  # noqa: E712
        )
    ).scalar_one_or_none()
    last_verified = db.execute(
        select(func.max(VerifiedBalance.date)).where(VerifiedBalance.family_id == family_id)
    ).scalar_one_or_none()
    anchors: list[date] = [d for d in (last_reconciled, last_verified) if d is not None]
    # The checking balance entered at setup is a real checkpoint. It is not a
    # reconciled day or an adjusted balance, so it must not change the forecast.
    starting_dates = (
        db.execute(select(Account.starting_balance_date).where(Account.family_id == family_id)).scalars().all()
    )
    for starting_date in starting_dates:
        if starting_date is not None and starting_date <= today:
            anchors.append(starting_date)
    if not anchors:
        return ForecastConfidenceOut(
            last_confirmed_balance_date=None,
            days_since_confirmed=None,
            confidence_level="very_low",
            show_verify_cta=True,
        )
    last_confirmed = max(anchors)
    # Calendar days, not elapsed hours, so the recommendation stays put all day.
    days_since = max(0, (today - last_confirmed).days)
    if days_since <= 7:
        level = "high"
    elif days_since <= 14:
        level = "medium"
    elif days_since <= 30:
        level = "low"
    else:
        level = "very_low"
    return ForecastConfidenceOut(
        last_confirmed_balance_date=last_confirmed,
        days_since_confirmed=days_since,
        confidence_level=level,
        show_verify_cta=days_since >= 7,
    )


@app.get("/api/families/{family_id}/forecast-confidence", response_model=ForecastConfidenceOut)
def forecast_confidence(
    family_id: int,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)
    return _forecast_confidence_for_family(db, family_id)


@app.post("/api/families/{family_id}/verified-balances", response_model=VerifiedBalanceItemOut)
def upsert_verified_balance(
    family_id: int,
    payload: VerifiedBalanceUpsertIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)

    balance_start = _family_balance_start_date(db, family_id)
    if balance_start is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Add an account first")
    if payload.date < balance_start:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Date is before your account starting balance")

    projected = _projected_balance_on_date(db=db, family_id=family_id, target_date=payload.date, mode="both")

    existing = db.execute(
        select(VerifiedBalance).where(
            VerifiedBalance.family_id == family_id,
            VerifiedBalance.date == payload.date,
        )
    ).scalar_one_or_none()
    if existing is None:
        existing = VerifiedBalance(
            family_id=family_id,
            date=payload.date,
            amount=payload.amount,
            projected_amount=projected,
            created_by_user_id=user_id,
        )
        db.add(existing)
    else:
        # Update the same-date adjustment; keep the original forecast snapshot.
        existing.amount = payload.amount
        if existing.projected_amount is None:
            existing.projected_amount = projected
        existing.created_by_user_id = user_id

    if payload.reconciled is not None:
        _set_reconciled_day(db, family_id=family_id, day=payload.date, reconciled=bool(payload.reconciled))

    db.commit()
    db.refresh(existing)
    return _verified_balance_item_out(existing)


@app.delete("/api/families/{family_id}/verified-balances/{checkpoint_date}", status_code=status.HTTP_204_NO_CONTENT)
def delete_verified_balance(
    family_id: int,
    checkpoint_date: date,
    mark_reconciled: bool = False,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)

    row = db.execute(
        select(VerifiedBalance).where(
            VerifiedBalance.family_id == family_id,
            VerifiedBalance.date == checkpoint_date,
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Confirmed balance not found")
    db.delete(row)
    if mark_reconciled:
        _set_reconciled_day(db, family_id=family_id, day=checkpoint_date, reconciled=True)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/api/families/{family_id}/accounts", response_model=list[AccountOut])
def list_accounts(
    family_id: int,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)
    rows = db.execute(select(Account).where(Account.family_id == family_id).order_by(Account.name.asc())).scalars().all()
    return [
        AccountOut(
            id=r.id,
            name=r.name,
            type=r.type,
            starting_balance=r.starting_balance,
            starting_balance_date=r.starting_balance_date or r.created_at.date(),
        )
        for r in rows
    ]


@app.post("/api/families/{family_id}/accounts", response_model=AccountOut)
def create_account(
    family_id: int,
    payload: AccountIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)

    key = payload.client_request_id

    def _replay_or_none():
        existing = _find_by_client_request_id(db, Account, family_id, key)
        if existing is None:
            return None
        _require_same_create_payload(
            existing.name == payload.name
            and existing.type == payload.type
            and _money2(existing.starting_balance) == _money2(payload.starting_balance)
            and existing.starting_balance_date == payload.starting_balance_date
        )
        return _account_create_out(existing)

    replay = _replay_or_none()
    if replay is not None:
        return replay

    # Quick sanity: category/account belong to same family is guaranteed by FK constraints.
    account = Account(
        family_id=family_id,
        name=payload.name,
        type=payload.type,
        starting_balance=payload.starting_balance,
        starting_balance_date=payload.starting_balance_date,
        client_request_id=key,
    )
    try:
        db.add(account)
        db.commit()
    except IntegrityError:
        db.rollback()
        replay = _replay_or_none()
        if replay is None:
            raise
        return replay
    db.refresh(account)
    return _account_create_out(account)


def _account_create_out(account: Account) -> AccountOut:
    return AccountOut(
        id=account.id,
        name=account.name,
        type=account.type,
        starting_balance=account.starting_balance,
        starting_balance_date=account.starting_balance_date or account.created_at.date(),
    )


@app.put("/api/families/{family_id}/accounts/{account_id}", response_model=AccountOut)
def update_account_starting_balance(
    family_id: int,
    account_id: int,
    payload: AccountUpdateIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)
    account = db.execute(
        select(Account).where(Account.id == account_id, Account.family_id == family_id)
    ).scalar_one_or_none()
    if account is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")

    account.starting_balance = payload.starting_balance
    account.starting_balance_date = payload.starting_balance_date
    db.commit()
    db.refresh(account)
    return AccountOut(
        id=account.id,
        name=account.name,
        type=account.type,
        starting_balance=account.starting_balance,
        starting_balance_date=account.starting_balance_date or account.created_at.date(),
    )


def _favorite_category_id(db, family_id: int, category_id: Optional[int]) -> Optional[int]:
    if category_id is None:
        return None
    category = db.execute(
        select(Category).where(Category.id == int(category_id), Category.family_id == family_id)
    ).scalar_one_or_none()
    if category is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid category_id")
    if bool(category.archived):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="That category is archived")
    return int(category.id)


def _favorite_account_id(db, family_id: int, account_id: Optional[int]) -> Optional[int]:
    if account_id is None:
        return None
    account = db.execute(
        select(Account).where(Account.id == int(account_id), Account.family_id == family_id)
    ).scalar_one_or_none()
    if account is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid account_id")
    return int(account.id)


def _favorite_out(row: FavoriteTransaction) -> FavoriteTransactionOut:
    kind = row.kind if isinstance(row.kind, TransactionKind) else TransactionKind(str(row.kind))
    return FavoriteTransactionOut(
        id=int(row.id),
        name=str(row.name),
        kind=kind,
        amount=row.amount,
        category_id=int(row.category_id) if row.category_id is not None else None,
        account_id=int(row.account_id) if row.account_id is not None else None,
        notes=row.notes,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _favorite_or_404(db, family_id: int, favorite_id: int) -> FavoriteTransaction:
    row = db.execute(
        select(FavoriteTransaction).where(
            FavoriteTransaction.id == favorite_id,
            FavoriteTransaction.family_id == family_id,
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Favorite transaction not found")
    return row


@app.get("/api/families/{family_id}/favorite-transactions", response_model=list[FavoriteTransactionOut])
def list_favorite_transactions(
    family_id: int,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)
    rows = (
        db.execute(
            select(FavoriteTransaction)
            .where(FavoriteTransaction.family_id == family_id)
            .order_by(FavoriteTransaction.created_at.asc(), FavoriteTransaction.id.asc())
        )
        .scalars()
        .all()
    )
    return [_favorite_out(row) for row in rows]


@app.post("/api/families/{family_id}/favorite-transactions", response_model=FavoriteTransactionOut)
def create_favorite_transaction(
    family_id: int,
    payload: FavoriteTransactionIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """Save a template only. This does not insert a transaction or a recurring series."""
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)
    saved = int(
        db.execute(
            select(func.count(FavoriteTransaction.id)).where(FavoriteTransaction.family_id == family_id)
        ).scalar_one()
        or 0
    )
    if saved >= FAVORITE_TRANSACTION_LIMIT:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A household can save up to 30 favorite transactions.",
        )
    row = FavoriteTransaction(
        family_id=family_id,
        name=payload.name,
        kind=payload.kind,
        amount=payload.amount,
        category_id=_favorite_category_id(db, family_id, payload.category_id),
        account_id=_favorite_account_id(db, family_id, payload.account_id),
        notes=payload.notes,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _favorite_out(row)


@app.put("/api/families/{family_id}/favorite-transactions/{favorite_id}", response_model=FavoriteTransactionOut)
def update_favorite_transaction(
    family_id: int,
    favorite_id: int,
    payload: FavoriteTransactionUpdateIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)
    row = _favorite_or_404(db, family_id, favorite_id)
    sent = payload.model_fields_set
    if "name" in sent:
        if payload.name is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Favorite name is required")
        row.name = payload.name
    if "kind" in sent:
        if payload.kind is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Transaction type is required")
        row.kind = payload.kind
    if "amount" in sent:
        if payload.amount is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Amount is required")
        row.amount = payload.amount
    if "category_id" in sent:
        row.category_id = _favorite_category_id(db, family_id, payload.category_id)
    if "account_id" in sent:
        row.account_id = _favorite_account_id(db, family_id, payload.account_id)
    if "notes" in sent:
        row.notes = payload.notes
    db.commit()
    db.refresh(row)
    return _favorite_out(row)


@app.delete("/api/families/{family_id}/favorite-transactions/{favorite_id}")
def delete_favorite_transaction(
    family_id: int,
    favorite_id: int,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)
    row = _favorite_or_404(db, family_id, favorite_id)
    db.delete(row)
    db.commit()
    return {"ok": True}


@app.get("/api/families/{family_id}/expected-transactions", response_model=list[ExpectedTransactionOut])
def list_expected_transactions(
    family_id: int,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)

    stmt = (
        select(
            ExpectedTransaction,
            Account.name.label("account_name"),
            Category.name.label("category_name"),
        )
        .join(Account, Account.id == ExpectedTransaction.account_id)
        .join(Category, Category.id == ExpectedTransaction.category_id, isouter=True)
        .where(ExpectedTransaction.family_id == family_id)
        .order_by(ExpectedTransaction.start_date.desc(), ExpectedTransaction.id.desc())
    )
    rows = db.execute(stmt).all()

    tx_ids = [tx.id for tx, _, _ in rows]
    override_by_key = _override_map_for_expected_ids(db, tx_ids)
    today = date.today()

    result: list[ExpectedTransactionOut] = []
    for tx, account_name, category_name in rows:
        next_eff, n_amt, n_var, n_kind, n_desc, next_sched = _next_occurrence_api_extensions(tx, override_by_key, today)
        result.append(
            ExpectedTransactionOut(
                id=tx.id,
                account=account_name,
                account_id=tx.account_id,
                start_date=tx.start_date,
                end_date=tx.end_date,
                end_count=getattr(tx, "end_count", None),
                recurrence=tx.recurrence,
                day_of_month=tx.day_of_month,
                second_day_of_month=tx.second_day_of_month,
                second_occurrence_month=getattr(tx, "second_occurrence_month", None),
                description=tx.description,
                notes=tx.notes,
                kind=tx.kind,
                amount=tx.amount,
                reimbursable=bool(getattr(tx, "reimbursable", False)),
                variable=bool(getattr(tx, "variable", False)),
                category=category_name,
                category_id=tx.category_id,
                created_by=tx.created_by_user_id,
                next_occurrence_date=next_eff,
                next_occurrence_scheduled_date=next_sched,
                next_occurrence_amount=n_amt,
                next_occurrence_variable=n_var,
                next_occurrence_kind=n_kind,
                next_occurrence_description=n_desc,
            )
        )
    return result


@app.post("/api/families/{family_id}/expected-transactions", response_model=ExpectedTransactionOut)
def create_expected_transaction(
    family_id: int,
    payload: ExpectedTransactionIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)

    key = payload.client_request_id

    def _replay_or_none():
        existing = _find_by_client_request_id(db, ExpectedTransaction, family_id, key)
        if existing is None:
            return None
        _require_same_create_payload(
            existing.account_id == payload.account_id
            and existing.start_date == payload.start_date
            and existing.end_date == payload.end_date
            and existing.end_count == payload.end_count
            and existing.recurrence == payload.recurrence
            and existing.kind == payload.kind
            and _money2(existing.amount) == _money2(payload.amount)
            and existing.category_id == payload.category_id
            and (existing.description or "") == (payload.description or "")
        )
        existing_account = db.execute(
            select(Account).where(Account.id == existing.account_id, Account.family_id == family_id)
        ).scalar_one()
        existing_category = (
            db.execute(
                select(Category).where(Category.id == existing.category_id, Category.family_id == family_id)
            ).scalar_one_or_none()
            if existing.category_id is not None
            else None
        )
        return _expected_transaction_create_out(
            db, existing, existing_account, existing_category.name if existing_category is not None else None
        )

    replay = _replay_or_none()
    if replay is not None:
        return replay

    account = db.execute(select(Account).where(Account.id == payload.account_id, Account.family_id == family_id)).scalar_one_or_none()
    if account is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid account for this family")

    _require_expected_start_on_or_after_account(account, payload.start_date)

    category_name: Optional[str] = None
    if payload.category_id is not None:
        category = db.execute(select(Category).where(Category.id == payload.category_id, Category.family_id == family_id)).scalar_one_or_none()
        if category is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid category for this family")
        category_name = category.name

    if payload.end_date is not None and payload.end_date < payload.start_date:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="end_date cannot be before start_date")

    _validate_expected_transaction_recurrence(payload)

    replaced_tx: Optional[Transaction] = None
    if payload.replace_transaction_id is not None:
        replaced_tx = db.execute(
            select(Transaction).where(
                Transaction.id == payload.replace_transaction_id, Transaction.family_id == family_id
            )
        ).scalar_one_or_none()
        if replaced_tx is None:
            # A concurrent identical request may have converted it after our first replay check.
            replay = _replay_or_none()
            if replay is not None:
                return replay
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Transaction not found")

    eff_second_day, eff_second_month = _second_occurrence_fields_for_recurrence(
        payload.recurrence,
        second_day_of_month=payload.second_day_of_month,
        second_occurrence_month=payload.second_occurrence_month,
    )
    incoming_day = payload.day_of_month if "day_of_month" in payload.model_fields_set else None
    tx = ExpectedTransaction(
        family_id=family_id,
        account_id=payload.account_id,
        created_by_user_id=user_id,
        start_date=payload.start_date,
        end_date=payload.end_date,
        end_count=payload.end_count,
        recurrence=payload.recurrence,
        day_of_month=_day_of_month_column(payload.start_date, incoming_day) if incoming_day is not None else None,
        second_day_of_month=eff_second_day,
        second_occurrence_month=eff_second_month,
        description=payload.description,
        notes=payload.notes.strip() if payload.notes and payload.notes.strip() else None,
        kind=payload.kind,
        amount=payload.amount,
        reimbursable=payload.reimbursable,
        variable=payload.variable,
        category_id=payload.category_id,
        fg_color=payload.fg_color.strip() if payload.fg_color and payload.fg_color.strip() else None,
        bg_color=payload.bg_color.strip() if payload.bg_color and payload.bg_color.strip() else None,
        client_request_id=key,
    )
    try:
        db.add(tx)
        db.flush()
        from .transaction_history import on_series_created

        on_series_created(db, tx, user_id)
        if replaced_tx is not None:
            from .transaction_history import on_transaction_deleted, snapshot_transaction

            before_transaction = snapshot_transaction(db, replaced_tx)
            on_transaction_deleted(
                db,
                before_transaction,
                family_id=family_id,
                transaction_id=replaced_tx.id,
                actor_user_id=user_id,
            )
            db.delete(replaced_tx)
        db.commit()
    except IntegrityError:
        db.rollback()
        replay = _replay_or_none()
        if replay is None:
            raise
        return replay
    db.refresh(tx)

    return _expected_transaction_create_out(db, tx, account, category_name)


def _expected_transaction_create_out(
    db, tx: ExpectedTransaction, account: Account, category_name: Optional[str]
) -> ExpectedTransactionOut:
    ovr_map = _override_map_for_expected_ids(db, [tx.id])
    next_eff, n_amt, n_var, n_kind, n_desc, next_sched = _next_occurrence_api_extensions(tx, ovr_map, date.today())

    return ExpectedTransactionOut(
        id=tx.id,
        account=account.name,
        account_id=tx.account_id,
        start_date=tx.start_date,
        end_date=tx.end_date,
        end_count=getattr(tx, "end_count", None),
        recurrence=tx.recurrence,
        day_of_month=tx.day_of_month,
        second_day_of_month=tx.second_day_of_month,
        second_occurrence_month=getattr(tx, "second_occurrence_month", None),
        description=tx.description,
        notes=tx.notes,
        kind=tx.kind,
        amount=tx.amount,
        reimbursable=bool(getattr(tx, "reimbursable", False)),
        variable=bool(getattr(tx, "variable", False)),
        category=category_name,
        category_id=tx.category_id,
        fg_color=getattr(tx, "fg_color", None),
        bg_color=getattr(tx, "bg_color", None),
        created_by=tx.created_by_user_id,
        next_occurrence_date=next_eff,
        next_occurrence_scheduled_date=next_sched,
        next_occurrence_amount=n_amt,
        next_occurrence_variable=n_var,
        next_occurrence_kind=n_kind,
        next_occurrence_description=n_desc,
    )


@app.put("/api/families/{family_id}/expected-transactions/{expected_id}", response_model=ExpectedTransactionOut)
def update_expected_transaction(
    family_id: int,
    expected_id: int,
    payload: ExpectedTransactionIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)

    tx = db.execute(
        select(ExpectedTransaction).where(
            ExpectedTransaction.id == expected_id,
            ExpectedTransaction.family_id == family_id,
        )
    ).scalar_one_or_none()
    if tx is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Expected transaction not found")

    account = db.execute(select(Account).where(Account.id == payload.account_id, Account.family_id == family_id)).scalar_one_or_none()
    if account is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid account for this family")

    category_name: Optional[str] = None
    if payload.category_id is not None:
        category = db.execute(select(Category).where(Category.id == payload.category_id, Category.family_id == family_id)).scalar_one_or_none()
        if category is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid category for this family")
        category_name = category.name

    if payload.end_date is not None and payload.end_date < payload.start_date:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="end_date cannot be before start_date")

    _validate_expected_transaction_recurrence(payload)

    _require_expected_start_on_or_after_account(account, payload.start_date)

    from .transaction_history import on_series_changed, snapshot_series

    before_series = snapshot_series(db, tx)
    previous_start = tx.start_date
    tx.account_id = payload.account_id
    tx.start_date = payload.start_date
    tx.end_date = payload.end_date
    tx.end_count = payload.end_count
    tx.recurrence = payload.recurrence
    if "day_of_month" in payload.model_fields_set:
        tx.day_of_month = (
            _day_of_month_column(payload.start_date, payload.day_of_month) if payload.day_of_month is not None else None
        )
    elif payload.start_date != previous_start:
        tx.day_of_month = None
    eff_second_day, eff_second_month = _second_occurrence_fields_for_recurrence(
        payload.recurrence,
        second_day_of_month=payload.second_day_of_month,
        second_occurrence_month=payload.second_occurrence_month,
    )
    tx.second_day_of_month = eff_second_day
    tx.second_occurrence_month = eff_second_month
    tx.description = payload.description
    tx.notes = payload.notes.strip() if payload.notes and payload.notes.strip() else None
    tx.kind = payload.kind
    tx.amount = payload.amount
    tx.reimbursable = payload.reimbursable
    tx.variable = payload.variable
    tx.category_id = payload.category_id
    tx.fg_color = payload.fg_color.strip() if payload.fg_color and payload.fg_color.strip() else None
    tx.bg_color = payload.bg_color.strip() if payload.bg_color and payload.bg_color.strip() else None

    on_series_changed(db, before_series, tx, user_id)
    db.commit()
    db.refresh(tx)

    ovr_map = _override_map_for_expected_ids(db, [tx.id])
    next_eff, n_amt, n_var, n_kind, n_desc, next_sched = _next_occurrence_api_extensions(tx, ovr_map, date.today())

    return ExpectedTransactionOut(
        id=tx.id,
        account=account.name,
        account_id=tx.account_id,
        start_date=tx.start_date,
        end_date=tx.end_date,
        end_count=getattr(tx, "end_count", None),
        recurrence=tx.recurrence,
        day_of_month=tx.day_of_month,
        second_day_of_month=tx.second_day_of_month,
        second_occurrence_month=getattr(tx, "second_occurrence_month", None),
        description=tx.description,
        notes=tx.notes,
        kind=tx.kind,
        amount=tx.amount,
        reimbursable=bool(getattr(tx, "reimbursable", False)),
        variable=bool(getattr(tx, "variable", False)),
        category=category_name,
        category_id=tx.category_id,
        fg_color=getattr(tx, "fg_color", None),
        bg_color=getattr(tx, "bg_color", None),
        created_by=tx.created_by_user_id,
        next_occurrence_date=next_eff,
        next_occurrence_scheduled_date=next_sched,
        next_occurrence_amount=n_amt,
        next_occurrence_variable=n_var,
        next_occurrence_kind=n_kind,
        next_occurrence_description=n_desc,
    )


@app.delete("/api/families/{family_id}/expected-transactions/{expected_id}")
def delete_expected_transaction(
    family_id: int,
    expected_id: int,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)

    tx = db.execute(
        select(ExpectedTransaction).where(
            ExpectedTransaction.id == expected_id,
            ExpectedTransaction.family_id == family_id,
        )
    ).scalar_one_or_none()
    if tx is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Expected transaction not found")

    from .transaction_history import on_series_deleted, snapshot_series

    before_series = snapshot_series(db, tx)
    on_series_deleted(
        db,
        before_series,
        family_id=family_id,
        series_id=tx.id,
        actor_user_id=user_id,
    )
    db.delete(tx)
    db.commit()
    return {"ok": True}


def _payment_identity(
    category_id: Optional[int],
    kind: TransactionKind,
    amount: Decimal,
) -> tuple[Optional[int], TransactionKind, int]:
    """Same identity the calendar uses to draw one row: category, kind, amount in cents."""
    cents = int(round(abs(Decimal(amount)) * 100))
    return (category_id, kind, cents)


def _occurrence_payment_identity(
    tx: ExpectedTransaction,
    ovr: Optional[ExpectedTransactionOverride],
) -> tuple[Optional[int], TransactionKind, int]:
    kind = tx.kind
    amount = tx.amount
    category_id = tx.category_id
    if ovr is not None and not ovr.cancelled:
        if ovr.kind is not None:
            kind = ovr.kind
        if ovr.amount is not None:
            amount = ovr.amount
        if ovr.category_id is not None:
            category_id = ovr.category_id
    return _payment_identity(category_id, kind, amount)


def _effective_occurrence_date(
    occurrence_date: date,
    ovr: Optional[ExpectedTransactionOverride],
) -> date:
    if ovr is not None and not ovr.cancelled and ovr.moved_to_date is not None:
        return ovr.moved_to_date
    return occurrence_date


def _cancel_expected_occurrence(
    db,
    expected_id: int,
    occurrence_date: date,
    ovr: Optional[ExpectedTransactionOverride],
) -> Optional[dict]:
    """Cancel one occurrence. Return the change when this call newly skips it."""
    if ovr is not None and ovr.cancelled:
        return None
    before = {
        "cancelled": False,
        "moved_to_date": ovr.moved_to_date.isoformat() if ovr is not None and ovr.moved_to_date else None,
    }
    if ovr is None:
        ovr = ExpectedTransactionOverride(
            expected_transaction_id=expected_id,
            occurrence_date=occurrence_date,
            cancelled=True,
        )
        db.add(ovr)
    ovr.cancelled = True
    ovr.moved_to_date = None
    return {
        "occurrence_date": occurrence_date,
        "before": before,
        "after": {"cancelled": True, "moved_to_date": None},
    }


def _absorb_identical_occurrences_on_date(
    db,
    tx: ExpectedTransaction,
    *,
    display_date: date,
    keep_occurrence: date,
    identity: tuple[Optional[int], TransactionKind, int],
    include_natural: bool = True,
) -> list[dict]:
    """Cancel other occurrences of this series that show as the same payment on one day.

    September's Taxes moved onto October 3 is drawn once, on top of October's
    own Taxes. Moving that row must not leave the hidden copy behind.

    `include_natural=False` only cancels moved-in copies. Used when healing
    series-template twins so an intentional different amount on a moved row
    does not wipe the natural occurrence on that day.
    """
    overrides = list(
        db.execute(
            select(ExpectedTransactionOverride).where(
                ExpectedTransactionOverride.expected_transaction_id == tx.id,
            )
        )
        .scalars()
        .all()
    )
    by_occ = {o.occurrence_date: o for o in overrides}
    cancel_on: list[date] = []

    for ovr in overrides:
        if ovr.occurrence_date == keep_occurrence or ovr.cancelled:
            continue
        if ovr.moved_to_date != display_date:
            continue
        if _occurrence_payment_identity(tx, ovr) != identity:
            continue
        cancel_on.append(ovr.occurrence_date)

    if include_natural:
        hits = _expected_occurrences_in_range(
            start_date=tx.start_date,
            end_date=tx.end_date,
            end_count=getattr(tx, "end_count", None),
            recurrence=tx.recurrence,
            range_start=display_date,
            range_end_exclusive=display_date + timedelta(days=1),
            second_day_of_month=tx.second_day_of_month,
            second_occurrence_month=getattr(tx, "second_occurrence_month", None),
            day_of_month=tx.day_of_month,
        )
        if display_date in hits and display_date != keep_occurrence:
            ovr = by_occ.get(display_date)
            if ovr is None or not ovr.cancelled:
                effective = display_date if ovr is None or ovr.moved_to_date is None else ovr.moved_to_date
                if effective == display_date and _occurrence_payment_identity(tx, ovr) == identity:
                    cancel_on.append(display_date)

    seen: set[date] = set()
    recorded: list[dict] = []
    for occ in cancel_on:
        if occ in seen or occ == keep_occurrence:
            continue
        seen.add(occ)
        change = _cancel_expected_occurrence(db, tx.id, occ, by_occ.get(occ))
        if change is not None:
            recorded.append(change)
    return recorded


def _absorb_collapsed_copies_when_date_changes(
    db,
    tx: ExpectedTransaction,
    *,
    occurrence_date: date,
    previous_display_date: date,
    new_display_date: Optional[date],
    previous_identity: tuple[Optional[int], TransactionKind, int],
    new_identity: tuple[Optional[int], TransactionKind, int],
) -> list[dict]:
    """Remove other copies of this series that were the same payment on the edited day.

    Changing only this date's amount used to leave the hidden copy in place.
    The calendar then drew it as a second paycheck, because the amounts no longer matched.
    Later dates in the series are left alone.

    Also heals pre-damaged twins: a moved copy still at the series template amount
    on this day is cancelled even when the edited row's previous amount already diverged.
    """
    if new_display_date is None:
        return []
    recorded = _absorb_identical_occurrences_on_date(
        db,
        tx,
        display_date=previous_display_date,
        keep_occurrence=occurrence_date,
        identity=previous_identity,
    )
    series_identity = _occurrence_payment_identity(tx, None)
    if series_identity != previous_identity:
        recorded.extend(
            _absorb_identical_occurrences_on_date(
                db,
                tx,
                display_date=previous_display_date,
                keep_occurrence=occurrence_date,
                identity=series_identity,
                include_natural=False,
            )
        )
    if new_display_date != previous_display_date:
        recorded.extend(
            _absorb_identical_occurrences_on_date(
                db,
                tx,
                display_date=new_display_date,
                keep_occurrence=occurrence_date,
                identity=new_identity,
            )
        )
        if series_identity != new_identity:
            recorded.extend(
                _absorb_identical_occurrences_on_date(
                    db,
                    tx,
                    display_date=new_display_date,
                    keep_occurrence=occurrence_date,
                    identity=series_identity,
                    include_natural=False,
                )
            )
    return recorded


@app.post("/api/families/{family_id}/expected-transactions/{expected_id}/instances/{occurrence_date}")
def upsert_expected_instance_override(
    family_id: int,
    expected_id: int,
    occurrence_date: date,
    payload: ExpectedInstanceOverrideIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)

    tx = db.execute(
        select(ExpectedTransaction).where(
            ExpectedTransaction.id == expected_id,
            ExpectedTransaction.family_id == family_id,
        )
    ).scalar_one_or_none()
    if tx is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Expected transaction not found")

    if payload.action == "cancel":
        account_id = None
        kind = None
        amount = None
        description = None
        reimbursable = None
        moved_to_date = None
        category_id = None
        fg_color = None
        bg_color = None
    else:
        if payload.account_id is None or payload.kind is None or payload.amount is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="account_id, kind, and amount are required for update")
        account_id = payload.account_id
        kind = payload.kind
        amount = payload.amount
        description = payload.description
        reimbursable = payload.reimbursable
        moved_to_date = payload.moved_to_date
        category_id = payload.category_id
        fg_color = payload.fg_color.strip() if payload.fg_color and payload.fg_color.strip() else None
        bg_color = payload.bg_color.strip() if payload.bg_color and payload.bg_color.strip() else None

        account = db.execute(select(Account).where(Account.id == account_id, Account.family_id == family_id)).scalar_one_or_none()
        if account is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid account for this family")
        if category_id is not None:
            category = db.execute(select(Category).where(Category.id == category_id, Category.family_id == family_id)).scalar_one_or_none()
            if category is None:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid category for this family")
        if moved_to_date is not None:
            _require_expected_start_on_or_after_account(account, moved_to_date)

    existing = db.execute(
        select(ExpectedTransactionOverride).where(
            ExpectedTransactionOverride.expected_transaction_id == expected_id,
            ExpectedTransactionOverride.occurrence_date == occurrence_date,
        )
    ).scalar_one_or_none()
    previous_display = _effective_occurrence_date(occurrence_date, existing)
    previous_identity = _occurrence_payment_identity(tx, existing)
    from .transaction_history import (
        lineage_for,
        new_batch_id,
        new_lineage_id,
        on_automatic_skips,
        on_occurrence_changed,
        snapshot_occurrence,
    )

    before_occurrence = snapshot_occurrence(db, existing)
    batch_id = new_batch_id()
    lineage_id = lineage_for(db, family_id, "expected_series", tx.id) or new_lineage_id()

    if existing is None:
        existing = ExpectedTransactionOverride(
            expected_transaction_id=expected_id,
            occurrence_date=occurrence_date,
        )
        db.add(existing)

    existing.cancelled = payload.action == "cancel"
    existing.account_id = account_id
    existing.kind = kind
    existing.amount = amount
    existing.description = description
    existing.reimbursable = reimbursable
    existing.moved_to_date = moved_to_date
    existing.category_id = category_id
    existing.fg_color = fg_color
    existing.bg_color = bg_color
    if payload.action == "cancel":
        existing.variable = None
    elif "variable" in payload.model_fields_set:
        existing.variable = payload.variable

    absorbed: list[dict] = []
    if payload.action != "cancel":
        new_display = moved_to_date if moved_to_date is not None else occurrence_date
        absorbed = _absorb_collapsed_copies_when_date_changes(
            db,
            tx,
            occurrence_date=occurrence_date,
            previous_display_date=previous_display,
            new_display_date=new_display,
            previous_identity=previous_identity,
            new_identity=_occurrence_payment_identity(tx, existing),
        )
    after_occurrence = snapshot_occurrence(db, existing)
    if before_occurrence.get("cancelled") and not after_occurrence.get("cancelled"):
        occurrence_action = "restored"
    elif after_occurrence.get("cancelled") and not before_occurrence.get("cancelled"):
        occurrence_action = "skipped"
    else:
        occurrence_action = "updated"
    on_occurrence_changed(
        db,
        before_occurrence,
        after_occurrence,
        family_id=family_id,
        series_id=tx.id,
        occurrence_date=occurrence_date,
        actor_user_id=user_id,
        action=occurrence_action,
        batch_id=batch_id,
        lineage_id=lineage_id,
    )
    on_automatic_skips(
        db,
        absorbed,
        family_id=family_id,
        series_id=tx.id,
        actor_user_id=user_id,
        batch_id=batch_id,
        lineage_id=lineage_id,
    )

    db.commit()
    db.refresh(existing)
    return {"ok": True}


@app.delete("/api/families/{family_id}/expected-transactions/{expected_id}/instances/{occurrence_date}")
def delete_expected_instance_override(
    family_id: int,
    expected_id: int,
    occurrence_date: date,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)

    existing = db.execute(
        select(ExpectedTransactionOverride).join(ExpectedTransaction, ExpectedTransaction.id == ExpectedTransactionOverride.expected_transaction_id).where(
            ExpectedTransaction.family_id == family_id,
            ExpectedTransactionOverride.expected_transaction_id == expected_id,
            ExpectedTransactionOverride.occurrence_date == occurrence_date,
        )
    ).scalar_one_or_none()

    if existing is not None:
        from .transaction_history import lineage_for, new_lineage_id, on_occurrence_changed, snapshot_occurrence

        before_occurrence = snapshot_occurrence(db, existing)
        after_occurrence = snapshot_occurrence(db, None)
        on_occurrence_changed(
            db,
            before_occurrence,
            after_occurrence,
            family_id=family_id,
            series_id=expected_id,
            occurrence_date=occurrence_date,
            actor_user_id=user_id,
            action="restored",
            lineage_id=lineage_for(db, family_id, "expected_series", expected_id) or new_lineage_id(),
        )
        db.delete(existing)
        db.commit()

    return {"ok": True}


@app.post(
    "/api/families/{family_id}/expected-transactions/{expected_id}/apply-from-occurrence/{occurrence_date}",
    response_model=ApplyFromOccurrenceOut,
)
def apply_expected_from_occurrence(
    family_id: int,
    expected_id: int,
    occurrence_date: date,
    payload: ApplyFromOccurrenceIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """
    Apply new amount/account/description to this occurrence and all future occurrences of the series.
    Splits the recurring row: past occurrences keep the old template; from `occurrence_date` forward uses the payload.
    For changes that start at the series start_date, updates the row in place.
    One-time (recurrence=once) schedules should use the per-instance override endpoint instead.
    """
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)

    tx = db.execute(
        select(ExpectedTransaction).where(
            ExpectedTransaction.id == expected_id,
            ExpectedTransaction.family_id == family_id,
        )
    ).scalar_one_or_none()
    if tx is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Expected transaction not found")

    if tx.recurrence == Recurrence.once:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Use per-instance override for one-time expected transactions",
        )

    account = db.execute(select(Account).where(Account.id == payload.account_id, Account.family_id == family_id)).scalar_one_or_none()
    if account is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid account for this family")

    _require_expected_start_on_or_after_account(account, occurrence_date)
    eff_start = payload.effective_start_date
    if eff_start is not None:
        _require_expected_start_on_or_after_account(account, eff_start)

    category_id = payload.category_id
    if category_id is not None:
        category = db.execute(select(Category).where(Category.id == category_id, Category.family_id == family_id)).scalar_one_or_none()
        if category is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid category for this family")

    if occurrence_date < tx.start_date:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="occurrence_date is before series start")
    if tx.end_date is not None and occurrence_date > tx.end_date:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="occurrence_date is after series end")

    hits = _expected_occurrences_in_range(
        start_date=tx.start_date,
        end_date=tx.end_date,
        end_count=getattr(tx, "end_count", None),
        recurrence=tx.recurrence,
        range_start=occurrence_date,
        range_end_exclusive=occurrence_date + timedelta(days=1),
        second_day_of_month=tx.second_day_of_month,
        second_occurrence_month=getattr(tx, "second_occurrence_month", None),
        day_of_month=tx.day_of_month,
    )
    if occurrence_date not in hits:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Date is not a scheduled occurrence for this series")

    eff_rec = payload.recurrence if payload.recurrence is not None else tx.recurrence
    if eff_rec == Recurrence.once:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot apply-from-occurrence when resulting recurrence is once; use per-instance override",
        )

    if eff_rec == Recurrence.semiannual:
        # Moving October 3 to October 7 used to keep October 3 as the other
        # yearly date and add October 7 beside it.
        new_start, rule_day, eff_second, eff_second_month = _semiannual_future_anchors(
            start_date=tx.start_date,
            day_of_month=tx.day_of_month,
            second_day_of_month=tx.second_day_of_month,
            second_occurrence_month=getattr(tx, "second_occurrence_month", None),
            occurrence_date=occurrence_date,
            effective_start_date=eff_start,
            proposed_second_day=payload.second_day_of_month,
            proposed_second_month=payload.second_occurrence_month,
        )
    else:
        uses_second = eff_rec == Recurrence.twice_monthly
        proposed_second = payload.second_day_of_month if uses_second else None
        new_start, rule_day, new_second = _future_recurrence_after_apply(
            start_date=tx.start_date,
            day_of_month=tx.day_of_month,
            second_day_of_month=tx.second_day_of_month,
            occurrence_date=occurrence_date,
            effective_start_date=eff_start,
            proposed_second_day=proposed_second,
            occurrence_uses_second_slot=(
                tx.recurrence == Recurrence.twice_monthly and eff_rec == Recurrence.twice_monthly
            ),
        )
        if eff_rec == Recurrence.twice_monthly:
            eff_second = new_second
            eff_second_month = None
        else:
            eff_second = None
            eff_second_month = None
    stored_day = _day_of_month_column(new_start, rule_day)

    if "fg_color" in payload.model_fields_set:
        eff_fg = payload.fg_color.strip() if payload.fg_color and payload.fg_color.strip() else None
    else:
        eff_fg = getattr(tx, "fg_color", None)
    if "bg_color" in payload.model_fields_set:
        eff_bg = payload.bg_color.strip() if payload.bg_color and payload.bg_color.strip() else None
    else:
        eff_bg = getattr(tx, "bg_color", None)

    if "notes" in payload.model_fields_set:
        eff_notes = payload.notes.strip() if payload.notes and payload.notes.strip() else None
    else:
        eff_notes = tx.notes

    eff_reimb = bool(payload.reimbursable) if "reimbursable" in payload.model_fields_set else bool(getattr(tx, "reimbursable", False))
    eff_variable = bool(payload.variable)

    validate_payload = ExpectedTransactionIn(
        account_id=payload.account_id,
        start_date=new_start,
        end_date=tx.end_date,
        end_count=getattr(tx, "end_count", None),
        recurrence=eff_rec,
        day_of_month=stored_day,
        second_day_of_month=eff_second,
        second_occurrence_month=eff_second_month,
        description=payload.description,
        notes=eff_notes,
        kind=payload.kind,
        amount=payload.amount,
        reimbursable=eff_reimb,
        variable=eff_variable,
        category_id=category_id,
        fg_color=eff_fg,
        bg_color=eff_bg,
    )
    _validate_expected_transaction_recurrence(validate_payload)

    current_ovr = db.execute(
        select(ExpectedTransactionOverride).where(
            ExpectedTransactionOverride.expected_transaction_id == tx.id,
            ExpectedTransactionOverride.occurrence_date == occurrence_date,
        )
    ).scalar_one_or_none()
    from .transaction_history import (
        lineage_for,
        new_batch_id,
        new_lineage_id,
        on_automatic_skips,
        on_series_changed,
        on_series_created,
        snapshot_series,
    )

    before_series = snapshot_series(db, tx)
    batch_id = new_batch_id()
    lineage_id = lineage_for(db, family_id, "expected_series", tx.id) or new_lineage_id()
    absorbed: list[dict] = []
    if eff_start is not None:
        # "This and future" splits off a new series. A payment already parked on
        # this day (September's Taxes moved onto October 3) is not part of that
        # split, so it would stay behind and look like a second Taxes row.
        absorbed = _absorb_collapsed_copies_when_date_changes(
            db,
            tx,
            occurrence_date=occurrence_date,
            previous_display_date=_effective_occurrence_date(occurrence_date, current_ovr),
            new_display_date=eff_start,
            previous_identity=_occurrence_payment_identity(tx, current_ovr),
            new_identity=_payment_identity(category_id, payload.kind, payload.amount),
        )

    db.execute(
        delete(ExpectedTransactionOverride).where(
            ExpectedTransactionOverride.expected_transaction_id == expected_id,
            ExpectedTransactionOverride.occurrence_date >= occurrence_date,
        )
    )

    # End the old series before both this occurrence and the new effective date.
    # Moving Oct 3 back onto Sept 3 must not leave September on both series.
    # new_start may be a clamped landing date; the recurrence day is stored separately.
    cutoff = new_start if new_start < occurrence_date else occurrence_date

    def _update_series_in_place() -> ApplyFromOccurrenceOut:
        tx.account_id = validate_payload.account_id
        tx.kind = validate_payload.kind
        tx.amount = validate_payload.amount
        tx.description = validate_payload.description
        tx.reimbursable = validate_payload.reimbursable
        tx.category_id = validate_payload.category_id
        tx.recurrence = validate_payload.recurrence
        tx.day_of_month = stored_day
        tx.second_day_of_month = validate_payload.second_day_of_month
        tx.second_occurrence_month = validate_payload.second_occurrence_month
        tx.notes = validate_payload.notes
        tx.variable = validate_payload.variable
        tx.fg_color = validate_payload.fg_color
        tx.bg_color = validate_payload.bg_color
        if eff_start is not None:
            if tx.end_date is not None and tx.end_date < eff_start:
                tx.end_date = None
            tx.start_date = eff_start
        on_series_changed(
            db,
            before_series,
            tx,
            user_id,
            action="updated",
            batch_id=batch_id,
            lineage_id=lineage_id,
        )
        on_automatic_skips(
            db,
            absorbed,
            family_id=family_id,
            series_id=tx.id,
            actor_user_id=user_id,
            batch_id=batch_id,
            lineage_id=lineage_id,
        )
        db.commit()
        db.refresh(tx)
        return ApplyFromOccurrenceOut(mode="updated_in_place", future_series_id=tx.id, ended_series_id=None)

    if occurrence_date == tx.start_date or cutoff <= tx.start_date:
        return _update_series_in_place()

    prev_occ = _occurrence_immediately_before(
        start_date=tx.start_date,
        series_end_date=tx.end_date,
        recurrence=tx.recurrence,
        occurrence_date=cutoff,
        second_day_of_month=tx.second_day_of_month,
        second_occurrence_month=getattr(tx, "second_occurrence_month", None),
        day_of_month=tx.day_of_month,
    )
    if prev_occ is None:
        return _update_series_in_place()

    old_end = tx.end_date
    tx.end_date = prev_occ
    future_end = old_end
    if future_end is not None and future_end < new_start:
        future_end = None

    new_tx = ExpectedTransaction(
        family_id=family_id,
        account_id=validate_payload.account_id,
        created_by_user_id=user_id,
        start_date=new_start,
        end_date=future_end,
        end_count=getattr(tx, "end_count", None),
        recurrence=validate_payload.recurrence,
        day_of_month=stored_day,
        second_day_of_month=validate_payload.second_day_of_month,
        second_occurrence_month=validate_payload.second_occurrence_month,
        description=validate_payload.description,
        notes=validate_payload.notes,
        kind=validate_payload.kind,
        amount=validate_payload.amount,
        reimbursable=validate_payload.reimbursable,
        variable=validate_payload.variable,
        category_id=validate_payload.category_id,
        fg_color=validate_payload.fg_color,
        bg_color=validate_payload.bg_color,
    )
    db.add(new_tx)
    db.flush()
    on_series_changed(
        db,
        before_series,
        tx,
        user_id,
        action="split",
        batch_id=batch_id,
        lineage_id=lineage_id,
        related_subject_id=new_tx.id,
    )
    on_series_created(
        db,
        new_tx,
        user_id,
        batch_id=batch_id,
        lineage_id=lineage_id,
        related_subject_id=tx.id,
    )
    on_automatic_skips(
        db,
        absorbed,
        family_id=family_id,
        series_id=tx.id,
        actor_user_id=user_id,
        batch_id=batch_id,
        lineage_id=lineage_id,
    )
    db.commit()
    db.refresh(new_tx)

    return ApplyFromOccurrenceOut(mode="split", future_series_id=new_tx.id, ended_series_id=tx.id)


@app.post(
    "/api/families/{family_id}/expected-transactions/{expected_id}/end-from-occurrence/{occurrence_date}",
    response_model=EndFromOccurrenceOut,
)
def end_expected_from_occurrence(
    family_id: int,
    expected_id: int,
    occurrence_date: date,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """
    Delete this occurrence and all future occurrences by ending the series before `occurrence_date`.
    Keeps historical occurrences intact.
    """
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)

    tx = db.execute(
        select(ExpectedTransaction).where(
            ExpectedTransaction.id == expected_id,
            ExpectedTransaction.family_id == family_id,
        )
    ).scalar_one_or_none()
    if tx is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Expected transaction not found")

    if tx.recurrence == Recurrence.once:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Not a recurring transaction")

    if occurrence_date < tx.start_date:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="occurrence_date is before series start")
    if tx.end_date is not None and occurrence_date > tx.end_date:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="occurrence_date is after series end")

    hits = _expected_occurrences_in_range(
        start_date=tx.start_date,
        end_date=tx.end_date,
        recurrence=tx.recurrence,
        range_start=occurrence_date,
        range_end_exclusive=occurrence_date + timedelta(days=1),
        second_day_of_month=tx.second_day_of_month,
        second_occurrence_month=getattr(tx, "second_occurrence_month", None),
        day_of_month=tx.day_of_month,
    )
    if occurrence_date not in hits:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Date is not a scheduled occurrence for this series")

    from .transaction_history import on_series_changed, on_series_deleted, snapshot_series

    before_series = snapshot_series(db, tx)
    prev_occ = _occurrence_immediately_before(
        start_date=tx.start_date,
        series_end_date=tx.end_date,
        recurrence=tx.recurrence,
        occurrence_date=occurrence_date,
        second_day_of_month=tx.second_day_of_month,
        second_occurrence_month=getattr(tx, "second_occurrence_month", None),
        day_of_month=tx.day_of_month,
    )

    # Delete overrides at/after occurrence_date: they are irrelevant once we end the series.
    db.execute(
        delete(ExpectedTransactionOverride).where(
            ExpectedTransactionOverride.expected_transaction_id == expected_id,
            ExpectedTransactionOverride.occurrence_date >= occurrence_date,
        )
    )

    if prev_occ is None:
        # No previous occurrence => nothing historical to keep; delete the series row entirely.
        on_series_deleted(
            db,
            before_series,
            family_id=family_id,
            series_id=tx.id,
            actor_user_id=user_id,
        )
        db.delete(tx)
        db.commit()
        return EndFromOccurrenceOut(mode="deleted", expected_id=None, ended_at=None)

    tx.end_date = prev_occ
    on_series_changed(db, before_series, tx, user_id, action="ended")
    db.commit()
    db.refresh(tx)
    return EndFromOccurrenceOut(mode="ended", expected_id=tx.id, ended_at=tx.end_date)


def _build_expected_calendar_items(
    *,
    expected_rows: Sequence[ExpectedTransaction],
    accounts_by_id: dict[int, Account],
    categories_by_id: dict[int, Category],
    override_map: dict[tuple[int, date], ExpectedTransactionOverride],
    range_start: date,
    range_end_exclusive: date,
) -> list[ExpectedCalendarItemOut]:
    items: list[ExpectedCalendarItemOut] = []
    for tx in expected_rows:
        occ_dates = _expected_occurrences_in_range(
            start_date=tx.start_date,
            end_date=tx.end_date,
            end_count=getattr(tx, "end_count", None),
            recurrence=tx.recurrence,
            range_start=range_start,
            range_end_exclusive=range_end_exclusive,
            second_day_of_month=tx.second_day_of_month,
            second_occurrence_month=getattr(tx, "second_occurrence_month", None),
            day_of_month=tx.day_of_month,
        )

        for occ in occ_dates:
            ovr = override_map.get((tx.id, occ))
            if ovr is not None and ovr.cancelled:
                continue

            eff_account_id = (ovr.account_id if ovr is not None and ovr.account_id is not None else tx.account_id)
            eff_kind = (ovr.kind if ovr is not None and ovr.kind is not None else tx.kind)
            eff_amount = (ovr.amount if ovr is not None and ovr.amount is not None else tx.amount)
            eff_description = (ovr.description if ovr is not None and ovr.description is not None else tx.description)
            eff_reimbursable = (
                ovr.reimbursable
                if ovr is not None and ovr.reimbursable is not None
                else bool(getattr(tx, "reimbursable", False))
            )
            eff_category_id = (ovr.category_id if ovr is not None and ovr.category_id is not None else tx.category_id)
            eff_variable = bool(getattr(tx, "variable", False))
            if ovr is not None and getattr(ovr, "variable", None) is not None:
                eff_variable = bool(ovr.variable)
            eff_fg = (
                ovr.fg_color
                if ovr is not None and getattr(ovr, "fg_color", None) is not None
                else getattr(tx, "fg_color", None)
            )
            eff_bg = (
                ovr.bg_color
                if ovr is not None and getattr(ovr, "bg_color", None) is not None
                else getattr(tx, "bg_color", None)
            )

            acc = accounts_by_id.get(eff_account_id)
            if acc is None:
                continue
            cat = categories_by_id.get(eff_category_id) if eff_category_id is not None else None

            eff_date = ovr.moved_to_date if (ovr is not None and ovr.moved_to_date is not None) else occ
            # If moved outside the current range, skip; it will appear when viewing that month.
            if eff_date < range_start or eff_date >= range_end_exclusive:
                continue

            items.append(
                ExpectedCalendarItemOut(
                    expected_transaction_id=tx.id,
                    date=eff_date,
                    occurrence_date=occ,
                    account_id=eff_account_id,
                    account=acc.name,
                    kind=eff_kind,
                    amount=eff_amount,
                    description=eff_description,
                    notes=tx.notes,
                    reimbursable=bool(eff_reimbursable),
                    category_id=eff_category_id,
                    category=cat.name if cat is not None else None,
                    variable=bool(eff_variable),
                    fg_color=eff_fg,
                    bg_color=eff_bg,
                )
            )

    return items


def _dedupe_expected_calendar_items(items: list[ExpectedCalendarItemOut]) -> list[ExpectedCalendarItemOut]:
    """Drop a second copy of the same occurrence, or a second identical bill that day.

    Moving September's Taxes onto October 3 must not draw Taxes twice when
    October 3 already has that same amount, category, and kind.
    """
    seen_occ: set[tuple[int, date]] = set()
    seen_flow: set[tuple[date, Optional[int], TransactionKind, int]] = set()
    unique: list[ExpectedCalendarItemOut] = []
    for it in items:
        occ_key = (int(it.expected_transaction_id), it.occurrence_date)
        if occ_key in seen_occ:
            continue
        flow_key = _pooled_forecast_dedupe_key(it.date, it.category_id, it.kind, it.amount)
        if flow_key in seen_flow:
            continue
        seen_occ.add(occ_key)
        seen_flow.add(flow_key)
        unique.append(it)
    return unique


def _expected_calendar_for_range(db, family_id: int, range_start: date, range_end_exclusive: date) -> list[ExpectedCalendarItemOut]:
    account_rows = db.execute(select(Account).where(Account.family_id == family_id)).scalars().all()
    accounts_by_id: dict[int, Account] = {a.id: a for a in account_rows}

    category_rows = db.execute(select(Category).where(Category.family_id == family_id)).scalars().all()
    categories_by_id: dict[int, Category] = {c.id: c for c in category_rows}

    expected_rows = db.execute(select(ExpectedTransaction).where(ExpectedTransaction.family_id == family_id)).scalars().all()

    overrides = db.execute(
        select(ExpectedTransactionOverride).join(
            ExpectedTransaction,
            ExpectedTransaction.id == ExpectedTransactionOverride.expected_transaction_id,
        ).where(
            ExpectedTransaction.family_id == family_id,
            or_(
                (ExpectedTransactionOverride.occurrence_date >= range_start)
                & (ExpectedTransactionOverride.occurrence_date < range_end_exclusive),
                (ExpectedTransactionOverride.moved_to_date.is_not(None))
                & (ExpectedTransactionOverride.moved_to_date >= range_start)
                & (ExpectedTransactionOverride.moved_to_date < range_end_exclusive),
            ),
        )
    ).scalars().all()

    override_map: dict[tuple[int, date], ExpectedTransactionOverride] = {
        (o.expected_transaction_id, o.occurrence_date): o for o in overrides
    }

    items = _build_expected_calendar_items(
        expected_rows=expected_rows,
        accounts_by_id=accounts_by_id,
        categories_by_id=categories_by_id,
        override_map=override_map,
        range_start=range_start,
        range_end_exclusive=range_end_exclusive,
    )

    # If an override moved an occurrence from a different month into this one, the base
    # occurrence_date will not be generated by _expected_occurrences_in_range() for this month,
    # so we need to surface those moved overrides explicitly.
    expected_by_id: dict[int, ExpectedTransaction] = {t.id: t for t in expected_rows}
    for ovr in overrides:
        if ovr is None or ovr.moved_to_date is None:
            continue
        if ovr.cancelled:
            continue
        if not (range_start <= ovr.moved_to_date < range_end_exclusive):
            continue
        # If the original occurrence is within this range, it is already handled by the
        # normal recurrence iteration above.
        if range_start <= ovr.occurrence_date < range_end_exclusive:
            continue

        tx = expected_by_id.get(ovr.expected_transaction_id)
        if tx is None:
            continue

        eff_account_id = ovr.account_id if ovr.account_id is not None else tx.account_id
        acc = accounts_by_id.get(eff_account_id)
        if acc is None:
            continue

        eff_kind = ovr.kind if ovr.kind is not None else tx.kind
        eff_amount = ovr.amount if ovr.amount is not None else tx.amount
        eff_description = ovr.description if ovr.description is not None else tx.description
        eff_reimbursable = (
            ovr.reimbursable
            if ovr.reimbursable is not None
            else bool(getattr(tx, "reimbursable", False))
        )
        eff_category_id = ovr.category_id if ovr.category_id is not None else tx.category_id
        cat = categories_by_id.get(eff_category_id) if eff_category_id is not None else None
        eff_variable = bool(getattr(tx, "variable", False))
        if getattr(ovr, "variable", None) is not None:
            eff_variable = bool(ovr.variable)
        eff_fg = ovr.fg_color if getattr(ovr, "fg_color", None) is not None else getattr(tx, "fg_color", None)
        eff_bg = ovr.bg_color if getattr(ovr, "bg_color", None) is not None else getattr(tx, "bg_color", None)

        items.append(
            ExpectedCalendarItemOut(
                expected_transaction_id=tx.id,
                date=ovr.moved_to_date,
                occurrence_date=ovr.occurrence_date,
                account_id=eff_account_id,
                account=acc.name,
                kind=eff_kind,
                amount=eff_amount,
                description=eff_description,
                notes=tx.notes,
                reimbursable=bool(eff_reimbursable),
                category_id=eff_category_id,
                category=cat.name if cat is not None else None,
                variable=bool(eff_variable),
                fg_color=eff_fg,
                bg_color=eff_bg,
            )
        )

    items = _dedupe_expected_calendar_items(items)
    items.sort(key=lambda it: (it.date, int(it.expected_transaction_id), it.occurrence_date))
    return items


@app.get("/api/families/{family_id}/expected-calendar", response_model=ExpectedCalendarOut)
def expected_calendar(
    family_id: int,
    month: Annotated[Optional[str], Query(description="Calendar month (YYYY-MM).")] = None,
    start_date: Annotated[Optional[date], Query(description="Inclusive range start (YYYY-MM-DD).")] = None,
    end_date: Annotated[Optional[date], Query(description="Inclusive range end (YYYY-MM-DD).")] = None,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)

    if start_date is not None or end_date is not None:
        if start_date is None or end_date is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="start_date and end_date are required together",
            )
        if end_date < start_date:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="end_date cannot be before start_date")
        if (end_date - start_date).days + 1 > 1100:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Date range cannot exceed 36 months")
        range_start = start_date
        range_end_exclusive = end_date + timedelta(days=1)
        month_out = start_date.strftime("%Y-%m")
    elif month:
        range_start, range_end_exclusive = _month_range(month)
        month_out = month
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="month or start_date and end_date is required",
        )

    items = _expected_calendar_for_range(db, family_id, range_start, range_end_exclusive)
    return ExpectedCalendarOut(month=month_out, items=items)


_LEDGER_MONEY_RE = re.compile(
    r"^\s*\$?\s*(-)?\s*(\d{1,3}(?:,\d{3})*|\d+)(?:\.(\d{1,2}))?\s*$"
)


def _ledger_parse_money(raw: Optional[str]) -> Optional[Decimal]:
    if raw is None:
        return None
    text_v = str(raw).strip()
    if not text_v:
        return None
    m = _LEDGER_MONEY_RE.match(text_v)
    if not m:
        return None
    sign = -1 if m.group(1) else 1
    whole = m.group(2).replace(",", "")
    frac = m.group(3) or "0"
    if len(frac) == 1:
        frac = frac + "0"
    try:
        return (Decimal(whole) + Decimal(frac) / Decimal(100)) * sign
    except Exception:
        return None


def _ledger_amount_cents(amount: Decimal) -> int:
    return int(round(abs(Decimal(amount)) * 100))


def _family_ledger_history_start(db, family_id: int) -> Optional[date]:
    """Earliest date BalanceWhiz can hold for this family (not an arbitrary N-month cut)."""
    candidates: list[date] = []
    balance_start = _family_balance_start_date(db, family_id)
    if balance_start is not None:
        candidates.append(balance_start)
    tx_min = db.execute(
        select(func.min(Transaction.date)).where(Transaction.family_id == family_id)
    ).scalar_one_or_none()
    if tx_min is not None:
        candidates.append(tx_min)
    exp_min = db.execute(
        select(func.min(ExpectedTransaction.start_date)).where(ExpectedTransaction.family_id == family_id)
    ).scalar_one_or_none()
    if exp_min is not None:
        candidates.append(exp_min)
    if not candidates:
        return None
    return min(candidates)


def _ledger_horizon_end(today: date) -> date:
    try:
        return today.replace(year=today.year + OPEN_SERIES_FORWARD_YEARS)
    except ValueError:
        # Feb 29 → Feb 28 in non-leap target year
        return date(today.year + OPEN_SERIES_FORWARD_YEARS, today.month, 28)


def _ledger_encode_cursor(payload: dict) -> str:
    raw = json.dumps(payload, separators=(",", ":"), default=str)
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def _ledger_decode_cursor(cursor: str) -> dict:
    try:
        pad = "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(cursor + pad)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("cursor must be an object")
        return data
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid cursor") from exc


def _ledger_item_sort_key(item: TransactionLedgerItemOut, *, today: date, when: str):
    type_rank = 0 if item.row_type == "actual" else 1
    tid = int(item.id or 0) if item.row_type == "actual" else int(item.expected_transaction_id or 0)
    occ = item.occurrence_date or item.date
    if when == "upcoming":
        return (0, item.date.toordinal(), type_rank, tid, occ.toordinal())
    if when == "past":
        # Descending date: negate ordinals inside a single ascending tuple.
        return (0, -item.date.toordinal(), type_rank, -tid, -occ.toordinal())
    # all: closest to today first, then past before future on ties, then date.
    dist = abs((item.date - today).days)
    side = 0 if item.date <= today else 1
    return (dist, side, item.date.toordinal(), type_rank, tid, occ.toordinal())


def _ledger_cursor_payload(item: TransactionLedgerItemOut, *, today: date, when: str) -> dict:
    key = _ledger_item_sort_key(item, today=today, when=when)
    return {
        "when": when,
        "k": list(key),
        "t": item.row_type,
        "d": item.date.isoformat(),
        "i": item.id if item.row_type == "actual" else item.expected_transaction_id,
        "o": (item.occurrence_date or item.date).isoformat() if item.row_type == "expected" else None,
    }


def _ledger_after_cursor(item: TransactionLedgerItemOut, cursor: dict, *, today: date, when: str) -> bool:
    if cursor.get("when") and cursor.get("when") != when:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cursor does not match when filter")
    key = _ledger_item_sort_key(item, today=today, when=when)
    ckey = cursor.get("k")
    if not isinstance(ckey, list):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid cursor")
    try:
        ckey_t = tuple(ckey)
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid cursor") from exc
    return key > ckey_t


def _ledger_text_haystack(description: str, notes: Optional[str], category: Optional[str]) -> str:
    parts = [description or "", notes or "", category or ""]
    return " ".join(parts).lower()


def _ledger_q_is_pure_money(q: str) -> bool:
    return bool(q and _LEDGER_MONEY_RE.match(str(q).strip()))


def _ledger_amount_matches(cents: int, target: Decimal, amount_mode: str) -> bool:
    target_cents = _ledger_amount_cents(target)
    if amount_mode == "approx":
        return abs(cents - target_cents) <= 100
    return cents == target_cents


def _ledger_matches_filters(
    *,
    description: str,
    notes: Optional[str],
    category: Optional[str],
    amount: Decimal,
    kind: TransactionKind,
    q: str,
    q_as_money: Optional[Decimal],
    amount_filter: Optional[Decimal],
    amount_min: Optional[Decimal],
    amount_max: Optional[Decimal],
    amount_mode: str,
    kind_filter: str,
) -> bool:
    kind_val = kind.value if isinstance(kind, TransactionKind) else str(kind)
    if kind_filter != "all" and kind_val != kind_filter:
        return False
    cents = _ledger_amount_cents(amount)
    abs_amt = abs(Decimal(amount))
    if amount_min is not None and abs_amt < abs(amount_min):
        return False
    if amount_max is not None and abs_amt > abs(amount_max):
        return False
    if amount_filter is not None and not _ledger_amount_matches(cents, amount_filter, amount_mode):
        return False
    text_q = (q or "").strip().lower()
    if not text_q:
        return True
    if _ledger_q_is_pure_money(q) and q_as_money is not None:
        # Amount already applied via amount_filter when provided; else match from q.
        if amount_filter is not None:
            return True
        return _ledger_amount_matches(cents, q_as_money, amount_mode)
    return text_q in _ledger_text_haystack(description, notes, category)


def _ledger_day_flags(db, family_id: int, days: set[date]) -> tuple[set[date], set[date]]:
    if not days:
        return set(), set()
    recon = set(
        db.execute(
            select(ReconciledDay.date).where(
                ReconciledDay.family_id == family_id,
                ReconciledDay.reconciled == True,  # noqa: E712
                ReconciledDay.date.in_(days),
            )
        )
        .scalars()
        .all()
    )
    adjusted = set(
        db.execute(
            select(VerifiedBalance.date).where(
                VerifiedBalance.family_id == family_id,
                VerifiedBalance.date.in_(days),
            )
        )
        .scalars()
        .all()
    )
    return recon, adjusted


def _ledger_rows_for_inclusive_range(
    db,
    family_id: int,
    range_start: date,
    range_end: date,
    *,
    source: str,
    kind_filter: str,
    q: str,
    q_as_money: Optional[Decimal],
    amount_filter: Optional[Decimal],
    amount_min: Optional[Decimal],
    amount_max: Optional[Decimal],
    amount_mode: str,
    category_id: Optional[int],
    recurrence: Optional[str],
    series_by_id: dict[int, ExpectedTransaction],
) -> list[TransactionLedgerItemOut]:
    if range_end < range_start:
        return []
    range_end_exclusive = range_end + timedelta(days=1)
    match_kwargs = dict(
        q=q,
        q_as_money=q_as_money,
        amount_filter=amount_filter,
        amount_min=amount_min,
        amount_max=amount_max,
        amount_mode=amount_mode,
        kind_filter=kind_filter,
    )
    actual_items: list[TransactionLedgerItemOut] = []
    if source in ("all", "one_time") and not recurrence:
        stmt = (
            select(Transaction, Category.name.label("category_name"))
            .join(Category, Category.id == Transaction.category_id, isouter=True)
            .where(
                Transaction.family_id == family_id,
                Transaction.date >= range_start,
                Transaction.date < range_end_exclusive,
            )
        )
        if kind_filter in ("income", "expense"):
            stmt = stmt.where(Transaction.kind == TransactionKind(kind_filter))
        if category_id is not None:
            if category_id == 0:
                stmt = stmt.where(Transaction.category_id.is_(None))
            else:
                stmt = stmt.where(Transaction.category_id == category_id)
        rows = db.execute(stmt).all()
        for tx, category_name in rows:
            if not _ledger_matches_filters(
                description=tx.description or "",
                notes=tx.notes,
                category=category_name,
                amount=tx.amount,
                kind=tx.kind,
                **match_kwargs,
            ):
                continue
            actual_items.append(
                TransactionLedgerItemOut(
                    row_type="actual",
                    date=tx.date,
                    occurrence_date=None,
                    id=tx.id,
                    expected_transaction_id=None,
                    account_id=None,
                    account=None,
                    kind=tx.kind,
                    amount=tx.amount,
                    description=tx.description or "",
                    notes=tx.notes,
                    category_id=tx.category_id,
                    category=category_name,
                    recurrence=None,
                    variable=False,
                    reimbursable=bool(getattr(tx, "reimbursable", False)),
                    fg_color=getattr(tx, "fg_color", None),
                    bg_color=getattr(tx, "bg_color", None),
                )
            )

    expected_items: list[TransactionLedgerItemOut] = []
    if source in ("all", "recurring"):
        cal_items = _expected_calendar_for_range(db, family_id, range_start, range_end_exclusive)
        # Flow-key dedupe against actuals in this chunk (same rule as Forecast calendar).
        flow_keys = {
            _pooled_forecast_dedupe_key(it.date, it.category_id, it.kind, it.amount) for it in actual_items
        }
        # Also claim keys for actuals that did not match text filters but still occupy the day,
        # so we do not show a planned twin the calendar would hide.
        if source == "all":
            all_actual_rows = db.execute(
                select(Transaction).where(
                    Transaction.family_id == family_id,
                    Transaction.date >= range_start,
                    Transaction.date < range_end_exclusive,
                )
            ).scalars().all()
            for tx in all_actual_rows:
                flow_keys.add(_pooled_forecast_dedupe_key(tx.date, tx.category_id, tx.kind, tx.amount))

        for it in cal_items:
            flow = _pooled_forecast_dedupe_key(it.date, it.category_id, it.kind, it.amount)
            if flow in flow_keys:
                continue
            flow_keys.add(flow)
            series = series_by_id.get(int(it.expected_transaction_id))
            if recurrence and (series is None or str(series.recurrence.value) != recurrence):
                continue
            if category_id is not None:
                cid = it.category_id
                if category_id == 0:
                    if cid is not None:
                        continue
                elif cid != category_id:
                    continue
            if not _ledger_matches_filters(
                description=it.description or "",
                notes=it.notes,
                category=it.category,
                amount=it.amount,
                kind=it.kind,
                **match_kwargs,
            ):
                continue
            expected_items.append(
                TransactionLedgerItemOut(
                    row_type="expected",
                    date=it.date,
                    occurrence_date=it.occurrence_date,
                    id=None,
                    expected_transaction_id=it.expected_transaction_id,
                    account_id=it.account_id,
                    account=it.account,
                    kind=it.kind,
                    amount=it.amount,
                    description=it.description or "",
                    notes=it.notes,
                    category_id=it.category_id,
                    category=it.category,
                    recurrence=series.recurrence if series is not None else None,
                    variable=bool(it.variable),
                    reimbursable=bool(it.reimbursable),
                    fg_color=it.fg_color,
                    bg_color=it.bg_color,
                )
            )

    out = actual_items + expected_items
    days = {r.date for r in out}
    recon, adjusted = _ledger_day_flags(db, family_id, days)
    for r in out:
        r.day_reconciled = r.date in recon
        r.day_adjusted = r.date in adjusted
    return out


def _iter_ledger_date_chunks(range_start: date, range_end: date, *, descending: bool):
    if range_end < range_start:
        return
    if descending:
        chunk_end = range_end
        while chunk_end >= range_start:
            chunk_start = max(range_start, chunk_end - timedelta(days=LEDGER_CHUNK_DAYS - 1))
            yield chunk_start, chunk_end
            if chunk_start <= range_start:
                break
            chunk_end = chunk_start - timedelta(days=1)
    else:
        chunk_start = range_start
        while chunk_start <= range_end:
            chunk_end = min(range_end, chunk_start + timedelta(days=LEDGER_CHUNK_DAYS - 1))
            yield chunk_start, chunk_end
            if chunk_end >= range_end:
                break
            chunk_start = chunk_end + timedelta(days=1)


def _collect_ledger_page(
    db,
    family_id: int,
    *,
    when: str,
    history_start: date,
    horizon_end: date,
    today: date,
    source: str,
    kind_filter: str,
    q: str,
    q_as_money: Optional[Decimal],
    amount_filter: Optional[Decimal],
    amount_min: Optional[Decimal],
    amount_max: Optional[Decimal],
    amount_mode: str,
    category_id: Optional[int],
    recurrence: Optional[str],
    limit: int,
    cursor: Optional[dict],
) -> tuple[list[TransactionLedgerItemOut], Optional[str]]:
    series_rows = list(
        db.execute(select(ExpectedTransaction).where(ExpectedTransaction.family_id == family_id)).scalars().all()
    )
    series_by_id = {int(s.id): s for s in series_rows}
    range_kwargs = dict(
        source=source,
        kind_filter=kind_filter,
        q=q,
        q_as_money=q_as_money,
        amount_filter=amount_filter,
        amount_min=amount_min,
        amount_max=amount_max,
        amount_mode=amount_mode,
        category_id=category_id,
        recurrence=recurrence,
        series_by_id=series_by_id,
    )

    if when == "past":
        scan_start, scan_end, descending = history_start, today - timedelta(days=1), True
        if scan_end < scan_start:
            return [], None
    elif when == "upcoming":
        scan_start, scan_end, descending = today, horizon_end, False
    else:
        scan_start, scan_end, descending = history_start, horizon_end, False

    collected: list[TransactionLedgerItemOut] = []
    seen: set[tuple] = set()

    def _row_id(item: TransactionLedgerItemOut) -> tuple:
        if item.row_type == "actual":
            return ("a", int(item.id or 0))
        return ("e", int(item.expected_transaction_id or 0), (item.occurrence_date or item.date).isoformat())

    if when == "all":
        # Expand a growing window around today so page 1 is recent without loading all history.
        window = 45
        max_span = max((horizon_end - history_start).days, 1)
        while True:
            win_start = max(history_start, today - timedelta(days=window))
            win_end = min(horizon_end, today + timedelta(days=window))
            rows = _ledger_rows_for_inclusive_range(db, family_id, win_start, win_end, **range_kwargs)
            for item in rows:
                rid = _row_id(item)
                if rid in seen:
                    continue
                if cursor is not None and not _ledger_after_cursor(item, cursor, today=today, when=when):
                    continue
                seen.add(rid)
                collected.append(item)
            collected.sort(key=lambda it: _ledger_item_sort_key(it, today=today, when=when))
            if len(collected) > limit:
                page = collected[:limit]
                return page, _ledger_encode_cursor(_ledger_cursor_payload(page[-1], today=today, when=when))
            if win_start == history_start and win_end == horizon_end:
                break
            if window >= max_span:
                # Next pass uses the full span via the win_* clamp above.
                window = max_span
                if win_start == history_start and win_end == horizon_end:
                    break
                # Force one full-range pass when doubling never reaches both bounds in one step.
                rows = _ledger_rows_for_inclusive_range(
                    db, family_id, history_start, horizon_end, **range_kwargs
                )
                for item in rows:
                    rid = _row_id(item)
                    if rid in seen:
                        continue
                    if cursor is not None and not _ledger_after_cursor(item, cursor, today=today, when=when):
                        continue
                    seen.add(rid)
                    collected.append(item)
                collected.sort(key=lambda it: _ledger_item_sort_key(it, today=today, when=when))
                break
            window = min(window * 2, max_span)
        page = collected[:limit]
        next_cursor = None
        if len(collected) > limit:
            next_cursor = _ledger_encode_cursor(_ledger_cursor_payload(page[-1], today=today, when=when))
        return page, next_cursor

    for chunk_start, chunk_end in _iter_ledger_date_chunks(scan_start, scan_end, descending=descending):
        rows = _ledger_rows_for_inclusive_range(db, family_id, chunk_start, chunk_end, **range_kwargs)
        rows.sort(key=lambda it: _ledger_item_sort_key(it, today=today, when=when))
        for item in rows:
            rid = _row_id(item)
            if rid in seen:
                continue
            if cursor is not None and not _ledger_after_cursor(item, cursor, today=today, when=when):
                continue
            seen.add(rid)
            collected.append(item)
            if len(collected) > limit:
                page = collected[:limit]
                return page, _ledger_encode_cursor(_ledger_cursor_payload(page[-1], today=today, when=when))

    return collected[:limit], None


@app.get("/api/families/{family_id}/transaction-ledger", response_model=TransactionLedgerOut)
def transaction_ledger(
    family_id: int,
    q: Annotated[str, Query(description="Search description, notes, category; pure money also matches amount.")] = "",
    amount: Annotated[
        Optional[Decimal],
        Query(description="Optional absolute dollar amount filter (exact or approx via amount_mode)."),
    ] = None,
    amount_min: Annotated[Optional[Decimal], Query(description="Optional minimum absolute amount.")] = None,
    amount_max: Annotated[Optional[Decimal], Query(description="Optional maximum absolute amount.")] = None,
    amount_mode: Annotated[Literal["exact", "approx"], Query()] = "exact",
    when: Annotated[Literal["all", "past", "upcoming"], Query()] = "all",
    kind: Annotated[Literal["all", "income", "expense"], Query()] = "all",
    source: Annotated[Literal["all", "one_time", "recurring"], Query()] = "all",
    category_id: Annotated[
        Optional[int],
        Query(description="Category id filter; 0 means uncategorized."),
    ] = None,
    recurrence: Annotated[
        Optional[str],
        Query(description="Recurrence filter (implies recurring source)."),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=LEDGER_MAX_LIMIT)] = LEDGER_DEFAULT_LIMIT,
    cursor: Annotated[Optional[str], Query(description="Opaque next_cursor from a prior page.")] = None,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """Paginated, searchable ledger of posted txs + Forecast effective expected occurrences.

    History extends to the family's earliest available data (account starting balance /
    earliest series or posted tx) — not an arbitrary N-month cut. Open-ended series
    expand forward only through ``horizon_end`` (today + OPEN_SERIES_FORWARD_YEARS).
    """
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)

    today = datetime.utcnow().date()
    history_start = _family_ledger_history_start(db, family_id)
    if history_start is None:
        history_start = today
    horizon_end = _ledger_horizon_end(today)
    if history_start > horizon_end:
        history_start = horizon_end

    cursor_data = _ledger_decode_cursor(cursor) if cursor else None
    q_as_money = _ledger_parse_money(q)
    amount_filter = abs(amount) if amount is not None else None
    min_amt = abs(amount_min) if amount_min is not None else None
    max_amt = abs(amount_max) if amount_max is not None else None
    rec = str(recurrence).strip() if recurrence else None
    if rec == "all":
        rec = None
    if rec:
        try:
            Recurrence(rec)
        except Exception as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid recurrence") from exc
        if source == "all":
            source = "recurring"

    items, next_cursor = _collect_ledger_page(
        db,
        family_id,
        when=when,
        history_start=history_start,
        horizon_end=horizon_end,
        today=today,
        source=source,
        kind_filter=kind,
        q=q or "",
        q_as_money=q_as_money,
        amount_filter=amount_filter,
        amount_min=min_amt,
        amount_max=max_amt,
        amount_mode=amount_mode,
        category_id=category_id,
        recurrence=rec,
        limit=limit,
        cursor=cursor_data,
    )

    return TransactionLedgerOut(
        items=items,
        next_cursor=next_cursor,
        history_start=history_start,
        horizon_end=horizon_end,
        open_series_horizon_years=OPEN_SERIES_FORWARD_YEARS,
        today=today,
    )


@app.get("/api/families/{family_id}/reports/category-totals", response_model=CategoryTotalsReportOut)
def category_totals_report(
    family_id: int,
    start_date: Annotated[date, Query(description="Inclusive range start (YYYY-MM-DD).")],
    end_date: Annotated[date, Query(description="Inclusive range end (YYYY-MM-DD).")],
    mode: Annotated[Literal["actual", "actual_plus_estimated"], Query()] = "actual",
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """
    Totals by category over a date range. ``actual_plus_estimated`` uses posted transactions
    through ``as_of`` (UTC calendar date) and scheduled expected occurrences after ``as_of``
    through ``end_date`` (same rules as expected-calendar).
    """
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)

    if end_date < start_date:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="end_date cannot be before start_date")
    span_days = (end_date - start_date).days + 1
    if span_days > 4000:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Date range cannot exceed 4000 days")

    as_of = datetime.utcnow().date()
    range_end_exclusive = end_date + timedelta(days=1)

    agg: dict[Optional[int], dict[str, object]] = defaultdict(
        lambda: {
            "name": "Select Category",
            "income_actual": Decimal("0"),
            "expense_actual": Decimal("0"),
            "income_estimated": Decimal("0"),
            "expense_estimated": Decimal("0"),
        }
    )

    def add_actual_row(category_id: Optional[int], category_name: str, kind: TransactionKind, amount: Decimal) -> None:
        bucket = agg[category_id]
        bucket["name"] = category_name
        if kind == TransactionKind.income:
            bucket["income_actual"] = bucket["income_actual"] + amount  # type: ignore[operator]
        else:
            bucket["expense_actual"] = bucket["expense_actual"] + amount  # type: ignore[operator]

    def add_estimated_row(category_id: Optional[int], category_name: str, kind: TransactionKind, amount: Decimal) -> None:
        bucket = agg[category_id]
        bucket["name"] = category_name
        if kind == TransactionKind.income:
            bucket["income_estimated"] = bucket["income_estimated"] + amount  # type: ignore[operator]
        else:
            bucket["expense_estimated"] = bucket["expense_estimated"] + amount  # type: ignore[operator]

    # --- Actual transactions (always the portion through min(end_date, as_of)) ---
    actual_end_inclusive = min(end_date, as_of)
    actual_end_exclusive = actual_end_inclusive + timedelta(days=1)
    if start_date <= actual_end_inclusive:
        tx_rows = db.execute(
            select(Transaction, Category.name.label("category_name"))
            .join(Category, Category.id == Transaction.category_id, isouter=True)
            .where(
                Transaction.family_id == family_id,
                Transaction.date >= start_date,
                Transaction.date < actual_end_exclusive,
            )
        ).all()
        for tx, category_name in tx_rows:
            nm = category_name or "Select Category"
            add_actual_row(tx.category_id, nm, tx.kind, tx.amount)

    # --- Estimated expected occurrences (only in actual_plus_estimated, future slice) ---
    if mode == "actual_plus_estimated":
        estimate_start = max(start_date, as_of + timedelta(days=1))
        if estimate_start <= end_date:
            account_rows = db.execute(select(Account).where(Account.family_id == family_id)).scalars().all()
            accounts_by_id: dict[int, Account] = {a.id: a for a in account_rows}

            category_rows = db.execute(select(Category).where(Category.family_id == family_id)).scalars().all()
            categories_by_id: dict[int, Category] = {c.id: c for c in category_rows}

            expected_rows = db.execute(select(ExpectedTransaction).where(ExpectedTransaction.family_id == family_id)).scalars().all()

            overrides = db.execute(
                select(ExpectedTransactionOverride).join(
                    ExpectedTransaction,
                    ExpectedTransaction.id == ExpectedTransactionOverride.expected_transaction_id,
                ).where(ExpectedTransaction.family_id == family_id)
            ).scalars().all()
            override_map: dict[tuple[int, date], ExpectedTransactionOverride] = {
                (o.expected_transaction_id, o.occurrence_date): o for o in overrides
            }

            est_items = _build_expected_calendar_items(
                expected_rows=expected_rows,
                accounts_by_id=accounts_by_id,
                categories_by_id=categories_by_id,
                override_map=override_map,
                range_start=estimate_start,
                range_end_exclusive=range_end_exclusive,
            )
            for it in est_items:
                nm = it.category or "Select Category"
                add_estimated_row(it.category_id, nm, it.kind, it.amount)

    lines: list[CategoryTotalsLineOut] = []
    sum_income_actual = Decimal("0")
    sum_expense_actual = Decimal("0")
    sum_income_estimated = Decimal("0")
    sum_expense_estimated = Decimal("0")

    for cid in sorted(agg.keys(), key=lambda x: (x is None, x or 0)):
        b = agg[cid]
        ia = b["income_actual"]  # type: ignore[assignment]
        ea = b["expense_actual"]  # type: ignore[assignment]
        ie = b["income_estimated"]  # type: ignore[assignment]
        ee = b["expense_estimated"]  # type: ignore[assignment]
        nm = str(b["name"])
        lines.append(
            CategoryTotalsLineOut(
                category_id=cid,
                category_name=nm,
                income_actual=ia,
                expense_actual=ea,
                income_estimated=ie,
                expense_estimated=ee,
            )
        )
        sum_income_actual += ia
        sum_expense_actual += ea
        sum_income_estimated += ie
        sum_expense_estimated += ee

    # Hide categories with all zeros (shouldn't happen often)
    lines = [ln for ln in lines if any((ln.income_actual, ln.expense_actual, ln.income_estimated, ln.expense_estimated))]

    lines.sort(
        key=lambda ln: (ln.expense_actual + ln.expense_estimated + ln.income_actual + ln.income_estimated),
        reverse=True,
    )

    warnings = _verified_balance_report_warnings(db=db, family_id=family_id, start_date=start_date, end_date=end_date)

    return CategoryTotalsReportOut(
        start_date=start_date,
        end_date=end_date,
        mode=mode,
        as_of=as_of,
        lines=lines,
        sum_income_actual=sum_income_actual,
        sum_expense_actual=sum_expense_actual,
        sum_income_estimated=sum_income_estimated,
        sum_expense_estimated=sum_expense_estimated,
        verified_balance_warnings=warnings,
    )


def _last_day_of_month(year: int, month: int) -> int:
    # Avoids external date libs; clamps to the last day when a month is shorter.
    import calendar

    return calendar.monthrange(year, month)[1]


def _add_months(d: date, months: int) -> date:
    # Adds months, clamping the day-of-month to keep the date valid.
    total_months = (d.year * 12 + (d.month - 1)) + months
    new_year = total_months // 12
    new_month = (total_months % 12) + 1
    new_day = min(d.day, _last_day_of_month(new_year, new_month))
    return date(new_year, new_month, new_day)


def _date_on_day_in_month(year: int, month: int, day: int) -> date:
    last = _last_day_of_month(year, month)
    return date(year, month, min(day, last))


def _resolved_recurrence_day(start_date: date, day_of_month: Optional[int]) -> int:
    """Stored recurrence day. A null column means the series still uses start_date.day."""
    if day_of_month is None:
        return int(start_date.day)
    return int(day_of_month)


def _day_of_month_column(start_date: date, rule_day: int) -> Optional[int]:
    """Store the rule day only when it is not already start_date.day."""
    if int(rule_day) == int(start_date.day):
        return None
    return int(rule_day)


def _recurrence_slot_for_occurrence(
    *,
    start_date: date,
    day_of_month: Optional[int],
    second_day_of_month: Optional[int],
    occurrence_date: date,
) -> str:
    """Which stored day produced this generated date, after month-end clamping."""
    rule_day = _resolved_recurrence_day(start_date, day_of_month)
    landed_first = _date_on_day_in_month(occurrence_date.year, occurrence_date.month, rule_day)
    if second_day_of_month is None:
        return "first"
    landed_second = _date_on_day_in_month(occurrence_date.year, occurrence_date.month, int(second_day_of_month))
    if occurrence_date == landed_second and landed_second != landed_first:
        return "second"
    return "first"


def _date_matches_yearly_anchor(occurrence: date, month: Optional[int], day: Optional[int]) -> bool:
    if month is None or day is None:
        return False
    return occurrence == _date_on_day_in_month(occurrence.year, int(month), int(day))


def _semiannual_future_anchors(
    *,
    start_date: date,
    day_of_month: Optional[int],
    second_day_of_month: Optional[int],
    second_occurrence_month: Optional[int],
    occurrence_date: date,
    effective_start_date: Optional[date],
    proposed_second_day: Optional[int],
    proposed_second_month: Optional[int],
) -> tuple[date, int, Optional[int], Optional[int]]:
    """Return (series start, first day, second day, second month) after this-and-future.

    The first anchor's month is the series start month. Beginning the future
    series on the other yearly date must keep that other date, not copy the
    old October day forward next to the new one.
    """
    first_day = _resolved_recurrence_day(start_date, day_of_month)
    first_month = start_date.month
    on_first = _date_matches_yearly_anchor(occurrence_date, first_month, first_day)
    on_second = _date_matches_yearly_anchor(occurrence_date, second_occurrence_month, second_day_of_month)
    moved_to = effective_start_date

    if on_second and not on_first and second_occurrence_month is not None and second_day_of_month is not None:
        landing = moved_to if moved_to is not None else occurrence_date
        proposed_is_this_anchor = proposed_second_month is None or proposed_second_day is None or (
            int(proposed_second_month) == int(second_occurrence_month)
            and int(proposed_second_day) == int(second_day_of_month)
        ) or (
            int(proposed_second_month) == landing.month and int(proposed_second_day) == landing.day
        )
        if proposed_is_this_anchor:
            other_month, other_day = first_month, first_day
        else:
            other_month, other_day = int(proposed_second_month), int(proposed_second_day)
        return landing, landing.day, other_day, other_month

    new_start = moved_to if moved_to is not None else occurrence_date
    rule_day = moved_to.day if moved_to is not None else first_day
    second_day = proposed_second_day if proposed_second_day is not None else second_day_of_month
    second_month = proposed_second_month if proposed_second_month is not None else second_occurrence_month
    return new_start, rule_day, second_day, second_month


def _future_recurrence_after_apply(
    *,
    start_date: date,
    day_of_month: Optional[int],
    second_day_of_month: Optional[int],
    occurrence_date: date,
    effective_start_date: Optional[date],
    proposed_second_day: Optional[int],
    occurrence_uses_second_slot: bool,
) -> tuple[date, int, Optional[int]]:
    """Return (effective start, first recurrence day, second recurrence day).

    The occurrence date is where "this and future" begins. It becomes a new
    recurrence day only when the user changed the date field.
    """
    original_day = _resolved_recurrence_day(start_date, day_of_month)
    if effective_start_date is None:
        new_second = proposed_second_day if proposed_second_day is not None else second_day_of_month
        return occurrence_date, original_day, new_second

    slot = "first"
    if occurrence_uses_second_slot:
        slot = _recurrence_slot_for_occurrence(
            start_date=start_date,
            day_of_month=day_of_month,
            second_day_of_month=second_day_of_month,
            occurrence_date=occurrence_date,
        )
    if slot == "second":
        new_second = effective_start_date.day
        if (
            proposed_second_day is not None
            and second_day_of_month is not None
            and int(proposed_second_day) != int(second_day_of_month)
        ):
            new_second = int(proposed_second_day)
        return effective_start_date, original_day, new_second

    new_second = proposed_second_day if proposed_second_day is not None else second_day_of_month
    return effective_start_date, effective_start_date.day, new_second


def _iter_month_step_occurrences(start_date: date, series_end_date: Optional[date], day: int, step_months: int):
    """Every step_months from the start month, clamped from the stored day each time."""
    year, month = start_date.year, start_date.month
    for _ in range(2400):
        occurred = _date_on_day_in_month(year, month, day)
        if series_end_date is not None and occurred > series_end_date:
            return
        if occurred >= start_date:
            yield occurred
        index = (year * 12 + (month - 1)) + step_months
        year = index // 12
        month = (index % 12) + 1


def _iter_twice_monthly_occurrences(
    start_date: date,
    series_end_date: Optional[date],
    day1: int,
    day2: int,
):
    """Chronological occurrences on two fixed calendar days each month (day-of-month 1–31, clamped)."""
    y, m = start_date.year, start_date.month
    for _ in range(2400):
        for d in sorted({_date_on_day_in_month(y, m, day1), _date_on_day_in_month(y, m, day2)}):
            if d < start_date:
                continue
            if series_end_date is not None and d > series_end_date:
                return
            yield d
        if m == 12:
            y, m = y + 1, 1
        else:
            m += 1


def _semiannual_anchor_pair(
    start_date: date,
    second_day_of_month: Optional[int],
    second_occurrence_month: Optional[int],
    day_of_month: Optional[int] = None,
) -> tuple[int, int, int, int]:
    """Return (month1, day1, month2, day2) for twice-yearly schedules."""
    m1, d1 = start_date.month, _resolved_recurrence_day(start_date, day_of_month)
    if second_occurrence_month is not None and second_day_of_month is not None:
        return m1, d1, int(second_occurrence_month), int(second_day_of_month)
    legacy = _add_months(start_date, 6)
    return m1, d1, legacy.month, legacy.day


def _iter_twice_yearly_occurrences(
    start_date: date,
    series_end_date: Optional[date],
    month1: int,
    day1: int,
    month2: int,
    day2: int,
):
    """Chronological occurrences on two fixed (month, day) anchors each calendar year."""
    y = start_date.year
    for _ in range(400):
        for d in sorted(
            {_date_on_day_in_month(y, month1, day1), _date_on_day_in_month(y, month2, day2)}
        ):
            if d < start_date:
                continue
            if series_end_date is not None and d > series_end_date:
                return
            yield d
        y += 1


def _second_occurrence_fields_for_recurrence(
    recurrence: Recurrence,
    *,
    second_day_of_month: Optional[int],
    second_occurrence_month: Optional[int],
) -> tuple[Optional[int], Optional[int]]:
    if recurrence == Recurrence.twice_monthly:
        return second_day_of_month, None
    if recurrence == Recurrence.semiannual:
        return second_day_of_month, second_occurrence_month
    return None, None


def _expected_occurrences_in_range(
    *,
    start_date: date,
    end_date: Optional[date],
    end_count: Optional[int] = None,
    recurrence: Recurrence,
    range_start: date,
    range_end_exclusive: date,
    second_day_of_month: Optional[int] = None,
    second_occurrence_month: Optional[int] = None,
    day_of_month: Optional[int] = None,
) -> list[date]:
    if end_count is not None and end_count < 1:
        return []

    def _iter_occurrences():
        n = 0
        if recurrence == Recurrence.once:
            yield start_date
            return

        if recurrence == Recurrence.weekly:
            current_w = start_date
            for _ in range(2400):
                if end_date is not None and current_w > end_date:
                    return
                n += 1
                if end_count is not None and n > end_count:
                    return
                yield current_w
                current_w += timedelta(days=7)
            return

        if recurrence == Recurrence.biweekly:
            current_b = start_date
            for _ in range(2400):
                if end_date is not None and current_b > end_date:
                    return
                n += 1
                if end_count is not None and n > end_count:
                    return
                yield current_b
                current_b += timedelta(days=14)
            return

        if recurrence == Recurrence.twice_monthly:
            if second_day_of_month is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="second_day_of_month is required for twice monthly recurrence",
                )
            rule_day = _resolved_recurrence_day(start_date, day_of_month)
            for d in _iter_twice_monthly_occurrences(start_date, end_date, rule_day, second_day_of_month):
                n += 1
                if end_count is not None and n > end_count:
                    return
                yield d
            return

        if recurrence == Recurrence.bimonthly:
            for d in _iter_twice_monthly_occurrences(start_date, end_date, 15, 31):
                n += 1
                if end_count is not None and n > end_count:
                    return
                yield d
            return

        if recurrence == Recurrence.semiannual:
            m1, d1, m2, d2 = _semiannual_anchor_pair(
                start_date, second_day_of_month, second_occurrence_month, day_of_month
            )
            for d in _iter_twice_yearly_occurrences(start_date, end_date, m1, d1, m2, d2):
                n += 1
                if end_count is not None and n > end_count:
                    return
                yield d
            return

        if recurrence == Recurrence.monthly:
            step_months = 1
        elif recurrence == Recurrence.quarterly:
            step_months = 3
        elif recurrence == Recurrence.yearly:
            step_months = 12
        else:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unsupported recurrence")

        rule_day = _resolved_recurrence_day(start_date, day_of_month)
        for d in _iter_month_step_occurrences(start_date, end_date, rule_day, step_months):
            n += 1
            if end_count is not None and n > end_count:
                return
            yield d

    out: list[date] = []
    for d in _iter_occurrences():
        if d >= range_end_exclusive:
            break
        if d >= range_start:
            out.append(d)
    return out


def _override_map_for_expected_ids(db, expected_ids: list[int]) -> dict[tuple[int, date], ExpectedTransactionOverride]:
    if not expected_ids:
        return {}
    rows = db.execute(
        select(ExpectedTransactionOverride).where(ExpectedTransactionOverride.expected_transaction_id.in_(expected_ids))
    ).scalars().all()
    return {(o.expected_transaction_id, o.occurrence_date): o for o in rows}


def _next_occurrence_snapshot_on_or_after(
    *,
    tx: ExpectedTransaction,
    on_or_after: date,
    override_by_key: dict[tuple[int, date], ExpectedTransactionOverride],
) -> Optional[tuple[date, date, Decimal, bool, TransactionKind, str]]:
    """
    First occurrence on or after on_or_after (by display/cash-flow date).
    Returns (display_date, scheduled_occurrence_date, amount, variable, kind, description) or None.
    Matches expected-calendar override rules.
    """
    horizon_end = on_or_after + timedelta(days=1100)
    occ_dates = _expected_occurrences_in_range(
        start_date=tx.start_date,
        end_date=tx.end_date,
        end_count=getattr(tx, "end_count", None),
        recurrence=tx.recurrence,
        range_start=tx.start_date,
        range_end_exclusive=horizon_end,
        second_day_of_month=tx.second_day_of_month,
        second_occurrence_month=getattr(tx, "second_occurrence_month", None),
        day_of_month=tx.day_of_month,
    )
    for occ in occ_dates:
        ovr = override_by_key.get((tx.id, occ))
        if ovr is not None and ovr.cancelled:
            continue
        eff_date = ovr.moved_to_date if (ovr is not None and ovr.moved_to_date is not None) else occ
        if eff_date < on_or_after:
            continue
        eff_amount = ovr.amount if (ovr is not None and ovr.amount is not None) else tx.amount
        eff_kind = ovr.kind if (ovr is not None and ovr.kind is not None) else tx.kind
        eff_description = ovr.description if (ovr is not None and ovr.description is not None) else tx.description
        eff_variable = bool(getattr(tx, "variable", False))
        if ovr is not None and getattr(ovr, "variable", None) is not None:
            eff_variable = bool(ovr.variable)
        return (eff_date, occ, eff_amount, eff_variable, eff_kind, eff_description)
    return None


def _next_effective_occurrence_on_or_after(
    *,
    tx: ExpectedTransaction,
    on_or_after: date,
    override_by_key: dict[tuple[int, date], ExpectedTransactionOverride],
) -> Optional[date]:
    snap = _next_occurrence_snapshot_on_or_after(tx=tx, on_or_after=on_or_after, override_by_key=override_by_key)
    return snap[0] if snap else None


def _next_occurrence_api_extensions(
    tx: ExpectedTransaction,
    override_by_key: dict[tuple[int, date], ExpectedTransactionOverride],
    on_or_after: date,
) -> tuple[Optional[date], Optional[Decimal], Optional[bool], Optional[TransactionKind], Optional[str], Optional[date]]:
    snap = _next_occurrence_snapshot_on_or_after(tx=tx, on_or_after=on_or_after, override_by_key=override_by_key)
    if snap is None:
        return (None, None, None, None, None, None)
    eff_date, occ, eff_amount, eff_variable, eff_kind, eff_description = snap
    return (eff_date, eff_amount, eff_variable, eff_kind, eff_description, occ)


def _occurrence_immediately_before(
    *,
    start_date: date,
    series_end_date: Optional[date],
    recurrence: Recurrence,
    occurrence_date: date,
    second_day_of_month: Optional[int] = None,
    second_occurrence_month: Optional[int] = None,
    day_of_month: Optional[int] = None,
) -> Optional[date]:
    """
    Last scheduled occurrence strictly before `occurrence_date` in the same series.
    Used when splitting a recurring series so `end_date` stays aligned with the recurrence pattern
    (e.g. month-end days), not merely calendar day - 1.
    """
    if recurrence == Recurrence.once or occurrence_date <= start_date:
        return None
    if recurrence == Recurrence.weekly:
        prev_w: Optional[date] = None
        current_w = start_date
        while current_w < occurrence_date:
            if series_end_date is not None and current_w > series_end_date:
                return prev_w
            prev_w = current_w
            current_w += timedelta(days=7)
            if series_end_date is not None and current_w > series_end_date:
                break
        return prev_w

    if recurrence == Recurrence.twice_monthly:
        if second_day_of_month is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="second_day_of_month is required for twice monthly recurrence",
            )
        prev_tm: Optional[date] = None
        rule_day = _resolved_recurrence_day(start_date, day_of_month)
        for d in _iter_twice_monthly_occurrences(start_date, series_end_date, rule_day, second_day_of_month):
            if d >= occurrence_date:
                return prev_tm
            prev_tm = d
        return prev_tm

    if recurrence == Recurrence.bimonthly:
        prev_tm: Optional[date] = None
        for d in _iter_twice_monthly_occurrences(start_date, series_end_date, 15, 31):
            if d >= occurrence_date:
                return prev_tm
            prev_tm = d
        return prev_tm

    if recurrence == Recurrence.semiannual:
        m1, d1, m2, d2 = _semiannual_anchor_pair(
            start_date, second_day_of_month, second_occurrence_month, day_of_month
        )
        prev_ty: Optional[date] = None
        for d in _iter_twice_yearly_occurrences(start_date, series_end_date, m1, d1, m2, d2):
            if d >= occurrence_date:
                return prev_ty
            prev_ty = d
        return prev_ty

    if recurrence == Recurrence.monthly:
        step_months = 1
    elif recurrence == Recurrence.quarterly:
        step_months = 3
    elif recurrence == Recurrence.yearly:
        step_months = 12
    else:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unsupported recurrence")

    prev: Optional[date] = None
    rule_day = _resolved_recurrence_day(start_date, day_of_month)
    for occurred in _iter_month_step_occurrences(start_date, series_end_date, rule_day, step_months):
        if occurred >= occurrence_date:
            return prev
        prev = occurred
    return prev


def _pooled_forecast_dedupe_key(
    day: date,
    category_id: Optional[int],
    kind: TransactionKind,
    amount: Decimal,
) -> tuple[date, Optional[int], TransactionKind, int]:
    """Match frontend txnBreakdownDedupeKey: date, category, kind, amount in cents."""
    cents = int(round(abs(amount) * 100))
    return (day, category_id, kind, cents)


def _forecast_day_tx_net(
    *,
    mode: Literal["both", "actual", "expected"],
    day: date,
    actual_by_date: dict[date, Decimal],
    expected_by_date: dict[date, Decimal],
) -> Decimal:
    """Pooled net cashflow for one day. In ``both`` mode: posted actuals plus scheduled expected (deduped at build)."""
    if mode == "actual":
        return actual_by_date.get(day, Decimal("0"))
    if mode == "expected":
        return expected_by_date.get(day, Decimal("0"))
    return actual_by_date.get(day, Decimal("0")) + expected_by_date.get(day, Decimal("0"))


def _build_pooled_forecast_flow_maps(
    *,
    db,
    family_id: int,
    balance_start: date,
    last_day: date,
    range_end_exclusive: date,
    mode: Literal["both", "actual", "expected"],
) -> tuple[dict[date, Decimal], dict[date, Decimal], dict[date, Decimal]]:
    """
    Build pooled actual/expected daily nets and per-day starting-balance injections.
    Shared by calendar-month-daily and low/high-balance-first.
    """
    account_rows = list(db.execute(select(Account).where(Account.family_id == family_id)).scalars().all())

    actual_by_date: dict[date, Decimal] = defaultdict(lambda: Decimal("0"))
    actual_dedupe_keys: dict[date, set[tuple[date, Optional[int], TransactionKind, int]]] = defaultdict(set)
    if mode in ("both", "actual"):
        tx_rows = db.execute(
            select(Transaction).where(
                Transaction.family_id == family_id,
                Transaction.date >= balance_start,
                Transaction.date <= last_day,
            )
        ).scalars().all()
        for tx in tx_rows:
            signed = tx.amount if tx.kind == TransactionKind.income else -tx.amount
            actual_by_date[tx.date] += signed
            if mode == "both":
                actual_dedupe_keys[tx.date].add(
                    _pooled_forecast_dedupe_key(tx.date, tx.category_id, tx.kind, tx.amount)
                )

    expected_by_date: dict[date, Decimal] = defaultdict(lambda: Decimal("0"))
    if mode in ("both", "expected"):
        accounts_by_id: dict[int, Account] = {a.id: a for a in account_rows}
        expected_rows = db.execute(select(ExpectedTransaction).where(ExpectedTransaction.family_id == family_id)).scalars().all()
        overrides = db.execute(
            select(ExpectedTransactionOverride).join(
                ExpectedTransaction,
                ExpectedTransaction.id == ExpectedTransactionOverride.expected_transaction_id,
            ).where(
                ExpectedTransaction.family_id == family_id,
                or_(
                    (ExpectedTransactionOverride.occurrence_date >= balance_start)
                    & (ExpectedTransactionOverride.occurrence_date < range_end_exclusive),
                    (ExpectedTransactionOverride.moved_to_date.is_not(None))
                    & (ExpectedTransactionOverride.moved_to_date >= balance_start)
                    & (ExpectedTransactionOverride.moved_to_date < range_end_exclusive),
                ),
            )
        ).scalars().all()
        override_map: dict[tuple[int, date], ExpectedTransactionOverride] = {
            (o.expected_transaction_id, o.occurrence_date): o for o in overrides
        }
        expected_by_id: dict[int, ExpectedTransaction] = {t.id: t for t in expected_rows}
        handled_occurrences: set[tuple[int, date]] = set()

        def _add_expected_on_effective_date(
            tx: ExpectedTransaction,
            occ: date,
            ovr: Optional[ExpectedTransactionOverride],
        ) -> None:
            if ovr is not None and ovr.cancelled:
                return
            eff_account_id = ovr.account_id if ovr is not None and ovr.account_id is not None else tx.account_id
            eff_kind = ovr.kind if ovr is not None and ovr.kind is not None else tx.kind
            eff_amount = ovr.amount if ovr is not None and ovr.amount is not None else tx.amount
            eff_category_id = (
                ovr.category_id if ovr is not None and ovr.category_id is not None else tx.category_id
            )
            if accounts_by_id.get(eff_account_id) is None:
                return
            signed = eff_amount if eff_kind == TransactionKind.income else -eff_amount
            eff_date = ovr.moved_to_date if (ovr is not None and getattr(ovr, "moved_to_date", None) is not None) else occ
            if eff_date < balance_start or eff_date > last_day:
                return
            # One cashflow per day, category, kind, and amount. A second identical
            # Taxes row — or the scheduled copy of a bill already posted — is not
            # another payment.
            dedupe_key = _pooled_forecast_dedupe_key(eff_date, eff_category_id, eff_kind, eff_amount)
            if dedupe_key in seen_expected_keys:
                return
            if mode == "both" and dedupe_key in actual_dedupe_keys.get(eff_date, set()):
                return
            seen_expected_keys.add(dedupe_key)
            expected_by_date[eff_date] += signed

        seen_expected_keys: set[tuple[date, Optional[int], TransactionKind, int]] = set()
        for tx in expected_rows:
            occ_dates = _expected_occurrences_in_range(
                start_date=tx.start_date,
                end_date=tx.end_date,
                end_count=getattr(tx, "end_count", None),
                recurrence=tx.recurrence,
                range_start=balance_start,
                range_end_exclusive=range_end_exclusive,
                second_day_of_month=tx.second_day_of_month,
                second_occurrence_month=getattr(tx, "second_occurrence_month", None),
                day_of_month=tx.day_of_month,
            )
            for occ in occ_dates:
                handled_occurrences.add((tx.id, occ))
                if occ > last_day:
                    continue
                _add_expected_on_effective_date(tx, occ, override_map.get((tx.id, occ)))

        # An occurrence moved in from a later month is not generated above: the series
        # walk stops at this window. The calendar already shows those rows; the balance
        # has to count them too, or the day total stays at the pre-move number.
        for ovr in overrides:
            if ovr.cancelled or ovr.moved_to_date is None:
                continue
            key = (ovr.expected_transaction_id, ovr.occurrence_date)
            if key in handled_occurrences:
                continue
            if balance_start <= ovr.occurrence_date < range_end_exclusive:
                continue
            tx = expected_by_id.get(ovr.expected_transaction_id)
            if tx is None:
                continue
            _add_expected_on_effective_date(tx, ovr.occurrence_date, ovr)

    start_adds: dict[date, Decimal] = defaultdict(lambda: Decimal("0"))
    for a in account_rows:
        sd = a.starting_balance_date or a.created_at.date()
        if balance_start <= sd <= last_day:
            start_adds[sd] += a.starting_balance

    return actual_by_date, expected_by_date, start_adds


def _verified_balance_amount_map(db, family_id: int, through: date) -> dict[date, Decimal]:
    rows = (
        db.execute(
            select(VerifiedBalance)
            .where(VerifiedBalance.family_id == family_id, VerifiedBalance.date <= through)
            .order_by(VerifiedBalance.date.asc())
        )
        .scalars()
        .all()
    )
    return {r.date: r.amount for r in rows}


def _pooled_sim_start_after_verified(
    *,
    balance_start: date,
    window_start: date,
    verified_by_date: dict[date, Decimal],
) -> tuple[date, Decimal]:
    """
    Skip history before the response window when a verified checkpoint already
    anchors the running balance. Returns (sim_start, initial_carry).
    """
    anchor_date: Optional[date] = None
    anchor_amount: Optional[Decimal] = None
    for day, amount in verified_by_date.items():
        if day < balance_start or day >= window_start:
            continue
        if anchor_date is None or day > anchor_date:
            anchor_date = day
            anchor_amount = amount
    if anchor_date is None or anchor_amount is None:
        return balance_start, Decimal("0")
    sim_start = anchor_date + timedelta(days=1)
    if sim_start < balance_start:
        sim_start = balance_start
    return sim_start, Decimal(anchor_amount)


def _simulate_pooled_daily_balance_rows(
    *,
    balance_start: date,
    last_day: date,
    mode: Literal["both", "actual", "expected"],
    actual_by_date: dict[date, Decimal],
    expected_by_date: dict[date, Decimal],
    start_adds: dict[date, Decimal],
    verified_by_date: dict[date, Decimal],
    initial_carry: Decimal = Decimal("0"),
) -> dict[date, dict[str, object]]:
    """Simulate pooled balances; verified checkpoints override end-of-day carry forward."""
    carry = Decimal(initial_carry)
    out: dict[date, dict[str, object]] = {}
    d = balance_start
    while d <= last_day:
        day_start = carry + start_adds.get(d, Decimal("0"))
        tx_net = _forecast_day_tx_net(
            mode=mode,
            day=d,
            actual_by_date=actual_by_date,
            expected_by_date=expected_by_date,
        )
        calculated_end = day_start + tx_net
        verified_amt = verified_by_date.get(d)
        if verified_amt is not None:
            day_end = verified_amt
            out[d] = {
                "start": day_start,
                "tx_net": tx_net,
                "end": day_end,
                "verified": True,
                "verified_amount": verified_amt,
                "projected_end": calculated_end,
            }
        else:
            day_end = calculated_end
            out[d] = {
                "start": day_start,
                "tx_net": tx_net,
                "end": day_end,
                "verified": False,
                "verified_amount": None,
                "projected_end": None,
            }
        carry = day_end
        d += timedelta(days=1)
    return out


def _family_balance_start_date(db, family_id: int) -> Optional[date]:
    account_rows = list(db.execute(select(Account).where(Account.family_id == family_id)).scalars().all())
    if not account_rows:
        return None
    return min((a.starting_balance_date or a.created_at.date()) for a in account_rows)


def _projected_balance_on_date(
    *,
    db,
    family_id: int,
    target_date: date,
    mode: Literal["both", "actual", "expected"] = "both",
) -> Optional[Decimal]:
    """Calculated end-of-day balance on target_date (existing checkpoints apply; no new checkpoint)."""
    balance_start = _family_balance_start_date(db, family_id)
    if balance_start is None or target_date < balance_start:
        return None
    verified_by_date = _verified_balance_amount_map(db, family_id, target_date)
    sim_start, initial_carry = _pooled_sim_start_after_verified(
        balance_start=balance_start,
        window_start=target_date,
        verified_by_date=verified_by_date,
    )
    actual_by_date, expected_by_date, start_adds = _build_pooled_forecast_flow_maps(
        db=db,
        family_id=family_id,
        balance_start=sim_start,
        last_day=target_date,
        range_end_exclusive=target_date + timedelta(days=1),
        mode=mode,
    )
    sim = _simulate_pooled_daily_balance_rows(
        balance_start=sim_start,
        last_day=target_date,
        mode=mode,
        actual_by_date=actual_by_date,
        expected_by_date=expected_by_date,
        start_adds=start_adds,
        verified_by_date=verified_by_date,
        initial_carry=initial_carry,
    )
    row = sim.get(target_date)
    if not row:
        return None
    if row.get("verified"):
        projected = row.get("projected_end")
        return projected if isinstance(projected, Decimal) else None
    end = row.get("end")
    return end if isinstance(end, Decimal) else None


def _verified_balance_gap_bounds(
    db,
    family_id: int,
    checkpoint_date: date,
) -> tuple[Optional[date], Optional[date]]:
    last_tx = db.execute(
        select(func.max(Transaction.date)).where(
            Transaction.family_id == family_id,
            Transaction.date < checkpoint_date,
        )
    ).scalar_one_or_none()
    last_verified = db.execute(
        select(func.max(VerifiedBalance.date)).where(
            VerifiedBalance.family_id == family_id,
            VerifiedBalance.date < checkpoint_date,
        )
    ).scalar_one_or_none()
    anchors: list[date] = [d for d in (last_tx, last_verified) if d is not None]
    if not anchors:
        return None, None
    gap_start = max(anchors) + timedelta(days=1)
    gap_end = checkpoint_date - timedelta(days=1)
    if gap_start > gap_end:
        return None, None
    return gap_start, gap_end


def _verified_balance_report_warnings(
    db,
    family_id: int,
    start_date: date,
    end_date: date,
) -> list[str]:
    if end_date < start_date:
        return []
    cp_dates = db.execute(
        select(VerifiedBalance.date)
        .where(VerifiedBalance.family_id == family_id)
        .order_by(VerifiedBalance.date.asc())
    ).scalars().all()
    out: list[str] = []
    for cp_date in cp_dates:
        if start_date <= cp_date <= end_date:
            out.append(
                "This report includes an Adjusted balance. Some transactions may have been "
                "skipped, so historical totals may not reflect all account activity."
            )
            break
    return out


def _shift_year_month(month: str, delta: int) -> str:
    start, _ = _month_range(month)
    shifted = _add_months(start, delta)
    return f"{shifted.year:04d}-{shifted.month:02d}"


def _calendar_month_daily_balances(
    *,
    db,
    family_id: int,
    month: str,
    mode: Literal["both", "actual", "expected"],
    pad_months: int = 0,
) -> list[CalendarDayBalanceOut]:
    """
    One pooled running balance: starting balances apply on their day, then each day's end balance
    feeds the next day. Simulates from the earliest account starting-balance date (or the latest
    verified checkpoint before the window) through the end of `month` (plus optional adjacent months).
    Days before that date in the requested window have null balances (no forecast data).
    """
    if pad_months < 0 or pad_months > 1:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="pad_months must be 0 or 1")

    if pad_months:
        range_start, _ = _month_range(_shift_year_month(month, -pad_months))
        _, range_end_excl = _month_range(_shift_year_month(month, pad_months))
    else:
        range_start, range_end_excl = _month_range(month)
    last_day = range_end_excl - timedelta(days=1)

    account_rows = list(db.execute(select(Account).where(Account.family_id == family_id)).scalars().all())
    if not account_rows:
        return []

    balance_start = min((a.starting_balance_date or a.created_at.date()) for a in account_rows)
    verified_by_date = _verified_balance_amount_map(db, family_id, last_day)
    sim_start, initial_carry = _pooled_sim_start_after_verified(
        balance_start=balance_start,
        window_start=range_start,
        verified_by_date=verified_by_date,
    )
    actual_by_date, expected_by_date, start_adds = _build_pooled_forecast_flow_maps(
        db=db,
        family_id=family_id,
        balance_start=sim_start,
        last_day=last_day,
        range_end_exclusive=range_end_excl,
        mode=mode,
    )
    sim = _simulate_pooled_daily_balance_rows(
        balance_start=sim_start,
        last_day=last_day,
        mode=mode,
        actual_by_date=actual_by_date,
        expected_by_date=expected_by_date,
        start_adds=start_adds,
        verified_by_date=verified_by_date,
        initial_carry=initial_carry,
    )

    out: list[CalendarDayBalanceOut] = []
    d = range_start
    while d < balance_start and d <= last_day:
        out.append(CalendarDayBalanceOut(date=d))
        d += timedelta(days=1)

    sim_day = max(balance_start, range_start)
    while sim_day <= last_day:
        row = sim.get(sim_day)
        if row:
            verified = bool(row.get("verified"))
            verified_amount = row.get("verified_amount")
            projected_end = row.get("projected_end")
            out.append(
                CalendarDayBalanceOut(
                    date=sim_day,
                    start=str(row["start"]),
                    tx_net=str(row["tx_net"]),
                    end=str(row["end"]),
                    verified=verified,
                    verified_amount=str(verified_amount) if verified and verified_amount is not None else None,
                    projected_end=str(projected_end) if verified and projected_end is not None else None,
                )
            )
        else:
            out.append(CalendarDayBalanceOut(date=sim_day))
        sim_day += timedelta(days=1)

    return out


def _pooled_daily_balance_first_hit_impl(
    *,
    db,
    family_id: int,
    start_date: date,
    days: int,
    level: Decimal,
    mode: Literal["both", "actual", "expected"],
    crossing: Literal["lte", "gte"],
) -> tuple[Optional[date], Optional[Decimal]]:
    """
    Find the first date strictly after start_date where pooled end-of-day balance crosses `level`
    (<= for "lte", >= for "gte"). Same pooled balance model as calendar-month-daily.
    """
    if days <= 0 or days > 4000:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="days out of allowed range")
    range_end_excl = start_date + timedelta(days=days + 1)
    last_day = range_end_excl - timedelta(days=1)

    account_rows = list(db.execute(select(Account).where(Account.family_id == family_id)).scalars().all())
    if not account_rows:
        return None, None

    balance_start = min((a.starting_balance_date or a.created_at.date()) for a in account_rows)
    verified_by_date = _verified_balance_amount_map(db, family_id, last_day)
    # Search window starts after start_date; a verified day on/before start_date is a safe carry-in.
    window_start = start_date + timedelta(days=1)
    if window_start < balance_start:
        window_start = balance_start
    sim_start, initial_carry = _pooled_sim_start_after_verified(
        balance_start=balance_start,
        window_start=window_start,
        verified_by_date=verified_by_date,
    )
    actual_by_date, expected_by_date, start_adds = _build_pooled_forecast_flow_maps(
        db=db,
        family_id=family_id,
        balance_start=sim_start,
        last_day=last_day,
        range_end_exclusive=range_end_excl,
        mode=mode,
    )
    sim = _simulate_pooled_daily_balance_rows(
        balance_start=sim_start,
        last_day=last_day,
        mode=mode,
        actual_by_date=actual_by_date,
        expected_by_date=expected_by_date,
        start_adds=start_adds,
        verified_by_date=verified_by_date,
        initial_carry=initial_carry,
    )

    hit_date: Optional[date] = None
    hit_balance: Optional[Decimal] = None
    for d in sorted(sim.keys()):
        row = sim[d]
        day_end = row.get("end")
        if not isinstance(day_end, Decimal):
            continue
        crossed = day_end <= level if crossing == "lte" else day_end >= level
        if d > start_date and hit_date is None and crossed:
            hit_date = d
            hit_balance = day_end
            break

    return hit_date, hit_balance


def _pooled_daily_balance_first_hit(
    *,
    db,
    family_id: int,
    start_date: date,
    days: int,
    threshold: Decimal,
    mode: Literal["both", "actual", "expected"],
) -> LowBalanceFirstHitOut:
    hit_date, hit_balance = _pooled_daily_balance_first_hit_impl(
        db=db,
        family_id=family_id,
        start_date=start_date,
        days=days,
        level=threshold,
        mode=mode,
        crossing="lte",
    )
    return LowBalanceFirstHitOut(
        threshold=threshold,
        start=start_date,
        days=days,
        mode=mode,
        hit_date=hit_date,
        hit_balance=hit_balance,
    )


@app.get("/api/families/{family_id}/calendar-month-daily", response_model=CalendarMonthDailyOut)
def calendar_month_daily(
    family_id: int,
    month: str,
    mode: Literal["both", "actual", "expected"] = "both",
    pad_months: int = 0,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """
    Pooled daily balance for each day in `month`: prior day's end + starting balances on the day + net flows.
    When pad_months=1, `days` also includes the previous and next calendar months from one simulation.
    """
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)

    try:
        _month_range(month)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid month (use YYYY-MM)")
    if pad_months < 0 or pad_months > 1:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="pad_months must be 0 or 1")

    days = _calendar_month_daily_balances(
        db=db, family_id=family_id, month=month, mode=mode, pad_months=pad_months
    )
    return CalendarMonthDailyOut(month=month, mode=mode, days=days)


@app.get("/api/families/{family_id}/projection", response_model=ProjectionOut)
def projection(
    family_id: int,
    start: Optional[date] = None,
    days: int = 1825,
    include_accounts: bool = False,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)

    if days <= 0 or days > 4000:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="days out of allowed range")

    range_start = start or datetime.utcnow().date()
    range_end = range_start + timedelta(days=days)

    account_rows = db.execute(
        select(Account).where(Account.family_id == family_id).order_by(Account.name.asc())
    ).scalars().all()
    if not account_rows:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No accounts configured for this family")

    accounts: list[AccountOut] = [
        AccountOut(
            id=a.id,
            name=a.name,
            type=a.type,
            starting_balance=a.starting_balance,
            starting_balance_date=a.starting_balance_date or a.created_at.date(),
        )
        for a in account_rows
    ]

    # Map: date -> account_id -> net cashflow signed amount.
    occurrences_by_date: dict[date, dict[int, Decimal]] = {}

    expected_rows = db.execute(select(ExpectedTransaction).where(ExpectedTransaction.family_id == family_id)).scalars().all()

    overrides = db.execute(
        select(ExpectedTransactionOverride).join(
            ExpectedTransaction,
            ExpectedTransaction.id == ExpectedTransactionOverride.expected_transaction_id,
        ).where(
            ExpectedTransaction.family_id == family_id,
            ExpectedTransactionOverride.occurrence_date >= range_start,
            ExpectedTransactionOverride.occurrence_date < range_end,
        )
    ).scalars().all()
    override_map: dict[tuple[int, date], ExpectedTransactionOverride] = {
        (o.expected_transaction_id, o.occurrence_date): o for o in overrides
    }

    for tx in expected_rows:
        occ_dates = _expected_occurrences_in_range(
            start_date=tx.start_date,
            end_date=tx.end_date,
            recurrence=tx.recurrence,
            range_start=range_start,
            range_end_exclusive=range_end,
            second_day_of_month=tx.second_day_of_month,
            second_occurrence_month=getattr(tx, "second_occurrence_month", None),
            day_of_month=tx.day_of_month,
        )
        if not occ_dates:
            continue

        for d in occ_dates:
            ovr = override_map.get((tx.id, d))
            if ovr is not None and ovr.cancelled:
                continue

            eff_account_id = ovr.account_id if ovr is not None and ovr.account_id is not None else tx.account_id
            eff_kind = ovr.kind if ovr is not None and ovr.kind is not None else tx.kind
            eff_amount = ovr.amount if ovr is not None and ovr.amount is not None else tx.amount

            signed_amount = eff_amount if eff_kind == TransactionKind.income else -eff_amount
            eff_date = ovr.moved_to_date if (ovr is not None and getattr(ovr, "moved_to_date", None) is not None) else d
            if eff_date < range_start or eff_date >= range_end:
                continue
            by_acc = occurrences_by_date.setdefault(eff_date, {})
            by_acc[eff_account_id] = by_acc.get(eff_account_id, Decimal("0")) + signed_amount

    account_balances: dict[int, Decimal] = {}
    for a in account_rows:
        if a.starting_balance_date < range_start:
            account_balances[a.id] = a.starting_balance
        else:
            account_balances[a.id] = Decimal("0")

    daily: list[ProjectionDailyOut] = []
    for i in range(days):
        current_date = range_start + timedelta(days=i)
        day_occ = occurrences_by_date.get(current_date, {})

        net_cashflow = Decimal("0")
        account_cashflow_map: Optional[dict[int, Decimal]] = {} if include_accounts else None
        account_balance_map: Optional[dict[int, Decimal]] = {} if include_accounts else None

        for a in account_rows:
            if a.starting_balance_date == current_date:
                account_balances[a.id] = account_balances[a.id] + a.starting_balance
            cashflow = day_occ.get(a.id, Decimal("0"))
            net_cashflow += cashflow
            account_balances[a.id] = account_balances[a.id] + cashflow
            if include_accounts:
                # Two separate maps so the frontend can present both.
                account_cashflow_map[a.id] = cashflow  # type: ignore[index]
                account_balance_map[a.id] = account_balances[a.id]  # type: ignore[index]

        total_balance = sum(account_balances.values(), Decimal("0"))
        daily.append(
            ProjectionDailyOut(
                date=current_date,
                net_cashflow=net_cashflow,
                total_balance=total_balance,
                account_cashflow=account_cashflow_map,
                account_balance=account_balance_map,
            )
        )

    return ProjectionOut(start=range_start, days=days, accounts=accounts, daily=daily)


@app.get("/api/families/{family_id}/low-balance-first", response_model=LowBalanceFirstHitOut)
def low_balance_first(
    family_id: int,
    threshold: Decimal,
    start: Optional[date] = None,
    days: int = 1825,
    mode: Literal["both", "actual", "expected"] = "both",
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)
    s = start or datetime.utcnow().date()
    return _pooled_daily_balance_first_hit(db=db, family_id=family_id, start_date=s, days=days, threshold=threshold, mode=mode)


@app.get("/api/families/{family_id}/high-balance-first", response_model=HighBalanceFirstHitOut)
def high_balance_first(
    family_id: int,
    ceiling: Decimal,
    start: Optional[date] = None,
    days: int = 1825,
    mode: Literal["both", "actual", "expected"] = "both",
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)
    s = start or datetime.utcnow().date()
    hit_date, hit_balance = _pooled_daily_balance_first_hit_impl(
        db=db, family_id=family_id, start_date=s, days=days, level=ceiling, mode=mode, crossing="gte"
    )
    return HighBalanceFirstHitOut(
        ceiling=ceiling,
        start=s,
        days=days,
        mode=mode,
        hit_date=hit_date,
        hit_balance=hit_balance,
    )


def _month_range(month: str) -> tuple[date, date]:
    # month in YYYY-MM
    parsed = datetime.strptime(month, "%Y-%m")
    start = date(parsed.year, parsed.month, 1)
    if parsed.month == 12:
        end = date(parsed.year + 1, 1, 1)
    else:
        end = date(parsed.year, parsed.month + 1, 1)
    return start, end


@app.get("/api/families/{family_id}/transactions", response_model=TransactionsListOut)
def list_transactions(
    family_id: int,
    month: Optional[str] = None,
    start_date: Annotated[Optional[date], Query(description="Inclusive range start (YYYY-MM-DD); use with end_date for date-range lists.")] = None,
    end_date: Annotated[Optional[date], Query(description="Inclusive range end (YYYY-MM-DD).")] = None,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)

    if start_date is not None:
        range_start = start_date
        if end_date is not None:
            if end_date < start_date:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="end_date cannot be before start_date")
            range_end_exclusive = end_date + timedelta(days=1)
        else:
            range_end_exclusive = start_date + timedelta(days=366)
        order_asc = True
    elif month:
        range_start, range_end_exclusive = _month_range(month)
        order_asc = False
    else:
        today = datetime.utcnow().date()
        range_start, range_end_exclusive = _month_range(f"{today.year:04d}-{today.month:02d}")
        order_asc = False

    # Totals
    income_sum = db.execute(
        select(func.coalesce(func.sum(Transaction.amount), 0)).where(
            Transaction.family_id == family_id,
            Transaction.date >= range_start,
            Transaction.date < range_end_exclusive,
            Transaction.kind == TransactionKind.income,
        )
    ).scalar_one()
    expense_sum = db.execute(
        select(func.coalesce(func.sum(Transaction.amount), 0)).where(
            Transaction.family_id == family_id,
            Transaction.date >= range_start,
            Transaction.date < range_end_exclusive,
            Transaction.kind == TransactionKind.expense,
        )
    ).scalar_one()

    # Items (+ category name)
    order_cols = (
        (Transaction.date.asc(), Transaction.id.asc()) if order_asc else (Transaction.date.desc(), Transaction.id.desc())
    )
    stmt = (
        select(Transaction, Category.name.label("category_name"))
        .join(Category, Category.id == Transaction.category_id, isouter=True)
        .where(
            Transaction.family_id == family_id,
            Transaction.date >= range_start,
            Transaction.date < range_end_exclusive,
        )
        .order_by(*order_cols)
    )
    rows = db.execute(stmt).all()

    items: list[TransactionOut] = []
    for tx, category_name in rows:
        items.append(
            TransactionOut(
                id=tx.id,
                date=tx.date,
                description=tx.description,
                notes=tx.notes,
                kind=tx.kind,
                amount=tx.amount,
                category=category_name,
                category_id=tx.category_id,
                fg_color=getattr(tx, "fg_color", None),
                bg_color=getattr(tx, "bg_color", None),
                reimbursable=bool(getattr(tx, "reimbursable", False)),
            )
        )

    return TransactionsListOut(
        items=items,
        totals={"income": income_sum, "expense": expense_sum, "net": income_sum - expense_sum},
    )

@app.post("/api/families/{family_id}/transactions/purge-after", response_model=TransactionsPurgeAfterOut)
def purge_transactions_after(
    family_id: int,
    after_date: Annotated[date, Query(description="Delete transactions strictly after this date (YYYY-MM-DD).")],
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """
    Admin tool: delete posted transactions after a cutoff date.
    Use this when you roll back code but need to remove imported rows from the database.
    """
    user_id = get_current_user_id(access_token)
    require_family_owner(db=db, family_id=family_id, user_id=user_id)
    from .billing_entitlement import assert_family_entitled

    assert_family_entitled(db, int(family_id))
    cutoff_exclusive = after_date + timedelta(days=1)
    res = db.execute(
        delete(Transaction).where(
            Transaction.family_id == family_id,
            Transaction.date >= cutoff_exclusive,
        )
    )
    db.commit()
    return TransactionsPurgeAfterOut(deleted=int(res.rowcount or 0))


def _table_columns(db, table: str) -> set[str]:
    """
    Return a set of column names for a table (sqlite + postgres).
    Used to safely handle older schema versions while operating on newer DBs.
    """
    try:
        if settings.DATABASE_URL.startswith("sqlite"):
            rows = db.execute(text(f"PRAGMA table_info({table})")).fetchall()
            return {str(r[1]) for r in rows if len(r) > 1}
        rows = db.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = :t"
            ),
            {"t": table},
        ).fetchall()
        return {str(r[0]) for r in rows if r and r[0]}
    except Exception:
        return set()


def _clean_optional_text(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    s = str(value).strip()
    return s or None


def _clean_required_text(value: str, field_name: str) -> str:
    s = str(value or "").strip()
    if not s:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"{field_name} is required")
    return s


def _reimbursement_out(row: Reimbursement) -> ReimbursementOut:
    return ReimbursementOut(
        id=int(row.id),
        user_id=int(row.user_id),
        date=row.date,
        vendor=row.vendor,
        description=row.description,
        amount=row.amount,
        category=row.category,
        status=row.status,
        notes=row.notes,
        source_type=row.source_type,
        linked_transaction_id=row.linked_transaction_id,
        is_recurring=bool(getattr(row, "is_recurring", False)),
        frequency=getattr(row, "frequency", None),
        series_id=getattr(row, "series_id", None),
        start_date=getattr(row, "start_date", None),
        end_date=getattr(row, "end_date", None),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _validate_reimbursement_linked_transaction(db, user_id: int, linked_transaction_id: Optional[int]) -> None:
    if linked_transaction_id is None:
        return
    row = (
        db.execute(
            select(Transaction.id)
            .join(FamilyMember, FamilyMember.family_id == Transaction.family_id)
            .where(Transaction.id == linked_transaction_id, FamilyMember.user_id == user_id)
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Linked transaction is not available")




def _normalize_reimbursement_vendor(vendor: str) -> str:
    s = str(vendor or "").upper().strip()
    s = re.sub(r"\b(ORDER|ORD|AUTH|ID|INV|INVOICE|REF|REFERENCE|TRANS|TXN|TICKET|RECEIPT)[\s:#-]*[A-Z0-9-]+\b", " ", s)
    s = re.sub(r"\b[A-Z]*\d[A-Z0-9-]{4,}\b", " ", s)
    s = re.sub(r"[^A-Z0-9& ]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:255] or str(vendor or "").upper().strip()[:255]


def _reimbursement_keyword_category(normalized_vendor: str) -> str:
    v = str(normalized_vendor or "").upper()
    rules = [
        ("Airfare", ("AIRLINE", "DELTA", "UNITED", "AMERICAN", "SOUTHWEST")),
        ("Hotel", ("HOTEL", "MARRIOTT", "HILTON", "HYATT", "IHG")),
        ("Rental Car", ("HERTZ", "AVIS", "ENTERPRISE", "NATIONAL")),
        ("Meals", ("RESTAURANT", "CAFE", "GRILL", "LUNCH", "DINING")),
        ("Software & Subscriptions", ("ADOBE", "ZOOM", "MICROSOFT", "GOOGLE", "OPENAI", "SLACK", "CANVA")),
        ("Parking", ("PARKING",)),
        ("Tolls", ("TOLL",)),
    ]
    for category, keywords in rules:
        if any(k in v for k in keywords):
            return category
    return "Other"


def _remember_vendor_category_mapping(db, user_id: int, vendor: str, category: str) -> None:
    display_vendor = _clean_required_text(vendor, "Vendor")[:255]
    clean_category = _clean_required_text(category, "Category")
    normalized = _normalize_reimbursement_vendor(display_vendor)
    now = datetime.utcnow()
    row = (
        db.execute(
            select(VendorCategoryMapping).where(
                VendorCategoryMapping.user_id == user_id,
                VendorCategoryMapping.normalized_vendor == normalized,
            )
        )
        .scalar_one_or_none()
    )
    if row is None:
        db.add(
            VendorCategoryMapping(
                user_id=user_id,
                normalized_vendor=normalized,
                display_vendor=display_vendor,
                category=clean_category,
                usage_count=1,
                last_used_at=now,
                updated_at=now,
            )
        )
        return
    row.display_vendor = display_vendor
    row.category = clean_category
    row.usage_count = int(row.usage_count or 0) + 1
    row.last_used_at = now
    row.updated_at = now


def _vendor_category_mapping_lookup(db, user_id: int) -> dict[str, str]:
    rows = (
        db.execute(select(VendorCategoryMapping).where(VendorCategoryMapping.user_id == user_id))
        .scalars()
        .all()
    )
    return {str(row.normalized_vendor): str(row.category) for row in rows}


def _reimbursement_possible_duplicate(db, user_id: int, dt: date, normalized_vendor: str, amount: Decimal) -> bool:
    candidates = (
        db.execute(
            select(Reimbursement).where(
                Reimbursement.user_id == user_id,
                Reimbursement.date == dt,
                Reimbursement.amount == amount,
            )
        )
        .scalars()
        .all()
    )
    return any(_normalize_reimbursement_vendor(row.vendor) == normalized_vendor for row in candidates)


def _reimbursement_possible_duplicate_similar(db, user_id: int, dt: date, vendor: str, amount: Decimal) -> bool:
    candidates = (
        db.execute(
            select(Reimbursement).where(
                Reimbursement.user_id == user_id,
                Reimbursement.date == dt,
                Reimbursement.amount == amount,
            )
        )
        .scalars()
        .all()
    )
    return any(_same_reimbursement_import_vendor(row.vendor, vendor) for row in candidates)


def _ocr_text_from_image_bytes(data: bytes, *, max_seconds: float = 7.0) -> str:
    try:
        from PIL import Image, ImageEnhance, ImageOps
        import pytesseract
    except Exception:
        return ""
    try:
        started = time.monotonic()
        image = Image.open(io.BytesIO(data))
        image = ImageOps.exif_transpose(image)
        gray = ImageOps.grayscale(image)
        w, h = gray.size
        if not w or not h:
            return ""
        resample = getattr(Image, "Resampling", Image).LANCZOS
        scaled = gray.resize((w * 2, h * 2), resample)
        contrast = ImageEnhance.Contrast(ImageOps.autocontrast(scaled)).enhance(2.0)
        jobs = [(scaled, "--psm 6"), (contrast, "--psm 6"), (contrast, "--psm 11")]
        if w > h * 3:
            wide_scaled = gray.resize((w * 3, h * 3), resample)
            wide_contrast = ImageEnhance.Contrast(ImageOps.autocontrast(wide_scaled)).enhance(2.4)
            jobs.extend([(wide_contrast, "--psm 6"), (wide_contrast, "--psm 11")])
        chunks: list[str] = []
        seen: set[str] = set()
        for variant, config in jobs:
            remaining = max_seconds - (time.monotonic() - started)
            if remaining <= 0:
                break
            try:
                text_value = str(
                    pytesseract.image_to_string(
                        variant,
                        config=config,
                        timeout=max(1, min(4, int(remaining))),
                    )
                    or ""
                ).strip()
            except Exception:
                continue
            if text_value and text_value not in seen:
                seen.add(text_value)
                chunks.append(text_value)
        return "\n".join(chunks)
    except Exception:
        return ""


def _ocr_text_with_image_layout(data: bytes, *, max_seconds: float = 9.0) -> tuple[str, list[dict[str, object]]]:
    try:
        from PIL import Image, ImageEnhance, ImageOps
        import pytesseract
    except Exception:
        return "", []
    try:
        started = time.monotonic()
        image = Image.open(io.BytesIO(data))
        image = ImageOps.exif_transpose(image)
        gray = ImageOps.grayscale(image)
        w, h = gray.size
        if not w or not h:
            return "", []
        resample = getattr(Image, "Resampling", Image).LANCZOS
        scaled = gray.resize((w * 2, h * 2), resample)
        contrast = ImageEnhance.Contrast(ImageOps.autocontrast(scaled)).enhance(2.0)
        jobs = [(scaled, "--psm 6"), (contrast, "--psm 6"), (contrast, "--psm 11")]
        if w > h * 3:
            wide_scaled = gray.resize((w * 3, h * 3), resample)
            wide_contrast = ImageEnhance.Contrast(ImageOps.autocontrast(wide_scaled)).enhance(2.4)
            jobs.extend([(wide_contrast, "--psm 6"), (wide_contrast, "--psm 11")])
        chunks: list[str] = []
        words: list[dict[str, object]] = []
        seen_chunks: set[str] = set()
        amount_re = re.compile(r"-?\$?\(?\d[\d,]*\.\d{2}\)?")
        seen_words: set[tuple[str, int, int, int, int]] = set()
        for source_idx, (variant, config) in enumerate(jobs):
            remaining = max_seconds - (time.monotonic() - started)
            if remaining <= 0:
                break
            try:
                ocr = pytesseract.image_to_data(
                    variant,
                    config=config,
                    output_type=pytesseract.Output.DICT,
                    timeout=max(1, min(4, int(remaining))),
                )
            except Exception:
                continue
            line_groups: dict[tuple[int, int, int], list[tuple[int, str]]] = {}
            count = len(ocr.get("text", []))
            for i in range(count):
                text_value = str(ocr["text"][i] or "").strip()
                if not text_value:
                    continue
                try:
                    conf = float(ocr.get("conf", ["-1"])[i])
                except Exception:
                    conf = -1
                if conf < 0 and not amount_re.search(text_value):
                    continue
                left = int(ocr["left"][i])
                top = int(ocr["top"][i])
                width = int(ocr["width"][i])
                height = int(ocr["height"][i])
                line_key = (
                    int(ocr.get("block_num", [0])[i] or 0),
                    int(ocr.get("par_num", [0])[i] or 0),
                    int(ocr.get("line_num", [0])[i] or 0),
                )
                line_groups.setdefault(line_key, []).append((left, text_value))
                word_key = (text_value, left, top, width, height)
                if word_key in seen_words:
                    continue
                seen_words.add(word_key)
                words.append(
                    {
                        "text": text_value,
                        "left": left,
                        "right": left + width,
                        "top": top,
                        "center_y": top + (height / 2),
                        "height": height,
                        "line_key": (source_idx, *line_key),
                    }
                )
            for line_words in line_groups.values():
                chunk = " ".join(text for _, text in sorted(line_words, key=lambda item: item[0])).strip()
                if chunk and chunk not in seen_chunks:
                    seen_chunks.add(chunk)
                    chunks.append(chunk)
        return "\n".join(chunks), words
    except Exception:
        return "", []


def _parse_reimbursement_import_date(raw: str) -> Optional[date]:
    s = str(raw or "").strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%m-%d-%y", "%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%B %d %Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    m = re.match(r"^(\d{1,2})[/-](\d{1,2})$", s)
    if m:
        try:
            return date(date.today().year, int(m.group(1)), int(m.group(2)))
        except ValueError:
            return None
    return None


def _parse_reimbursement_amount(raw: str) -> Optional[Decimal]:
    s = str(raw or "").strip().replace(",", "")
    s = re.sub(r"^\((.*)\)$", r"\1", s).replace("$", "")
    try:
        amount = Decimal(s).copy_abs()
    except Exception:
        return None
    return amount if amount > 0 else None


def _clean_reimbursement_ocr_vendor(raw: str) -> str:
    s = re.sub(r"[^A-Za-z0-9& .'-]+", " ", str(raw or "")).strip()
    s = re.sub(r"^(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|SEPT|OCT|NOV|DEC)\s+\d{1,2},?\s+\d{2,4}\s+", "", s, flags=re.I)
    s = re.sub(r"^(?:19|20)\d{2}\s+(?=[A-Za-z])", "", s).strip()
    s = re.sub(r"^\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\s+", "", s)
    s = re.sub(r"^(?:[Iil1|\\[\\]{}(),.]+\\s+)+", "", s).strip()
    s = re.sub(r"^[a-z]\s+(?=[A-Z][a-z])", "", s).strip()
    # Tesseract can read merchant icons as repeated leading text, e.g. "YE Claude".
    s = re.sub(r"^(?:YE\s+){1,3}(?=[A-Za-z][A-Za-z])", "", s, flags=re.I).strip()
    s = re.sub(r"\s{2,}", " ", s).strip(" -•|,")
    return s


def _same_reimbursement_import_vendor(left: str, right: str) -> bool:
    a = _normalize_reimbursement_vendor(left)
    b = _normalize_reimbursement_vendor(right)
    if not a or not b:
        return False
    if a == b:
        return True
    compact_a = a.replace(" ", "")
    compact_b = b.replace(" ", "")
    if len(compact_a) < 6 or len(compact_b) < 6:
        return False
    return compact_a.startswith(compact_b) or compact_b.startswith(compact_a)


def _same_reimbursement_import_row(existing: ReimbursementImportDraftRowOut, dt: Optional[date], vendor: str, amount: Optional[Decimal]) -> bool:
    if existing.amount is None or amount is None or existing.amount != amount:
        return False
    if not _same_reimbursement_import_vendor(existing.vendor, vendor):
        return False
    if existing.date == dt:
        return True
    today = date.today()
    return existing.date == today or dt == today


def _extract_reimbursement_rows_from_text(text_value: str) -> list[tuple[date, str, Decimal]]:
    rows: list[tuple[date, str, Decimal]] = []
    date_re = r"(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?|(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|SEPT|OCT|NOV|DEC)[A-Z]*\s+\d{1,2},?\s+\d{4})"
    amount_re = r"(-?\$?\(?\d[\d,]*\.\d{2}\)?)"
    pending_vendor: Optional[str] = None
    for raw_line in str(text_value or "").splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        date_match = re.search(date_re, line, flags=re.I)
        amount_matches = list(re.finditer(amount_re, line))
        if not amount_matches:
            # Mobile card screenshots often OCR the merchant and amount onto separate lines.
            candidate = _clean_reimbursement_ocr_vendor(line)
            if re.search(r"[A-Za-z]", candidate) and len(candidate) >= 2:
                pending_vendor = candidate[:255]
            continue
        previous_amount_end = 0
        for amount_match in amount_matches:
            dt = _parse_reimbursement_import_date(date_match.group(1)) if date_match else date.today()
            amount = _parse_reimbursement_amount(amount_match.group(1))
            if dt is None or amount is None:
                continue
            vendor_source = line[previous_amount_end : amount_match.start()]
            if date_match and previous_amount_end <= date_match.start() < amount_match.start():
                vendor_source = (vendor_source[: date_match.start() - previous_amount_end] + " " + vendor_source[date_match.end() - previous_amount_end :])
            vendor_part = _clean_reimbursement_ocr_vendor(vendor_source)
            if len(vendor_part) < 2 and pending_vendor:
                vendor_part = pending_vendor
            if len(vendor_part) >= 2:
                rows.append((dt, vendor_part[:255], amount))
                pending_vendor = None
            previous_amount_end = amount_match.end()
    return rows


def _extract_reimbursement_draft_candidates_from_text(text_value: str) -> list[tuple[Optional[date], str, Optional[Decimal]]]:
    rows: list[tuple[Optional[date], str, Optional[Decimal]]] = []
    date_re = r"(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?|(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|SEPT|OCT|NOV|DEC)[A-Z]*\s+\d{1,2},?\s+\d{4})"
    amount_re = r"(-?\$?\(?\d[\d,]*\.\d{2}\)?)"
    pending_vendor: Optional[str] = None
    current_date: Optional[date] = None
    for raw_line in str(text_value or "").splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        date_match = re.search(date_re, line, flags=re.I)
        line_date = _parse_reimbursement_import_date(date_match.group(1)) if date_match else None
        if line_date is not None:
            current_date = line_date
        amount_matches = list(re.finditer(amount_re, line))
        if not amount_matches:
            candidate = _clean_reimbursement_ocr_vendor(line)
            if re.search(r"[A-Za-z]", candidate) and len(candidate) >= 2:
                pending_vendor = candidate[:255]
            continue
        previous_amount_end = 0
        for amount_match in amount_matches:
            amount = _parse_reimbursement_amount(amount_match.group(1))
            vendor_source = line[previous_amount_end : amount_match.start()]
            if date_match and previous_amount_end <= date_match.start() < amount_match.start():
                vendor_source = (
                    vendor_source[: date_match.start() - previous_amount_end]
                    + " "
                    + vendor_source[date_match.end() - previous_amount_end :]
                )
            vendor_part = _clean_reimbursement_ocr_vendor(vendor_source)
            if len(vendor_part) < 2 and pending_vendor:
                vendor_part = pending_vendor
            if len(vendor_part) >= 2 or amount is not None or line_date is not None or current_date is not None:
                rows.append((line_date or current_date, vendor_part[:255], amount))
                if len(vendor_part) >= 2:
                    pending_vendor = None
            previous_amount_end = amount_match.end()
    return rows


def _looks_like_reimbursement_import_noise(line: str) -> bool:
    s = re.sub(r"\s+", " ", str(line or "")).strip().lower()
    if not s:
        return True
    if s in {"date vendor amount", "date, vendor, amount", "date|vendor|amount"}:
        return True
    if re.search(r"\b(date|vendor|merchant|description|amount|category|status)\b", s) and not re.search(r"\d", s):
        return True
    return bool(
        re.search(
            r"\b(total|subtotal|balance|available credit|credit limit|statement|summary|payment due|minimum payment|previous balance|new balance)\b",
            s,
        )
    )


def _split_reimbursement_pasted_row(line: str) -> list[str]:
    raw = str(line or "").strip()
    if "|" in raw:
        return [part.strip() for part in raw.split("|")]
    if "\t" in raw:
        return [part.strip() for part in raw.split("\t")]
    try:
        parsed = next(csv.reader([raw]))
        if len(parsed) > 1:
            return [part.strip() for part in parsed]
    except Exception:
        pass
    return [raw]


def _extract_reimbursement_candidates_from_pasted_text(text_value: str) -> list[tuple[Optional[date], str, Optional[Decimal]]]:
    candidates: list[tuple[Optional[date], str, Optional[Decimal]]] = []
    date_re = re.compile(
        r"(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?|(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|SEPT|OCT|NOV|DEC)[A-Z]*\s+\d{1,2},?\s+\d{4})",
        flags=re.I,
    )
    amount_re = re.compile(r"(-?\$?\(?\d[\d,]*\.\d{2}\)?)")
    for raw_line in str(text_value or "").splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if _looks_like_reimbursement_import_noise(line):
            continue
        parts = [part for part in _split_reimbursement_pasted_row(line) if part]
        date_value: Optional[date] = None
        amount: Optional[Decimal] = None
        amount_part_index: Optional[int] = None
        date_part_index: Optional[int] = None

        for idx, part in enumerate(parts):
            if date_value is None:
                m = date_re.search(part)
                if m:
                    parsed_date = _parse_reimbursement_import_date(m.group(1))
                    if parsed_date is not None:
                        date_value = parsed_date
                        date_part_index = idx
            if amount is None:
                amount_matches = list(amount_re.finditer(part))
                if amount_matches:
                    # In transaction rows, the rightmost money-like value is usually the charge amount.
                    amount = _parse_reimbursement_amount(amount_matches[-1].group(1))
                    amount_part_index = idx

        if len(parts) >= 3 and date_part_index is not None and amount_part_index is not None:
            vendor_parts = [
                part
                for idx, part in enumerate(parts)
                if idx not in {date_part_index, amount_part_index}
            ]
            vendor = _clean_reimbursement_ocr_vendor(" ".join(vendor_parts))
        else:
            date_match = date_re.search(line)
            amount_matches = list(amount_re.finditer(line))
            amount_match = amount_matches[-1] if amount_matches else None
            if date_value is None and date_match:
                date_value = _parse_reimbursement_import_date(date_match.group(1))
            if amount is None and amount_match:
                amount = _parse_reimbursement_amount(amount_match.group(1))
            vendor_source = line
            if date_match:
                vendor_source = vendor_source.replace(date_match.group(1), " ", 1)
            if amount_match:
                vendor_source = vendor_source[: amount_match.start()] + " " + vendor_source[amount_match.end() :]
            vendor = _clean_reimbursement_ocr_vendor(vendor_source)

        if vendor or date_value is not None or amount is not None:
            candidates.append((date_value, vendor[:255], amount))
    return candidates


def _extract_reimbursement_rows_from_image_layout(
    data: bytes,
    *,
    max_seconds: float = 9.0,
) -> list[tuple[date, str, Decimal]]:
    layout_text, words = _ocr_text_with_image_layout(data, max_seconds=max_seconds)
    rows = _extract_reimbursement_rows_from_text(layout_text)
    amount_re = re.compile(r"-?\$?\(?\d[\d,]*\.\d{2}\)?")

    for word in words:
        raw_amount = str(word["text"])
        amount_match = amount_re.search(raw_amount)
        if not amount_match:
            continue
        amount = _parse_reimbursement_amount(amount_match.group(0))
        if amount is None:
            continue
        center_y = float(word["center_y"])
        amount_left = int(word["left"])
        band = max(18, int(word["height"]) * 1.3)
        row_words = [
            w
            for w in words
            if int(w["right"]) < amount_left - 6
            and abs(float(w["center_y"]) - center_y) <= band
            and not amount_re.search(str(w["text"]))
        ]
        if not row_words:
            # Some mobile screenshots put the merchant slightly above the amount.
            row_words = [
                w
                for w in words
                if int(w["right"]) < amount_left - 6
                and 0 < center_y - float(w["center_y"]) <= band * 2.2
                and not amount_re.search(str(w["text"]))
            ]
        row_words.sort(key=lambda w: int(w["left"]))
        vendor = _clean_reimbursement_ocr_vendor(" ".join(str(w["text"]) for w in row_words))
        vendor = re.sub(r"^(?:JUN|JAN|FEB|MAR|APR|MAY|JUL|AUG|SEP|SEPT|OCT|NOV|DEC)\b.*?\d{2,4}\s*", "", vendor, flags=re.I).strip()
        if len(vendor) < 2:
            continue
        rows.append((date.today(), vendor[:255], amount))
    return rows


def _extract_reimbursement_draft_candidates_from_image_layout(data: bytes) -> list[tuple[Optional[date], str, Optional[Decimal]]]:
    layout_text, words = _ocr_text_with_image_layout(data)
    rows = _extract_reimbursement_draft_candidates_from_text(layout_text)
    amount_re = re.compile(r"-?\$?\(?\d[\d,]*\.\d{2}\)?")
    for word in words:
        raw_amount = str(word["text"])
        amount_match = amount_re.search(raw_amount)
        if not amount_match:
            continue
        amount = _parse_reimbursement_amount(amount_match.group(0))
        center_y = float(word["center_y"])
        amount_left = int(word["left"])
        band = max(18, int(word["height"]) * 1.3)
        row_words = [
            w
            for w in words
            if int(w["right"]) < amount_left - 6
            and abs(float(w["center_y"]) - center_y) <= band
            and not amount_re.search(str(w["text"]))
        ]
        if not row_words:
            row_words = [
                w
                for w in words
                if int(w["right"]) < amount_left - 6
                and 0 < center_y - float(w["center_y"]) <= band * 2.2
                and not amount_re.search(str(w["text"]))
            ]
        row_words.sort(key=lambda w: int(w["left"]))
        vendor = _clean_reimbursement_ocr_vendor(" ".join(str(w["text"]) for w in row_words))
        vendor = re.sub(r"^(?:JUN|JAN|FEB|MAR|APR|MAY|JUL|AUG|SEP|SEPT|OCT|NOV|DEC)\b.*?\d{2,4}\s*", "", vendor, flags=re.I).strip()
        if vendor or amount is not None:
            rows.append((None, vendor[:255], amount))
    return rows


def _reimbursement_import_draft_from_candidates(
    db,
    user_id: int,
    candidates: list[tuple[Optional[date], str, Optional[Decimal]]],
) -> ReimbursementImportDraftOut:
    mapping = _vendor_category_mapping_lookup(db, user_id)
    draft_rows: list[ReimbursementImportDraftRowOut] = []
    seen: set[tuple[str, str, str]] = set()
    for dt, vendor, amount in candidates:
        vendor = _clean_reimbursement_ocr_vendor(vendor)
        normalized = _normalize_reimbursement_vendor(vendor)
        key = (dt.isoformat() if dt else "", normalized, str(amount) if amount is not None else "")
        if key in seen:
            continue
        if any(_same_reimbursement_import_row(row, dt, vendor, amount) for row in draft_rows):
            continue
        seen.add(key)
        category = (mapping.get(normalized) or _reimbursement_keyword_category(normalized)) if normalized else "Other"
        draft_rows.append(
            ReimbursementImportDraftRowOut(
                include=True,
                date=dt,
                vendor=vendor,
                normalized_vendor=normalized,
                amount=amount,
                suggested_category=category,
                status="Needs Review",
                notes=None,
                possible_duplicate=bool(
                    dt
                    and amount is not None
                    and vendor
                    and _reimbursement_possible_duplicate_similar(db, user_id, dt, vendor, amount)
                ),
            )
        )
    return ReimbursementImportDraftOut(rows=draft_rows, found=len(draft_rows))


def _month_end_day(year: int, month: int) -> int:
    if month == 12:
        return (date(year + 1, 1, 1) - timedelta(days=1)).day
    return (date(year, month + 1, 1) - timedelta(days=1)).day


def _add_months_clamped(d: date, months: int) -> date:
    month_index = (d.month - 1) + int(months)
    year = d.year + month_index // 12
    month = month_index % 12 + 1
    return date(year, month, min(d.day, _month_end_day(year, month)))


def _reimbursement_frequency_months(frequency: Optional[str]) -> int:
    f = str(frequency or "").strip().lower()
    if f == "monthly":
        return 1
    if f == "quarterly":
        return 3
    if f == "semiannual":
        return 6
    if f == "annual":
        return 12
    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid recurrence frequency")


def _reimbursement_future_count(frequency: str) -> int:
    return {"monthly": 12, "quarterly": 4, "semiannual": 2, "annual": 1}.get(frequency, 0)


def _normalized_reimbursement_recurrence(payload: ReimbursementIn) -> tuple[bool, Optional[str], Optional[str], Optional[date], Optional[date]]:
    if not payload.is_recurring:
        return False, None, None, None, None
    frequency = str(payload.frequency or "").strip().lower()
    if frequency not in REIMBURSEMENT_FREQUENCIES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Frequency is required for recurring reimbursements")
    start = payload.start_date or payload.date
    end = payload.end_date
    if end is not None and end < start:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="End date cannot be before start date")
    series_id = _clean_optional_text(payload.series_id) or f"reimb_{secrets.token_hex(10)}"
    return True, frequency, series_id, start, end


def _require_reimbursement_write(*, db, user_id: int) -> None:
    from .billing_entitlement import assert_user_entitled_for_write

    assert_user_entitled_for_write(db, int(user_id))


def _reimbursement_common_fields(payload: ReimbursementIn, *, status_value: Optional[str] = None) -> dict:
    is_recurring, frequency, series_id, start, end = _normalized_reimbursement_recurrence(payload)
    return {
        "date": payload.date,
        "vendor": _clean_required_text(payload.vendor, "Vendor"),
        "description": _clean_optional_text(payload.description),
        "amount": payload.amount,
        "category": _clean_required_text(payload.category, "Category"),
        "status": status_value or payload.status,
        "notes": _clean_optional_text(payload.notes),
        "source_type": _clean_optional_text(payload.source_type),
        "linked_transaction_id": payload.linked_transaction_id,
        "is_recurring": is_recurring,
        "frequency": frequency,
        "series_id": series_id,
        "start_date": start,
        "end_date": end,
    }


def _create_future_reimbursement_occurrences(db, *, user_id: int, payload: ReimbursementIn, series_id: str) -> None:
    if not payload.is_recurring or not payload.auto_create_future:
        return
    frequency = str(payload.frequency or "").strip().lower()
    step_months = _reimbursement_frequency_months(frequency)
    count = _reimbursement_future_count(frequency)
    start = payload.start_date or payload.date
    end = payload.end_date
    now = datetime.utcnow()
    for i in range(1, count + 1):
        occurrence_date = _add_months_clamped(start, step_months * i)
        if end is not None and occurrence_date > end:
            break
        row = Reimbursement(
            user_id=user_id,
            date=occurrence_date,
            vendor=_clean_required_text(payload.vendor, "Vendor"),
            description=_clean_optional_text(payload.description),
            amount=payload.amount,
            category=_clean_required_text(payload.category, "Category"),
            status="Needs Review",
            notes=_clean_optional_text(payload.notes),
            source_type=_clean_optional_text(payload.source_type),
            linked_transaction_id=None,
            is_recurring=True,
            frequency=frequency,
            series_id=series_id,
            start_date=start,
            end_date=end,
            updated_at=now,
        )
        db.add(row)


@app.get("/api/reimbursements", response_model=list[ReimbursementOut])
def list_reimbursements(
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    rows = (
        db.execute(
            select(Reimbursement)
            .where(Reimbursement.user_id == user_id)
            .order_by(Reimbursement.date.desc(), Reimbursement.id.desc())
        )
        .scalars()
        .all()
    )
    return [_reimbursement_out(row) for row in rows]


@app.post("/api/reimbursements/import-screenshot", response_model=ReimbursementImportDraftOut)
async def import_reimbursements_screenshot(
    file: UploadFile = File(...),
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    _require_reimbursement_write(db=db, user_id=user_id)
    content_type = str(file.content_type or "")
    if content_type and not content_type.startswith("image/"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Please upload an image file")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Screenshot file is empty")
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Screenshot must be smaller than 8 MB")

    text_value = _ocr_text_from_image_bytes(data)
    parsed = _extract_reimbursement_rows_from_text(text_value)
    candidates: list[tuple[Optional[date], str, Optional[Decimal]]] = [(dt, vendor, amount) for dt, vendor, amount in parsed]
    candidates.extend(_extract_reimbursement_draft_candidates_from_text(text_value))
    if len(candidates) < 2:
        candidates.extend((dt, vendor, amount) for dt, vendor, amount in _extract_reimbursement_rows_from_image_layout(data))
        candidates.extend(_extract_reimbursement_draft_candidates_from_image_layout(data))
    if not candidates and text_value.strip():
        amount_re = re.compile(r"-?\$?\(?\d[\d,]*\.\d{2}\)?")
        for raw_line in str(text_value).splitlines()[:20]:
            line = re.sub(r"\s+", " ", raw_line).strip()
            if not line:
                continue
            amount_match = amount_re.search(line)
            amount = _parse_reimbursement_amount(amount_match.group(0)) if amount_match else None
            vendor_source = line[: amount_match.start()] if amount_match else line
            vendor = _clean_reimbursement_ocr_vendor(vendor_source)
            if vendor or amount is not None:
                candidates.append((None, vendor[:255], amount))
    if not candidates:
        return ReimbursementImportDraftOut(
            rows=[],
            found=0,
            message="We couldn't find any possible rows in this screenshot. Try cropping to show the transaction list clearly.",
        )

    return _reimbursement_import_draft_from_candidates(db, user_id, candidates)


@app.post("/api/reimbursements/import-paste", response_model=ReimbursementImportDraftOut)
def import_reimbursements_paste(
    payload: ReimbursementPasteImportIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    _require_reimbursement_write(db=db, user_id=user_id)
    candidates = _extract_reimbursement_candidates_from_pasted_text(payload.text)
    if not candidates:
        return ReimbursementImportDraftOut(
            rows=[],
            found=0,
            message="We couldn't find any transaction rows in the pasted text. Try pasting date, vendor, and amount rows.",
        )
    return _reimbursement_import_draft_from_candidates(db, user_id, candidates)


@app.post("/api/reimbursements/import-screenshot/save", response_model=ReimbursementImportSaveOut)
def save_reimbursements_screenshot_import(
    payload: ReimbursementImportSaveIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    _require_reimbursement_write(db=db, user_id=user_id)
    if not payload.rows:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Select at least one expense to save")
    now = datetime.utcnow()
    created: list[Reimbursement] = []
    for item in payload.rows:
        row = Reimbursement(
            user_id=user_id,
            date=item.date,
            vendor=_clean_required_text(item.vendor, "Vendor"),
            description=_clean_optional_text(item.notes),
            amount=item.amount,
            category=_clean_required_text(item.category, "Category"),
            status=item.status or "Needs Review",
            notes=_clean_optional_text(item.notes),
            source_type="screenshot_import",
            linked_transaction_id=None,
            is_recurring=False,
            frequency=None,
            series_id=None,
            start_date=None,
            end_date=None,
            updated_at=now,
        )
        db.add(row)
        created.append(row)
        _remember_vendor_category_mapping(db, user_id, item.vendor, item.category)
    db.commit()
    for row in created:
        db.refresh(row)
    return ReimbursementImportSaveOut(created=len(created), items=[_reimbursement_out(row) for row in created])


@app.post("/api/reimbursements", response_model=ReimbursementOut)
def create_reimbursement(
    payload: ReimbursementIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    _require_reimbursement_write(db=db, user_id=user_id)
    _validate_reimbursement_linked_transaction(db, user_id, payload.linked_transaction_id)
    now = datetime.utcnow()
    fields = _reimbursement_common_fields(payload)
    row = Reimbursement(user_id=user_id, **fields, updated_at=now)
    db.add(row)
    _remember_vendor_category_mapping(db, user_id, row.vendor, row.category)
    if fields["is_recurring"] and fields["series_id"]:
        _create_future_reimbursement_occurrences(db, user_id=user_id, payload=payload, series_id=str(fields["series_id"]))
    db.commit()
    db.refresh(row)
    return _reimbursement_out(row)


@app.put("/api/reimbursements/{reimbursement_id}", response_model=ReimbursementOut)
def update_reimbursement(
    reimbursement_id: int,
    payload: ReimbursementIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    _require_reimbursement_write(db=db, user_id=user_id)
    row = (
        db.execute(select(Reimbursement).where(Reimbursement.id == reimbursement_id, Reimbursement.user_id == user_id))
        .scalar_one_or_none()
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reimbursement not found")
    _validate_reimbursement_linked_transaction(db, user_id, payload.linked_transaction_id)
    existing_series_id = getattr(row, "series_id", None)
    existing_date = row.date
    fields = _reimbursement_common_fields(payload)
    if payload.is_recurring and existing_series_id and payload.apply_scope == "future":
        fields["series_id"] = existing_series_id
    for key, val in fields.items():
        setattr(row, key, val)
    row.updated_at = datetime.utcnow()
    _remember_vendor_category_mapping(db, user_id, row.vendor, row.category)

    if payload.apply_scope == "future" and existing_series_id:
        future_rows = (
            db.execute(
                select(Reimbursement).where(
                    Reimbursement.user_id == user_id,
                    Reimbursement.series_id == existing_series_id,
                    Reimbursement.id != reimbursement_id,
                    Reimbursement.date >= existing_date,
                )
            )
            .scalars()
            .all()
        )
        future_fields = {k: v for k, v in fields.items() if k not in {"date", "linked_transaction_id"}}
        future_fields["series_id"] = existing_series_id if fields["is_recurring"] else None
        for future in future_rows:
            for key, val in future_fields.items():
                setattr(future, key, val)
            future.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(row)
    return _reimbursement_out(row)


@app.patch("/api/reimbursements/{reimbursement_id}/status", response_model=ReimbursementOut)
def update_reimbursement_status(
    reimbursement_id: int,
    payload: ReimbursementStatusIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    _require_reimbursement_write(db=db, user_id=user_id)
    row = (
        db.execute(select(Reimbursement).where(Reimbursement.id == reimbursement_id, Reimbursement.user_id == user_id))
        .scalar_one_or_none()
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reimbursement not found")
    row.status = payload.status
    row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(row)
    return _reimbursement_out(row)


@app.delete("/api/reimbursements/{reimbursement_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_reimbursement(
    reimbursement_id: int,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    _require_reimbursement_write(db=db, user_id=user_id)
    row = (
        db.execute(select(Reimbursement).where(Reimbursement.id == reimbursement_id, Reimbursement.user_id == user_id))
        .scalar_one_or_none()
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reimbursement not found")
    db.delete(row)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)



@app.post("/api/families/{family_id}/transactions/purge-imported", response_model=TransactionsPurgeImportedOut)
def purge_imported_transactions(
    family_id: int,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """
    Admin tool: delete imported transactions only.
    Works across schema versions by detecting marker columns:
    - imported (boolean)
    - import_batch_id (string)
    - imported_at (timestamp)
    """
    user_id = get_current_user_id(access_token)
    require_family_owner(db=db, family_id=family_id, user_id=user_id)
    from .billing_entitlement import assert_family_entitled

    assert_family_entitled(db, int(family_id))

    cols = _table_columns(db, "transactions")
    where_parts: list[str] = []
    used: list[str] = []
    if "imported" in cols:
        where_parts.append("imported = 1")
        used.append("imported")
    if "import_batch_id" in cols:
        where_parts.append("import_batch_id IS NOT NULL")
        used.append("import_batch_id")
    if "imported_at" in cols:
        where_parts.append("imported_at IS NOT NULL")
        used.append("imported_at")

    if not where_parts:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This database schema has no import marker columns to identify imported transactions.",
        )

    stmt = text(
        "DELETE FROM transactions "
        "WHERE family_id = :fid AND (" + " OR ".join(where_parts) + ")"
    )
    res = db.execute(stmt, {"fid": int(family_id)})
    db.commit()
    return TransactionsPurgeImportedOut(deleted=int(res.rowcount or 0), used_markers=used)


def _require_maint_token(authorization: Optional[str]) -> None:
    token = (settings.MAINT_TOKEN or "").strip()
    if not token:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Maintenance endpoint disabled")
    hdr = (authorization or "").strip()
    if not hdr.lower().startswith("bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing Bearer token")
    got = hdr.split(" ", 1)[1].strip()
    if got != token:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid maintenance token")


@app.get("/api/maintenance/users", response_model=list[MaintenanceUserOut], include_in_schema=False)
def maintenance_list_users(
    authorization: Annotated[Optional[str], Header()] = None,
    db=Depends(get_db),
):
    """
    List all registered user accounts (id, email, name, created_at).
    Enabled only when Settings.MAINT_TOKEN is set; authorized via Authorization: Bearer <token>.
    """
    _require_maint_token(authorization)
    users = db.execute(select(User).order_by(User.id.asc())).scalars().all()
    return [
        MaintenanceUserOut(id=u.id, email=u.email, name=u.name, created_at=u.created_at) for u in users
    ]


@app.post("/api/maintenance/sql", response_model=MaintenanceSqlOut, include_in_schema=False)
def maintenance_sql(
    payload: MaintenanceSqlIn,
    authorization: Annotated[Optional[str], Header()] = None,
    db=Depends(get_db),
):
    """
    Fully arbitrary SQL execution endpoint (dangerous).
    Enabled only when Settings.MAINT_TOKEN is set; authorized via Authorization: Bearer <token>.

    Intentionally single-statement: send multiple requests for multiple statements.
    """
    _require_maint_token(authorization)
    sql = (payload.sql or "").strip()
    if not sql:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="sql is required")

    # Keep to one statement to reduce foot-guns / driver differences.
    if ";" in sql.strip().rstrip(";"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only one SQL statement per request")

    first = sql.lstrip().split(None, 1)[0].lower() if sql.lstrip() else ""
    try:
        res = db.execute(text(sql))
        if first in {"select", "with", "show"}:
            rows = res.mappings().all()
            return MaintenanceSqlOut(statement_type=first, rows=[dict(r) for r in rows], rowcount=len(rows))
        db.commit()
        return MaintenanceSqlOut(statement_type=first or "unknown", rowcount=int(getattr(res, "rowcount", None) or 0))
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


def _account_effective_start_date(account: Account) -> date:
    return account.starting_balance_date or account.created_at.date()


def _family_earliest_account_start_date(db, family_id: int) -> Optional[date]:
    accounts = list(db.execute(select(Account).where(Account.family_id == family_id)).scalars().all())
    if not accounts:
        return None
    return min(_account_effective_start_date(a) for a in accounts)


def _require_transaction_date_on_or_after_family_start(db, family_id: int, tx_date: date) -> None:
    earliest = _family_earliest_account_start_date(db, family_id)
    if earliest is not None and tx_date < earliest:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="That date is before your starting balance.",
        )


def _require_expected_start_on_or_after_account(account: Account, start_date: date) -> None:
    eff = _account_effective_start_date(account)
    if start_date < eff:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="That date is before your starting balance.",
        )


@app.post("/api/families/{family_id}/transactions", response_model=TransactionOut)
def create_transaction(
    family_id: int,
    payload: TransactionIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)

    key = payload.client_request_id

    def _replay_or_none():
        existing = _find_by_client_request_id(db, Transaction, family_id, key)
        if existing is None:
            return None
        _require_same_create_payload(
            existing.date == payload.date
            and existing.kind == payload.kind
            and _money2(existing.amount) == _money2(payload.amount)
            and existing.category_id == payload.category_id
            and (existing.description or "") == (payload.description or "")
        )
        return _transaction_out(db, existing)

    replay = _replay_or_none()
    if replay is not None:
        return replay

    if payload.category_id is not None:
        category = db.execute(
            select(Category).where(Category.id == payload.category_id, Category.family_id == family_id)
        ).scalar_one_or_none()
        if category is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid category for this family")

    _require_transaction_date_on_or_after_family_start(db, family_id, payload.date)

    tx = Transaction(
        family_id=family_id,
        date=payload.date,
        description=payload.description,
        notes=payload.notes.strip() if payload.notes and payload.notes.strip() else None,
        kind=payload.kind,
        amount=payload.amount,
        category_id=payload.category_id,
        fg_color=payload.fg_color.strip() if payload.fg_color and payload.fg_color.strip() else None,
        bg_color=payload.bg_color.strip() if payload.bg_color and payload.bg_color.strip() else None,
        reimbursable=payload.reimbursable,
        client_request_id=key,
    )
    try:
        db.add(tx)
        db.flush()
        from .transaction_history import on_transaction_created

        on_transaction_created(db, tx, user_id)
        db.commit()
    except IntegrityError:
        db.rollback()
        replay = _replay_or_none()
        if replay is None:
            raise
        return replay
    db.refresh(tx)

    return _transaction_out(db, tx)


def _transaction_out(db, tx: Transaction) -> TransactionOut:
    category_name: Optional[str] = None
    if tx.category_id is not None:
        cat = db.execute(select(Category).where(Category.id == tx.category_id)).scalar_one_or_none()
        category_name = cat.name if cat is not None else None
    return TransactionOut(
        id=tx.id,
        date=tx.date,
        description=tx.description,
        notes=tx.notes,
        kind=tx.kind,
        amount=tx.amount,
        category=category_name,
        category_id=tx.category_id,
        fg_color=getattr(tx, "fg_color", None),
        bg_color=getattr(tx, "bg_color", None),
        reimbursable=bool(getattr(tx, "reimbursable", False)),
    )


@app.put("/api/families/{family_id}/transactions/{transaction_id}", response_model=TransactionOut)
def update_transaction(
    family_id: int,
    transaction_id: int,
    payload: TransactionIn,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)

    tx = db.execute(
        select(Transaction).where(Transaction.id == transaction_id, Transaction.family_id == family_id)
    ).scalar_one_or_none()
    if tx is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Transaction not found")

    if payload.category_id is not None:
        category = db.execute(
            select(Category).where(Category.id == payload.category_id, Category.family_id == family_id)
        ).scalar_one_or_none()
        if category is None:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid category for this family")

    _require_transaction_date_on_or_after_family_start(db, family_id, payload.date)

    from .transaction_history import on_transaction_changed, snapshot_transaction

    before_transaction = snapshot_transaction(db, tx)
    tx.date = payload.date
    tx.description = payload.description
    tx.notes = payload.notes.strip() if payload.notes and payload.notes.strip() else None
    tx.kind = payload.kind
    tx.amount = payload.amount
    tx.category_id = payload.category_id
    tx.fg_color = payload.fg_color.strip() if payload.fg_color and payload.fg_color.strip() else None
    tx.bg_color = payload.bg_color.strip() if payload.bg_color and payload.bg_color.strip() else None
    tx.reimbursable = payload.reimbursable
    on_transaction_changed(db, before_transaction, tx, user_id)
    db.commit()
    db.refresh(tx)
    return _transaction_out(db, tx)


@app.delete("/api/families/{family_id}/transactions/{transaction_id}")
def delete_transaction(
    family_id: int,
    transaction_id: int,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    user_id = get_current_user_id(access_token)
    require_family_write(db=db, family_id=family_id, user_id=user_id)

    tx = db.execute(
        select(Transaction).where(Transaction.id == transaction_id, Transaction.family_id == family_id)
    ).scalar_one_or_none()
    if tx is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Transaction not found")

    from .transaction_history import on_transaction_deleted, snapshot_transaction

    before_transaction = snapshot_transaction(db, tx)
    on_transaction_deleted(
        db,
        before_transaction,
        family_id=family_id,
        transaction_id=tx.id,
        actor_user_id=user_id,
    )
    db.delete(tx)
    db.commit()
    return {"ok": True}


@app.get("/api/families/{family_id}/transaction-history")
def read_transaction_history(
    family_id: int,
    subject_type: str,
    subject_id: int,
    occurrence_date: Optional[date] = None,
    access_token: Optional[str] = Depends(_read_access_token_from_cookie_or_authorization),
    db=Depends(get_db),
):
    """Read-only history for one transaction or recurring series. Does not change the forecast."""
    user_id = get_current_user_id(access_token)
    require_family_member(db=db, family_id=family_id, user_id=user_id)
    if subject_type not in {"transaction", "expected_series", "expected_occurrence"}:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unknown history subject")
    if subject_type == "expected_occurrence" and occurrence_date is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="occurrence_date is required")
    from .transaction_history import TransactionHistoryOut, load_history

    payload = load_history(
        db,
        family_id=family_id,
        subject_type=subject_type,
        subject_id=subject_id,
        occurrence_date=occurrence_date,
    )
    if payload is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="History not found")
    return TransactionHistoryOut.model_validate(payload)


def _frontend_dir() -> Path:
    """
    Resolve the repo's `frontend/` folder.

    Walks upward from this file until `frontend/index.html` exists so local dev works
    even if the repo is nested or the working directory differs.
    """
    here = Path(__file__).resolve()
    for p in [here.parent, *here.parents]:
        candidate = p / "frontend"
        if candidate.is_dir() and (candidate / "index.html").is_file():
            return candidate
    # Fallback (same as old behavior): repo root = parent of `backend/`
    return here.parent.parent.parent / "frontend"


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def root():
    # Prefer serving the SPA entrypoint if it exists.
    index_path = _frontend_dir() / "index.html"
    if index_path.exists():
        return index_path.read_text(encoding="utf-8")
    return "BalanceWhiz"


static_dir = _frontend_dir()
if static_dir.exists():
    app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")
else:
    logger.warning(
        "Frontend static directory not found at %s — only the API will work; "
        "open index.html via a server that serves frontend/ or fix the repo layout.",
        static_dir,
    )

