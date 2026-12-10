"""One branded template for every email: wordmark header, readable without images, plain-text twin.

Uses a disposable local SQLite file. Does not call Resend, Stripe, or a hosted database.
"""

from __future__ import annotations

import re
import sys
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "e2e"))

from smoke_guard import apply_safe_environment, assert_process_is_safe, smoke_db_path  # noqa: E402
from verified_signup import signup_verified  # noqa: E402

_DB = smoke_db_path("balancewhiz-smoke-email-template.db")
_DB.parent.mkdir(parents=True, exist_ok=True)
for _extra in (_DB, Path(str(_DB) + "-wal"), Path(str(_DB) + "-shm")):
    if _extra.exists():
        _extra.unlink()

apply_safe_environment(_DB)
assert_process_is_safe(_DB)

sys.path.insert(0, str(ROOT / "backend"))
from app import email_templates as T  # noqa: E402
from app.main import app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

APP = "https://balancewhiz.com"
WHEN = datetime(2026, 12, 20, 12, 0)
RESET_URL = f"{APP}/login.html?reset=tok_abcdefghijklmnopqrstuvwxyz012345"
CONFIRM_URL = f"{APP}/account-setup/?verify=tok_abcdefghijklmnopqrstuvwxyz012345"


def _every_email() -> dict[str, T.TransactionalEmailContent]:
    return {
        "verification": T.build_email_verification_content(confirm_url=CONFIRM_URL, first_name="Tracy"),
        "password_reset": T.build_password_reset_content(reset_url=RESET_URL, minutes=45),
        "welcome": T.build_welcome_email_content(app_url=APP, first_name="Tracy", trial_ends_on=WHEN),
        "existing_account": T.build_existing_account_notice_content(app_url=APP),
        "trial_3d": T.build_trial_ending_email_content(app_url=APP, trial_ends_on=WHEN),
        "trial_1d": T.build_trial_ending_1d_email_content(app_url=APP, trial_ends_on=WHEN),
        "trial_expired": T.build_trial_expired_email_content(app_url=APP),
        "plan": T.build_plan_selection_email_content(
            app_url=APP, plan_label="Monthly", price_display="$5.99/month", trial_ends_on=WHEN
        ),
        "renewal": T.build_annual_renewal_email_content(app_url=APP, renews_on=WHEN, renewal_amount="$59.99"),
        "payment_failed": T.build_payment_failed_email_content(
            app_url=APP, plan_label="Monthly", amount_display="$5.99", payment_on=WHEN
        ),
        "canceled": T.build_subscription_canceled_email_content(app_url=APP, plan_label="Monthly", access_through=WHEN),
        "ended": T.build_subscription_ended_nonpayment_email_content(app_url=APP),
        "resumed": T.build_subscription_reactivated_email_content(
            app_url=APP, resumed=True, plan_label="Monthly", amount_display="$5.99", renews_on=WHEN
        ),
        "restored": T.build_subscription_reactivated_email_content(
            app_url=APP, resumed=False, plan_label="Annual", amount_display="$59.99", renews_on=WHEN
        ),
        "card_updated": T.build_payment_method_updated_email_content(app_url=APP, card_label="Visa ending in 4242"),
        "contact": T.build_contact_notification_content(
            name="Jordan", email="jordan@example.com", subject="Billing", message="Hi"
        ),
    }


@pytest.mark.parametrize("kind", sorted(_every_email()))
def test_every_email_uses_the_branded_shell(kind):
    content = _every_email()[kind]
    html_body, text_body = T.render_transactional_email(content, app_url=APP)
    assert f'src="{APP}/assets/email-logo.png"' in html_body
    assert 'alt="BalanceWhiz"' in html_body
    assert f'bgcolor="{T.HEADER_BG}"' in html_body
    assert html_body.count("<img") == 1, "only the wordmark; no tracking pixels or decorative images"
    assert "utm_" not in html_body
    assert content.heading in html_body
    assert content.heading in text_body
    assert "<" not in text_body
    assert text_body.rstrip().endswith(f"BalanceWhiz · {APP}")
    if kind == "contact":
        assert "Reply to this email to respond to Jordan at jordan@example.com." in html_body
    else:
        assert f'href="mailto:{T.SUPPORT_EMAIL}"' in html_body
        assert T.FOOTER_SUPPORT in text_body
    if content.cta_url:
        assert f'href="{content.cta_url}"' in html_body
        assert content.cta_url in text_body
        assert "v:roundrect" in html_body, "Outlook desktop button"


