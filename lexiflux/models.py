"""Models for the lexiflux app."""

import hashlib
import json
import logging
import re
import secrets
from datetime import datetime
from html import unescape
from typing import Any, Optional, TypeAlias

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import models, transaction
from django.db.models import Manager, Q, QuerySet
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from lxml import etree
from lxml import html as lxml_html
from transliterate import get_available_language_codes, translit
from unidecode import unidecode

from lexiflux.language.ai_models import validate_knobs
from lexiflux.language.sentence_extractor import break_into_sentences
from lexiflux.language.translation import AVAILABLE_TRANSLATORS
from lexiflux.language.word_extractor import parse_words
from lexiflux.language_preferences_default import (
    add_language_pair_articles,
    create_default_language_preferences,
    is_language_pair_article,
)

BOOK_CODE_LENGTH = 100

TocEntry: TypeAlias = tuple[str, int, int]  # <title>, <page num>, <word on the page num>
Toc: TypeAlias = list[TocEntry]


log = logging.getLogger()


def html_to_text(html: str) -> str:
    """Text content of an HTML fragment, without script and style code."""
    if not html.strip():
        return ""
    root = lxml_html.fragment_fromstring(html, create_parent="div")
    etree.strip_elements(root, "script", "style", with_tail=False)
    return str(root.text_content())


def normalize_for_search(text: str) -> str:
    """Remove diacritics, HTML tags and convert to lowercase."""
    return unidecode(html_to_text(text)).lower()


class LexicalArticleType(models.TextChoices):  # type: ignore  # pylint: disable=too-many-ancestors
    """Types of AI insights."""

    DICTIONARY = "Dictionary", _("Dictionary")
    SITE = "Site", _("Site")
    AI_DICTIONARY = "AI dictionary", _("AI dictionary")
    IN_DEPTH = "In depth", _("In depth")
    TRANSLATE = "Translate", _("Translate")
    SENTENCE = "Sentence", _("Sentence")
    EXPLAIN = "Explain", _("Explain")
    LEXICAL = "Lexical", _("Lexical")
    ORIGIN = "Origin", _("Origin")
    AI = "AI", _("AI")


AI_ARTICLE_KNOBS = ["model", "effort", "tier"]

# Their prompts ask for plain text or inline tags only, so the answer's line breaks are its layout.
LINE_BREAK_ARTICLE_TYPES = frozenset(
    {"AI dictionary", "In depth", "Translate", "Sentence", "Explain"},
)

AI_ARTICLE_TYPES = frozenset(
    {"AI dictionary", "In depth", "Translate", "Sentence", "Explain", "Lexical", "Origin", "AI"},
)

LEXICAL_ARTICLE_PARAMETERS = {
    "Dictionary": ["dictionary"],
    "Site": ["url", "window"],
    "AI dictionary": AI_ARTICLE_KNOBS,
    "In depth": AI_ARTICLE_KNOBS,
    "Translate": AI_ARTICLE_KNOBS,
    "Sentence": AI_ARTICLE_KNOBS,
    "Explain": AI_ARTICLE_KNOBS,
    "Lexical": AI_ARTICLE_KNOBS,
    "Origin": AI_ARTICLE_KNOBS,
    "AI": [*AI_ARTICLE_KNOBS, "prompt"],
}


def validate_dictionary(parameters: dict[str, Any]) -> None:
    if "dictionary" not in parameters:
        raise ValidationError("Dictionary article must have 'dictionary' parameter.")
    if parameters["dictionary"] not in AVAILABLE_TRANSLATORS:
        raise ValidationError(
            f"Unknown dictionary '{parameters['dictionary']}'. "
            f"Available: {', '.join(AVAILABLE_TRANSLATORS)}.",
        )


class CustomUser(AbstractUser):  # type: ignore
    """Custom user model for the application."""

    email = models.EmailField(unique=True, blank=False)
    is_approved = models.BooleanField(default=False)
    premium = models.BooleanField(default=False)
    language = models.ForeignKey(
        "Language",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="users_with_language",
    )

    default_language_preferences = models.ForeignKey(
        "lexiflux.LanguagePreferences",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="default_for_users",
    )


def split_into_words(text: str) -> list[str]:
    """Regular expression pattern to match words (ignores punctuation and spaces)."""
    stop_words = {"the", "et", "i", "a", "an", "and", "or", "of", "in", "on", "at", "to", "po"}
    pattern = re.compile(r"\b[^\s]+\b")
    return [
        word.lower()
        for word in pattern.findall(text)
        if word.lower() not in stop_words
        and len(word) > 1
        and not re.match(r"^[a-zA-Z]\.$|^[a-zA-Z]\.[a-zA-Z]\.?$", word)  # ignore initials
    ]


