import csv
import time
from datetime import datetime, timedelta
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

import allure
import pytest
import requests
from django.urls import reverse
from django.utils import timezone

from lexiflux.background import Jobs
from lexiflux.models import Language, WordsExport
from lexiflux.views import words_export

pytestmark = [
    pytest.mark.usefixtures("jobs_in_the_request"),
    allure.epic("Pages endpoints"),
    allure.story("Words export"),
]

ANKI_CONNECT = "lexiflux.views.words_export.export_words_to_anki_connect"


def options(client, language: str | None = None):
    return client.get(
        reverse("api_words_export"), {} if language is None else {"language": language}
    )


def count(client, language: str, since: str):
    return client.get(reverse("word_count"), {"language": language, "since": since})


def yesterday() -> str:
    return (timezone.now() - timedelta(days=1)).isoformat()


def export(client, language: str, method: str, **changes):
    data = {
        "id": str(uuid4()),
        "language": language,
        "method": method,
        "since": yesterday(),
        "deck": "Test Deck",
        **changes,
    }
    return client.post(reverse("export_words"), data, content_type="application/json")


def file_of(client, response):
    assert response.json()["work"]["state"] == "done"
    return client.get(reverse("export_file", args=[response.json()["work"]["id"]]))


class TestOptions:
    def test_with_words(self, client, user_with_translations, translation_history):
        client.force_login(user_with_translations)
        code = user_with_translations.default_language_preferences.language.google_code

        answer = options(client).json()

        assert code in [item["id"] for item in answer["selections"]]
        assert answer["selected"] == code
        assert answer["words"] > 0
        assert answer["exported_before"] is False
        assert answer["deck"].startswith("Lexiflux - ")
        assert answer["decks"] == []
        assert answer["method"] == "ankiConnect"

    def test_without_words(self, client, approved_user):
        client.force_login(approved_user)
        assert options(client).json() == {"selections": [], "looked_up": False, "work": None}

    def test_words_of_another_year_wait_until_they_are_exported(
        self, client, approved_user, language, translation_history
    ):
        client.force_login(approved_user)
        translation_history.last_lookup = timezone.now() - timedelta(days=800)
        translation_history.save()

        answer = options(client).json()

        assert (answer["selected"], answer["words"]) == (language.google_code, 1)
        assert count(client, language.google_code, answer["since"]).json() == {"words": 1}

    def test_only_languages_with_waiting_words(
        self, client, approved_user, language, language_group, translation_history
    ):
        """French is in the group, but has no words."""
        client.force_login(approved_user)
        ids = [item["id"] for item in options(client).json()["selections"]]
        assert ids == [str(language_group.id), language.google_code]

        translation_history.pk = None
        translation_history.source_language = Language.objects.get(google_code="de")
        translation_history.save()
        export(client, language.google_code, "csvFile")

        answer = options(client, language.google_code).json()
        assert [item["id"] for item in answer["selections"]] == ["de"]
        assert answer["selected"] == "de"

    def test_after_everything_was_exported(
        self, client, approved_user, language, translation_history
    ):
        client.force_login(approved_user)
        export(client, language.google_code, "csvFile", id="same")
        answer = options(client, language.google_code).json()
        assert (answer["selections"], answer["looked_up"]) == ([], True)
        assert answer["work"]["id"] == "same"

    def test_the_last_export_is_where_the_next_one_starts(
        self, client, approved_user, language, translation_history
    ):
        client.force_login(approved_user)
        exported = timezone.now() - timedelta(hours=1)
        for ago, deck, method in ((5, "Old", "csvFile"), (0, "New", "ankiFile")):
            WordsExport.objects.create(
                user=approved_user,
                language=language,
                word_count=10,
                deck_name=deck,
                export_format=method,
                export_datetime=exported - timedelta(days=ago),
            )

        answer = options(client, language.google_code).json()

        assert answer["exported_before"] is True
        assert abs(datetime.fromisoformat(answer["since"]) - exported) < timedelta(seconds=1)
        assert (answer["deck"], answer["method"]) == ("New", "ankiFile")
        assert sorted(answer["decks"]) == ["New", "Old"]
        assert answer["words"] == 1

    def test_a_group_starts_from_the_last_export_of_any_of_its_languages(
        self, client, approved_user, language_group, translation_history
    ):
        client.force_login(approved_user)
        exported = timezone.now() - timedelta(hours=1)
        WordsExport.objects.create(
            user=approved_user,
            language=language_group.languages.first(),
            word_count=10,
            export_datetime=exported,
        )

        answer = options(client, str(language_group.id)).json()

        assert abs(datetime.fromisoformat(answer["since"]) - exported) < timedelta(seconds=1)
        assert {"id": str(language_group.id), "name": language_group.name, "group": True} in (
            answer["selections"]
        )

    def test_a_language_in_a_group_is_offered_as_the_group(
        self, client, approved_user, language_group, translation_history
    ):
        client.force_login(approved_user)
        assert options(client).json()["selected"] == str(language_group.id)


