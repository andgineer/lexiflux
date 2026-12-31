"""URLs for Lexiflux app."""

from django.conf import settings
from django.contrib import admin
from django.contrib.auth.views import LogoutView
from django.urls import include, path

import lexiflux.views.ai_keys_views
import lexiflux.views.anki_views
import lexiflux.views.app_views
import lexiflux.views.book_chat_views
import lexiflux.views.calibre_library
import lexiflux.views.calibre_views
import lexiflux.views.import_views
import lexiflux.views.lexical_views
import lexiflux.views.library_chat
import lexiflux.views.library_views
import lexiflux.views.my_language_views
import lexiflux.views.place_views
import lexiflux.views.reader_views
import lexiflux.views.search_view
import lexiflux.views.settings_views
import lexiflux.views.words_export
from lexiflux.views.auth_views import CustomLoginView, SignUpView

urlpatterns = [
    # admin
    path("admin/", admin.site.urls),
    path("accounts/login/", CustomLoginView.as_view(), name="login"),
    path("accounts/logout/", LogoutView.as_view(next_page="login"), name="logout"),
    path("accounts/signup/", SignUpView.as_view(), name="signup"),
    path("accounts/", include("django.contrib.auth.urls")),
    # the Vue app
    path("", lexiflux.views.app_views.app, name="home"),
    path("library", lexiflux.views.app_views.app, name="library"),
    path("library/calibre", lexiflux.views.app_views.app, name="library_calibre"),
    path("api/library/ask", lexiflux.views.library_chat.ask, name="ask_library"),
    path("library/add", lexiflux.views.app_views.app, name="add_book"),
    path("library/edit/<int:book_id>", lexiflux.views.app_views.app, name="edit_book"),
    path("library/my-language", lexiflux.views.app_views.app, name="my_language"),
    path("sw.js", lexiflux.views.app_views.service_worker, name="service_worker"),
    path("api/boot", lexiflux.views.app_views.boot, name="boot"),
    path("api/library", lexiflux.views.app_views.library, name="api_library"),
    path("api/books/<str:book_code>/text", lexiflux.views.app_views.book_text, name="book_text"),
    # reader
    path("reader", lexiflux.views.app_views.app, name="reader"),
    path(
        "book/<str:book_code>/image/<path:image_filename>",
        lexiflux.views.reader_views.serve_book_image,
        name="serve_book_image",
    ),
    path("page", lexiflux.views.reader_views.page, name="page"),
    path("search/", lexiflux.views.search_view.search, name="search"),
    path("translate", lexiflux.views.lexical_views.translate, name="translate"),
    path("pronounce", lexiflux.views.lexical_views.pronounce, name="pronounce"),
    path(
        "translate/stream",
        lexiflux.views.lexical_views.translate_stream,
        name="translate_stream",
    ),
    path("translate/ask", lexiflux.views.lexical_views.ask_follow_up, name="ask_follow_up"),
    path("book/ask", lexiflux.views.book_chat_views.ask_book_chat, name="ask_book_chat"),
    path(
        "book/look-inside",
        lexiflux.views.book_chat_views.look_inside,
        name="book_chat_look_inside",
    ),
    path(
        "book/look-inside/status",
        lexiflux.views.book_chat_views.look_inside_status,
        name="book_chat_look_inside_status",
    ),
    path(
        "book/meaning-search",
        lexiflux.views.book_chat_views.meaning_search_status,
        name="meaning_search_status",
    ),
    path(
        "book/meaning-search/retry",
        lexiflux.views.book_chat_views.retry_meaning_search,
        name="retry_meaning_search",
    ),
    path("api/places/<str:book_code>", lexiflux.views.place_views.places, name="places"),
    path(
        "api/places/<str:book_code>/<uuid:device>",
        lexiflux.views.place_views.device_place,
        name="device_place",
    ),
    # lexical
    path(
        "api/reader-settings/",
        lexiflux.views.reader_views.save_reader_settings,
        name="save_reader_settings",
    ),
    # settings: the screens of the app, what they ask, and the pages that they replaced
    path("settings", lexiflux.views.app_views.app, name="settings"),
    path("settings/", lexiflux.views.app_views.app),
    path("settings/ai-keys", lexiflux.views.app_views.app, name="ai-keys"),
    path("settings/anki", lexiflux.views.app_views.app, name="anki"),
    path("export", lexiflux.views.app_views.app, name="words-export"),
    path("about", lexiflux.views.app_views.app, name="about"),
    path("settings/language/<str:code>", lexiflux.views.app_views.app, name="language_settings"),
    path("settings/<path:screen>", lexiflux.views.app_views.app),
    path("api/settings", lexiflux.views.settings_views.overview, name="api_settings"),
    path(
        "api/settings/<str:code>",
        lexiflux.views.settings_views.language_settings,
        name="api_language_settings",
    ),
    path(
        "api/settings/<str:code>/articles",
        lexiflux.views.settings_views.add_article,
        name="api_add_article",
    ),
    path(
        "api/settings/<str:code>/articles/<int:article_id>",
        lexiflux.views.settings_views.change_article,
        name="api_article",
    ),
    path(
        "api/settings/<str:code>/order",
        lexiflux.views.settings_views.article_order,
        name="api_article_order",
    ),
    path(
        "api/settings/<str:code>/everywhere",
        lexiflux.views.settings_views.use_everywhere,
        name="api_use_everywhere",
    ),
    path("api/ai-keys", lexiflux.views.ai_keys_views.ai_key_list, name="api_ai_keys"),
    path("api/ai-keys/<str:ref>/", lexiflux.views.ai_keys_views.ai_key_api, name="ai_key_api"),
    path("api/anki", lexiflux.views.anki_views.anki_state, name="api_anki"),
    path("api/anki/connect", lexiflux.views.anki_views.anki_connect, name="anki_connect"),
    path("api/anki/disconnect", lexiflux.views.anki_views.anki_disconnect, name="anki_disconnect"),
    path("api/anki/take-copy", lexiflux.views.anki_views.anki_take_copy, name="anki_take_copy"),
    path("api/words-export", lexiflux.views.words_export.export_options, name="api_words_export"),
    path("api/export-words/", lexiflux.views.words_export.export_words, name="export_words"),
    path(
        "api/export-words/<str:export_id>",
        lexiflux.views.words_export.forget_export,
        name="forget_export",
    ),
    path(
        "api/export-words/<str:export_id>/file",
        lexiflux.views.words_export.export_file,
        name="export_file",
    ),
    path("api/word-count/", lexiflux.views.words_export.word_count, name="word_count"),
    path(
        "language-preferences/",
        lexiflux.views.settings_views.old_address,
        {"to": "settings"},
    ),
    path("ai-keys/", lexiflux.views.settings_views.old_address, {"to": "ai-keys"}),
    path("anki/", lexiflux.views.settings_views.old_address, {"to": "anki"}),
    path("words-export/", lexiflux.views.settings_views.old_address, {"to": "words-export"}),
    path("calibre", lexiflux.views.app_views.app, name="calibre"),
    path("api/calibre", lexiflux.views.calibre_library.library, name="api_calibre"),
    # calibre integration
    path(  # type: ignore[no-matching-overload]
        "calibre/handshake/",
        lexiflux.views.calibre_views.calibre_handshake,
        name="calibre_handshake",
    ),
    path(  # type: ignore[no-matching-overload]
        "calibre/upload/",
        lexiflux.views.calibre_views.calibre_upload_book,
        name="calibre_upload_book",
    ),
    path("calibre/status/", lexiflux.views.calibre_views.calibre_status, name="calibre_status"),  # type: ignore[no-matching-overload]
]

# the library
urlpatterns += [
    path("api/books/<int:book_id>", lexiflux.views.library_views.book_details, name="api_book"),
    path(
        "api/my-language",
        lexiflux.views.my_language_views.my_language,
        name="api_my_language",
    ),
    path(
        "api/search-authors/",
        lexiflux.views.library_views.search_authors,
        name="search_authors",
    ),
    path("api/import-book/", lexiflux.views.import_views.import_book, name="import_book"),
    path(
        "api/import-book/<uuid:job_id>",
        lexiflux.views.import_views.import_state,
        name="import_state",
    ),
    path(
        "api/calibre-plugin/",
        lexiflux.views.import_views.download_calibre_plugin,
        name="download_calibre_plugin",
    ),
    path(  # type: ignore[no-matching-overload]
        "api/generate-token/",
        lexiflux.views.import_views.generate_api_token,
        name="generate_api_token",
    ),
]

if settings.DEBUGGER_TOOLBAR:
    from debug_toolbar.toolbar import debug_toolbar_urls

    urlpatterns += debug_toolbar_urls()
