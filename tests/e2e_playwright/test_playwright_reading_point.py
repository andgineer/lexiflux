"""The reading point is never lost: real browsers, the real server and the ways to lose it."""

import json
import os
import re
import shutil
import signal
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import nullcontext, suppress
from itertools import count
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import urlopen

import pytest
from django.conf import settings
from playwright.sync_api import Browser, BrowserContext, Playwright, expect
from playwright.sync_api import Error as PlaywrightError

from lexiflux.models import Book, BookImage, BookPage, Language
from tests.conftest import USER_PASSWORD
from tests.e2e_playwright.conftest import long_page_text
from tests.e2e_playwright.connection import Connection, http_answer
from tests.e2e_playwright.device import SHOWN, STORED, Device, Spot

pytestmark = pytest.mark.django_db(transaction=True)

PHONE = {"width": 390, "height": 844}
COMPUTER = {"width": 1280, "height": 800}
PLACES = "/api/places/"
PICTURE = (
    b'<svg xmlns="http://www.w3.org/2000/svg" width="250" height="700">'
    b'<rect width="250" height="700"/></svg>'
)
# As often as wanted before a release: LEXIFLUX_READING_POINT_SOAK=20
ROUNDS = range(int(os.environ.get("LEXIFLUX_READING_POINT_SOAK", "1")))


@pytest.fixture(autouse=True, params=ROUNDS, ids=lambda number: f"round{number}")
def round_number(request) -> int:
    return request.param


@pytest.fixture
def book(db_init, approved_user, author) -> Book:
    book = Book.objects.create(
        title="The Long Way",
        author=author,
        language=Language.objects.get(name="English"),
        code="reading-point",
        owner=approved_user,
        anchor_map={"target.html": {"page": 2, "item_id": "1", "item_name": "target.html"}},
    )
    link = '<a href="target.html">golink</a>'
    contents = [
        long_page_text(1, dict.fromkeys(range(5, 900, 10), link)),
        long_page_text(2),
        # One paragraph: the picture moves the words of every line after it.
        '<p>above <img src="map.svg" alt="A map"> '
        + long_page_text(3).replace("</p><p>", " ").removeprefix("<p>"),
    ]
    for number, content in enumerate(contents, 1):
        BookPage.objects.create(book=book, number=number, content=content)
    BookImage.objects.create(
        book=book, filename="map.svg", image_data=PICTURE, content_type="image/svg+xml"
    )
    return book


@pytest.fixture
def new_device(live_server, approved_user, book) -> Iterator[Callable[..., Device]]:
    devices: list[Device] = []

    def new(context: BrowserContext) -> Device:
        connection = Connection(urlparse(live_server.url).port)
        devices.append(Device(context, connection, approved_user, book))
        devices[-1].sign_in()
        return devices[-1]

    yield new
    for device in devices:
        device.context.close()
        device.connection.cut()
    # The server takes requests in turn: once this one is answered, nothing holds the database,
    # which the end of the test empties.
    urlopen(f"http://127.0.0.1:{urlparse(live_server.url).port}/sw.js").read()
    for device in devices:
        device.check_errors()


@pytest.fixture
def new_context(any_browser: Browser, tmp_path) -> Callable[..., BrowserContext]:
    """A profile on the disk in WebKit.

    One in memory forgets the saved app when no page is open and the service worker stops.
    """
    engine = any_browser.browser_type
    if engine.name != "webkit":
        return any_browser.new_context
    profiles = count()

    def new(**options) -> BrowserContext:
        context = engine.launch_persistent_context(tmp_path / f"webkit{next(profiles)}", **options)
        # On Linux the browser ends with its last page, so its first empty one stays.
        context.new_page()
        return context

    return new


@pytest.fixture
def device(new_context, new_device) -> Device:
    """A phone with the book open and saved."""
    return new_device(new_context(viewport=PHONE, has_touch=True)).open().save()


