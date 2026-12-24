import socket
import time
from urllib.parse import urlparse

import allure
import httpx
import pytest


@allure.epic("Tests")
@allure.feature("Live server")
@pytest.mark.django_db(transaction=True)
def test_an_idle_connection_does_not_block_other_requests(live_server):
    url = urlparse(live_server.url)
    with socket.create_connection((url.hostname, url.port)) as idle:
        time.sleep(0.2)
        assert httpx.get(f"{live_server.url}/healthz-none", timeout=3).status_code == 404

        idle.sendall(b"GET /healthz-none HTTP/1.1\r\nHost: localhost\r\n\r\n")
        idle.settimeout(3)
        assert b"404" in idle.recv(100)
