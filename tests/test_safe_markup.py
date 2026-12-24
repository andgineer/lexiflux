"""Books are shared, so their pages carry nothing that can run."""

import re

import pytest
from django.core.cache import cache
from django.urls import reverse
from pagesmith import parse_partial_html

from lexiflux.models import BookImage, BookPage
from lexiflux.safe_markup import remove_active_content, to_html


@pytest.fixture(autouse=True)
def no_cached_pages():
    cache.clear()


HOSTILE = [
    "<script>alert(1)</script>",
    "<SCRIPT src=//evil.example/x.js></SCRIPT>",
    "<<script>alert(1)//<</script>",
    "<scr<script>ipt>alert(1)</scr</script>ipt>",
    "<img src=x onerror=alert(1)>",
    "<img/onerror=alert(1)//src=x>",
    '<img src="x" `onerror=alert(1)>',
    '<img src="x" "onclick=alert(1)>',
    "<IMG SRC=x OnErRoR=alert(1)",
    "<p onclick='alert(1)'>x",
    "<body onload=alert(1)><p>x</p></body>",
    "<svg onload=alert(1)></svg>",
    "<svg/onload=alert(1)>",
    "<svg><script>alert(1)</script></svg>",
    "<svg><a xlink:href='javascript:alert(1)'><text>x</text></a></svg>",
    "<svg><a><animate attributeName=href values=javascript:alert(1) /><text>x</text></a></svg>",
    "<svg><set attributeName=onmouseover to=alert(1)>",
    "<svg><use href='data:image/svg+xml,<svg id=x onload=alert(1)>#x'/></svg>",
    "<svg><foreignObject><iframe src=javascript:alert(1)></iframe></foreignObject></svg>",
    "<svg><style><img src=x onerror=alert(1)></style></svg>",
    "<math><mtext><table><mglyph><style><img src=x onerror=alert(1)></style></table></math>",
    "<math><a xlink:href=javascript:alert(1)>x</a></math>",
    "<a href=javascript:alert(1)>x</a>",
    "<a href='JaVaScRiPt:alert(1)'>x</a>",
    "<a href=' \n javascript:alert(1)'>x</a>",
    "<a href='jav&#x09;ascript:alert(1)'>x</a>",
    "<a href='java\nscript:alert(1)'>x</a>",
    "<a href='&#1;javascript:alert(1)'>x</a>",
    "<a href='&#106;&#97;&#118;&#97;&#115;&#99;&#114;&#105;&#112;&#116;&colon;alert(1)'>x</a>",
    "<a href='javascript&#58;alert(1)'>x</a>",
    "<a href='vbscript:x'>x</a>",
    "<a href='data:text/html,<script>alert(1)</script>'>x</a>",
    "<iframe src='https://evil.example'></iframe>",
    "<iframe srcdoc='<script>alert(1)</script>'></iframe>",
    "<object data=javascript:alert(1)></object>",
    "<embed src=javascript:alert(1)>",
    "<form action=javascript:alert(1)><button formaction=javascript:alert(1)>x</button></form>",
    "<meta http-equiv=refresh content='0;url=javascript:alert(1)'>",
    "<base href='https://evil.example/'>",
    "<link rel=stylesheet href='https://evil.example/x.css'>",
    '<noscript><p title="</noscript><img src=x onerror=alert(1)>"></noscript>',
    '<textarea><p title="</textarea><img src=x onerror=alert(1)>"></textarea>',
    '<title><p title="</title><img src=x onerror=alert(1)>"></title>',
    "<template><img src=x onerror=alert(1)></template>",
    "<xmp><p title='</xmp><img src=x onerror=alert(1)>'></xmp>",
    "<div hx-on:click='alert(1)' data-hx-get='/x' hx-trigger=load>x</div>",
    "&lt;img src=x onerror=alert(1)&gt;",
    "text &lt;script&gt;alert(1)&lt;/script&gt; <p>x</p>",
    "<!--><img src=x onerror=alert(1)>-->",
    "<![CDATA[<img src=x onerror=alert(1)>]]>",
    "<custom-tag onclick=alert(1)>x</custom-tag>",
]


def cleaned(html: str) -> str:
    root = parse_partial_html(html)
    remove_active_content(root)
    return to_html(root)