@pytest.mark.parametrize("configured", ["https://balancewhiz.com", ""])
def test_production_links_and_logo_use_balancewhiz_com(configured):
    site = T.resolve_app_url(is_staging_deployment=False, app_public_base_url=configured)
    assert site == "https://balancewhiz.com"
    for kind, content in _every_email().items():
        if kind in ("verification", "password_reset"):
            continue
        rebuilt = {
            "welcome": T.build_welcome_email_content(app_url=site, trial_ends_on=WHEN),
            "plan": T.build_plan_selection_email_content(app_url=site, plan_label="Monthly", price_display="$5.99/month"),
            "card_updated": T.build_payment_method_updated_email_content(app_url=site),
        }.get(kind, content)
        html_body, text_body = T.render_transactional_email(rebuilt, app_url=site)
        assert "staging" not in html_body and "staging" not in text_body, kind
        assert 'src="https://balancewhiz.com/assets/email-logo.png"' in html_body


def test_logo_follows_the_environment_and_has_a_text_fallback():
    content = T.build_trial_expired_email_content(app_url="https://staging.balancewhiz.com")
    html_body = T.render_transactional_html(content, app_url="https://staging.balancewhiz.com")
    assert 'src="https://staging.balancewhiz.com/assets/email-logo.png"' in html_body
    no_site = T.render_transactional_html(content, app_url="")
    assert "<img" not in no_site
    assert ">BalanceWhiz</span>" in no_site


def test_logo_asset_matches_the_declared_size():
    from PIL import Image

    with Image.open(ROOT / "frontend" / "assets" / "email-logo.png") as img:
        assert img.size == (T.EMAIL_LOGO_WIDTH * 3, T.EMAIL_LOGO_HEIGHT * 3)


@pytest.mark.parametrize("kind", ["verification", "password_reset"])
def test_token_emails_show_a_copyable_fallback_link(kind):
    content = _every_email()[kind]
    html_body = T.render_transactional_html(content, app_url=APP)
    assert "If the button doesn’t work, copy and paste this link into your browser:" in html_body
    assert html_body.count(f'href="{content.cta_url}"') == 3, "VML button, HTML button, fallback link"
    assert f">{content.cta_url}</a>" in html_body


def test_other_emails_do_not_repeat_the_button_link():
    html_body = T.render_transactional_html(_every_email()["welcome"], app_url=APP)
    assert "copy and paste this link" not in html_body


def test_password_reset_keeps_expiry_and_security_instructions():
    content = T.build_password_reset_content(reset_url=RESET_URL, minutes=45)
    _, text_body = T.render_transactional_email(content, app_url=APP)
    assert content.subject == "Reset your BalanceWhiz password"
    assert "This link expires in 45 minutes and can only be used once." in text_body
    assert "If you did not request a reset, you can ignore this email." in text_body
    assert f"Reset my password:\n{RESET_URL}" in text_body


def test_password_reset_never_drops_a_relative_link():
    content = T.build_password_reset_content(reset_url="./login.html?reset=tok_abc", minutes=45)
    html_body, text_body = T.render_transactional_email(content, app_url=APP)
    assert "./login.html?reset=tok_abc" in text_body
    assert "./login.html?reset=tok_abc" in html_body


def test_verification_keeps_expiry_and_security_instructions():
    content = T.build_email_verification_content(confirm_url=CONFIRM_URL)
    _, text_body = T.render_transactional_email(content, app_url=APP)
    assert "This link expires in 60 minutes and can only be used once." in text_body
    assert "If you did not start creating a BalanceWhiz account, you can ignore this email." in text_body


def test_details_render_as_a_label_value_table():
    html_body, text_body = T.render_transactional_email(_every_email()["payment_failed"], app_url=APP)
    assert re.search(r">Amount</td>\s*<td[^>]*>\$5\.99</td>", html_body)
    assert "Amount: $5.99" in text_body
    restored_html, restored_text = T.render_transactional_email(_every_email()["restored"], app_url=APP)
    assert re.search(r">Amount paid</td>\s*<td[^>]*>\$59\.99</td>", restored_html)
    assert "Amount paid: $59.99" in restored_text
    _, card_text = T.render_transactional_email(_every_email()["card_updated"], app_url=APP)
    assert "Payment method: Visa ending in 4242" in card_text


