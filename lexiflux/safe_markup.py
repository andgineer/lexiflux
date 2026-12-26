"""Book markup without anything that can run code: books are shared between readers."""

import re
from html import escape

from lxml import etree
from pagesmith import etree_to_str

# fmt: off
TEXT_TAGS = [
    "a", "abbr", "acronym", "address", "article", "aside", "b", "bdi", "bdo", "big",
    "blockquote", "br", "center", "cite", "code", "dd", "del", "details", "dfn", "dir", "div",
    "dl", "dt", "em", "figcaption", "figure", "font", "footer", "h1", "h2", "h3", "h4", "h5",
    "h6", "header", "hgroup", "hr", "i", "ins", "kbd", "li", "main", "mark", "menu", "nav",
    "nobr", "ol", "p", "pre", "q", "rb", "rp", "rt", "rtc", "ruby", "s", "samp", "section",
    "small", "span", "strike", "strong", "sub", "summary", "sup", "time", "tt", "u", "ul",
    "var", "wbr",
]
TABLE_TAGS = [
    "caption", "col", "colgroup", "table", "tbody", "td", "tfoot", "th", "thead", "tr",
]
MEDIA_TAGS = [
    "area", "audio", "img", "map", "picture", "source", "track", "video",
]
# In the lower case that the parser gives. No animations: they could set a link.
SVG_TAGS = [
    "svg", "circle", "clippath", "defs", "ellipse", "g", "image", "line", "lineargradient",
    "marker", "mask", "path", "pattern", "polygon", "polyline", "radialgradient", "rect",
    "stop", "symbol", "text", "textpath", "tspan", "use",
]
MATHML_TAGS = [
    "math", "menclose", "merror", "mfenced", "mfrac", "mi", "mmultiscripts", "mn", "mo",
    "mover", "mpadded", "mphantom", "mprescripts", "mroot", "mrow", "ms", "mspace", "msqrt",
    "mstyle", "msub", "msubsup", "msup", "mtable", "mtd", "mtext", "mtr", "munder",
    "munderover", "none", "semantics",
]
# What is inside them is not text of the book. Of other unknown tags the inside stays.
DROPPED_TAGS = [
    "animate", "animatemotion", "animatetransform", "annotation", "annotation-xml", "applet",
    "base", "embed", "foreignobject", "frame", "frameset", "iframe", "link", "meta", "metadata",
    "noembed", "noframes", "noscript", "object", "param", "script", "set", "style", "template",
    "title",
]
# fmt: on
ALLOWED_TAGS = frozenset(TEXT_TAGS + TABLE_TAGS + MEDIA_TAGS + SVG_TAGS + MATHML_TAGS)
DOCUMENT_TAGS = frozenset(("html", "head", "body"))

ATTRIBUTE_NAME = re.compile(r"[a-z_][a-z0-9_.:-]*", re.IGNORECASE)
# Handlers, and what front-end libraries would act upon.
ACTIVE_ATTRIBUTE = re.compile(
    r"on|hx-|data-(hx|bs)-|(srcdoc|action|formaction|ping)$",
    re.IGNORECASE,
)
LINK_ATTRIBUTES = frozenset(
    ("href", "xlink:href", "src", "poster", "background", "cite", "longdesc", "data"),
)
SCHEME = re.compile(r"([^/?#:]*):")
SAFE_SCHEMES = frozenset(("http", "https", "ftp", "mailto", "tel"))
PICTURE_TAGS = frozenset(("img", "image"))
# Browsers skip these inside a scheme.
IGNORED_IN_LINKS = re.compile(r"[\x00-\x20\x7f-\xa0]")


def _is_safe_link(link: str, tag: str) -> bool:
    link = IGNORED_IN_LINKS.sub("", link).lower()
    scheme = SCHEME.match(link)
    if scheme is None or scheme[1] in SAFE_SCHEMES:
        return True
    return tag in PICTURE_TAGS and link.startswith("data:image/")


def _is_safe_attribute(name: str, value: str, tag: str) -> bool:
    if not ATTRIBUTE_NAME.fullmatch(name) or ACTIVE_ATTRIBUTE.match(name):
        return False
    return name.lower() not in LINK_ATTRIBUTES or _is_safe_link(value, tag)


def _drop(element: etree._Element) -> None:
    parent = element.getparent()
    previous = element.getprevious()
    if element.tail:
        if previous is None:
            parent.text = (parent.text or "") + element.tail
        else:
            previous.tail = (previous.tail or "") + element.tail
        element.tail = None
    parent.remove(element)


def remove_active_content(root: etree._Element) -> None:
    for element in list(root.iterdescendants()):
        tag = element.tag.lower() if isinstance(element.tag, str) else None
        if tag is None or tag in DROPPED_TAGS:
            _drop(element)
            continue
        attributes = [
            (name, value)
            for name, value in element.attrib.items()
            if _is_safe_attribute(name, value, tag)
        ]
        if len(attributes) != len(element.attrib):
            element.attrib.clear()
            for name, value in attributes:
                element.set(name, value)
        if tag not in ALLOWED_TAGS:
            element.tag = "div" if tag in DOCUMENT_TAGS else "span"


def to_html(root: etree._Element) -> str:
    # etree_to_str gives the text before the first tag unescaped: "&lt;script&gt;" becomes a tag.
    root.text = root.text and escape(root.text, quote=False)
    return etree_to_str(root)  # type: ignore[no-any-return]
