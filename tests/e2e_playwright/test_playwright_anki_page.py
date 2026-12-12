from datetime import UTC, datetime
from types import SimpleNamespace

import allure
import pytest
from django.urls import reverse
from playwright.sync_api import Page, expect

from lexiflux.anki import accounts
from lexiflux.anki.store import SyncState
from lexiflux.models import AnkiWebConnection

pytestmark = [
    pytest.mark.django_db(transaction=True),
    allure.epic("Instant Anki"),
    allure.feature("Anki page"),
]


def show(page: Page, server_url: str, monkeypatch, **state) -> None:
    login = SimpleNamespace(account="reader@example.com", username="reader@example.com")
    login.source = AnkiWebConnection.OWN
    status = SyncState(
        enabled=True,
        last_result="ok",
        last_sync_at=datetime(2026, 12, 12, 8, 15, tzinfo=UTC),
        unsynced_changes=False,
        full_sync_required=False,
        **state,
    )
    monkeypatch.setattr(accounts, "login_of", lambda user: login)  # noqa: ARG005
    monkeypatch.setattr(accounts, "status_of", lambda account: ("open", status, None))  # noqa: ARG005
    page.goto(f"{server_url}{reverse('anki')}")


@pytest.mark.browser_context_args(timezone_id="Europe/Belgrade")
def test_the_last_sync_is_shown_in_the_readers_local_time(
    logged_in_page: Page, server_url, monkeypatch
):
    show(logged_in_page, server_url, monkeypatch)

    expect(logged_in_page.locator(".anki-last-sync")).to_have_text("2026-12-12 09:15 (ok)")
    expect(logged_in_page.locator(".anki-ankiweb-newer")).to_have_count(0)


def test_changes_from_other_devices_are_not_shown_as_waiting_for_ankiweb(
    logged_in_page: Page, server_url, monkeypatch
):
    show(logged_in_page, server_url, monkeypatch, ankiweb_newer=True)

    expect(logged_in_page.locator(".anki-unsynced")).to_have_text("none")
    expect(logged_in_page.locator(".anki-ankiweb-newer")).to_contain_text("other devices")