class TestCount:
    def test_a_language(self, client, approved_user, language, translation_history):
        client.force_login(approved_user)
        assert count(client, language.google_code, yesterday()).json() == {"words": 1}

    def test_a_group(self, client, approved_user, language_group, translation_history):
        client.force_login(approved_user)
        assert count(client, str(language_group.id), yesterday()).json() == {"words": 1}

    def test_it_counts_what_the_export_takes(
        self, client, approved_user, language, translation_history
    ):
        """A word looked up again since the last export goes out again."""
        client.force_login(approved_user)
        translation_history.first_lookup = timezone.now() - timedelta(days=30)
        translation_history.save()

        assert count(client, language.google_code, yesterday()).json() == {"words": 1}
        response = file_of(client, export(client, language.google_code, "csvFile"))
        assert len(rows_of(response)) == 2

    @pytest.mark.parametrize(
        ("language_code", "since", "status", "field"),
        [
            ("xx", "2026-01-01T00:00", 404, "language"),
            ("99999", "2026-01-01T00:00", 404, "language"),
            ("en", "yesterday", 400, "since"),
            ("en", "", 400, "since"),
        ],
    )
    def test_refusals(
        self, client, approved_user, translation_history, language_code, since, status, field
    ):
        client.force_login(approved_user)
        response = count(client, language_code, since)
        assert response.status_code == status
        assert list(response.json()["fields"]) == [field]


def rows_of(response) -> list[list[str]]:
    return list(csv.reader(StringIO(response.content.decode("utf-8"))))