class TestScrolling:
    def test_with_the_wheel(self, device):
        top = device.scroll(700)
        assert top.word > 0
        device.expect_kept(top)

    @pytest.mark.parametrize(
        "events",
        [
            "send('wheel'); late(); scroll();",
            "scroll(); await frame(); await frame(); send('wheel');",
        ],
        ids=["the layout changes meanwhile", "the browser tells of the wheel last"],
    )
    def test_whatever_comes_between_the_wheel_and_the_scroll(self, device, events):
        before = device.shown()
        device.page.evaluate(f"""async () => {{
          const scroller = document.getElementById('book-page-scroller');
          const frame = () => new Promise(requestAnimationFrame);
          const send = (type) => scroller.dispatchEvent(new Event(type, {{ bubbles: true }}));
          // As a late picture: the app puts the text back.
          const late = () => scroller.querySelector('.word').dispatchEvent(new Event('load'));
          const scroll = () => {{ scroller.scrollTop += 700; }};
          {events}
        }}""")
        top = device.at_rest()
        assert top != before
        device.expect_kept(top)

    def test_with_a_finger_and_momentum(self, device, any_browser):
        """The text goes on after the finger has left the screen."""
        finger = 300
        if any_browser.browser_type.name == "chromium":
            # `Input.synthesizeScrollGesture` moves nothing on Linux.
            cdp = device.context.new_cdp_session(device.page)

            start = time.time()

            # With its own times: the speed of the finger, not of the computer, gives the momentum.
            def touch(kind: str, moved: int, *points: dict[str, int]) -> None:
                event = {
                    "type": kind,
                    "touchPoints": list(points),
                    "timestamp": start + moved / 3000,
                }
                cdp.send("Input.dispatchTouchEvent", event)

            touch("touchStart", 0, {"x": 200, "y": 600})
            for moved in range(30, finger + 1, 30):
                touch("touchMove", moved, {"x": 200, "y": 600 - moved})
            touch("touchEnd", finger)
        else:
            # Playwright has no fingers for WebKit: the same events, made by a script.
            device.page.evaluate(
                """async (finger) => {
                  const scroller = document.getElementById('book-page-scroller');
                  const frame = () => new Promise(requestAnimationFrame);
                  const send = (type) => scroller.dispatchEvent(new Event(type, { bubbles: true }));
                  send('touchstart');
                  for (let moved = 0; moved < finger; moved += 30) {
                    send('touchmove');
                    scroller.scrollTop += 30;
                    await frame();
                  }
                  send('touchend');
                  for (let speed = 30; speed >= 1; speed *= 0.95) {
                    scroller.scrollTop += speed;
                    await frame();
                  }
                }""",
                finger,
            )
        top = device.at_rest()
        travelled = device.page.evaluate("document.querySelector('.scroller').scrollTop")
        assert travelled > finger, "there was no momentum"
        device.expect_kept(top)


