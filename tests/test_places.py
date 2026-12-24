import json
import sqlite3
import threading
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import allure
import pytest
from django.contrib.auth import get_user_model
from django.db import connection, connections
from django.test import Client
from django.urls import reverse

from lexiflux.models import Book, BookPage, DevicePlace, ReadingLoc

CASES = json.loads(
    (Path(__file__).parent / "resources" / "place_cases.json").read_text(encoding="utf8")
)
NOW = datetime(2027, 1, 15, 8, 0, tzinfo=timezone.utc)
BOOK_CODE = "some-book-code"
JSON_HEADERS = {"Content-Type": "application/json", "X-Lexiflux": "1"}
PHONE = "11111111-1111-4111-8111-111111111111"
COMPUTER = "22222222-2222-4222-8222-222222222222"

pytestmark = [
    allure.epic("Pages endpoints"),
    allure.feature("Reader"),
    allure.story("Reading places"),
    pytest.mark.django_db,
]


@pytest.fixture
def now(monkeypatch):
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)
    return NOW


@pytest.fixture
def other_user():
    return get_user_model().objects.create_user(
        username="other", email="other@example.com", password="other"
    )


@pytest.fixture
def reader(client, user, book):
    client.force_login(user)
    return client


def put(client, device, body, book=BOOK_CODE, headers=JSON_HEADERS):
    headers = dict(headers)
    return client.put(
        f"/api/places/{book}/{device}",
        json.dumps(body),
        content_type=headers.pop("Content-Type"),
        headers=headers,
    )


def move_id(number):
    return str(uuid.UUID(int=number))


def body(user, seq=1, page=2, word=30, age_ms=0, **changed):
    place = {"page": page, "word": word, "scroll": 0}
    return {
        "user": user.id,
        "move": move_id(seq),
        "known_moves": [move_id(known) for known in range(1, seq + 1)][-100:],
        "seq": seq,
        "age_ms": age_ms,
        "opened_age_ms": age_ms,
        **place,
        "history": [place],
        "current": 0,
        "device_name": "phone",
        **changed,
    }


def snapshot():
    return [list(model.objects.order_by("id").values()) for model in (DevicePlace, ReadingLoc)]


def stored_rows(user, book):
    return [
        {
            "device": str(row.device),
            "device_name": row.device_name,
            "move": str(row.move),
            "seq": row.seq,
            "page": row.page,
            "word": row.word,
            "scroll": row.scroll,
            "history": row.history,
            "current": row.current,
            "age_ms": (NOW - row.read_at) / timedelta(milliseconds=1),
        }
        for row in DevicePlace.objects.filter(user=user, book=book).order_by("device")
    ]


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_shared_cases(client, user, other_user, book, now, case):
    users = {"reader": user, "other": other_user}
    for row in case["stored"]:
        fields = {key: value for key, value in row.items() if key != "age_ms"}
        DevicePlace.objects.create(
            user=user, book=book, read_at=now - timedelta(milliseconds=row["age_ms"]), **fields
        )
    request = case["request"]
    session = request.get("session", "reader")
    if session:
        client.force_login(users[session])

    response = put(
        client,
        request["device"],
        {**request["body"], "user": users[request["body"]["user"]].id},
        book=request.get("book", BOOK_CODE),
        headers=request.get("headers", JSON_HEADERS),
    )

    assert response.status_code == case["status"]
    assert response["Content-Type"] == "application/json"
    if "answer" in case:
        assert response.json() == {**case["answer"], "user": user.id}
    else:
        assert response.json()["error"]
    expected = sorted(case["expected_stored"], key=lambda row: row["device"])
    assert stored_rows(user, book) == expected
    assert not DevicePlace.objects.exclude(user=user).exists()
    location = ReadingLoc.objects.filter(user=user, book=book).first()
    if expected_location := case.get("expected_location"):
        assert {
            "page": location.page_number,
            "word": location.word,
            "last_access_age_ms": (now - location.last_access) / timedelta(milliseconds=1),
        } == expected_location


def test_get_returns_every_devices_place(reader, user, other_user, book, now):
    put(reader, COMPUTER, body(user, seq=9, page=4, age_ms=60_000, device_name="computer"))
    put(reader, PHONE, body(user, seq=1, page=2, age_ms=1_000))
    DevicePlace.objects.create(
        user=other_user,
        book=book,
        device=uuid.uuid4(),
        move=uuid.uuid4(),
        seq=1,
        page=5,
        word=0,
        read_at=now,
    )

    answer = reader.get(f"/api/places/{BOOK_CODE}").json()

    assert (answer["user"], answer["book"]) == (user.id, BOOK_CODE)
    assert [(p["device"], p["device_name"], p["page"], p["age_ms"]) for p in answer["places"]] == [
        (PHONE, "phone", 2, 1_000),
        (COMPUTER, "computer", 4, 60_000),
    ]
    assert answer["places"][0]["history"] == [{"page": 2, "word": 30, "scroll": 0}]


def test_get_and_opening_the_reader_change_no_place(reader, user, book, approved_user):
    put(reader, PHONE, body(user, page=3, word=7))
    places, _ = snapshot()

    assert reader.get(f"/api/places/{BOOK_CODE}").status_code == 200
    assert snapshot()[0] == places
    assert reader.get(reverse("reader"), {"book-code": BOOK_CODE}).status_code == 200

    assert snapshot()[0] == places
    location = ReadingLoc.objects.get(user=user, book=book)
    assert (location.page_number, location.word) == (3, 7)


