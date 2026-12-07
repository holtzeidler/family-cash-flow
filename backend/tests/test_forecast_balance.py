"""One forecast check: a known starting balance, income, and expense.

The safe environment is set before the app is imported. This test does not
call Stripe or send email.
"""

from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "e2e"))

from smoke_guard import (  # noqa: E402
    apply_safe_environment,
    assert_loaded_settings,
    assert_process_is_safe,
    smoke_db_path,
)
from verified_signup import signup_verified  # noqa: E402

_DB = smoke_db_path("balancewhiz-smoke-pytest.db")
_DB.parent.mkdir(parents=True, exist_ok=True)
for _extra in (_DB, Path(str(_DB) + "-wal"), Path(str(_DB) + "-shm")):
    if _extra.exists():
        _extra.unlink()

apply_safe_environment(_DB)
assert_process_is_safe(_DB)

sys.path.insert(0, str(ROOT / "backend"))
from app.main import ExpectedTransactionOverride, SessionLocal, app, settings  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

assert_loaded_settings(
    database_url=settings.DATABASE_URL,
    env=settings.ENV,
    stripe_key=settings.STRIPE_SECRET_KEY,
    resend_key=settings.RESEND_API_KEY,
    smtp_host=settings.CONTACT_SMTP_HOST,
    db_filename=_DB.name,
)


