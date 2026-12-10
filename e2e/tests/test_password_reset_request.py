"""Forgot password: Enter in the email field sends the reset link, once."""

from __future__ import annotations

import pytest
from playwright.sync_api import expect

from support import assert_route_ok

RESET_REQUEST = "**/api/public/password-reset/request"


def _open_forgot(page) -> None:
    response = page.goto("/login.html")
    assert_route_ok(response, "/login.html")
    page.locator("#loginForgotBtn").click()
    expect(page.locator("#pwForgotEmail")).to_be_visible()


def _count_requests(page) -> list:
    bodies: list = []

    def _handle(route):
        bodies.append(route.request.post_data_json)
        route.fulfill(status=200, content_type="application/json", body='{"ok": true}')

    page.route(RESET_REQUEST, _handle)
    return bodies


@pytest.mark.smoke_title("Forgot password: Enter sends the reset link")
def test_enter_in_email_sends_reset_link(page, guard):
    _open_forgot(page)
    bodies = _count_requests(page)
    page.locator("#pwForgotEmail").fill("reset-enter@example.com")
    page.locator("#pwForgotEmail").press("Enter")
    expect(page.locator("#loginFlowForgotSent")).to_be_visible()
    assert bodies == [{"email": "reset-enter@example.com"}]
    guard.assert_clean()


@pytest.mark.smoke_title("Forgot password: Enter with no email shows the error")
def test_enter_with_empty_email_shows_error(page, guard):
    _open_forgot(page)
    bodies = _count_requests(page)
    page.locator("#pwForgotEmail").press("Enter")
    expect(page.locator("#pwForgotRequestErr")).to_have_text("Please enter your email.")
    expect(page.locator("#forgot")).to_be_visible()
    assert bodies == []
    guard.assert_clean()