class Language(models.Model):  # type: ignore
    """Model to store languages."""

    google_code = models.CharField(
        max_length=10,
        primary_key=True,
    )  # Google Translate language code
    epub_code = models.CharField(max_length=10)  # EPUB (ISO-639) language code

    name = models.CharField(max_length=100, unique=True)

    def __str__(self) -> str:
        """Return the string representation of a Language."""
        return self.name  # type: ignore

    @classmethod
    def find(
        cls: Any,
        name: str | None = None,
        google_code: str | None = None,
        epub_code: str | None = None,
    ) -> str | None:
        """Find language by provided parameters (which are not None).

        Return language name if found, None otherwise.
        """
        query = Q()
        if name:
            query |= Q(name=name)
        if google_code:
            query |= Q(google_code=google_code)
        if epub_code:
            query |= Q(epub_code=epub_code)

        language = cls.objects.filter(query).first()
        return language.name if language else None


class Author(models.Model):  # type: ignore
    """An author of a book."""

    name = models.CharField(max_length=100)

    def __str__(self) -> str:
        """Return the string representation of an Author."""
        return self.name  # type: ignore


class Book(models.Model):  # type: ignore
    """A book containing multiple pages."""

    # Type hints for auto-created Django reverse relationships
    pages: Manager["BookPage"]
    current_readers: Manager["LanguagePreferences"]
    images: Manager["BookImage"]

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="owned_books",
    )

    code = models.CharField(max_length=BOOK_CODE_LENGTH, unique=True, db_index=True)
    public = models.BooleanField(default=False)
    shared_with = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="shared_books",
    )

    title = models.CharField(max_length=200)
    author = models.ForeignKey(Author, on_delete=models.CASCADE)
    language = models.ForeignKey(Language, on_delete=models.SET_NULL, null=True)
    toc = models.JSONField(
        default=list,
        blank=True,
        help_text="Table of contents: (title, page, word)",
    )
    anchor_map = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            "Maps anchors to page numbers and EPUB items. "
            "anchor -> {`page`: .., `item_id``: .., item_name``: ..}"
        ),
    )
    # Hidden from the library unless the reader asks to see archived books.
    archived = models.BooleanField(default=False)
    # Of everything a device downloads. Blank: to be computed, after any change of the book.
    text_hash = models.CharField(max_length=64, blank=True, default="", editable=False)

    @property
    def current_reading_by_count(self) -> int:
        """Return the number of users currently reading this book."""
        return self.current_readers.count()  # type: ignore

    def generate_unique_book_code(self) -> str:
        """Generate a unique book code."""

        def transliterate(book_code: str, lang_code: str | None) -> str:
            try:
                if lang_code in get_available_language_codes():
                    book_code = translit(book_code, lang_code, reversed=True)
                book_code = unidecode(book_code)
                # replace all non-word characters with a dash
                # except space(word separator), dot we use to detect initials, also allow hyphen
                book_code = re.sub(r"[^a-zA-Z0-9-. ]+", "", book_code).lower()
                return "" if book_code.replace("-", "").strip() == "" else book_code
            except Exception:  # noqa: BLE001
                return unidecode(book_code)

        lang_code = self.language.google_code if self.language else None
        title_words = split_into_words(transliterate(self.title, lang_code))
        author_words = split_into_words(transliterate(self.author.name, lang_code))
        code = "-".join(title_words[:2]) if title_words else "book"
        if author_words:
            code = f"{code}-{author_words[-1]}"
        code = code.replace(" ", "").replace(".", "")

        # Transliterate the code to latin chars if the language is supported
        code = transliterate(code, lang_code)

        # reserving 3 chars for the delimiter and two-digits counter in case the name is not unique
        code = code[: BOOK_CODE_LENGTH - 3]

        # Check if the code is unique, if not, append a counter
        unique_code = code
        counter = 1
        while Book.objects.filter(code=unique_code).exists():
            unique_code = f"{code}-{counter}"
            counter += 1

        return unique_code

    def reading_loc(self, user: CustomUser) -> "ReadingLoc":
        """Get the reading location for the given user."""
        return ReadingLoc.get_or_create_reading_loc(user, self)

    def can_be_read_by(self, user: CustomUser) -> bool:
        """Check if the user can see the book."""
        return (
            user.is_superuser or self.owner == user or user in self.shared_with.all() or self.public
        )

    def ensure_can_be_read_by(self, user: CustomUser) -> None:
        """Ensure the user can see the book."""
        if not self.can_be_read_by(user):
            user_identifier = user.email if not user.is_anonymous else "Anonymous user"
            raise PermissionDenied(
                f"{user_identifier} does not have permission to read book '(ID: {self.id})",
            )

    @classmethod
    def get_if_can_be_read(cls, user: CustomUser, **kwargs: Any) -> "Book":
        """Get book if user can read it.

        Expects fields to filter by (e.g., id=1, code='abc') in kwargs.

        Raises:
            Http404: If book not found
            PermissionDenied: If user can't read the book

        """
        try:
            book = cls.objects.get(**kwargs)
            book.ensure_can_be_read_by(user)
            return book  # type: ignore
        except cls.DoesNotExist as e:
            raise ObjectDoesNotExist(f"Book ({kwargs}) not found") from e

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Override the save method to generate a unique code if it doesn't have one yet.

        Also ensure anchor_map is a dictionary.
        """
        if self.pk:  # Checks if the object already exists in the database
            original = Book.objects.get(pk=self.pk)
            if original.code:  # Checks if the original object has a code
                self.code = original.code  # Prevents the code from being changed
        elif not self.code:
            # This is a new object, so generate a unique code if it doesn't have one yet
            self.code = self.generate_unique_book_code()

        # Ensure anchor_map is a dictionary
        if not isinstance(self.anchor_map, dict):
            self.anchor_map = {}

        self.text_hash = ""
        if kwargs.get("update_fields") is not None:
            kwargs["update_fields"] = {*kwargs["update_fields"], "text_hash"}
        super().save(*args, **kwargs)

    def current_text_hash(self) -> str:
        if not self.text_hash:
            self.text_hash = Book._store_text_hash(self.pk)
        return self.text_hash  # type: ignore

    @classmethod
    def _store_text_hash(cls, book_id: int) -> str:
        with transaction.atomic():
            # The write locks the book, on SQLite too: what is hashed is then what it has now.
            cls.forget_text_hash(book_id)
            book = cls.objects.only("toc", "anchor_map").get(pk=book_id)
            digest = hashlib.sha256(json.dumps([book.toc, book.anchor_map]).encode())
            for number, content in book.pages.order_by("number").values_list("number", "content"):
                digest.update(f"\0{number}\0{content}".encode())
            for filename in book.images.order_by("id").values_list("filename", flat=True):
                digest.update(f"\0{filename}".encode())
            text_hash = digest.hexdigest()
            cls.objects.filter(pk=book_id).update(text_hash=text_hash)
        return text_hash

    @classmethod
    def forget_text_hash(cls, book_id: int) -> None:
        cls.objects.filter(pk=book_id).update(text_hash="")

    def __str__(self) -> str:
        """Return the string representation of a Book."""
        return self.title  # type: ignore


class BookFile(models.Model):  # type: ignore
    """Model to store original book files as blobs."""

    book = models.OneToOneField(Book, on_delete=models.CASCADE, related_name="original_file")
    file_blob = models.BinaryField()

    def __str__(self) -> str:
        """Return the string representation of a BookFile."""
        return f"Original file for {self.book.title}"


class BookPage(models.Model):  # type: ignore
    """A page of a book."""

    number = models.PositiveIntegerField()
    content = models.TextField()
    normalized_content = models.TextField(blank=True)
    book = models.ForeignKey("Book", related_name="pages", on_delete=models.CASCADE)
    word_slices = models.JSONField(  # access with property `words`
        null=True,
        blank=True,
        help_text="List of tuples with start and end index for each word.",
    )
    word_to_sentence_map = models.JSONField(null=True, blank=True)

    _word_sentence_mapping_cache: dict[int, int] | None = None
    _words_cache: list[tuple[int, int]] | None = None

    class Meta:
        ordering = ["number"]
        unique_together = ("book", "number")
        indexes = [
            models.Index(fields=["book", "number"]),
            # Index for SQLite searching
            models.Index(
                fields=["book", "normalized_content"],
                name="book_normalized_content_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"Page {self.number} of {self.book.title}"

    def clean(self) -> None:
        super().clean()
        if self.word_slices is not None and not isinstance(self.word_slices, list):
            raise ValidationError({"word_slices": "Must be a list of tuples"})
        # todo: fail in tests
        # for item in self.word_slices:
        #     if not (isinstance(item, list) and len(item) == 2
        #     and all(isinstance(x, int) for x in item)):
        #         raise ValidationError(
        #         {"word_slices": "Each item must be a tuple of two integers"}
        #         )

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Override the save method to clear cache of word indices."""
        self._words_cache = None
        self._word_sentence_mapping_cache = None
        if self.content:
            self.normalized_content = normalize_for_search(self.content)
        self.full_clean()
        super().save(*args, **kwargs)
        changed = kwargs.get("update_fields")
        # The words and sentences found while reading do not change the text.
        if changed is None or "content" in changed:
            Book.forget_text_hash(self.book_id)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        deleted = super().delete(*args, **kwargs)
        Book.forget_text_hash(self.book_id)
        return deleted

    @property
    def words(self) -> list[tuple[int, int]]:
        """Property to parse words from the content or retrieve from DB."""
        if self._words_cache is None:
            if self.word_slices is None:
                self._parse_and_save_words()
            else:
                self._words_cache = self.word_slices
        return self._words_cache  # type: ignore

    def find_word_at_position(self, position: int) -> int:
        """Find the word id at or after the given position in the page content."""
        # Ensure words are parsed
        if not self.words:
            return 0

        for word_id, (start, end) in enumerate(self.words):
            if start <= position < end:
                # Position is within this word
                return word_id
            if start > position:
                # This word starts after the position
                return word_id

        # If position is after all words, return the last word
        return len(self.words) - 1

    def word_string(self, word_id: int) -> str:
        """Get an unescaped word string by its ID."""
        if 0 <= word_id < len(self.words):
            start, end = self.words[word_id]
            return unescape(self.content[start:end])  # type: ignore
        raise ValueError(f"Invalid word ID: {word_id}")

    def _parse_and_save_words(self) -> None:
        """Parse words from content and save to DB."""
        lang_code = self.book.language.google_code if self.book.language else "en"
        parsed_words, _ = parse_words(self.content, lang_code=lang_code)
        self.word_slices = parsed_words
        if self.pk:
            # Without the validation of a save: an imported page may be empty.
            BookPage.objects.filter(pk=self.pk).update(word_slices=parsed_words)
        # if object have not been saved to DB yet - the word slices will be saved as object save
        self._words_cache = parsed_words

    def extract_words(
        self,
        start_word_id: int,
        end_word_id: int,
    ) -> tuple[str, list[tuple[int, int]]]:
        """Extract a fragment of text from start_word_id to end_word_id (inclusive)."""
        words = self.words
        if not words:
            return "", []

        start_word_id = max(start_word_id, 0)
        end_word_id = min(end_word_id, len(words) - 1)
        if start_word_id > end_word_id:
            raise ValueError("Invalid word IDs")

        start_pos = words[start_word_id][0]
        end_pos = words[end_word_id][1]

        text_fragment = self.content[start_pos:end_pos]
        word_slices = words[start_word_id : end_word_id + 1]

        # Adjust word indices to be relative to the start of the fragment
        adjusted_indices = [(start - start_pos, end - start_pos) for start, end in word_slices]

        return text_fragment, adjusted_indices

    @property
    def word_sentence_mapping(self) -> dict[int, int]:
        """Property to parse word to sentence mapping from DB or cache."""
        if self._word_sentence_mapping_cache is None:
            if self.word_to_sentence_map is None:
                self._detect_and_store_sentences()
            assert self.word_to_sentence_map is not None  # mypy
            # Ensure all keys are integers
            self._word_sentence_mapping_cache = {
                int(k): v for k, v in self.word_to_sentence_map.items()
            }
        return self._word_sentence_mapping_cache

    def _detect_and_store_sentences(self) -> None:
        lang_code = self.book.language.google_code if self.book.language else "en"
        _, word_to_sentence = break_into_sentences(
            self.content,
            self.words,
            lang_code=lang_code,
        )
        # Ensure all keys are strings
        self.word_to_sentence_map = {str(k): v for k, v in word_to_sentence.items()}
        self.save(update_fields=["word_to_sentence_map"])
        # Ensure all keys are integers in the cache
        self._word_sentence_mapping_cache = {int(k): v for k, v in word_to_sentence.items()}