def _money(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"))


def test_projected_balance_includes_starting_balance_income_and_expense():
    with TestClient(app) as client:
        created = signup_verified(
            client,
            email="bw-smoke-math@example.com",
            password="SmokeOnly1!",
            first_name="Smoke",
            last_name="Math",
        )
        assert created.status_code == 200

        families = client.get("/api/families")
        assert families.status_code == 200, families.text
        family_id = families.json()[0]["id"]

        account = client.post(
            f"/api/families/{family_id}/accounts",
            json={
                "name": "Checking",
                "type": "checking",
                "starting_balance": "1000.00",
                "starting_balance_date": "2026-09-01",
            },
        )
        assert account.status_code == 200, account.text

        income = client.post(
            f"/api/families/{family_id}/transactions",
            json={"date": "2026-09-01", "kind": "income", "amount": "300.00", "description": "Known income"},
        )
        assert income.status_code == 200, income.text

        expense = client.post(
            f"/api/families/{family_id}/transactions",
            json={"date": "2026-09-01", "kind": "expense", "amount": "125.00", "description": "Known expense"},
        )
        assert expense.status_code == 200, expense.text

        calendar = client.get(
            f"/api/families/{family_id}/calendar-month-daily",
            params={"month": "2026-09"},
        )
        assert calendar.status_code == 200, calendar.text
        by_date = {row["date"]: row for row in calendar.json()["days"]}

    # 1000 starting balance + 300 income - 125 expense = 1175, then carried forward.
    assert _money(by_date["2026-09-01"]["end"]) == Decimal("1175.00")
    assert _money(by_date["2026-09-02"]["end"]) == Decimal("1175.00")


def test_cash_and_atm_follows_the_selected_transaction_type():
    """A shared Cash & ATM category must not decide the sign by its name."""
    with TestClient(app) as client:
        created = signup_verified(
            client,
            email="bw-smoke-cash-atm@example.com",
            password="SmokeOnly1!",
            first_name="Smoke",
            last_name="Cash",
        )
        assert created.status_code == 200, created.text
        family_id = int(created.json()["family_id"])

        tree = client.get(f"/api/families/{family_id}/categories/tree")
        assert tree.status_code == 200, tree.text
        cash = next(
            category
            for group in tree.json()["groups"]
            if group["name"] == "Savings & Transfers"
            for category in group["categories"]
            if category["name"] == "Cash & ATM"
        )

        account = client.post(
            f"/api/families/{family_id}/accounts",
            json={
                "name": "Checking",
                "type": "checking",
                "starting_balance": "1000.00",
                "starting_balance_date": "2026-10-01",
            },
        )
        assert account.status_code == 200, account.text

        withdrawal = client.post(
            f"/api/families/{family_id}/transactions",
            json={
                "date": "2026-10-02",
                "kind": "expense",
                "amount": "100.00",
                "description": "ATM withdrawal",
                "category_id": cash["id"],
            },
        )
        assert withdrawal.status_code == 200, withdrawal.text
        assert withdrawal.json()["category"] == "Cash & ATM"
        assert withdrawal.json()["kind"] == "expense"

        after_withdrawal = client.get(
            f"/api/families/{family_id}/calendar-month-daily",
            params={"month": "2026-10"},
        )
        assert after_withdrawal.status_code == 200, after_withdrawal.text
        days = {row["date"]: row for row in after_withdrawal.json()["days"]}
        assert _money(days["2026-10-01"]["end"]) == Decimal("1000.00")
        assert _money(days["2026-10-02"]["end"]) == Decimal("900.00")

        deposit = client.post(
            f"/api/families/{family_id}/transactions",
            json={
                "date": "2026-10-03",
                "kind": "income",
                "amount": "100.00",
                "description": "Cash deposit",
                "category_id": cash["id"],
            },
        )
        assert deposit.status_code == 200, deposit.text
        assert deposit.json()["category"] == "Cash & ATM"
        assert deposit.json()["kind"] == "income"

        after_deposit = client.get(
            f"/api/families/{family_id}/calendar-month-daily",
            params={"month": "2026-10"},
        )
        assert after_deposit.status_code == 200, after_deposit.text
        days = {row["date"]: row for row in after_deposit.json()["days"]}
        assert _money(days["2026-10-02"]["end"]) == Decimal("900.00")
        assert _money(days["2026-10-03"]["end"]) == Decimal("1000.00")


def test_moved_expected_occurrence_updates_earlier_month_balance():
    """Moving 10/3 onto 9/30 must change September's ending balance.

    The calendar already shows that moved row. The balance used to ignore it
    because the original occurrence sits in the next month.
    """
    with TestClient(app) as client:
        created = signup_verified(
            client,
            email="bw-smoke-move@example.com",
            password="SmokeOnly1!",
            first_name="Smoke",
            last_name="Move",
        )
        assert created.status_code == 200

        families = client.get("/api/families")
        assert families.status_code == 200, families.text
        family_id = families.json()[0]["id"]

        account = client.post(
            f"/api/families/{family_id}/accounts",
            json={
                "name": "Checking",
                "type": "checking",
                "starting_balance": "10000.00",
                "starting_balance_date": "2026-09-01",
            },
        )
        assert account.status_code == 200, account.text
        account_id = account.json()["id"]

        expected = client.post(
            f"/api/families/{family_id}/expected-transactions",
            json={
                "account_id": account_id,
                "start_date": "2026-10-03",
                "end_date": "2026-10-03",
                "recurrence": "once",
                "kind": "income",
                "amount": "500.00",
                "description": "Holt Paycheck",
            },
        )
        assert expected.status_code == 200, expected.text
        expected_id = expected.json()["id"]

        before = client.get(
            f"/api/families/{family_id}/calendar-month-daily",
            params={"month": "2026-09"},
        )
        assert before.status_code == 200, before.text
        before_days = {row["date"]: row for row in before.json()["days"]}
        assert _money(before_days["2026-09-30"]["end"]) == Decimal("10000.00")

        moved = client.post(
            f"/api/families/{family_id}/expected-transactions/{expected_id}/instances/2026-10-03",
            json={
                "action": "update",
                "account_id": account_id,
                "kind": "income",
                "amount": "500.00",
                "description": "Holt Paycheck",
                "moved_to_date": "2026-09-30",
            },
        )
        assert moved.status_code == 200, moved.text

        september = client.get(
            f"/api/families/{family_id}/calendar-month-daily",
            params={"month": "2026-09"},
        )
        assert september.status_code == 200, september.text
        sept_days = {row["date"]: row for row in september.json()["days"]}
        assert _money(sept_days["2026-09-29"]["end"]) == Decimal("10000.00")
        assert _money(sept_days["2026-09-30"]["end"]) == Decimal("10500.00")
        assert _money(sept_days["2026-09-30"]["tx_net"]) == Decimal("500.00")

        october = client.get(
            f"/api/families/{family_id}/calendar-month-daily",
            params={"month": "2026-10"},
        )
        assert october.status_code == 200, october.text
        oct_days = {row["date"]: row for row in october.json()["days"]}
        assert _money(oct_days["2026-10-01"]["end"]) == Decimal("10500.00")
        assert _money(oct_days["2026-10-03"]["tx_net"]) == Decimal("0.00")
        assert _money(oct_days["2026-10-03"]["end"]) == Decimal("10500.00")


def test_identical_taxes_on_the_same_day_are_not_counted_twice():
    """Moving September's Taxes onto October 3 keeps both occurrences.

    They share a day, category, kind, and amount, and they are still two
    scheduled payments. The day subtracts each one.
    """
    with TestClient(app) as client:
        created = signup_verified(
            client,
            email="bw-smoke-taxes@example.com",
            password="SmokeOnly1!",
            first_name="Smoke",
            last_name="Taxes",
        )
        assert created.status_code == 200

        families = client.get("/api/families")
        assert families.status_code == 200, families.text
        family_id = families.json()[0]["id"]

        account = client.post(
            f"/api/families/{family_id}/accounts",
            json={
                "name": "Checking",
                "type": "checking",
                "starting_balance": "20000.00",
                "starting_balance_date": "2026-09-01",
            },
        )
        assert account.status_code == 200, account.text
        account_id = account.json()["id"]

        expected = client.post(
            f"/api/families/{family_id}/expected-transactions",
            json={
                "account_id": account_id,
                "start_date": "2026-09-03",
                "end_date": "2026-10-03",
                "recurrence": "monthly",
                "kind": "expense",
                "amount": "10662.97",
                "description": "Taxes",
            },
        )
        assert expected.status_code == 200, expected.text
        expected_id = expected.json()["id"]

        moved = client.post(
            f"/api/families/{family_id}/expected-transactions/{expected_id}/instances/2026-09-03",
            json={
                "action": "update",
                "account_id": account_id,
                "kind": "expense",
                "amount": "10662.97",
                "description": "Taxes",
                "moved_to_date": "2026-10-03",
            },
        )
        assert moved.status_code == 200, moved.text

        october = client.get(
            f"/api/families/{family_id}/expected-calendar",
            params={"month": "2026-10"},
        )
        assert october.status_code == 200, october.text
        taxes = [it for it in october.json()["items"] if it["date"] == "2026-10-03" and it["description"] == "Taxes"]
        assert sorted(it["occurrence_date"] for it in taxes) == ["2026-09-03", "2026-10-03"], taxes

        daily = client.get(
            f"/api/families/{family_id}/calendar-month-daily",
            params={"month": "2026-10"},
        )
        assert daily.status_code == 200, daily.text
        days = {row["date"]: row for row in daily.json()["days"]}
        assert _money(days["2026-10-03"]["tx_net"]) == Decimal("-21325.94")


def _taxes_series(client, email: str):
    created = signup_verified(
        client,
        email=email,
        password="SmokeOnly1!",
        first_name="Smoke",
        last_name="Taxes",
    )
    assert created.status_code == 200
    families = client.get("/api/families")
    assert families.status_code == 200, families.text
    family_id = families.json()[0]["id"]
    account = client.post(
        f"/api/families/{family_id}/accounts",
        json={
            "name": "Checking",
            "type": "checking",
            "starting_balance": "20000.00",
            "starting_balance_date": "2026-09-01",
        },
    )
    assert account.status_code == 200, account.text
    account_id = account.json()["id"]
    expected = client.post(
        f"/api/families/{family_id}/expected-transactions",
        json={
            "account_id": account_id,
            "start_date": "2026-09-03",
            "end_date": "2026-10-03",
            "recurrence": "monthly",
            "kind": "expense",
            "amount": "10662.97",
            "description": "Taxes",
        },
    )
    assert expected.status_code == 200, expected.text
    return family_id, account_id, expected.json()["id"]


def _move_taxes(client, family_id, account_id, expected_id, occurrence, moved_to):
    moved = client.post(
        f"/api/families/{family_id}/expected-transactions/{expected_id}/instances/{occurrence}",
        json={
            "action": "update",
            "account_id": account_id,
            "kind": "expense",
            "amount": "10662.97",
            "description": "Taxes",
            "moved_to_date": moved_to,
        },
    )
    assert moved.status_code == 200, moved.text


def _october_taxes(client, family_id):
    october = client.get(
        f"/api/families/{family_id}/expected-calendar",
        params={"month": "2026-10"},
    )
    assert october.status_code == 200, october.text
    return [it for it in october.json()["items"] if it["description"] == "Taxes"]


def test_moving_the_visible_stacked_taxes_row_does_not_leave_the_hidden_copy():
    """Moving October's Taxes leaves the September occurrence that was parked on that day."""
    with TestClient(app) as client:
        family_id, account_id, expected_id = _taxes_series(client, "bw-smoke-taxes-hidden@example.com")
        with SessionLocal() as db:
            db.add(
                ExpectedTransactionOverride(
                    expected_transaction_id=expected_id,
                    occurrence_date=date(2026, 9, 3),
                    cancelled=False,
                    moved_to_date=date(2026, 10, 3),
                )
            )
            db.commit()

        stacked = _october_taxes(client, family_id)
        assert sorted(it["occurrence_date"] for it in stacked) == ["2026-09-03", "2026-10-03"], stacked

        _move_taxes(client, family_id, account_id, expected_id, "2026-10-03", "2026-10-07")

        moved = _october_taxes(client, family_id)
        by_occ = {it["occurrence_date"]: it["date"] for it in moved}
        assert by_occ == {"2026-09-03": "2026-10-03", "2026-10-03": "2026-10-07"}, moved

        daily = client.get(
            f"/api/families/{family_id}/calendar-month-daily",
            params={"month": "2026-10"},
        )
        assert daily.status_code == 200, daily.text
        days = {row["date"]: row for row in daily.json()["days"]}
        assert _money(days["2026-10-03"]["tx_net"]) == Decimal("-10662.97")
        assert _money(days["2026-10-07"]["tx_net"]) == Decimal("-10662.97")


def test_moving_stacked_taxes_to_a_new_day_does_not_leave_a_copy():
    """Moving September's parked Taxes to October 7 leaves October's own Taxes on October 3."""
    with TestClient(app) as client:
        family_id, account_id, expected_id = _taxes_series(client, "bw-smoke-taxes-move@example.com")
        _move_taxes(client, family_id, account_id, expected_id, "2026-09-03", "2026-10-03")

        stacked = _october_taxes(client, family_id)
        assert sorted(it["occurrence_date"] for it in stacked) == ["2026-09-03", "2026-10-03"], stacked

        _move_taxes(client, family_id, account_id, expected_id, "2026-09-03", "2026-10-07")

        moved = _october_taxes(client, family_id)
        by_occ = {it["occurrence_date"]: it["date"] for it in moved}
        assert by_occ == {"2026-09-03": "2026-10-07", "2026-10-03": "2026-10-03"}, moved

        daily = client.get(
            f"/api/families/{family_id}/calendar-month-daily",
            params={"month": "2026-10"},
        )
        assert daily.status_code == 200, daily.text
        days = {row["date"]: row for row in daily.json()["days"]}
        assert _money(days["2026-10-03"]["tx_net"]) == Decimal("-10662.97")
        assert _money(days["2026-10-07"]["tx_net"]) == Decimal("-10662.97")


def test_rescheduling_hidden_stacked_taxes_this_and_future_does_not_leave_a_copy():
    """This and future from the visible October 3 row must not keep September's parked Taxes there."""
    with TestClient(app) as client:
        family_id, account_id, expected_id = _taxes_series(client, "bw-smoke-taxes-hidden-future@example.com")
        with SessionLocal() as db:
            db.add(
                ExpectedTransactionOverride(
                    expected_transaction_id=expected_id,
                    occurrence_date=date(2026, 9, 3),
                    cancelled=False,
                    moved_to_date=date(2026, 10, 3),
                )
            )
            db.commit()

        applied = client.post(
            f"/api/families/{family_id}/expected-transactions/{expected_id}/apply-from-occurrence/2026-10-03",
            json={
                "account_id": account_id,
                "kind": "expense",
                "amount": "10662.97",
                "description": "Taxes",
                "recurrence": "monthly",
                "effective_start_date": "2026-10-07",
            },
        )
        assert applied.status_code == 200, applied.text

        moved = _october_taxes(client, family_id)
        by_date: dict[str, list[str]] = {}
        for it in moved:
            by_date.setdefault(it["date"], []).append(it["occurrence_date"])
        assert by_date["2026-10-03"] == ["2026-09-03"], moved
        assert by_date["2026-10-07"] == ["2026-10-07"], moved


def test_rescheduling_stacked_taxes_this_and_future_does_not_leave_a_copy():
    """This and future from October's Taxes leaves September's parked occurrence alone."""
    with TestClient(app) as client:
        family_id, account_id, expected_id = _taxes_series(client, "bw-smoke-taxes-future@example.com")
        _move_taxes(client, family_id, account_id, expected_id, "2026-09-03", "2026-10-03")

        applied = client.post(
            f"/api/families/{family_id}/expected-transactions/{expected_id}/apply-from-occurrence/2026-10-03",
            json={
                "account_id": account_id,
                "kind": "expense",
                "amount": "10662.97",
                "description": "Taxes",
                "recurrence": "monthly",
                "effective_start_date": "2026-10-07",
            },
        )
        assert applied.status_code == 200, applied.text

        moved = _october_taxes(client, family_id)
        by_date: dict[str, list[str]] = {}
        for it in moved:
            by_date.setdefault(it["date"], []).append(it["occurrence_date"])
        assert by_date["2026-10-03"] == ["2026-09-03"], moved
        assert by_date["2026-10-07"] == ["2026-10-07"], moved


def _calendar_descriptions_by_date(client, family_id, month):
    res = client.get(
        f"/api/families/{family_id}/expected-calendar",
        params={"month": month},
    )
    assert res.status_code == 200, res.text
    by_date: dict[str, list[str]] = {}
    for it in res.json()["items"]:
        by_date.setdefault(it["date"], []).append(it["description"])
    return by_date


def test_moving_twice_yearly_taxes_replaces_that_date():
    """October 3 is the other twice-yearly date. Moving it to October 7 must not keep October 3.

    The date field is this occurrence. The second-yearly field still holds the
    old October 3, so a naive save used to schedule both days.
    """
    with TestClient(app) as client:
        created = signup_verified(
            client,
            email="bw-smoke-taxes-semiannual@example.com",
            password="SmokeOnly1!",
            first_name="Smoke",
            last_name="Taxes",
        )
        assert created.status_code == 200
        family_id = client.get("/api/families").json()[0]["id"]
        account_id = client.post(
            f"/api/families/{family_id}/accounts",
            json={
                "name": "Checking",
                "type": "checking",
                "starting_balance": "20000.00",
                "starting_balance_date": "2026-01-01",
            },
        ).json()["id"]
        expected = client.post(
            f"/api/families/{family_id}/expected-transactions",
            json={
                "account_id": account_id,
                "start_date": "2026-04-03",
                "recurrence": "semiannual",
                "second_day_of_month": 3,
                "second_occurrence_month": 10,
                "kind": "expense",
                "amount": "10662.97",
                "description": "Taxes",
            },
        )
        assert expected.status_code == 200, expected.text
        expected_id = expected.json()["id"]

        applied = client.post(
            f"/api/families/{family_id}/expected-transactions/{expected_id}/apply-from-occurrence/2026-10-03",
            json={
                "account_id": account_id,
                "kind": "expense",
                "amount": "10662.97",
                "description": "Taxes",
                "recurrence": "semiannual",
                "second_day_of_month": 3,
                "second_occurrence_month": 10,
                "effective_start_date": "2026-10-07",
            },
        )
        assert applied.status_code == 200, applied.text

        october = _calendar_descriptions_by_date(client, family_id, "2026-10")
        assert october.get("2026-10-03", []) == []
        assert october["2026-10-07"] == ["Taxes"]
        april = _calendar_descriptions_by_date(client, family_id, "2027-04")
        assert april["2027-04-03"] == ["Taxes"]
        next_october = _calendar_descriptions_by_date(client, family_id, "2027-10")
        assert next_october.get("2027-10-03", []) == []
        assert next_october["2027-10-07"] == ["Taxes"]


def _april_october_taxes(client, email: str, start_date: str):
    created = signup_verified(
        client,
        email=email,
        password="SmokeOnly1!",
        first_name="Smoke",
        last_name="Taxes",
    )
    assert created.status_code == 200
    family_id = client.get("/api/families").json()[0]["id"]
    account_id = client.post(
        f"/api/families/{family_id}/accounts",
        json={
            "name": "Checking",
            "type": "checking",
            "starting_balance": "20000.00",
            "starting_balance_date": "2024-01-01",
        },
    ).json()["id"]
    expected = client.post(
        f"/api/families/{family_id}/expected-transactions",
        json={
            "account_id": account_id,
            "start_date": start_date,
            "recurrence": "semiannual",
            "second_day_of_month": 1,
            "second_occurrence_month": 4,
            "kind": "expense",
            "amount": "10662.97",
            "description": "Taxes",
        },
    )
    assert expected.status_code == 200, expected.text
    return family_id, account_id, expected.json()["id"]


def _assert_october_moved_and_april_kept(client, family_id):
    october = _calendar_descriptions_by_date(client, family_id, "2026-10")
    assert october.get("2026-10-03", []) == [], october
    assert october["2026-10-07"] == ["Taxes"]
    april = _calendar_descriptions_by_date(client, family_id, "2027-04")
    assert april["2027-04-01"] == ["Taxes"]
    daily = client.get(
        f"/api/families/{family_id}/calendar-month-daily",
        params={"month": "2026-10"},
    )
    assert daily.status_code == 200, daily.text
    days = {row["date"]: row for row in daily.json()["days"]}
    assert _money(days["2026-10-03"]["tx_net"]) == Decimal("0.00")
    assert _money(days["2026-10-07"]["tx_net"]) == Decimal("-10662.97")


def test_moving_october_taxes_to_the_7th_keeps_april_1_and_drops_october_3():
    """Date 10/07/2026, second yearly date 04/01. October must not keep the 3rd."""
    with TestClient(app) as client:
        family_id, account_id, expected_id = _april_october_taxes(
            client, "bw-smoke-taxes-apr1@example.com", "2026-10-03"
        )
        applied = client.post(
            f"/api/families/{family_id}/expected-transactions/{expected_id}/apply-from-occurrence/2026-10-03",
            json={
                "account_id": account_id,
                "kind": "expense",
                "amount": "10662.97",
                "description": "Taxes",
                "recurrence": "semiannual",
                "second_day_of_month": 1,
                "second_occurrence_month": 4,
                "effective_start_date": "2026-10-07",
            },
        )
        assert applied.status_code == 200, applied.text
        _assert_october_moved_and_april_kept(client, family_id)

        family_id, account_id, expected_id = _april_october_taxes(
            client, "bw-smoke-taxes-apr1-later@example.com", "2024-10-03"
        )
        applied = client.post(
            f"/api/families/{family_id}/expected-transactions/{expected_id}/apply-from-occurrence/2026-10-03",
            json={
                "account_id": account_id,
                "kind": "expense",
                "amount": "10662.97",
                "description": "Taxes",
                "recurrence": "semiannual",
                "second_day_of_month": 1,
                "second_occurrence_month": 4,
                "effective_start_date": "2026-10-07",
            },
        )
        assert applied.status_code == 200, applied.text
        _assert_october_moved_and_april_kept(client, family_id)
        this_april = _calendar_descriptions_by_date(client, family_id, "2026-04")
        assert this_april["2026-04-01"] == ["Taxes"]

        family_id, account_id, expected_id = _april_october_taxes(
            client, "bw-smoke-taxes-apr1-once@example.com", "2024-10-03"
        )
        moved = client.post(
            f"/api/families/{family_id}/expected-transactions/{expected_id}/instances/2026-10-03",
            json={
                "action": "update",
                "account_id": account_id,
                "kind": "expense",
                "amount": "10662.97",
                "description": "Taxes",
                "moved_to_date": "2026-10-07",
            },
        )
        assert moved.status_code == 200, moved.text
        _assert_october_moved_and_april_kept(client, family_id)
        next_october = _calendar_descriptions_by_date(client, family_id, "2027-10")
        assert next_october["2027-10-03"] == ["Taxes"]


def test_moving_taxes_onto_a_different_bill_keeps_both():
    with TestClient(app) as client:
        family_id, account_id, expected_id = _taxes_series(client, "bw-smoke-taxes-other@example.com")
        other = client.post(
            f"/api/families/{family_id}/expected-transactions",
            json={
                "account_id": account_id,
                "start_date": "2026-10-07",
                "end_date": "2026-10-07",
                "recurrence": "once",
                "kind": "expense",
                "amount": "333.00",
                "description": "Travel",
            },
        )
        assert other.status_code == 200, other.text

        _move_taxes(client, family_id, account_id, expected_id, "2026-10-03", "2026-10-07")

        october = client.get(
            f"/api/families/{family_id}/expected-calendar",
            params={"month": "2026-10"},
        )
        assert october.status_code == 200, october.text
        by_date: dict[str, list[str]] = {}
        for it in october.json()["items"]:
            by_date.setdefault(it["date"], []).append(it["description"])
        assert by_date.get("2026-10-03", []) == []
        assert sorted(by_date["2026-10-07"]) == ["Taxes", "Travel"]


def _paycheck_on_the_15th(client, email: str):
    created = signup_verified(
        client,
        email=email,
        password="SmokeOnly1!",
        first_name="Smoke",
        last_name="Paycheck",
    )
    assert created.status_code == 200
    families = client.get("/api/families")
    assert families.status_code == 200, families.text
    family_id = families.json()[0]["id"]
    account = client.post(
        f"/api/families/{family_id}/accounts",
        json={
            "name": "Checking",
            "type": "checking",
            "starting_balance": "10000.00",
            "starting_balance_date": "2026-10-01",
        },
    )
    assert account.status_code == 200, account.text
    account_id = account.json()["id"]
    expected = client.post(
        f"/api/families/{family_id}/expected-transactions",
        json={
            "account_id": account_id,
            "start_date": "2026-10-15",
            "recurrence": "monthly",
            "kind": "income",
            "amount": "5456.75",
            "description": "Holt Paycheck",
            "bg_color": "#d1d5db",
        },
    )
    assert expected.status_code == 200, expected.text
    return family_id, account_id, expected.json()["id"]


def _paychecks_on(client, family_id, day: str):
    res = client.get(
        f"/api/families/{family_id}/expected-calendar",
        params={"month": day[:7]},
    )
    assert res.status_code == 200, res.text
    return [
        it
        for it in res.json()["items"]
        if it["date"] == day and it["description"] == "Holt Paycheck"
    ]


def test_one_date_amount_edit_replaces_that_paycheck_only():
    """Editing one paycheck date must not add a second paycheck or change later dates."""
    with TestClient(app) as client:
        family_id, account_id, expected_id = _paycheck_on_the_15th(
            client, "bw-smoke-paycheck-one-date@example.com"
        )
        updated = client.post(
            f"/api/families/{family_id}/expected-transactions/{expected_id}/instances/2026-11-15",
            json={
                "action": "update",
                "account_id": account_id,
                "kind": "income",
                "amount": "4805.35",
                "description": "Holt Paycheck",
                "bg_color": "#e7d0d0",
            },
        )
        assert updated.status_code == 200, updated.text

        november = _paychecks_on(client, family_id, "2026-11-15")
        assert [(it["amount"], it["occurrence_date"]) for it in november] == [
            ("4805.35", "2026-11-15")
        ]
        december = _paychecks_on(client, family_id, "2026-12-15")
        assert [it["amount"] for it in december] == ["5456.75"]

        series = client.get(f"/api/families/{family_id}/expected-transactions")
        assert series.status_code == 200, series.text
        paychecks = [row for row in series.json() if row["description"] == "Holt Paycheck"]
        assert len(paychecks) == 1
        assert _money(paychecks[0]["amount"]) == Decimal("5456.75")

        posted = client.get(
            f"/api/families/{family_id}/transactions",
            params={"month": "2026-11"},
        )
        assert posted.status_code == 200, posted.text
        assert posted.json()["items"] == []


def test_one_date_amount_edit_does_not_reveal_a_hidden_copy_on_that_day():
    """A paycheck already parked on this day must not reappear when this date's amount changes."""
    with TestClient(app) as client:
        family_id, account_id, expected_id = _paycheck_on_the_15th(
            client, "bw-smoke-paycheck-stacked@example.com"
        )
        moved = client.post(
            f"/api/families/{family_id}/expected-transactions/{expected_id}/instances/2026-10-15",
            json={
                "action": "update",
                "account_id": account_id,
                "kind": "income",
                "amount": "5456.75",
                "description": "Holt Paycheck",
                "moved_to_date": "2026-11-15",
            },
        )
        assert moved.status_code == 200, moved.text
        parked = _paychecks_on(client, family_id, "2026-11-15")
        assert sorted(it["occurrence_date"] for it in parked) == ["2026-10-15", "2026-11-15"], parked

        updated = client.post(
            f"/api/families/{family_id}/expected-transactions/{expected_id}/instances/2026-11-15",
            json={
                "action": "update",
                "account_id": account_id,
                "kind": "income",
                "amount": "4805.35",
                "description": "Holt Paycheck",
                "bg_color": "#e7d0d0",
            },
        )
        assert updated.status_code == 200, updated.text

        november = _paychecks_on(client, family_id, "2026-11-15")
        assert sorted((it["occurrence_date"], it["amount"]) for it in november) == [
            ("2026-10-15", "5456.75"),
            ("2026-11-15", "4805.35"),
        ], november
        december = _paychecks_on(client, family_id, "2026-12-15")
        assert [it["amount"] for it in december] == ["5456.75"]
        october = _paychecks_on(client, family_id, "2026-10-15")
        assert october == []

        daily = client.get(
            f"/api/families/{family_id}/calendar-month-daily",
            params={"month": "2026-11"},
        )
        assert daily.status_code == 200, daily.text
        days = {row["date"]: row for row in daily.json()["days"]}
        assert _money(days["2026-11-15"]["tx_net"]) == Decimal("10262.10")

        series = client.get(f"/api/families/{family_id}/expected-transactions")
        assert series.status_code == 200, series.text
        assert len([row for row in series.json() if row["description"] == "Holt Paycheck"]) == 1


def test_one_date_amount_edit_keeps_a_different_paycheck_already_on_that_day():
    with TestClient(app) as client:
        family_id, account_id, expected_id = _paycheck_on_the_15th(
            client, "bw-smoke-paycheck-distinct@example.com"
        )
        moved = client.post(
            f"/api/families/{family_id}/expected-transactions/{expected_id}/instances/2026-10-15",
            json={
                "action": "update",
                "account_id": account_id,
                "kind": "income",
                "amount": "100.00",
                "description": "Holt Paycheck",
                "moved_to_date": "2026-11-15",
            },
        )
        assert moved.status_code == 200, moved.text

        updated = client.post(
            f"/api/families/{family_id}/expected-transactions/{expected_id}/instances/2026-11-15",
            json={
                "action": "update",
                "account_id": account_id,
                "kind": "income",
                "amount": "4805.35",
                "description": "Holt Paycheck",
            },
        )
        assert updated.status_code == 200, updated.text

        november = sorted(it["amount"] for it in _paychecks_on(client, family_id, "2026-11-15"))
        assert november == ["100.00", "4805.35"]


def test_calendar_month_daily_pad_months_matches_single_month_requests():
    """One padded request must equal three single-month simulations."""
    with TestClient(app) as client:
        created = signup_verified(
            client,
            email="bw-smoke-pad-months@example.com",
            password="SmokeOnly1!",
            first_name="Smoke",
            last_name="Pad",
        )
        assert created.status_code == 200, created.text
        family_id = int(created.json()["family_id"])

        account = client.post(
            f"/api/families/{family_id}/accounts",
            json={
                "name": "Checking",
                "type": "checking",
                "starting_balance": "1000.00",
                "starting_balance_date": "2026-08-01",
            },
        )
        assert account.status_code == 200, account.text

        for day, kind, amount in (
            ("2026-08-15", "income", "200.00"),
            ("2026-09-10", "expense", "50.00"),
            ("2026-10-05", "income", "75.00"),
        ):
            row = client.post(
                f"/api/families/{family_id}/transactions",
                json={"date": day, "kind": kind, "amount": amount, "description": day},
            )
            assert row.status_code == 200, row.text

        padded = client.get(
            f"/api/families/{family_id}/calendar-month-daily",
            params={"month": "2026-09", "pad_months": 1},
        )
        assert padded.status_code == 200, padded.text
        padded_days = {row["date"]: row for row in padded.json()["days"]}
        assert "2026-08-01" in padded_days
        assert "2026-09-30" in padded_days
        assert "2026-10-31" in padded_days

        for month in ("2026-08", "2026-09", "2026-10"):
            alone = client.get(
                f"/api/families/{family_id}/calendar-month-daily",
                params={"month": month},
            )
            assert alone.status_code == 200, alone.text
            for row in alone.json()["days"]:
                got = padded_days[row["date"]]
                assert got["end"] == row["end"], row["date"]
                assert got["tx_net"] == row["tx_net"], row["date"]
                assert got["start"] == row["start"], row["date"]


def test_verified_checkpoint_keeps_later_month_balances_identical():
    """A verified balance before the month must not change later calendar math."""
    with TestClient(app) as client:
        created = signup_verified(
            client,
            email="bw-smoke-verified-anchor@example.com",
            password="SmokeOnly1!",
            first_name="Smoke",
            last_name="Anchor",
        )
        assert created.status_code == 200, created.text
        family_id = int(created.json()["family_id"])

        account = client.post(
            f"/api/families/{family_id}/accounts",
            json={
                "name": "Checking",
                "type": "checking",
                "starting_balance": "5000.00",
                "starting_balance_date": "2026-01-01",
            },
        )
        assert account.status_code == 200, account.text

        for day, kind, amount in (
            ("2026-01-15", "income", "1000.00"),
            ("2026-02-01", "expense", "250.00"),
            ("2026-03-10", "expense", "100.00"),
            ("2026-03-20", "income", "40.00"),
        ):
            row = client.post(
                f"/api/families/{family_id}/transactions",
                json={"date": day, "kind": kind, "amount": amount, "description": day},
            )
            assert row.status_code == 200, row.text

        before = client.get(
            f"/api/families/{family_id}/calendar-month-daily",
            params={"month": "2026-03"},
        )
        assert before.status_code == 200, before.text
        before_days = {row["date"]: row for row in before.json()["days"]}

        # Checkpoint the exact projected end of Feb 28 so March carry-in is unchanged.
        feb_end = before_days["2026-03-01"]["start"]
        verified = client.post(
            f"/api/families/{family_id}/verified-balances",
            json={"date": "2026-02-28", "amount": feb_end},
        )
        assert verified.status_code == 200, verified.text

        after = client.get(
            f"/api/families/{family_id}/calendar-month-daily",
            params={"month": "2026-03"},
        )
        assert after.status_code == 200, after.text
        after_days = {row["date"]: row for row in after.json()["days"]}

        for iso, row in before_days.items():
            got = after_days[iso]
            assert got["end"] == row["end"], iso
            assert got["tx_net"] == row["tx_net"], iso
            assert got["start"] == row["start"], iso
