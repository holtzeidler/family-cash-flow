"""Shared BalanceWhiz transactional email HTML + plain-text templates.

Individual emails supply content; this module owns the shell (header, card,
typography, CTA, footer, preheader). Table-based markup for Outlook. No JS,
no web fonts, no tracking, no attached images. The only image is the header
wordmark, hosted on the site; its alt text keeps the brand readable when blocked.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

SITE_NAME = "BalanceWhiz"
SUPPORT_EMAIL = "support@balancewhiz.com"
FOOTER_SUPPORT = f"Questions? Reply to this email or contact us at {SUPPORT_EMAIL}."
SUPPORT_MAILTO = f"mailto:{SUPPORT_EMAIL}"
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_CARD_LABEL_RE = re.compile(r"^([A-Za-z][A-Za-z ]{0,40}) ending in (\d{4})$")

STAGING_APP_URL = "https://staging.balancewhiz.com"
PRODUCTION_APP_URL = "https://balancewhiz.com"

# Site tokens: --bg (page), --text, --muted, --accent (header bar and buttons).
PAGE_BG = "#E6E7EA"
CARD_BG = "#FFFFFF"
HEADER_BG = "#0B3D2E"
TEXT = "#111827"
BODY_TEXT = "#1F2937"
MUTED = "#4B5563"
SUBTLE = "#6B7280"
CTA_BG = "#0B3D2E"
CTA_FG = "#FFFFFF"
LINK = "#0F5B43"
BORDER = "#E5E7EB"
PANEL_BG = "#F6F7F8"

# Site wordmark on the header green, served from the site (scripts/generate_email_logo.py).
EMAIL_LOGO_PATH = "/assets/email-logo.png"
EMAIL_LOGO_WIDTH = 146
EMAIL_LOGO_HEIGHT = 30

_FONT = "Arial, Helvetica, sans-serif"


@dataclass(frozen=True)
class TransactionalEmailContent:
    """Fields one transactional email fills in. The shell is not duplicated."""

    subject: str
    heading: str
    body: str
    preheader: str = ""
    cta_label: str = ""
    cta_url: str = ""
    support_line: str = ""
    support_link_label: str = ""
    support_link_url: str = ""
    additional_text: str = ""
    summary_rows: tuple[tuple[str, str], ...] = ()
    # Show the button URL as a copyable link for clients that mangle buttons (token links).
    show_link_fallback: bool = False
    # Free-form text with its line breaks kept, e.g. a Contact Us message.
    message_label: str = ""
    message: str = ""
    # Replaces the support footer line (internal mail, where "reply to support" makes no sense).
    footer_line: str = ""


def normalize_first_name(value: Optional[str]) -> str:
    """Return a short first name for greetings, or empty if missing/unusable."""
    raw = (value or "").strip()
    if not raw:
        return ""
    token = raw.split()[0].strip()
    if not token or len(token) > 40:
        return ""
    if any(ch in token for ch in "<>@\n\r\t"):
        return ""
    return token


def welcome_heading(*, first_name: str = "") -> str:
    name = normalize_first_name(first_name)
    if name:
        return f"Welcome to BalanceWhiz, {name}."
    return "Welcome to BalanceWhiz."


BILLING_SETTINGS_PATH = "/settings/?section=billing"


def billing_settings_url(app_url: str) -> str:
    """Logged-in Billing page (monthly or annual plan)."""
    site = _safe_http_url(app_url).rstrip("/")
    if not site:
        return ""
    return f"{site}{BILLING_SETTINGS_PATH}"


CHECKOUT_PATH = "/checkout/"


def checkout_plan_url(app_url: str) -> str:
    """Standalone plan page for someone starting a subscription."""
    site = _safe_http_url(app_url).rstrip("/")
    if not site:
        return ""
    return f"{site}{CHECKOUT_PATH}"


def format_trial_end_date(value: Optional[datetime]) -> str:
    """Friendly calendar date, e.g. October 12, 2026. Empty when unknown."""
    if value is None:
        return ""
    end = value
    if end.tzinfo is not None:
        end = end.astimezone(timezone.utc).replace(tzinfo=None)
    return f"{end.strftime('%B')} {end.day}, {end.year}"


def build_welcome_email_content(
    *,
    app_url: str,
    first_name: str = "",
    trial_days: int = 14,
    trial_ends_on: Optional[datetime] = None,
) -> TransactionalEmailContent:
    """Welcome email, also the trial-start confirmation. One send per new account."""
    site = _safe_http_url(app_url)
    days = int(trial_days) if int(trial_days) > 0 else 14
    body = (
        "Your first forecast is underway.\n\n"
        "You’ve added the starting point. Now keep building out your forecast with the income and expenses you know are coming.\n\n"
        "The more you add, the clearer your cash flow picture becomes — so you can see what’s ahead and plan with confidence."
    )
    friendly_end = format_trial_end_date(trial_ends_on)
    if friendly_end:
        started = f"Your {days}-day free trial is underway and ends {friendly_end}."
    else:
        started = f"Your {days}-day free trial is underway."
    ends = "No payment method is required, and you won’t be charged when your trial ends."
    return TransactionalEmailContent(
        subject="Welcome to BalanceWhiz",
        preheader="Your cash forecast starts here.",
        heading=welcome_heading(first_name=first_name),
        body=body,
        cta_label="Go to my forecast",
        cta_url=welcome_forecast_cta_url(app_url),
        support_line=f"{started}\n\n{ends}",
    )


def build_email_verification_content(
    *,
    confirm_url: str,
    first_name: str = "",
) -> TransactionalEmailContent:
    """One confirmation link. The link is single-use and expires in 60 minutes."""
    name = normalize_first_name(first_name)
    heading = f"Confirm your email, {name}." if name else "Confirm your email."
    return TransactionalEmailContent(
        subject="Confirm your email for BalanceWhiz",
        preheader="This link expires in 60 minutes.",
        heading=heading,
        body=(
            "Use the button below to confirm your email and continue setting up BalanceWhiz.\n\n"
            "This link expires in 60 minutes and can only be used once."
        ),
        cta_label="Confirm my email",
        cta_url=_safe_http_url(confirm_url),
        show_link_fallback=True,
        support_line="If you did not start creating a BalanceWhiz account, you can ignore this email.",
    )


def build_existing_account_notice_content(*, app_url: str) -> TransactionalEmailContent:
    """Sent when a signup is attempted for an address that already has an account."""
    site = _safe_http_url(app_url).rstrip("/")
    return TransactionalEmailContent(
        subject="Sign in to BalanceWhiz",
        preheader="This email already has a BalanceWhiz account.",
        heading="You already have an account.",
        body=(
            "A new BalanceWhiz signup was started with this email address. "
            "Sign in to continue with the account you already have.\n\n"
            "If you did not try to create an account, you can ignore this email. "
            "Your password was not changed."
        ),
        cta_label="Sign in",
        cta_url=f"{site}/login.html" if site else "",
        support_line="Your password was not changed.",
    )


def build_trial_ending_email_content(
    *,
    app_url: str,
    first_name: str = "",
    trial_ends_on: Optional[datetime] = None,
) -> TransactionalEmailContent:
    """3-day trial reminder. Uses the shared Welcome shell; copy is fixed for this reminder."""
    friendly_end = format_trial_end_date(trial_ends_on)
    if friendly_end:
        when = f"Your BalanceWhiz trial ends on {friendly_end}."
    else:
        when = "Your BalanceWhiz trial ends in 3 days."
    body = (
        f"{when}\n\n"
        "Keep your forecast up to date and see what’s ahead by choosing a plan before your trial ends."
    )
    return TransactionalEmailContent(
        subject="Your BalanceWhiz trial ends in 3 days",
        preheader="Your BalanceWhiz trial ends in 3 days.",
        heading="Your free trial ends in 3 days.",
        body=body,
        cta_label="Choose a plan",
        cta_url=checkout_plan_url(app_url),
        support_line=(
            "If you don’t subscribe, you won’t be charged. Your account will become view-only "
            "when your trial ends, so you can still see the forecast you’ve already created."
        ),
    )


def build_trial_ending_1d_email_content(
    *,
    app_url: str,
    first_name: str = "",
    trial_ends_on: Optional[datetime] = None,
) -> TransactionalEmailContent:
    """1-day trial reminder. Same shell as the 3-day note; copy is for one day left."""
    friendly_end = format_trial_end_date(trial_ends_on)
    if friendly_end:
        when = f"Your BalanceWhiz trial ends tomorrow, {friendly_end}."
    else:
        when = "Your BalanceWhiz trial ends tomorrow."
    body = (
        f"{when}\n\n"
        "Keep your forecast up to date and see what’s ahead by choosing a plan before your trial ends."
    )
    return TransactionalEmailContent(
        subject="Your BalanceWhiz trial ends tomorrow.",
        preheader="Your BalanceWhiz trial ends tomorrow.",
        heading="Your free trial ends tomorrow.",
        body=body,
        cta_label="Choose a plan",
        cta_url=checkout_plan_url(app_url),
        support_line=(
            "If you don’t subscribe, you won’t be charged. Your forecast will become view-only "
            "when your trial ends, and the data you’ve already added will remain available to view."
        ),
    )


def build_trial_expired_email_content(*, app_url: str) -> TransactionalEmailContent:
    """Tells someone who never chose a plan that the trial ended and data remains."""
    from .billing_catalog import TRIAL_DAYS

    days = int(TRIAL_DAYS) if int(TRIAL_DAYS) > 0 else 14
    body = (
        f"Your {days}-day free trial has ended, and your BalanceWhiz account is now view-only.\n\n"
        "Everything you've added is still here. Choose a plan whenever you're ready to start updating your forecast again."
    )
    return TransactionalEmailContent(
        subject="Your BalanceWhiz trial has ended",
        preheader="Your free trial has ended. Your forecast is still here.",
        heading="Your forecast is still here.",
        body=body,
        cta_label="Choose a plan",
        cta_url=checkout_plan_url(app_url),
        support_line=(
            "You weren't charged when your trial ended. Your forecast will remain available to view even if you don't subscribe."
        ),
    )


def build_plan_selection_email_content(
    *,
    app_url: str,
    first_name: str = "",
    plan_label: str,
    price_display: str,
    trial_ends_on: Optional[datetime] = None,
    renews_each: str = "month",
) -> TransactionalEmailContent:
    """Confirms a plan chosen during the free trial, before the first charge."""
    name = normalize_first_name(first_name)
    greeting = f"Hi {name}," if name else "Hi,"
    friendly_end = format_trial_end_date(trial_ends_on)
    through = friendly_end or "the end of your free trial"
    cadence = "year" if (renews_each or "").strip().lower() == "year" else "month"
    body = (
        f"{greeting}\n\n"
        f"You’ve chosen your BalanceWhiz plan. Your free trial will continue through {through}, "
        "and you won’t be charged until it ends."
    )
    return TransactionalEmailContent(
        subject="Your BalanceWhiz plan is set",
        preheader="Your plan is set. You won’t be charged until your trial ends.",
        heading="You’re all set.",
        body=body,
        cta_label="Go to my forecast",
        cta_url=_safe_http_url(app_url),
        summary_rows=(
            ("Plan:", plan_label),
            ("Price:", price_display),
            ("Due today:", "$0.00"),
            ("First charge:", through),
        ),
        support_line=(
            f"After your first payment, your plan will renew automatically each {cadence} unless you cancel. "
            "You can manage your subscription or payment method anytime from Billing."
        ),
        support_link_label="Billing",
        support_link_url=billing_settings_url(app_url),
    )


def build_annual_renewal_email_content(
    *,
    app_url: str,
    renews_on: Optional[datetime] = None,
    renewal_amount: str,
) -> TransactionalEmailContent:
    """Reminds an annual subscriber 7 days before the saved card is charged."""
    friendly = format_trial_end_date(renews_on)
    when = friendly or "your renewal date"
    amount = (renewal_amount or "").strip() or "your renewal amount"
    body = f"Your BalanceWhiz annual subscription will renew on {when}."
    return TransactionalEmailContent(
        subject="Your BalanceWhiz plan renews soon",
        preheader="Your annual plan renews in 7 days.",
        heading="Your annual plan renews in 7 days.",
        body=body,
        cta_label="Manage my subscription",
        cta_url=billing_settings_url(app_url),
        summary_rows=(
            ("Plan:", "Annual"),
            ("Renewal amount:", amount),
            ("Renewal date:", when),
        ),
        support_line=(
            "Your saved payment method will be charged automatically on your renewal date. "
            "You can manage your subscription, update your payment method, or cancel anytime from Billing."
        ),
        support_link_label="Billing",
        support_link_url=billing_settings_url(app_url),
    )


def build_payment_failed_email_content(
    *,
    app_url: str,
    plan_label: str,
    amount_display: str,
    payment_on: Optional[datetime] = None,
) -> TransactionalEmailContent:
    """Tells the subscriber the latest charge failed and their forecast is still available."""
    when = format_trial_end_date(payment_on) or "the payment date"
    amount = (amount_display or "").strip() or "your subscription amount"
    plan = (plan_label or "").strip() or "your plan"
    body = (
        f"We couldn't process your BalanceWhiz payment of {amount}.\n\n"
        "You still have full access to your forecast while we retry the payment. "
        "Please update your payment method to keep your subscription active."
    )
    return TransactionalEmailContent(
        subject="We couldn't process your BalanceWhiz payment",
        preheader="Your forecast is still available. Please update your payment method.",
        heading="There was a problem with your payment.",
        body=body,
        cta_label="Update payment method",
        cta_url=billing_settings_url(app_url),
        summary_rows=(
            ("Plan:", plan),
            ("Amount:", amount),
            ("Payment attempted:", when),
        ),
        support_line=(
            "We'll automatically retry your payment. If we're unable to complete it after the retry period, "
            "your BalanceWhiz account will become view-only. Your existing forecast will still be there for you to see."
        ),
    )


def build_subscription_canceled_email_content(
    *,
    app_url: str,
    plan_label: str,
    access_through: Optional[datetime] = None,
) -> TransactionalEmailContent:
    """Confirms a user scheduled their subscription to end at the paid period."""
    when = format_trial_end_date(access_through) or "the end of your current period"
    plan = (plan_label or "").strip() or "your plan"
    body = f"You'll continue to have full access to BalanceWhiz through {when}."
    return TransactionalEmailContent(
        subject="Your BalanceWhiz cancellation is confirmed",
        preheader="You'll keep full access through the end of this period.",
        heading="Your cancellation is confirmed.",
        body=body,
        cta_label="Go to my forecast",
        cta_url=_safe_http_url(app_url),
        summary_rows=(
            ("Plan:", plan),
            ("Full access through:", when),
            ("Future charges:", "None"),
        ),
        support_line=(
            f"After {when}, your account will become view-only. Your existing forecast will still be there whenever you want to see it.\n\n"
            f"You can resume your subscription anytime from Billing if you decide to keep full access beyond {when}."
        ),
        support_link_label="Billing",
        support_link_url=billing_settings_url(app_url),
    )


def build_subscription_ended_nonpayment_email_content(*, app_url: str) -> TransactionalEmailContent:
    """Tells the subscriber unpaid retries ended the subscription and data remains."""
    return TransactionalEmailContent(
        subject="Your BalanceWhiz subscription has ended",
        preheader="Your subscription has ended. Your forecast is still here.",
        heading="Your account is now view-only.",
        body=(
            "We weren't able to complete your BalanceWhiz payment, so your subscription has ended.\n\n"
            "Your forecast is still here. Restore your subscription whenever you're ready to start updating it again."
        ),
        cta_label="Restore my subscription",
        cta_url=billing_settings_url(app_url),
        support_line="Your existing forecast will remain available to view even if you don't resubscribe.",
    )


def build_subscription_reactivated_email_content(
    *,
    app_url: str,
    resumed: bool,
    plan_label: str,
    amount_display: str,
    renews_on: Optional[datetime] = None,
) -> TransactionalEmailContent:
    """Confirms a reversed cancellation, or a new paid subscription after view-only access."""
    when = format_trial_end_date(renews_on) or "your next billing date"
    plan = (plan_label or "").strip() or "your plan"
    amount = (amount_display or "").strip() or "your plan amount"
    if resumed:
        body = "Your BalanceWhiz subscription will continue without interruption."
        return TransactionalEmailContent(
            subject="Your BalanceWhiz subscription will continue",
            preheader="Your subscription will continue without interruption.",
            heading="Your subscription will continue.",
            body=body,
            cta_label="Go to my forecast",
            cta_url=_safe_http_url(app_url),
            summary_rows=(
                ("Plan:", plan),
                ("Next payment:", amount),
                ("Next billing date:", when),
            ),
            support_line="You can manage your subscription or payment method anytime from Billing.",
            support_link_label="Billing",
            support_link_url=billing_settings_url(app_url),
        )
    body = "Your BalanceWhiz subscription is active again, and you can continue building and updating your forecast."
    return TransactionalEmailContent(
        subject="Welcome back to BalanceWhiz",
        preheader="Your full access is restored.",
        heading="Your full access is restored.",
        body=body,
        cta_label="Go to my forecast",
        cta_url=_safe_http_url(app_url),
        summary_rows=(
            ("Plan:", plan),
            ("Amount paid:", amount),
            ("Next billing date:", when),
        ),
        support_line=(
            "Your existing forecast is right where you left it. "
            "You can manage your subscription or payment method anytime from Billing."
        ),
        support_link_label="Billing",
        support_link_url=billing_settings_url(app_url),
    )


def _support_contact(support_email: str) -> tuple[str, str]:
    """Configured support mailbox. Falls back to the app's existing support address."""
    raw = (support_email or "").strip()
    if not _EMAIL_RE.match(raw):
        raw = SUPPORT_EMAIL
    return raw, f"mailto:{raw}"