@pytest.mark.parametrize(
    "unit_amount, interval, shown",
    [(599, "month", "$5.99/month"), (5999, "year", "$59.99/year")],
)
def test_plan_email_shows_the_subscription_price_from_stripe(unit_amount, interval, shown):
    import stripe

    from app.billing_entitlement import subscription_plan_display

    sub = stripe.Subscription.construct_from(
        {"items": {"data": [{"price": {"unit_amount": unit_amount, "recurring": {"interval": interval}}}]}},
        "sk_test_placeholder",
    )
    plan = subscription_plan_display(sub)
    assert plan is not None and plan["price_display"] == shown
    content = T.build_plan_selection_email_content(
        app_url=APP, plan_label=plan["plan_label"], price_display=plan["price_display"], renews_each=plan["renews_each"]
    )
    html_body, text_body = T.render_transactional_email(content, app_url=APP)
    assert f"Price: {shown}" in text_body
    assert f">{shown}</td>" in html_body


def test_contact_notification_escapes_input_and_keeps_line_breaks():
    content = T.build_contact_notification_content(
        name='<b>Jo</b> "x"',
        email="jo@example.com",
        subject="<script>alert(1)</script>",
        message="Line one\nLine <two>\n\nThanks",
    )
    html_body, text_body = T.render_transactional_email(content, app_url=APP)
    assert "<script>" not in html_body and "<b>Jo</b>" not in html_body
    assert "&lt;script&gt;" in html_body
    assert "Line one<br>Line &lt;two&gt;<br><br>Thanks" in html_body
    assert content.subject == "BalanceWhiz: <script>alert(1)</script>", "subject header unchanged"
    assert "Message:\nLine one\nLine <two>\n\nThanks" in text_body


def test_password_reset_request_sends_html_and_text(monkeypatch):
    sent: dict = {}
    monkeypatch.setattr("app.main._invite_email_delivery_configured", lambda: True)
    monkeypatch.setattr("app.main._send_password_reset_email_sync", lambda **kw: sent.update(kw))
    email = f"bw-smoke-{uuid.uuid4().hex[:12]}@example.com"
    with TestClient(app) as client:
        assert signup_verified(client, email=email, password="SmokeOnly1!", first_name="Reset").status_code == 200
        client.cookies.clear()
        res = client.post("/api/public/password-reset/request", json={"email": email})
    assert res.status_code == 200
    assert sent["to_addr"] == email
    assert sent["subject"] == "Reset your BalanceWhiz password"
    text_body, html_body = sent["text_body"], sent["html_body"]
    link = text_body.split("Reset my password:\n", 1)[1].split()[0]
    assert "reset=" in link and len(unquote(link.split("reset=", 1)[1])) >= 24
    assert f'href="{link}"' in html_body
    assert "expires in" in text_body and "can only be used once" in text_body


def test_contact_form_sends_html_and_keeps_reply_to(monkeypatch):
    sent: dict = {}
    monkeypatch.setattr("app.main._contact_email_configured", lambda: True)
    monkeypatch.setattr("app.main._contact_resend_configured", lambda: True)
    monkeypatch.setattr("app.main.settings.CONTACT_EMAIL_TO", "support@balancewhiz.com")
    monkeypatch.setattr("app.main._send_contact_via_resend_sync", lambda **kw: sent.update(kw))
    with TestClient(app) as client:
        res = client.post(
            "/api/public/contact",
            json={"name": "Jordan", "email": "jordan@example.com", "subject": "Billing", "message": "Hi\nthere"},
        )
    assert res.status_code == 200, res.text
    assert sent["to_addr"] == "support@balancewhiz.com"
    assert sent["reply_to"] == "jordan@example.com"
    assert sent["subject"] == "BalanceWhiz: Billing"
    assert "Hi<br>there" in sent["html_body"]
    assert "Name: Jordan\nEmail: jordan@example.com" in sent["text_body"]