class BookImage(models.Model):  # type: ignore
    """Model to store book images as blobs."""

    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name="images")
    image_data = models.BinaryField()
    content_type = models.CharField(max_length=100)
    filename = models.CharField(max_length=255)

    def __str__(self) -> str:
        return f"Image {self.filename} for {self.book.title}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        super().save(*args, **kwargs)
        Book.forget_text_hash(self.book_id)


class ReaderSettings(models.Model):  # type: ignore
    """Font settings for books."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="reader_settings",
    )
    book = models.ForeignKey(
        "Book",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        help_text="If null, these are the user's default font settings",
    )
    font_family = models.CharField(
        max_length=255,
        help_text="Font family name or system font stack",
    )
    font_size = models.CharField(max_length=10, help_text="Font size with units (e.g., '16px')")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ["user", "book"]
        ordering = ["-updated_at"]
        indexes = [
            models.Index(fields=["user", "book"]),
            models.Index(fields=["user", "-updated_at"]),
        ]

    @classmethod
    def get_settings(cls, user: CustomUser, book: Book) -> dict[str, str | None]:
        """Get reader settings for a user and book.

        Return the most recently saved settings.
        If no settings exist at all, return default.
        """
        if reader_settings := cls.objects.filter(user=user, book=book).first():
            return cls._settings_to_dict(reader_settings)
        if reader_settings := cls.objects.filter(user=user).first():
            return cls._settings_to_dict(reader_settings)
        return {
            "font_family": None,  # brawser default
            "font_size": None,  # brawser default
        }

    @staticmethod
    def _settings_to_dict(reader_settings: "ReaderSettings") -> dict[str, str | None]:
        """Convert settings model to dictionary, excluding None values."""
        result: dict[str, str | None] = {}
        if reader_settings.font_family is not None:
            result["font_family"] = reader_settings.font_family
        if reader_settings.font_size is not None:
            result["font_size"] = reader_settings.font_size
        return result

    @classmethod
    def save_settings(
        cls,
        user: CustomUser,
        reader_settings: dict[str, str | None],
        book: Book,
    ) -> None:
        """Save reader settings for a user and optionally a specific book."""
        cls.objects.update_or_create(
            user=user,
            book=book,
            defaults=reader_settings,
        )


class LexicalArticle(models.Model):  # type: ignore
    """A lexical article."""

    language_preferences = models.ForeignKey(
        "LanguagePreferences",
        on_delete=models.CASCADE,
        related_name="lexical_articles",
    )
    type = models.CharField(
        max_length=20,
        choices=LexicalArticleType.choices,
    )
    title = models.CharField(max_length=100)
    parameters = models.JSONField(default=dict)
    order = models.IntegerField(default=0)

    class Meta:
        unique_together = ("language_preferences", "title")
        ordering = ["order"]

    @property
    def keeps_line_breaks(self) -> bool:
        return self.type in LINE_BREAK_ARTICLE_TYPES

    @property
    def takes_follow_ups(self) -> bool:
        return self.type in AI_ARTICLE_TYPES

    def clean(self) -> None:
        if self.type == "Site":
            if "url" not in self.parameters or "window" not in self.parameters:
                raise ValidationError("Site article must have 'url' and 'window' parameters.")
        elif self.type == "Dictionary":
            validate_dictionary(self.parameters)
        else:
            if self.type == "AI" and "prompt" not in self.parameters:
                raise ValidationError("AI article must have 'prompt' parameter.")
            if "model" not in self.parameters:
                raise ValidationError(f"{self.type} article must have 'model' parameter.")
            try:
                validate_knobs(
                    self.parameters["model"],
                    self.parameters.get("effort"),
                    self.parameters.get("tier"),
                )
            except ValueError as exc:
                raise ValidationError(str(exc)) from exc

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.clean()
        super().save(*args, **kwargs)


class LanguagePreferences(models.Model):  # type: ignore
    """Dictionary & AI Insights Settings.

    Configuration for inline translation dictionary, AI insights (lexical analysis,
    word origins, explanations), and sidebar display preferences.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="language_preferences",
    )
    language = models.ForeignKey(
        Language,
        on_delete=models.CASCADE,
        related_name="language_preferences",
    )
    current_book = models.ForeignKey(
        Book,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="current_readers",
    )
    user_language = models.ForeignKey(
        Language,
        on_delete=models.SET_NULL,
        null=True,
        related_name="language_preferences_user_language",
    )
    inline_translation_type = models.CharField(
        max_length=20,
        choices=LexicalArticleType.choices,
        default=LexicalArticleType.TRANSLATE,
    )
    inline_translation_parameters = models.JSONField(default=dict)
    anki_instant = models.BooleanField(default=True)
    # Blank: "Lexiflux - <language>".
    anki_deck = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        unique_together = ("user", "language")

    def clean(self) -> None:
        super().clean()
        if self.inline_translation_type not in LexicalArticleType.values:
            raise ValidationError(
                {
                    "inline_translation_type": _(
                        "'%(value)s' is not a valid choice. Valid choices are %(choices)s.",
                    )
                    % {
                        "value": self.inline_translation_type,
                        "choices": ", ".join(LexicalArticleType.values),
                    },
                },
            )
        if self.inline_translation_type == LexicalArticleType.DICTIONARY:
            try:
                validate_dictionary(self.inline_translation_parameters)
            except ValidationError as exc:
                raise ValidationError({"inline_translation_parameters": exc.messages}) from exc

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.full_clean()
        super().save(*args, **kwargs)

    @classmethod
    def get_or_create_language_preferences(
        cls,
        user: CustomUser,
        language: Language,
    ) -> "LanguagePreferences":
        """Get or create Dictionary & AI Insights Settings for the given user and language."""
        default = user.default_language_preferences
        if default is None:
            # Use the first existing record or create a new default
            default = cls.objects.filter(user=user).first() or create_default_language_preferences(
                user,
            )
            user.default_language_preferences = default
            user.save()

        preferences, created = cls.objects.get_or_create(
            user=user,
            language=language,
            defaults={
                "user_language": default.user_language,
                "inline_translation_type": default.inline_translation_type,
                "inline_translation_parameters": default.inline_translation_parameters,
            },
        )

        if created:
            # Copy lexical articles from the default language preferences
            for article in default.lexical_articles.all():  # type: ignore[attr-defined]
                if is_language_pair_article(article.parameters):
                    continue
                LexicalArticle.objects.create(
                    language_preferences=preferences,
                    type=article.type,
                    title=article.title,
                    parameters=article.parameters,
                    order=article.order,
                )
            add_language_pair_articles(preferences)

        return preferences  # type: ignore

    @property
    def inline_translation(self) -> dict[str, Any]:
        """Return inline translation configuration."""
        return {
            "type": self.inline_translation_type,
            "parameters": self.inline_translation_parameters,
        }

    def get_lexical_articles(self) -> "QuerySet[LexicalArticle]":
        """Return all lexical articles for this language_preferences."""
        return self.lexical_articles.all().order_by("order")  # type: ignore[attr-defined]