def build_payment_method_updated_email_content(
    *,
    app_url: str,
    card_label: str = "",
    support_email: str = "",
) -> TransactionalEmailContent:
    """Confirms a saved payment method was replaced. Card line is brand and last 4 only."""
    address, mailto = _support_contact(support_email)
    body = (
        "The payment method for your BalanceWhiz subscription was successfully updated.\n\n"
        "If you made this change, there's nothing else you need to do."
    )
    match = _CARD_LABEL_RE.match((card_label or "").strip())
    rows: tuple[tuple[str, str], ...] = ()
    if match:
        rows = (("Payment method:", f"{match.group(1)} ending in {match.group(2)}"),)
    return TransactionalEmailContent(
        subject="Your BalanceWhiz payment method was updated",
        preheader="The payment method for your BalanceWhiz subscription was updated.",
        heading="Your payment method has been updated.",
        body=body,
        summary_rows=rows,
        cta_label="Go to Billing",
        cta_url=billing_settings_url(app_url),
        support_line=f"Didn't make this change? Contact us at {address}.",
        support_link_label=address,
        support_link_url=mailto,
    )


def build_password_reset_content(*, reset_url: str, minutes: int) -> TransactionalEmailContent:
    """Password reset link. The caller owns the token, its expiry, and single use."""
    body = (
        "We received a request to reset the password for your BalanceWhiz account.\n\n"
        f"This link expires in {minutes} minutes and can only be used once."
    )
    raw_link = (reset_url or "").strip()
    if raw_link and not _safe_http_url(raw_link):
        # No public base URL configured: the button cannot be drawn, so keep the link in the text.
        body += f"\n\nReset link: {raw_link}"
    return TransactionalEmailContent(
        subject="Reset your BalanceWhiz password",
        preheader=f"This link expires in {minutes} minutes.",
        heading="Reset your password.",
        body=body,
        cta_label="Reset my password",
        cta_url=_safe_http_url(reset_url),
        show_link_fallback=True,
        support_line=(
            "If you did not request a reset, you can ignore this email. "
            "Your password won’t change unless you choose a new one."
        ),
    )


