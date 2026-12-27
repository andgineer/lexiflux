from unittest.mock import patch

import allure
import pytest
from django.test import Client

pytestmark = [allure.epic("Pages endpoints"), allure.feature("Errors"), pytest.mark.django_db]


@pytest.fixture
def failing(approved_user):
    client = Client(raise_request_exception=False)
    client.force_login(approved_user)
    with patch("lexiflux.views.app_views._visible_books", side_effect=RuntimeError("Broken")):
        yield client


@pytest.mark.parametrize(
    "accept", [{}, {"HTTP_ACCEPT": "*/*"}], ids=["the calibre plugin", "the app"]
)
def test_a_program_gets_json(failing, accept):
    response = failing.get("/api/library", **accept)
    assert (response.status_code, response.json()["error"]) == (500, "Broken")


def test_a_reader_gets_the_page(failing):
    accept = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
    response = failing.get("/api/library", HTTP_ACCEPT=accept)
    assert response.status_code == 500
    assert b"Something went wrong" in response.content
    assert b"Broken" not in response.content


@pytest.mark.parametrize("path", ["/calibre/status/", "/calibre/upload/"])
def test_the_calibre_plugin_gets_json(path):
    with patch("lexiflux.models.APIToken.objects.select_related", side_effect=RuntimeError("x")):
        with patch("lexiflux.models.APIToken.objects.get", side_effect=RuntimeError("x")):
            response = Client(raise_request_exception=False).generic(
                "POST" if "upload" in path else "GET", path, HTTP_AUTHORIZATION="Bearer abc"
            )
    assert (response.status_code, response.json()["error"]) == (500, "x")