class ReadingLoc(models.Model):  # type: ignore  # pylint: disable=too-many-instance-attributes
    """A reading location.

    Current reading location and jump history.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="reading_pos",
    )
    book = models.ForeignKey("Book", on_delete=models.CASCADE)
    jump_history = models.JSONField(default=list)
    current_jump = models.IntegerField(default=-1)
    page_number = models.PositiveIntegerField(help_text="Page number currently being read")
    word = models.IntegerField(
        help_text="Last word read on the current reading page. -1 for no words on the page.",
    )
    last_access = models.DateTimeField(null=True, blank=True, default=None)
    furthest_reading_page = models.PositiveIntegerField(
        default=0,
        help_text="Stores the furthest reading page number",
    )
    furthest_reading_word = models.IntegerField(
        default=0,
        help_text="Stores the furthest reading top word on the furthest page. "
        "-1 for no words on the page.",
    )
    last_position_percent = models.FloatField(default=0.0)

    class Meta:
        unique_together = ("user", "book")

    def jump(self, page_number: int, word: int) -> None:
        """Jump to a new reading location."""
        log.info(f"Jumping to {page_number}#{word}")
        self.jump_history = self.jump_history[: self.current_jump + 1]
        self.jump_history.append({"page_number": page_number, "word": word})
        self.current_jump = len(self.jump_history) - 1
        self._update_reading_location(page_number, word)
        self.save()

    def jump_back(self) -> tuple[int, int]:
        """Jump back to the previous reading location."""
        if self.current_jump > 0:
            self.current_jump -= 1
            position = self.jump_history[self.current_jump]
            self._update_reading_location(position["page_number"], position["word"])
            self.save()
            return self.page_number, self.word
        return self.page_number, self.word

    def jump_forward(self) -> tuple[int, int]:
        """Jump forward to the next reading location."""
        if self.current_jump < len(self.jump_history) - 1:
            self.current_jump += 1
            position = self.jump_history[self.current_jump]
            self._update_reading_location(position["page_number"], position["word"])
            self.save()
            return self.page_number, self.word
        return self.page_number, self.word

    def _update_reading_location(
        self,
        page_number: int,
        word: int,
        last_access: datetime | None = None,
    ) -> None:
        """Update the current reading location.

        To use inside jump* methods.
        Do not call save() and no need to update the jump_history.
        """
        self.page_number = page_number
        self.word = word
        self.last_access = last_access or timezone.now()

        # Check and update the furthest reading point
        if page_number > self.furthest_reading_page or (
            page_number == self.furthest_reading_page and word > self.furthest_reading_word
        ):
            self.furthest_reading_page = page_number
            self.furthest_reading_word = word

        total_pages = self.book.pages.count()
        if total_pages > 1:
            progress = (page_number - 1) / (total_pages - 1)
            self.last_position_percent = round(progress * 100, 1)
        else:
            self.last_position_percent = 0.0

    @classmethod
    def update_reading_location(
        cls,
        user: CustomUser,
        book_id: int,
        page_number: int,
        top_word_id: int,
    ) -> None:
        """Update the current reading location."""
        loc: ReadingLoc
        loc, _ = cls.objects.get_or_create(
            user=user,
            book_id=book_id,
            defaults={"page_number": page_number, "word": top_word_id},
        )
        loc._update_reading_location(page_number, top_word_id)  # noqa: SLF001

        # Update the current jump in jump_history
        if not loc.jump_history:
            loc.jump_history = [
                {},
            ]
        if loc.current_jump < 0:
            loc.current_jump = len(loc.jump_history) - 1
        loc.jump_history[loc.current_jump] = {"page_number": page_number, "word": top_word_id}
        log.info(
            f"Reading location updated for {loc.book.code}: "
            f"{loc.page_number}({loc.furthest_reading_page}):{loc.word}"
            f"/{loc.last_position_percent}\n{loc.jump_history}/{loc.current_jump}",
        )
        loc.save()

    @classmethod
    def lock(cls, user: CustomUser, book: Book) -> "ReadingLoc":
        """Serialize the writers of one reader's places in one book, inside a transaction."""
        # A write first: SQLite has no row locks, and a transaction that reads first
        # fails with "database is locked" when another one has written meanwhile.
        cls.objects.bulk_create(
            [cls(user=user, book=book, page_number=1, word=0)],
            ignore_conflicts=True,
        )
        return cls.objects.select_for_update().get(user=user, book=book)  # type: ignore

    def follow_newest_place(self, opened_at: datetime) -> None:
        """Take the place read last on any device."""
        newest = DevicePlace.objects.filter(user=self.user, book=self.book).latest("read_at", "id")
        last_access = max(filter(None, (self.last_access, newest.read_at, opened_at)))
        self._update_reading_location(newest.page, newest.word, last_access)
        self.save()

    @classmethod
    def get_or_create_reading_loc(cls, user: CustomUser, book: Book) -> "ReadingLoc":
        """Get or create a reading location."""
        loc, _ = cls.objects.get_or_create(
            user=user,
            book=book,
            defaults={"page_number": 1, "word": 0},
        )
        return loc  # type: ignore