def build_contact_notification_content(*, name: str, email: str, subject: str, message: str) -> TransactionalEmailContent:
    """Internal Contact Us notification to the support inbox. Reply-To is set by the caller."""
    who = (name or "").strip() or "the sender"
    addr = (email or "").strip()
    return TransactionalEmailContent(
        subject=f"BalanceWhiz: {subject}",
        preheader=f"From {who} ({addr})" if addr else f"From {who}",
        heading="New Contact Us message",
        body="",
        summary_rows=(
            ("Name:", (name or "").strip()),
            ("Email:", addr),
            ("Subject:", (subject or "").strip()),
        ),
        message_label="Message",
        message=message or "",
        footer_line=f"Reply to this email to respond to {who} at {addr}." if addr else "Reply to this email to respond.",
    )


def resolve_app_url(*, is_staging_deployment: bool, app_public_base_url: str = "") -> str:
    """Public site URL for this environment. Prefer APP_PUBLIC_BASE_URL when set."""
    raw = (app_public_base_url or "").strip().rstrip("/")
    if raw:
        return raw
    return STAGING_APP_URL if is_staging_deployment else PRODUCTION_APP_URL


def _esc(value: str) -> str:
    return html.escape((value or "").strip(), quote=True)


def _safe_http_url(url: str) -> str:
    raw = (url or "").strip()
    if raw.startswith("https://") or raw.startswith("http://"):
        return raw
    return ""