def test_get_creates_nothing(reader, user, book):
    assert reader.get(f"/api/places/{BOOK_CODE}").json()["places"] == []
    assert snapshot() == [[], []]


def test_get_without_a_session_is_401_json(client, book):
    response = client.get(f"/api/places/{BOOK_CODE}")
    assert response.status_code == 401
    assert response.json()["error"]


def test_auto_login_needs_no_session(client, book, monkeypatch):
    monkeypatch.setattr("lexiflux.auth.settings.lexiflux.skip_auth", True)
    book.public = True
    book.save()
    assert client.get(f"/api/places/{BOOK_CODE}").status_code == 200


def test_other_readers_book_is_403(client, user, other_user, book):
    client.force_login(other_user)
    assert client.get(f"/api/places/{BOOK_CODE}").status_code == 403
    assert put(client, PHONE, body(other_user)).status_code == 403
    assert snapshot() == [[], []]


def test_no_csrf_token_is_needed(user, book):
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)
    assert put(client, PHONE, body(user)).status_code == 200


@pytest.mark.parametrize(
    "raw", ["[1]", "{", "NaN", "[" * 200_000], ids=["list", "broken", "NaN", "nested"]
)
def test_a_body_that_is_no_json_object_is_400(reader, raw):
    response = reader.put(
        f"/api/places/{BOOK_CODE}/{PHONE}",
        raw,
        content_type="application/json",
        headers={"X-Lexiflux": "1"},
    )
    assert response.status_code == 400
    assert snapshot() == [[], []]


@pytest.mark.parametrize(
    "changed", [{"age_ms": float("nan")}, {"scroll": float("inf")}, {"page": 10**400}]
)
def test_numbers_no_database_can_hold_are_400(reader, user, changed):
    assert put(reader, PHONE, body(user, **changed)).status_code == 400


def test_an_enormous_age_is_stored_as_long_ago(reader, user, now):
    assert put(reader, PHONE, body(user, age_ms=10**30)).status_code == 200
    assert DevicePlace.objects.get().read_at < now - timedelta(days=3650)


def test_history_holds_100_entries(reader, user):
    entry = {"page": 1, "word": 1, "scroll": 0}
    assert put(reader, PHONE, body(user, history=[entry] * 100)).status_code == 200
    assert put(reader, PHONE, body(user, seq=2, history=[entry] * 101)).status_code == 400


def test_reading_location_follows_the_newest_place(reader, user, book):
    put(reader, COMPUTER, body(user, seq=1, page=5, word=3, age_ms=60_000))
    location = ReadingLoc.objects.get(user=user, book=book)
    assert (location.page_number, location.word, location.last_position_percent) == (5, 3, 100.0)

    put(reader, PHONE, body(user, seq=1, page=2, word=8, age_ms=1_000))
    location.refresh_from_db()
    assert (location.page_number, location.word, location.last_position_percent) == (2, 8, 25.0)
    assert (location.furthest_reading_page, location.furthest_reading_word) == (5, 3)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("devices", [[PHONE, PHONE], [PHONE, COMPUTER]], ids=["one", "two"])
def test_simultaneous_writes(user, book, tmp_path, monkeypatch, devices):
    """On a database file: the shared in-memory one has other locks."""
    codes = [f"book-{i}" for i in range(15)]
    for code in codes:
        copy = Book.objects.create(
            title=code, code=code, author=book.author, language=book.language, owner=user
        )
        BookPage.objects.create(book=copy, number=1, content="text")
    database = tmp_path / "places.sqlite3"
    with connection.cursor() as cursor:
        cursor.execute("VACUUM INTO %s", [str(database)])
    with closing(sqlite3.connect(database)) as raw:
        raw.execute("PRAGMA journal_mode=WAL")
    clients = [Client(), Client()]
    for client in clients:
        client.force_login(user)
    monkeypatch.setitem(connections.settings["default"], "NAME", str(database))

    barrier = threading.Barrier(2)
    statuses, rows, locations = [], {}, {}

    def write(index):
        try:
            for code in codes:
                barrier.wait(timeout=30)
                # The later writer has the lower page, so the winner is not found by page.
                place = body(user, seq=index + 1, page=9 - index, age_ms=5_000 * (1 - index))
                statuses.append(put(clients[index], devices[index], place, code).status_code)
        finally:
            connections["default"].close()

    def read():
        for code in codes:
            rows[code] = sorted(
                DevicePlace.objects.filter(book__code=code).values_list("device_name", "page")
            )
            locations[code] = ReadingLoc.objects.get(book__code=code).page_number
        connections["default"].close()

    threads = [threading.Thread(target=write, args=(index,)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    reading = threading.Thread(target=read)
    reading.start()
    reading.join()

    assert statuses == [200] * 30
    expected = [("phone", 8)] if devices[0] == devices[1] else [("phone", 8), ("phone", 9)]
    assert rows == dict.fromkeys(codes, expected)
    assert locations == dict.fromkeys(codes, 8)