class TestSending:
    @pytest.mark.parametrize(
        "answer",
        [
            None,
            http_answer("500 Internal Server Error", "text/plain", b"broken"),
            http_answer("200 OK", "text/html", b"<h1>Sign in</h1>"),
            http_answer("200 OK", "application/json", b'{"status": "ok"}'),
        ],
        ids=["dropped", "server-error", "login-page", "captive-portal"],
    )
    def test_what_did_not_arrive_is_sent_again(self, device, answer):
        if answer is None:
            trap = device.connection.lose_request("PUT", PLACES)
        else:
            trap = device.connection.answer("PUT", PLACES, answer)
        top = device.next()
        trap.wait_caught()
        # Without another move, a reopened book or a tap.
        device.expect_sent(top)
        assert (trap.body["page"], trap.body["word"]) == (top.page, top.word)
        device.expect_kept(top)

    def test_an_old_request_that_comes_late_changes_nothing(self, device):
        late = device.connection.hold("PUT", PLACES)
        old = device.next()
        late.wait_caught()
        device.reopen()
        new = device.next()
        assert new.word > old.word
        device.expect_sent(new)
        late.release()
        assert (late.body["page"], late.body["word"]) == (old.page, old.word)
        assert device.server_has(new)
        device.expect_kept(new)

    @pytest.mark.parametrize("committed", [False, True], ids=["before", "after"])
    def test_a_server_that_stops_around_the_commit(self, device, committed):
        connection = device.connection
        lose = connection.lose_answer if committed else connection.lose_request
        trap = lose("PUT", PLACES)
        trap.then = connection.cut
        first = device.next()
        assert trap.finished.wait(10)
        assert device.server_has(first) == committed
        record = device.record()
        assert record and record["ackedSeq"] == 0
        device.reopen()
        device.expect_at(first)
        second = device.next()

        connection.restore()
        device.expect_sent(second)
        device.expect_kept(second)

    def test_what_was_read_offline_is_sent_by_itself(self, device):
        device.connection.cut()
        device.next()
        device.go_to_page(2)
        top = device.next()
        device.reopen()
        device.expect_at(top)
        assert not device.rows()

        device.connection.restore()
        device.expect_sent(top)
        device.expect_kept(top)

    def test_an_expired_login(self, device):
        device.end_session()
        with device.page.expect_response(lambda answer: PLACES in answer.url) as sent:
            top = device.scroll(700)
        assert sent.value.status == 401
        assert not device.rows()

        # What needs the server leads to the login page.
        device.page.locator("#words-container .word").nth(top.word + 40).click()
        page = device.page
        page.get_by_label("Username").fill(device.user.username)
        page.locator("input[name=password]").fill(USER_PASSWORD)
        page.locator("button[type=submit], input[type=submit]").first.click()
        device.reader.expect_text()
        device.expect_at(top)
        device.expect_sent(top)
        device.expect_kept(top)


def on_later_scroll(script: str, once: bool) -> str:
    """Runs it when the text has moved on since the first place that was stored."""
    return f"""() => {{
      const scroller = document.getElementById('book-page-scroller');
      let first = null;
      let done = false;
      scroller.addEventListener('scroll', () => {{
        {SHOWN}
        if (first === null) {{
          first = shown.word;
          scroller.scrollTop += 100;
        }} else if (shown.word !== first && !done) {{
          done = {str(once).lower()};
          {script}
        }}
      }});
    }}"""