def welcome_forecast_cta_url(app_url: str) -> str:
    """Welcome-email button. Login continues to the calendar. No tokens or user data."""
    site = _safe_http_url(app_url).rstrip("/")
    if not site:
        return ""
    return f"{site}/login.html?next=/calendar"


def _safe_href(url: str) -> str:
    """HTTP(S) link, or mailto to a single email address."""
    http = _safe_http_url(url)
    if http:
        return http
    raw = (url or "").strip()
    if raw.lower().startswith("mailto:"):
        addr = raw.split(":", 1)[1].strip()
        if _EMAIL_RE.match(addr):
            return f"mailto:{addr}"
    return ""


def _paragraphs(text: str) -> list[str]:
    chunks = [part.strip() for part in (text or "").replace("\r\n", "\n").split("\n\n")]
    return [part for part in chunks if part]


def _summary_html(rows: tuple[tuple[str, str], ...]) -> str:
    """Key details (plan, amount, date) in a light panel: muted label left, value right."""
    cells: list[str] = []
    kept = [(label or "").strip().rstrip(":") for label, _ in rows]
    for (label, value), lab in zip(rows, kept):
        if not lab:
            continue
        cells.append(
            "<tr>"
            f'<td valign="top" style="padding:5px 12px 5px 0;font-family:{_FONT};font-size:14px;'
            f'line-height:1.4;color:{MUTED};">{_esc(lab)}</td>'
            f'<td valign="top" align="right" style="padding:5px 0;font-family:{_FONT};font-size:15px;'
            f'line-height:1.4;font-weight:700;color:{TEXT};">{_esc(value or "")}</td>'
            "</tr>"
        )
    if not cells:
        return ""
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        f'style="margin:4px 0 20px;background-color:{PANEL_BG};border:1px solid {BORDER};border-radius:8px;">'
        f'<tr><td style="padding:12px 18px;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">'
        f'{"".join(cells)}</table></td></tr></table>'
    )