class DevicePlace(models.Model):  # type: ignore
    """Where one device stopped in a book, and its Back/Forward history."""

    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name="device_places")
    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name="device_places")
    device = models.UUIDField()
    device_name = models.CharField(max_length=100, blank=True, default="")
    # A random id of the move: a copy of the device that does not know it may not replace it.
    move = models.UUIDField()
    # The device numbers its moves; only a higher number replaces the place.
    seq = models.BigIntegerField()
    page = models.PositiveIntegerField()
    word = models.IntegerField(help_text="First word on screen. -1 for no words on the page.")
    scroll = models.FloatField(default=0.0, help_text="0-1, for a page without words.")
    history = models.JSONField(default=list)
    current = models.IntegerField(default=-1)
    read_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "book", "device"],
                name="device_place_user_book_device",
            ),
        ]

    def __str__(self) -> str:
        """Return the reader, the device and the place."""
        return f"{self.user.username} - {self.device_name} - {self.page}:{self.word}"


class TranslationHistory(models.Model):  # type: ignore
    """Model to store translation history."""

    CONTEXT_MARK = "‹§›"

    term = models.CharField(max_length=255, help_text="Term looked up for translation")
    translation = models.TextField(help_text="Translation of the term")
    translation_from_llm = models.BooleanField(
        default=False,
        help_text="The translation is the LLM translation of the term in its passage",
    )
    source_language = models.ForeignKey(
        "Language",
        on_delete=models.CASCADE,
        related_name="translation_history",
    )
    target_language = models.ForeignKey(
        "Language",
        on_delete=models.CASCADE,
        related_name="target_translation_history",
    )
    context = models.TextField(
        help_text=(
            f"Context of the term. Sentence with the term surrounded with {CONTEXT_MARK}. "
            f"Place of the term inside marked with single {CONTEXT_MARK}."
        ),
    )
    book = models.ForeignKey("Book", on_delete=models.CASCADE, related_name="translation_history")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="translation_history",
    )
    lookup_count = models.PositiveIntegerField(default=1, help_text="Number of lookups")
    first_lookup = models.DateTimeField(default=timezone.now, help_text="First lookup timestamp")
    last_lookup = models.DateTimeField(
        default=timezone.now,
        help_text="Most recent lookup timestamp",
    )

    class Meta:
        unique_together = ["term", "source_language", "user"]
        indexes = [
            models.Index(fields=["term", "source_language", "user"]),
            models.Index(fields=["last_lookup"]),
            models.Index(fields=["lookup_count"]),
            models.Index(fields=["user", "source_language"]),
            models.Index(fields=["user", "source_language", "last_lookup"]),
        ]

    def __str__(self) -> str:
        """Return the string representation of a TranslationHistory."""
        return f"{self.term} ({self.source_language} -> {self.target_language})"