class TestLeavingAtOnce:
    SEEN = "localStorage.setItem('test-seen', shown.word);"
    TURN = "document.getElementById('next-button').click();"

    @pytest.mark.parametrize(
        "leave",
        ["location.reload();", "location.assign('/library');", ""],
        ids=["reload", "go-away", "close"],
    )
    @pytest.mark.parametrize("move", ["turn", "scroll"])
    def test_without_a_connection(self, device, move, leave):
        """A script leaves in the very task of the move: nothing asynchronous of it can end."""
        device.connection.cut()
        device.reopen()
        page = device.page
        leaving = page.expect_event("framenavigated") if leave else nullcontext()
        with leaving:
            if move == "turn":
                page.evaluate(f"() => {{ {self.TURN} {self.TURN} {SHOWN} {self.SEEN} {leave} }}")
            else:
                page.evaluate(on_later_scroll(f"{self.SEEN} {leave}", once=bool(leave)))
                device.reader.scroller.hover()
                page.mouse.wheel(0, 300)
        if not leave:
            page.wait_for_function("() => localStorage.getItem('test-seen')")
            # Not by a script: a page closed so gets no `pagehide`.
            device.close_page()
        if "reload" in leave:
            device.reader.expect_text()
        else:
            page.close()
            device.page = device.context.new_page()
            device.open()

        seen = Spot(1, int(device.page.evaluate("localStorage.getItem('test-seen')")))
        assert seen.word > 0
        device.expect_at(seen)
        device.connection.restore()
        device.expect_kept(seen)

    def test_a_page_that_is_not_told_it_closes(self, device):
        """Browsers do not always tell: the first scrolled place is stored without it."""
        device.context.add_init_script(
            "for (const type of ['pagehide', 'visibilitychange', 'freeze'])"
            " addEventListener(type, (event) => event.stopImmediatePropagation(), true);"
        )
        device.connection.cut()
        device.reopen()
        device.page.evaluate(
            f"""() => document.getElementById('book-page-scroller').addEventListener('scroll', () => {{
              {SHOWN}
              const seen = JSON.parse(localStorage.getItem('test-seen') ?? '[]');
              localStorage.setItem('test-seen', JSON.stringify([...seen, shown.word]));
            }})"""
        )
        device.reader.scroller.hover()
        device.page.mouse.wheel(0, 300)
        device.page.wait_for_function("() => localStorage.getItem('test-seen')")
        device.page.close()

        device.page = device.context.new_page()
        device.open()
        top = device.at_rest()
        seen = json.loads(device.page.evaluate("localStorage.getItem('test-seen')"))
        assert top.page == 1
        assert top.word > 0
        assert top.word in seen
        device.connection.restore()
        device.expect_kept(top)

    def test_a_closed_page_still_sends(self, device):
        lost = device.connection.lose_request("PUT", PLACES)
        top = device.next()
        lost.wait_caught()
        device.close_page()
        # The book is not opened again: only the closing page could send its place.
        device.page = device.context.new_page()
        device.until(lambda: bool(device.rows()), lambda: "nothing was sent")
        device.expect_kept(top)