def _message_html(label: str, message: str) -> str:
    """Escaped free text with its line breaks, in the same panel style as the details."""
    raw = (message or "").replace("\r\n", "\n").strip()
    if not raw:
        return ""
    lines = "<br>".join(html.escape(line, quote=True) for line in raw.split("\n"))
    label_html = (
        f'<p style="margin:0 0 8px;font-family:{_FONT};font-size:14px;line-height:1.4;'
        f'font-weight:700;color:{TEXT};">{_esc(label)}</p>'
        if (label or "").strip()
        else ""
    )
    return (
        f"{label_html}"
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        f'style="margin:0 0 20px;background-color:{PANEL_BG};border:1px solid {BORDER};border-radius:8px;">'
        f'<tr><td style="padding:14px 18px;font-family:{_FONT};font-size:15px;line-height:1.6;'
        f'color:{BODY_TEXT};word-break:break-word;">{lines}</td></tr></table>'
    )


def _p_html(text: str, *, color: str, size: str = "16px", weight: str = "400", extra: str = "") -> str:
    return (
        f'<p style="margin:0 0 16px;font-family:{_FONT};font-size:{size};'
        f'line-height:1.6;font-weight:{weight};color:{color};{extra}">{_esc(text)}</p>'
    )


def _p_html_with_link(
    text: str,
    *,
    link_label: str,
    link_url: str,
    color: str,
    size: str = "16px",
    extra: str = "",
) -> str:
    """Escape a paragraph and link one exact word, such as Billing."""
    label = (link_label or "").strip()
    href = _safe_href(link_url)
    if not label or not href or label not in (text or ""):
        return _p_html(text, color=color, size=size, extra=extra)
    before, after = (text or "").split(label, 1)
    inner = (
        f"{html.escape(before, quote=True)}"
        f'<a href="{_esc(href)}" style="color:{LINK};text-decoration:underline;">{html.escape(label, quote=True)}</a>'
        f"{html.escape(after, quote=True)}"
    )
    return (
        f'<p style="margin:0 0 16px;font-family:{_FONT};font-size:{size};'
        f'line-height:1.6;font-weight:400;color:{color};{extra}">{inner}</p>'
    )


