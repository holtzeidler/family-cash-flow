"""Every product email uses one sender, and password reset replies go to support.

Uses a disposable local SQLite file. Does not call Resend, Stripe, or a hosted database.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "e2e"))

from smoke_guard import (  # noqa: E402
    apply_safe_environment,
    assert_process_is_safe,
    smoke_db_path,
)

_DB = smoke_db_path("balancewhiz-smoke-email-sender.db")
_DB.parent.mkdir(parents=True, exist_ok=True)
for _extra in (_DB, Path(str(_DB) + "-wal"), Path(str(_DB) + "-shm")):
    if _extra.exists():
        _extra.unlink()

apply_safe_environment(_DB)
assert_process_is_safe(_DB)

sys.path.insert(0, str(ROOT / "backend"))
from app import email_service  # noqa: E402
from app import main as app_main  # noqa: E402

ROOT_SENDER = "BalanceWhiz <notifications@balancewhiz.com>"
STAGING_SENDER = "BalanceWhiz <notifications@updates.balancewhiz.com>"


@pytest.fixture
def sent(monkeypatch):
    calls: list[dict] = []

    class _Emails:
        @staticmethod
        def send(params):
            calls.append(dict(params))
            return {"id": "test-id"}

    import resend

    monkeypatch.setattr(resend, "Emails", _Emails)
    return calls


CONFIGURED_SENDER = "BalanceWhiz <hello@balancewhiz.com>"


def _production(monkeypatch, resend_from: str = "") -> None:
    monkeypatch.setattr(app_main, "_is_staging_deployment", lambda: False)
    monkeypatch.setattr(app_main.settings, "RESEND_FROM", resend_from)


def _welcome() -> None:
    email_service.send_welcome_email(api_key="re_test", to_addr="a@example.com", app_url="https://balancewhiz.com")


def test_production_sends_from_resend_from(monkeypatch, sent):
    _production(monkeypatch, CONFIGURED_SENDER)
    _welcome()
    email_service.send_trial_ending_email(api_key="re_test", to_addr="a@example.com", app_url="https://balancewhiz.com")
    email_service.send_payment_failed_email(
        api_key="re_test",
        to_addr="a@example.com",
        app_url="https://balancewhiz.com",
        plan_label="Monthly",
        amount_display="$9",
    )
    assert [c["from"] for c in sent] == [CONFIGURED_SENDER] * 3
    assert sent[-1]["reply_to"] == "support@balancewhiz.com"


def test_production_without_resend_from_uses_the_root_domain(monkeypatch, sent):
    assert email_service.DEFAULT_FROM == ROOT_SENDER
    for blank in ("", "   "):
        _production(monkeypatch, blank)
        _welcome()
    assert [c["from"] for c in sent] == [ROOT_SENDER, ROOT_SENDER]


def test_staging_keeps_the_updates_sender_whatever_resend_from_holds(monkeypatch, sent):
    monkeypatch.setattr(app_main, "_is_staging_deployment", lambda: True)
    for value in ("", CONFIGURED_SENDER):
        monkeypatch.setattr(app_main.settings, "RESEND_FROM", value)
        _welcome()
        email_service.send_staging_test_email(api_key="re_test", template="welcome")
    assert [c["from"] for c in sent] == [STAGING_SENDER] * 4


def test_explicit_sender_still_wins(monkeypatch, sent):
    _production(monkeypatch, CONFIGURED_SENDER)
    email_service.send_welcome_email(
        api_key="re_test", to_addr="a@example.com", app_url="https://balancewhiz.com", from_addr=ROOT_SENDER
    )
    assert sent[-1]["from"] == ROOT_SENDER


def test_no_wrapper_pins_its_own_sender():
    src = (ROOT / "backend" / "app" / "email_service.py").read_text(encoding="utf-8")
    assert "from_addr: str = DEFAULT_FROM" not in src
    assert "from_addr or DEFAULT_FROM" not in src
    assert "updates.balancewhiz.com" not in src.split("DEFAULT_FROM =", 1)[1].split("\n", 1)[0]


def test_password_reset_replies_go_to_support(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(app_main, "_contact_resend_configured", lambda: True)
    monkeypatch.setattr(app_main.settings, "TRANSACTIONAL_REPLY_TO", "support@balancewhiz.com")
    monkeypatch.setattr(app_main, "_send_invite_via_resend_sync", lambda **kw: captured.update(kw))
    app_main._send_password_reset_email_sync(to_addr="a@example.com", subject="Reset", text_body="Body")
    assert captured["reply_to"] == "support@balancewhiz.com"


def test_password_reset_and_contact_send_from_resend_from(monkeypatch):
    import json
    import urllib.request

    payloads: list[dict] = []

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b"{}"

        def getcode(self):
            return 200

    def _urlopen(req, timeout=None):
        payloads.append(json.loads(req.data.decode("utf-8")))
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", _urlopen)
    monkeypatch.setattr(app_main.settings, "RESEND_API_KEY", "re_test")
    monkeypatch.setattr(app_main.settings, "RESEND_FROM", CONFIGURED_SENDER)
    monkeypatch.setattr(app_main.settings, "CONTACT_EMAIL_TO", "support@balancewhiz.com")
    monkeypatch.setattr(app_main.settings, "TRANSACTIONAL_REPLY_TO", "support@balancewhiz.com")
    app_main._send_password_reset_email_sync(to_addr="a@example.com", subject="Reset", text_body="Body")
    app_main._send_contact_via_resend_sync(
        to_addr="support@balancewhiz.com", subject="Contact", text_body="Hi", reply_to="a@example.com"
    )
    assert [p["from"] for p in payloads] == [CONFIGURED_SENDER, CONFIGURED_SENDER]
    assert payloads[0]["reply_to"] == "support@balancewhiz.com"