class TestNoMoveOfTheReader:
    @pytest.fixture
    def stored(self, device) -> tuple[Spot, str]:
        """In the middle of a line and of a page, where any new layout moves the text."""
        top = device.scroll(700)
        device.expect_sent(top)
        return top, device.record()["moveId"]

    @staticmethod
    def expect_unmoved(device: Device, stored: tuple[Spot, str]) -> None:
        spot, move = stored
        device.expect_at(spot)
        # Leaving stores a scroll that still waits for its turn.
        device.expect_kept(spot)
        assert device.record()["moveId"] == move

    def test_turning_the_phone(self, device, stored):
        for width, height in ((844, 390), (390, 844), (844, 390)):
            device.page.set_viewport_size({"width": width, "height": height})
            device.expect_at(stored[0])
        self.expect_unmoved(device, stored)

    def test_another_font(self, device, stored):
        menu = device.reader.open_menu()
        for _ in range(4):
            menu.get_by_role("button", name="Larger text").click()
        with device.page.expect_response(lambda answer: "reader-settings" in answer.url):
            menu.get_by_label("Font").select_option(label="Monospace")
        menu.get_by_role("button", name="Close menu").click()
        self.expect_unmoved(device, stored)

    # On a wider screen the panel takes only the margins of the text.
    @pytest.mark.parametrize(
        "size", [PHONE, {"width": 1000, "height": 800}], ids=["phone", "computer"]
    )
    def test_the_side_panel(self, device, size):
        device.page.set_viewport_size(size)
        top = device.scroll(700)
        device.expect_sent(top)
        stored = top, device.record()["moveId"]
        device.reader.chat_button().click()
        panel = device.page.get_by_role("region", name="Reader panel")
        expect(panel).to_be_visible()
        if size == PHONE:
            device.page.get_by_role("button", name="Close panel").click()
        else:
            device.expect_at(top)
            device.reader.chat_button().click()
        expect(panel).to_be_hidden()
        self.expect_unmoved(device, stored)

    def test_a_late_picture(self, device, book):
        """It is above the text being read, pushes it down and wraps its lines anew."""
        held = device.connection.hold("GET", f"/book/{book.code}/image/")
        device.reader.go_to_page(3)
        held.wait_caught()
        top = device.scroll(500)
        device.expect_sent(top)
        stored = top, device.record()["moveId"]
        held.release()
        device.page.wait_for_function(
            "() => document.querySelector('[alt=\"A map\"]').naturalWidth"
        )
        self.expect_unmoved(device, stored)

    def test_opening_the_book(self, device, stored):
        for _ in range(3):
            device.reopen()
            device.expect_at(stored[0])
        self.expect_unmoved(device, stored)

    def test_a_page_that_fails(self, new_context, new_device):
        device = new_device(new_context(viewport=PHONE))
        broken = http_answer("500 Internal Server Error", "text/plain", b"broken")
        # The book is not on the device: every page is asked from the server.
        failing = ["/api/books/"]
        device.connection.answer_by(lambda path: broken if path.startswith(*failing) else None)
        device.open()
        top = device.scroll(700)
        device.expect_sent(top)
        stored = top, device.record()["moveId"]

        failing[:] = [("/api/books/", "/page")]
        menu = device.reader.open_menu()
        menu.get_by_label("Go to page").fill("2")
        with device.page.expect_response(lambda answer: "/page?" in answer.url) as failed:
            menu.get_by_role("button", name="Go", exact=True).click()
        assert failed.value.status == 500
        assert device.shown() == top
        failing[:] = ["/api/books/"]
        self.expect_unmoved(device, stored)

    def test_next_at_the_end_of_the_book(self, device):
        device.reader.go_to_page(3)
        end = device.scroll_to_end()
        device.expect_sent(end)
        stored = end, device.record()["moveId"]
        for _ in range(3):
            device.page.get_by_role("button", name="Next page").click()
            device.page.keyboard.press("PageDown")
        assert device.shown() == end
        self.expect_unmoved(device, stored)

    def test_next_with_only_the_margin_of_the_text_left(self, device):
        device.reader.go_to_page(3)
        device.scroll_to_end()
        device.reader.scroller.hover()
        device.page.mouse.wheel(0, -5)
        device.page.wait_for_timeout(300)
        end = device.at_rest()
        device.page.get_by_role("button", name="Next page").click()
        device.page.wait_for_timeout(300)
        assert end.word != -1
        assert device.shown() == end


class TestJumps:
    def test_a_link_right_after_a_scroll_and_back(self, device):
        """The place left is the one on the screen, though its turn to be stored has not come."""
        device.connection.cut()
        follow = """
          window.left = shown.word;
          [...document.querySelectorAll('#words-container a[data-href]')]
            .find((link) => link.getBoundingClientRect().top > area.top).click();
        """
        device.page.evaluate(on_later_scroll(follow, once=True))
        device.reader.scroller.hover()
        device.page.mouse.wheel(0, 700)
        device.reader.expect_page(2)
        expect(device.reader.popup).to_have_count(0)
        left = Spot(1, device.page.evaluate("window.left"))
        assert left.word > 0
        device.at_rest()

        device.reopen()
        device.reader.expect_page(2)
        device.back()
        device.expect_at(left)
        device.reader.open_menu().get_by_role("button", name="Forward").click()
        device.reader.expect_page(2)
        device.back()
        device.expect_at(left)
        device.connection.restore()
        device.expect_kept(left)

    def test_an_address_with_a_page_keeps_the_place_in_back(self, device):
        top = device.scroll(700)
        device.open(page=3)
        device.reader.expect_page(3)
        expect(device.page).to_have_url(re.compile(rf"/reader\?book-code={device.book.code}$"))
        there = device.at_rest()
        device.reopen()
        device.expect_at(there)

        device.back()
        device.expect_at(top)
        assert device.at_rest() == top
        device.expect_kept(top)