def _cta_vml_width(label: str) -> int:
    return min(360, max(200, 9 * len(label) + 64))


def render_cta_html(*, label: str, url: str) -> str:
    """Outlook-safe primary button (VML for Outlook desktop, padded link elsewhere)."""
    href = _safe_http_url(url)
    text = (label or "").strip()
    if not href or not text:
        return ""
    esc_label = _esc(text)
    esc_href = _esc(href)
    width = _cta_vml_width(text)
    return f"""
<table role="presentation" cellpadding="0" cellspacing="0" border="0" class="email-btn" style="margin:8px 0 24px;">
  <tr>
    <td align="center" bgcolor="{CTA_BG}" style="border-radius:8px;background-color:{CTA_BG};">
      <!--[if mso]>
      <v:roundrect xmlns:v="urn:schemas-microsoft-com:vml" xmlns:w="urn:schemas-microsoft-com:office:word" href="{esc_href}" style="height:48px;v-text-anchor:middle;width:{width}px;" arcsize="17%" stroke="f" fillcolor="{CTA_BG}">
        <w:anchorlock/>
        <center style="color:{CTA_FG};font-family:Arial,Helvetica,sans-serif;font-size:16px;font-weight:bold;">{esc_label}</center>
      </v:roundrect>
      <![endif]-->
      <!--[if !mso]><!-->
      <a href="{esc_href}" class="email-btn-link" style="display:inline-block;background-color:{CTA_BG};color:{CTA_FG};font-family:{_FONT};font-size:16px;font-weight:700;line-height:20px;text-decoration:none;padding:14px 28px;border-radius:8px;mso-hide:all;">{esc_label}</a>
      <!--<![endif]-->
    </td>
  </tr>
</table>
""".strip()