def assert_harmless(html: str) -> None:
    root = parse_partial_html(html)
    forbidden = {"script", "iframe", "object", "embed", "style", "template", "noscript", "title"}
    forbidden |= {"base", "link", "meta", "form", "animate", "set", "foreignobject", "xmp"}
    for element in root.iterdescendants():
        assert element.tag not in forbidden, html
        for name, value in element.attrib.items():
            assert re.fullmatch(r"[a-z][a-z0-9:_-]*", name), html
            assert not name.startswith(("on", "hx-", "data-hx-")), html
            if name in ("href", "xlink:href", "src") and value != "javascript:void(0);":
                assert not re.search(r"script\s*:|data:text", value, re.IGNORECASE), html


@pytest.mark.parametrize("html", HOSTILE)
def test_nothing_that_can_run_is_left(html):
    result = cleaned(html)
    assert_harmless(result)
    # The browser parses what the server wrote: that must not bring anything back.
    assert cleaned(result) == result


@pytest.mark.parametrize(
    "html",
    [
        '<h2 id="ch1" class="title">One <em>two</em></h2><hr>',
        '<p style="text-align: center" lang="de" dir="ltr">a &amp; b &lt; c</p>',
        '<table border="1"><tbody><tr><td colspan="2">x</td></tr></tbody></table>',
        '<ol start="3" type="a"><li value="4">x</li></ol>',
        "<ruby>漢<rp>(</rp><rt>kan</rt><rp>)</rp></ruby>",
        '<a href="https://example.com/a?b=1&amp;c=2#d">x</a><a href="mailto:a@b.example">y</a>',
        '<a href="ch2.xhtml#note:1" epub:type="noteref" id="r1">1</a><a name="old"></a>',
        '<img src="images/a.png" alt="A" width="10"><img src="data:image/png;base64,AAAA">',
        '<svg viewbox="0 0 9 9"><g fill="red"><path d="M0 0h9"></path></g><text x="1">t</text></svg>',
        "<math><mfrac><mi>a</mi><mn>2</mn></mfrac></math>",
        '<figure><img src="a.png"><figcaption>One</figcaption></figure><blockquote>q</blockquote>',
    ],
)
def test_the_markup_of_books_stays(html):
    assert cleaned(html) == html


def test_the_text_of_unknown_tags_and_after_removed_ones_stays():
    html = 'a<script>x</script> b <o:p id="n1">c</o:p><p>d<style>x</style> e</p><center>f</center>'
    assert cleaned(html) == 'a b <span id="n1">c</span><p>d e</p><center>f</center>'


@pytest.mark.django_db
@pytest.mark.parametrize("html", HOSTILE)
def test_pages_already_in_the_database_are_served_clean(client, user, book, html):
    book.owner = user
    book.save()
    # As an earlier version imported it.
    BookPage.objects.filter(book=book, number=1).update(content=html, word_slices=None)
    client.force_login(user)

    text = client.get(reverse("book_text", kwargs={"book_code": book.code}), {"count": 1}).json()
    page = client.get(reverse("page"), {"book-code": book.code, "book-page-number": 1}).json()

    assert text["pages"][0]["html"] == page["html"]
    assert_harmless(page["html"])


@pytest.mark.django_db
def test_links_and_pictures_of_the_book_still_work(client, user, book):
    book.owner = user
    book.save()
    BookImage.objects.create(
        book=book, filename="images/a.png", image_data=b"x", content_type="image/png"
    )
    html = '<p><img src="images/a.png" onerror="x()"><a href="ch2.xhtml#n1">note</a></p>'
    BookPage.objects.filter(book=book, number=1).update(content=html, word_slices=None)
    client.force_login(user)

    page = client.get(reverse("page"), {"book-code": book.code, "book-page-number": 1}).json()

    source = reverse("serve_book_image", args=[book.code, "images/a.png"])
    assert f'<img src="{source}">' in page["html"]
    assert 'href="javascript:void(0);" data-href="ch2.xhtml#n1"' in page["html"]
    assert '<span id="word-0" class="word">note</span>' in page["html"]


@pytest.mark.django_db
def test_a_picture_opened_by_itself_runs_nothing(client, user, book):
    book.owner = user
    book.save()
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>'
    BookImage.objects.create(
        book=book, filename="a.svg", image_data=svg, content_type="image/svg+xml"
    )
    client.force_login(user)

    response = client.get(reverse("serve_book_image", args=[book.code, "a.svg"]))

    assert response["Content-Security-Policy"].startswith("sandbox; default-src 'none'")
    assert response["X-Content-Type-Options"] == "nosniff"