class TestSeveralPlaces:
    @pytest.mark.parametrize("connects_first", ["computer", "phone"])
    @pytest.mark.parametrize("reads_last", ["computer", "phone"])
    def test_a_computer_and_a_phone(
        self, new_context, new_device, device, reads_last, connects_first
    ):
        agent = {"user_agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}
        computer = new_device(new_context(viewport=COMPUTER, **agent)).open().save()
        both = {"computer": computer, "phone": device}
        for one in both.values():
            one.connection.cut()
        read = {}
        last = both.pop(reads_last)
        [first] = both.values()
        first.go_to_page(3)
        read[first] = first.scroll(500)
        read[last] = last.scroll(700)

        order = [computer, device] if connects_first == "computer" else [device, computer]
        for one in order:
            one.connection.restore()
            one.expect_sent(read[one])

        last.expect_kept(read[last], devices=2)
        first.reopen()
        first.expect_at(read[last])
        notice = first.page.get_by_role("status").filter(has_text="You stopped here on")
        notice.get_by_role("button", name=re.compile("^Go to page 3, last read on this")).click()
        first.expect_at(read[first])
        first.expect_kept(read[first], devices=2)

    def test_two_tabs(self, device):
        """Whichever of them moves last, its place opens."""
        device.connection.cut()
        device.reopen()
        tabs = [device.page, device.context.new_page()]
        device.page = tabs[1]
        device.open()
        for turn in range(4):
            device.page = tabs[turn % 2]
            device.page.bring_to_front()
            top = device.scroll(300)
        tabs[0].close()
        device.reopen()
        device.expect_at(top)
        device.connection.restore()
        device.expect_kept(top)

    def test_two_tabs_that_move_at_once(self, device):
        tabs = [device.page, device.context.new_page()]
        device.page = tabs[1]
        device.open()
        for number, tab in enumerate(tabs, 1):
            tab.evaluate(
                """(times) => {
                  new BroadcastChannel('test').onmessage = () => {
                    for (let i = 0; i < times; i++) document.getElementById('next-button').click();
                  };
                }""",
                number,
            )
        tabs[0].evaluate("() => void new BroadcastChannel('test').postMessage('go')")
        shown = []
        for tab in tabs:
            device.page = tab
            device.until(lambda: device.shown().word > 0, lambda: "the page was not turned")
            shown.append(device.shown())
        assert shown[0] != shown[1]
        tabs[0].close()
        # Either may be the last, but it is one device with one place, whatever the moves' numbers.
        device.reopen()
        top = device.at_rest()
        assert top in shown
        device.expect_kept(top)


def test_a_browser_that_stores_nothing(new_context, new_device):
    context = new_context(viewport=PHONE)
    context.add_init_script(
        "Object.defineProperty(window, 'indexedDB', { value: undefined });"
        "Storage.prototype.setItem = () => { throw new Error('refused'); };"
    )
    device = new_device(context).open()
    device.wheel(700)
    expect(device.page.get_by_text("This browser cannot save your place.")).to_be_visible()
    device.until(
        lambda: [row.word for row in device.rows()] == [device.shown().word],
        lambda: f"{device.shown()}, {device.server()}",
    )
    top = device.shown()
    device.reopen()
    device.expect_at(top)
    [row] = device.rows()
    assert Spot(row.page, row.word) == top


class TestKilledBrowser:
    @staticmethod
    def pids(profile: Path) -> list[int]:
        found = subprocess.run(["pgrep", "-f", str(profile)], capture_output=True, text=True)
        return [int(pid) for pid in found.stdout.split()]

    @pytest.fixture
    def start(self, playwright: Playwright, tmp_path, any_browser) -> Callable[[], BrowserContext]:
        if any_browser.browser_type.name != "chromium":
            pytest.skip("only Chromium is killed")
        profile = tmp_path / "profile"
        return lambda: playwright.chromium.launch_persistent_context(profile, viewport=PHONE)

    @pytest.mark.parametrize("pause", [0, 100, 2000])
    def test_offline(self, start, new_device, tmp_path, pause):
        device = new_device(start())
        device.open().save()
        device.scroll(100)
        # The end of the last visit: the login and the saved book are on the disk.
        device.context.close()
        device.connection.cut()

        device.context = start()
        device.page = device.context.pages[0]
        device.open()
        pids = self.pids(tmp_path / "profile")
        assert pids
        device.next()
        # The place on the screen as soon as the database has it, not a moment later.
        word = device.page.evaluate(
            f"""async (code) => {{
              {STORED}
              const {{ seq }} = await stored(code);
              document.getElementById('next-button').click();
              {SHOWN}
              while ((await stored(code)).seq === seq) {{}}
              return shown.word;
            }}""",
            device.book.code,
        )
        device.page.wait_for_timeout(pause)
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        while self.pids(tmp_path / "profile"):
            time.sleep(0.02)
        with suppress(PlaywrightError):
            device.context.close()

        device.context = start()
        device.page = device.context.pages[0]
        device.open()
        device.expect_at(Spot(1, word))
        # The app is whole after it: the reader reads on.
        device.next()
        device.go_to_page(2)
        top = device.next()
        device.sign_in()
        device.connection.restore()
        device.expect_kept(top)


class TestAppUpdate:
    @pytest.fixture
    def new_version(self, tmp_path) -> Callable[[str], bytes | None]:
        """The app of the next release: its files have other names, those of today are gone."""
        base = "/static/lexiflux/app/"
        built = Path(settings.WEBAPP_DIR)
        new = shutil.copytree(built, tmp_path / "app")
        renamed = {file.name: f"next-{file.name}" for file in (new / "assets").iterdir()}
        for file in [path for path in new.rglob("*") if path.is_file()]:
            text = file.read_text()
            for old, now in renamed.items():
                text = text.replace(old, now)
            file.write_text(text.replace("<title>", '<meta name="version" content="next"><title>'))
            if file.name in renamed:
                file.rename(file.with_name(renamed[file.name]))
        worker = new / "sw.js"
        revision = re.compile(r'"revision":"\w+"|revision:"\w+"')
        worker.write_text(revision.sub('"revision":"next"', worker.read_text()))
        types = {
            **{".js": "text/javascript", ".css": "text/css", ".html": "text/html"},
            ".webmanifest": "application/json",
        }

        def files(path: str) -> bytes | None:
            name = {"/": "index.html", "/reader": "index.html", "/library": "index.html"}.get(path)
            if path == "/sw.js":
                name = "sw.js"
            elif path.startswith(base):
                name = path.removeprefix(base)
                if not (new / name).is_file():
                    return http_answer("404 Not Found", "text/plain", b"")
            if name is None:
                return None
            file = new / name
            return http_answer("200 OK", types[file.suffix], file.read_bytes())

        return files

    def test_while_the_book_is_open(self, device, new_version):
        version = "() => document.querySelector('meta[name=version]')?.content ?? 'today'"
        # The page of the first visit has no worker yet.
        device.reopen()
        device.page.evaluate("window.openedOnce = true")
        device.scroll(300)
        device.connection.answer_by(new_version)
        waiting = """() => navigator.serviceWorker.ready.then(async (worker) => {
          if (!worker.waiting) await worker.update();
          return worker.waiting?.state === 'installed';
        })"""
        device.until(lambda: device.page.evaluate(waiting), lambda: "no new version installed")
        device.connection.cut()

        device.go_to_page(2)
        device.next()
        top = device.scroll(300)
        assert device.page.evaluate("window.openedOnce")
        assert device.page.evaluate(version) == "today"

        def reopened_as_new() -> bool:
            # The worker of today goes only when no page is left.
            device.reopen()
            device.expect_at(top)
            return device.page.evaluate(version) == "next"

        device.until(reopened_as_new, lambda: "the new version was never used")
        device.connection.restore()
        device.expect_kept(top)