class LanguageGroup(models.Model):  # type: ignore
    """Model to store groups of languages that could be learned as one."""

    name = models.CharField(max_length=100, unique=True)
    languages = models.ManyToManyField(Language, related_name="language_groups")

    def __str__(self) -> str:
        """Return the string representation of a LanguageGroup."""
        return self.name  # type: ignore


class WordsExport(models.Model):  # type: ignore
    """Model to store exports of words into learning apps like Anki."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="words_exports",
    )
    language = models.ForeignKey("Language", on_delete=models.CASCADE)

    export_datetime = models.DateTimeField(default=timezone.now)

    word_count = models.PositiveIntegerField()
    details = models.JSONField(default=dict, help_text="Details of the export")
    deck_name = models.CharField(max_length=255, default="")
    export_format = models.CharField(max_length=20, default="ankiConnect")

    class Meta:
        indexes = [
            models.Index(fields=["user", "language"]),
            models.Index(fields=["user", "language", "-export_datetime"]),
        ]

    def __str__(self) -> str:
        """Return the string representation of a WordsExport."""
        return f"{self.user.username} - {self.language.name} export on {self.export_datetime}"

    @classmethod
    def get_last_export(
        cls,
        user: settings.AUTH_USER_MODEL,
        language: "Language",
    ) -> Optional["WordsExport"]:
        """Get the most recent export for a user and language."""
        return (  # type: ignore
            cls.objects.filter(user=user, language=language).order_by("-export_datetime").first()
        )

    @classmethod
    def get_previous_deck_names(cls, user: settings.AUTH_USER_MODEL) -> list[str]:
        """Get the previous deck names for a user."""
        return list(
            cls.objects.filter(user=user)
            .exclude(deck_name="")
            .values_list("deck_name", flat=True)
            .distinct(),
        )

    @classmethod
    def get_default_deck_name(
        cls,
        user: settings.AUTH_USER_MODEL,
        language: Optional["Language"],
    ) -> str:
        """Get the default deck name for a user and language."""
        last_export = cls.get_last_export(user, language) if language else None
        if last_export and last_export.deck_name:
            return last_export.deck_name  # type: ignore

        any_export = (
            cls.objects.filter(user=user).exclude(deck_name="").order_by("-export_datetime").first()
        )
        if any_export:
            return any_export.deck_name  # type: ignore

        return f"Lexiflux - {language.name}"  # type: ignore

    @classmethod
    def get_last_export_format(
        cls,
        user: settings.AUTH_USER_MODEL,
        language: Optional["Language"],
    ) -> str:
        """Get the export format for the last export for a user and language."""
        last_export = cls.get_last_export(user, language) if language else None
        if last_export:
            return last_export.export_format  # type: ignore
        return "ankiConnect"


class APIToken(models.Model):
    """API tokens for external access (Calibre plugin, etc)."""

    user = models.ForeignKey("CustomUser", on_delete=models.CASCADE, related_name="api_tokens")
    token = models.CharField(max_length=64, unique=True, db_index=True)
    name = models.CharField(max_length=100, default="Calibre Plugin")
    created_at = models.DateTimeField(auto_now_add=True)
    last_used = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "lexiflux_api_token"

    @classmethod
    def generate_for_user(cls, user, name="Calibre Plugin"):
        """Generate a new API token for the user."""
        # Revoke any existing Calibre tokens for this user
        cls.objects.filter(user=user, name=name).update(is_active=False)

        # Generate new token
        token = f"lex_{secrets.token_urlsafe(32)}"
        return cls.objects.create(
            user=user,
            token=token,
            name=name,
        )

    def touch(self):
        """Update last_used timestamp."""
        self.last_used = timezone.now()
        self.save(update_fields=["last_used"])

    def __str__(self):
        return f"{self.name} - {self.user.email}"


class AIKey(models.Model):  # type: ignore
    """A user's own key for one llmbroker key ref, encrypted with a key derived from SECRET_KEY."""

    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name="ai_keys")
    ref = models.CharField(max_length=100)
    encrypted = models.TextField()
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "ref"], name="ai_key_user_ref"),
        ]

    def __str__(self) -> str:
        return f"{self.user.username} - {self.ref}"