def _link_fallback_html(url: str) -> str:
    href = _safe_http_url(url)
    if not href:
        return ""
    return (
        f'<p style="margin:0 0 6px;font-family:{_FONT};font-size:13px;line-height:1.5;color:{SUBTLE};">'
        "If the button doesn’t work, copy and paste this link into your browser:</p>"
        f'<p style="margin:0 0 24px;font-family:{_FONT};font-size:13px;line-height:1.5;word-break:break-all;">'
        f'<a href="{_esc(href)}" style="color:{LINK};text-decoration:underline;">{_esc(href)}</a></p>'
    )


def email_logo_url(app_url: str) -> str:
    site = _safe_http_url(app_url).rstrip("/")
    return f"{site}{EMAIL_LOGO_PATH}" if site else ""


def _wordmark_html(*, app_url: str) -> str:
    """Site wordmark image. With images blocked, the alt text shows "BalanceWhiz" in white on the green bar."""
    alt_style = (
        f"font-family:{_FONT};font-size:18px;line-height:{EMAIL_LOGO_HEIGHT}px;font-weight:700;color:#FFFFFF;"
    )
    src = email_logo_url(app_url)
    if not src:
        return f'<span style="{alt_style}">{_esc(SITE_NAME)}</span>'
    img = (
        f'<img src="{_esc(src)}" width="{EMAIL_LOGO_WIDTH}" height="{EMAIL_LOGO_HEIGHT}" alt="{_esc(SITE_NAME)}" '
        f'style="display:block;border:0;outline:none;text-decoration:none;width:{EMAIL_LOGO_WIDTH}px;'
        f'height:{EMAIL_LOGO_HEIGHT}px;{alt_style}">'
    )
    return f'<a href="{_esc(_safe_http_url(app_url))}" style="text-decoration:none;color:#FFFFFF;">{img}</a>'


def _preheader_html(preheader: str) -> str:
    """Hidden inbox preview text. No filler entities or extra stuffing."""
    text = (preheader or "").strip()
    if not text:
        return ""
    return (
        f'<div style="display:none;max-height:0;overflow:hidden;">{_esc(text)}</div>'
    )


