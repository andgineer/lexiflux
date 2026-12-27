import allure
import pytest
from django.test import Client, override_settings

from lexiflux.environments import docker

pytestmark = [allure.epic("Deployment"), allure.feature("Docker"), pytest.mark.django_db]

HOST = "computer.tailnet.ts.net"


@pytest.mark.parametrize("path", ["/api/reader-settings/", "/translate/ask", "/api/import-book/"])
@pytest.mark.parametrize("by_docker, refused", [(True, False), (False, True)])
def test_a_change_through_an_https_proxy(approved_user, path, by_docker, refused):
    header = docker.SECURE_PROXY_SSL_HEADER if by_docker else None
    container = {"ALLOWED_HOSTS": ["*"], "CSRF_TRUSTED_ORIGINS": []}
    with override_settings(**container, SECURE_PROXY_SSL_HEADER=header):
        client = Client(enforce_csrf_checks=True)
        client.force_login(approved_user)
        proxy = {"HTTP_HOST": HOST, "HTTP_X_FORWARDED_PROTO": "https"}
        client.get("/api/boot", **proxy)
        response = client.post(
            path,
            content_type="application/json",
            HTTP_ORIGIN=f"https://{HOST}",
            HTTP_X_CSRFTOKEN=client.cookies["csrftoken"].value,
            **proxy,
        )

    assert (b"The form has expired" in response.content) is refused


def test_the_missing_app_is_taken_at_the_start():
    assert docker.DOWNLOAD_MISSING_APP
