import os

import allure
import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from lexiflux.anki import accounts, loop, registry

pytestmark = [
    pytest.mark.real_anki,
    pytest.mark.skipif(
        os.environ.get("LEXIFLUX_REAL_ANKI") != "1",
        reason="syncs with the real AnkiWeb; set LEXIFLUX_REAL_ANKI=1",
    ),
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("single_user"),
    allure.epic("Instant Anki"),
    allure.feature("Real AnkiWeb"),
]


def test_the_servers_login_bootstraps_a_scratch_collection_and_shows_the_sync():
    """Writes no cards, so nothing is uploaded: the collection lands in the test's temp folder."""
    credentials = accounts.environment_credentials()
    assert credentials is not None, "set LEXIFLUX_ANKIWEB_USER and _PASSWORD"
    user = get_user_model().objects.create_user(username="reader", password="x", is_approved=True)
    client = Client()
    client.force_login(user)
    account = credentials.username.lower()

    first = client.get(reverse("anki"))
    store = loop.run(registry.store_for(account, accounts.make_store(account)), timeout=900)
    loop.run(store.sync_now(), timeout=900)
    page = client.get(reverse("anki")).content.decode()

    assert first.context["login"].source == "environment"
    assert store.collection is not None
    assert store.sync_error is None
    assert "with the server's AnkiWeb login" in page
    assert "(ok)" in page
    assert credentials.password not in page
    error = loop.run(registry.release_store(account), timeout=900)
    assert error is None