class TestExport:
    def test_anki_connect(self, client, approved_user, language, translation_history):
        client.force_login(approved_user)
        with patch(ANKI_CONNECT, return_value=1) as anki:
            response = export(client, language.google_code, "ankiConnect")
        assert response.status_code == 200
        assert (response.json()["work"]["state"], response.json()["work"]["skipped"]) == ("done", 0)
        assert WordsExport.objects.filter(
            user=approved_user,
            language=language,
            export_format="ankiConnect",
            deck_name="Test Deck",
            word_count=1,
        ).exists()
        anki.assert_called_once()

    def test_anki_connect_tells_how_many_it_had(
        self, client, approved_user, language, translation_history
    ):
        client.force_login(approved_user)
        with patch(ANKI_CONNECT, return_value=0):
            response = export(client, language.google_code, "ankiConnect")
        assert response.json()["work"]["skipped"] == 1

    def test_anki_connect_without_anki(self, client, approved_user, language, translation_history):
        client.force_login(approved_user)
        with patch(
            "lexiflux.anki.anki_connect.requests.post", side_effect=requests.ConnectionError
        ):
            response = export(client, language.google_code, "ankiConnect")
        assert response.json()["work"]["state"] == "failed"
        assert response.json()["work"]["error"] == (
            "Failed to connect to AnkiConnect. Is Anki running with the AnkiConnect add-on?"
        )
        assert not WordsExport.objects.exists()

    def test_anki_file(self, client, approved_user, language, translation_history):
        client.force_login(approved_user)
        response = file_of(client, export(client, language.google_code, "ankiFile"))
        assert response.status_code == 200
        assert 'attachment; filename="lexiflux_' in response["Content-Disposition"]
        assert response.content[:2] == b"PK"

    def test_csv_file(self, client, approved_user, language, translation_history):
        client.force_login(approved_user)
        response = file_of(client, export(client, language.google_code, "csvFile"))

        assert response.status_code == 200
        assert response["Content-Type"] == "text/csv"
        assert "attachment" in response["Content-Disposition"]
        header, *rows = rows_of(response)
        assert header == ["Term", "Translation", "Language", "Translation Language", "Sentence"]
        (row,) = [row for row in rows if row[0] == translation_history.term]
        assert row[1:4] == [
            translation_history.translation,
            translation_history.source_language.name,
            translation_history.target_language.name,
        ]
        assert "before" in row[4]

    def test_a_group(self, client, user_with_translations, language_group, translation_history):
        client.force_login(user_with_translations)
        response = file_of(client, export(client, str(language_group.id), "csvFile"))
        assert response.status_code == 200
        assert 'attachment; filename="lexiflux_' in response["Content-Disposition"]
        exported = WordsExport.objects.values_list("language_id", flat=True)
        assert sorted(exported) == sorted(
            language_group.languages.values_list("google_code", flat=True)
        )

    @pytest.mark.parametrize("method", ["ankiConnect", "ankiFile", "csvFile"])
    def test_the_same_export_again_is_one_export(
        self, client, approved_user, language, translation_history, method
    ):
        """The app asks again when the answer was lost."""
        client.force_login(approved_user)
        with patch(ANKI_CONNECT, return_value=0) as anki:
            answers = [export(client, language.google_code, method, id="same") for _ in range(2)]
        assert [answer.status_code for answer in answers] == [200, 200]
        assert WordsExport.objects.count() == 1
        if method == "ankiConnect":
            anki.assert_called_once()
            assert answers[1].json()["work"]["skipped"] == 1

    @pytest.mark.parametrize(
        ("changes", "status", "error", "field"),
        [
            ({"language": "xx"}, 404, "Language not found", "language"),
            ({"method": "fax"}, 400, "Invalid export method", "method"),
            ({"deck": " "}, 400, "Enter the name of the deck", "deck"),
            ({"since": "soon"}, 400, "Enter a date and a time", "since"),
            ({"id": ""}, 400, "The export needs an `id`", None),
            ({"since": "2999-01-01T00:00"}, 400, "No words to export", None),
        ],
    )
    def test_refusals(
        self,
        client,
        approved_user,
        language,
        translation_history,
        changes,
        status,
        error,
        field,
    ):
        client.force_login(approved_user)
        response = export(
            client, **{"language": language.google_code, "method": "ankiFile"} | changes
        )
        assert response.status_code == status
        assert response.json()["error"] == error
        assert response.json().get("fields") == ({field: error} if field else None)
        assert not WordsExport.objects.exists()

    def test_after_a_restart_of_the_server_it_is_still_one_export(
        self, client, approved_user, language, translation_history, monkeypatch
    ):
        client.force_login(approved_user)
        first = export(client, language.google_code, "csvFile", id="same")
        before = file_of(client, first).content
        monkeypatch.setattr(words_export, "JOBS", Jobs(in_background=False))
        assert client.get(reverse("export_words"), {"id": "same"}).json() == {"work": None}
        assert client.get(reverse("export_file", args=["same"])).status_code == 404

        again = export(client, language.google_code, "csvFile", id="same")

        assert file_of(client, again).content == before
        assert WordsExport.objects.count() == 1

    def test_the_file_is_only_for_its_reader(
        self, client, approved_user, language, translation_history, django_user_model
    ):
        client.force_login(approved_user)
        export(client, language.google_code, "csvFile", id="same")
        other = django_user_model.objects.create_user(
            "other", email="other@example.com", password="x", is_approved=True
        )
        client.force_login(other)
        assert client.get(reverse("export_words"), {"id": "same"}).json() == {"work": None}
        assert client.get(reverse("export_file", args=["same"])).status_code == 404

    def test_words_looked_up_meanwhile_are_for_the_next_one(
        self, client, approved_user, language, translation_history, book
    ):
        def slow(_language, words, _deck) -> int:
            count = len(words)
            translation_history.pk = None
            translation_history.term = "pear"
            translation_history.last_lookup = timezone.now()
            translation_history.save()
            return count

        client.force_login(approved_user)
        with patch(ANKI_CONNECT, slow):
            work = export(client, language.google_code, "ankiConnect").json()["work"]
        assert (work["words"], work["skipped"]) == (1, 0)
        assert options(client, language.google_code).json()["words"] == 1

    def test_the_last_one_is_told_of_until_the_app_has_its_file(
        self, client, approved_user, language, translation_history
    ):
        client.force_login(approved_user)
        export(client, language.google_code, "csvFile", id="same")
        work = options(client).json()["work"]
        assert (work["id"], work["state"], work["words"]) == ("same", "done", 1)
        assert client.delete(reverse("forget_export", args=["same"])).status_code == 200
        assert options(client).json()["work"] is None
        assert client.get(reverse("export_file", args=["same"])).status_code == 404

    def test_a_file_that_nobody_takes_is_not_kept(
        self, client, approved_user, language, translation_history, monkeypatch
    ):
        monkeypatch.setattr(
            words_export, "JOBS", Jobs(in_background=False, keep_results_seconds=0.05)
        )
        client.force_login(approved_user)
        export(client, language.google_code, "csvFile", id="same")
        for _ in range(100):
            if options(client).json()["work"] is None:
                return
            time.sleep(0.05)
        raise AssertionError("the file is still there")