class AnkiWebAccount(models.Model):  # type: ignore
    """An AnkiWeb account lexiflux has a collection for, named by its lowercased login."""

    username = models.CharField(max_length=254, unique=True)
    # Set by every bootstrap to whether AnkiWeb held nothing; cleared by the first upload.
    empty_account = models.BooleanField(default=False)

    def __str__(self) -> str:
        return self.username


class AnkiWebConnection(models.Model):  # type: ignore
    """A user's AnkiWeb login: the sync key and endpoint, never the password."""

    OWN = "own"
    ENVIRONMENT = "environment"
    SOURCES = [(OWN, "Own"), (ENVIRONMENT, "Environment")]

    user = models.OneToOneField(
        CustomUser,
        on_delete=models.CASCADE,
        related_name="ankiweb_connection",
    )
    account = models.OneToOneField(
        AnkiWebAccount,
        on_delete=models.CASCADE,
        related_name="connection",
    )
    # The login as typed; the account holds it lowercased.
    username = models.CharField(max_length=254)
    encrypted_key = models.TextField(blank=True, default="")
    encrypted_endpoint = models.TextField(blank=True, default="")
    source = models.CharField(max_length=20, choices=SOURCES, default=OWN)
    updated = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.user.username} - {self.account.username}"


class AnkiWord(models.Model):  # type: ignore
    """One word's notes in an AnkiWeb account's collection; pending while note_ids is null."""

    account = models.ForeignKey(AnkiWebAccount, on_delete=models.CASCADE, related_name="words")
    language = models.ForeignKey(Language, on_delete=models.CASCADE, related_name="+")
    term = models.CharField(max_length=255)  # NFC
    user = models.ForeignKey(
        CustomUser,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    # (Front, Back) of the three notes and the deck, as last rendered from the history.
    fields = models.JSONField()
    deck = models.CharField(max_length=255)
    note_ids = models.JSONField(null=True, blank=True, default=None)
    recording = models.CharField(max_length=255, blank=True, default="")
    reached_ankiweb = models.BooleanField(default=False)
    changed_since = models.BooleanField(default=False)
    notes_behind = models.BooleanField(default=False)
    # Wall-clock seconds, compared with the start of a sync.
    notes_written_at = models.FloatField(null=True, blank=True)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["account", "language", "term"],
                name="anki_word_account_language_term",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.account.username} - {self.language_id} - {self.term}"


class WiktionaryPage(models.Model):  # type: ignore
    """A kaikki.org Wiktionary page pruned for one user language; no content: no such page."""

    url = models.TextField()
    user_language = models.CharField(max_length=16)
    content = models.JSONField(null=True, blank=True)
    fetched = models.DateTimeField(db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["url", "user_language"],
                name="wiktionary_page_url_user_language",
            ),
        ]

    def __str__(self) -> str:
        """Return the page URL."""
        return self.url  # type: ignore


class BookMeaningIndex(models.Model):  # type: ignore
    """A book's passages as meaning vectors, shared by every reader of the book."""

    book = models.OneToOneField(Book, on_delete=models.CASCADE, related_name="meaning_index")
    model_revision = models.CharField(max_length=64)
    chunking_version = models.PositiveIntegerField()
    # Each chunk's first and last word: [first page, first word, last page, last word].
    chunks = models.JSONField(default=list)
    # Row-major float32 matrix, one row per chunk.
    vectors = models.BinaryField()

    def __str__(self) -> str:
        return f"Meaning index of {self.book.title}"