def render_transactional_html(content: TransactionalEmailContent, *, app_url: str) -> str:
    heading = (content.heading or "").strip()
    body_parts = _paragraphs(content.body)
    extra_parts = _paragraphs(content.additional_text)
    support = (content.support_line or "").strip()
    preheader = (content.preheader or "").strip()
    subject = (content.subject or "").strip() or SITE_NAME
    site = _safe_http_url(app_url)
    cta = render_cta_html(label=content.cta_label, url=content.cta_url)

    body_html = "".join(_p_html(part, color=BODY_TEXT) for part in body_parts)
    summary_html = _summary_html(tuple(content.summary_rows or ()))
    message_html = _message_html(content.message_label, content.message)
    extra_html = "".join(_p_html(part, color=BODY_TEXT) for part in extra_parts)
    fallback_html = _link_fallback_html(content.cta_url) if (cta and content.show_link_fallback) else ""
    heading_html = (
        f'<h1 style="margin:0 0 16px;font-family:{_FONT};font-size:22px;line-height:1.3;'
        f'font-weight:700;color:{TEXT};">{_esc(heading)}</h1>'
        if heading
        else ""
    )
    support_parts = _paragraphs(support)
    support_html = ""
    if support_parts:
        last = len(support_parts) - 1
        support_html = "".join(
            _p_html_with_link(
                part,
                link_label=content.support_link_label,
                link_url=content.support_link_url,
                color=MUTED,
                size="14px",
                extra="margin:0;" if i == last else "margin:0 0 8px;",
            )
            for i, part in enumerate(support_parts)
        )
    inner = f"{heading_html}{body_html}{summary_html}{message_html}{extra_html}{cta}{fallback_html}{support_html}"
    host = site.split("://", 1)[-1].rstrip("/") if site else ""
    footer_brand = (
        f'{_esc(SITE_NAME)} &middot; <a href="{_esc(site)}" style="color:{SUBTLE};text-decoration:underline;">{_esc(host)}</a>'
        if site
        else _esc(SITE_NAME)
    )
    footer_line = (content.footer_line or "").strip()
    footer_support = (
        _esc(footer_line)
        if footer_line
        else (
            "Questions? Reply to this email or contact us at "
            f'<a href="{_esc(SUPPORT_MAILTO)}" style="color:{LINK};text-decoration:underline;">{_esc(SUPPORT_EMAIL)}</a>.'
        )
    )

    return f"""<!DOCTYPE html>
<html lang="en" xmlns="http://www.w3.org/1999/xhtml" xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <meta http-equiv="X-UA-Compatible" content="IE=edge"/>
  <meta name="color-scheme" content="light"/>
  <meta name="supported-color-schemes" content="light"/>
  <title>{_esc(subject)}</title>
  <!--[if mso]>
  <noscript>
    <xml>
      <o:OfficeDocumentSettings>
        <o:PixelsPerInch>96</o:PixelsPerInch>
      </o:OfficeDocumentSettings>
    </xml>
  </noscript>
  <![endif]-->
  <style type="text/css">
    body, table, td, a {{ -webkit-text-size-adjust: 100%; -ms-text-size-adjust: 100%; }}
    table, td {{ mso-table-lspace: 0pt; mso-table-rspace: 0pt; }}
    img {{ -ms-interpolation-mode: bicubic; border: 0; }}
    @media only screen and (max-width: 620px) {{
      .email-outer {{ padding: 16px 8px !important; }}
      .email-card {{ width: 100% !important; }}
      .email-pad {{ padding-left: 22px !important; padding-right: 22px !important; }}
      .email-btn {{ width: 100% !important; }}
      .email-btn-link {{ display: block !important; text-align: center !important; }}
    }}
  </style>
</head>
<body style="margin:0;padding:0;background-color:{PAGE_BG};">
  {_preheader_html(preheader)}
  <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" style="background-color:{PAGE_BG};">
    <tr>
      <td align="center" class="email-outer" style="padding:32px 16px;">
        <table role="presentation" cellpadding="0" cellspacing="0" border="0" width="600" class="email-card" style="width:600px;max-width:600px;background-color:{CARD_BG};border:1px solid {BORDER};border-radius:12px;">
          <tr>
            <td class="email-pad" bgcolor="{HEADER_BG}" style="padding:22px 36px;background-color:{HEADER_BG};border-radius:12px 12px 0 0;">
              {_wordmark_html(app_url=site)}
            </td>
          </tr>
          <tr>
            <td class="email-pad" style="padding:32px 36px 12px;">
              {inner}
            </td>
          </tr>
          <tr>
            <td class="email-pad" style="padding:20px 36px 24px;border-top:1px solid {BORDER};">
              <p style="margin:0 0 6px;font-family:{_FONT};font-size:13px;line-height:1.5;color:{MUTED};">
                {footer_support}
              </p>
              <p style="margin:0;font-family:{_FONT};font-size:12px;line-height:1.5;color:{SUBTLE};">
                {footer_brand}
              </p>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>
"""


def render_transactional_text(content: TransactionalEmailContent, *, app_url: str) -> str:
    lines: list[str] = []
    heading = (content.heading or "").strip()
    if heading:
        lines.append(heading)
        lines.append("")
    for part in _paragraphs(content.body):
        lines.append(part)
        lines.append("")
    summary_rows = tuple(content.summary_rows or ())
    if summary_rows:
        for label, value in summary_rows:
            lab = (label or "").strip()
            if lab:
                lines.append(f"{lab} {value or ''}".rstrip())
        lines.append("")
    message = (content.message or "").replace("\r\n", "\n").strip()
    if message:
        label = (content.message_label or "").strip()
        if label:
            lines.append(f"{label}:")
        lines.append(message)
        lines.append("")
    for part in _paragraphs(content.additional_text):
        lines.append(part)
        lines.append("")
    cta_label = (content.cta_label or "").strip()
    cta_url = _safe_http_url(content.cta_url)
    if cta_label and cta_url:
        lines.append(f"{cta_label}:")
        lines.append(cta_url)
        lines.append("")
    support = (content.support_line or "").strip()
    if support:
        lines.append(support)
        link = _safe_href(content.support_link_url)
        if link and (content.support_link_label or "").strip() and (content.support_link_label or "").strip() in support:
            lines.append(link)
        lines.append("")
    lines.append("—")
    lines.append((content.footer_line or "").strip() or FOOTER_SUPPORT)
    site = _safe_http_url(app_url)
    lines.append(f"{SITE_NAME} · {site}" if site else SITE_NAME)
    return "\n".join(lines).strip() + "\n"


def render_transactional_email(content: TransactionalEmailContent, *, app_url: str) -> tuple[str, str]:
    """Return (html_body, text_body) for a transactional message."""
    return (
        render_transactional_html(content, app_url=app_url),
        render_transactional_text(content, app_url=app_url),
    )
