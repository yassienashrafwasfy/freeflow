# mypy: disable-error-code="misc,arg-type,unused-ignore,union-attr"
"""The Rust accelerator must be indistinguishable from the Python reference.

Every test feeds the same input through both implementations (``native.configure`` "0"
and "1") and requires the same outcome: the same value, or the same exception, or the
same problems in the same order. Valid input must also be *handled* natively (otherwise
an accelerator that declines everything would pass trivially), and hostile input must
be declined, never expanded. Examples are hand-written edge cases, exhaustive sweeps
over code points, and seeded hypothesis generators (``FREEFLOW_FUZZ_EXAMPLES`` raises
the example count for a deeper local run).
"""

from __future__ import annotations

import io
import json
import os
import struct
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import numpy as np
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from freeflow.domain import export, importers, native
from freeflow.domain.archive import Archive, Limits
from freeflow.domain.export import (
    AnnotatedImage,
    Annotation,
    to_coco,
    to_voc_xml,
    version_entries,
)
from freeflow.domain.geometry import Box
from tests.fixtures.datasets import zip_bytes

pytestmark = pytest.mark.skipif(
    not native.available(), reason="freeflow_native is not built"
)

EXAMPLES = int(os.environ.get("FREEFLOW_FUZZ_EXAMPLES", "300"))
FUZZ = settings(
    max_examples=EXAMPLES,
    deadline=None,
    derandomize=True,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)

# --- harness -----------------------------------------------------------------------


@contextmanager
def mode(value: str) -> Iterator[None]:
    native.configure(value)
    try:
        yield
    finally:
        native.configure()


Outcome = tuple[Any, ...]


def both(fn: Callable[[], Any]) -> tuple[Outcome, Outcome]:
    outcomes: list[Outcome] = []
    outcomes = []
    for value in ("0", "1"):
        with mode(value):
            try:
                outcomes.append(("ok", fn()))
            except Exception as e:
                outcomes.append(("raise", type(e).__name__, str(e)))
    return outcomes[0], outcomes[1]


def same(fn: Callable[[], Any]) -> Any:
    python, rust = both(fn)
    assert rust == python
    return rust[1] if rust[0] == "ok" else rust


# --- VOC reader --------------------------------------------------------------------


def read_voc(data: bytes) -> tuple[Any, ...]:
    """Everything ``parse_voc`` learns from one file: the document and the problems."""
    problems = importers.Problems()
    doc = importers._voc_document("dir/a.xml", data, problems)
    summary = (
        None
        if doc is None
        else (doc.named, doc.size(), doc.boxes(problems))  # may add problems
    )
    return (
        summary,
        [(p.file, p.location, p.message) for p in problems.items],
        problems.total,
    )


def same_voc(data: bytes) -> Any:
    python, rust = both(lambda: read_voc(data))
    assert rust == python, data
    return rust[1]


def native_accepts(data: bytes) -> bool:
    with mode("1"):
        return native.voc_read(data) is not None


GOOD = (
    "<annotation><filename>a.jpg</filename><size><width>64</width><height>48</height>"
    "<depth>3</depth></size><object><name>cat</name><bndbox><xmin>1</xmin><ymin>2</ymin>"
    "<xmax>11</xmax><ymax>12</ymax></bndbox></object></annotation>"
)


def voc(body: str = "", name: str = "cat", box: str | None = None) -> str:
    box = box or "<xmin>1</xmin><ymin>2</ymin><xmax>11</xmax><ymax>12</ymax>"
    return f"<annotation>{body}<object><name>{name}</name><bndbox>{box}</bndbox></object></annotation>"


def test_a_plain_file_is_read_natively_and_identically() -> None:
    summary, problems, _ = same_voc(GOOD.encode())
    assert native_accepts(GOOD.encode())
    assert problems == []
    assert summary[0] == "a.jpg" and summary[1] == (64, 48)


EDGE_FILES: dict[str, str | bytes] = {
    "empty": "",
    "blank": "  \n ",
    "bom": "﻿" + GOOD,
    "double bom": "﻿﻿" + GOOD,
    "bom and declaration": '﻿<?xml version="1.0"?>' + GOOD,
    "crlf": GOOD.replace("><", ">\r\n<"),
    "cr only": GOOD.replace("><", ">\r<"),
    "tabs": GOOD.replace("><", ">\t<"),
    "declaration": '<?xml version="1.0" encoding="utf-8"?>\n' + GOOD,
    "declaration single quotes": "<?xml version='1.0' encoding='UTF-8' standalone='yes'?>"
    + GOOD,
    "declaration latin-1 over utf-8 text": '<?xml version="1.0" encoding="latin-1"?>'
    + voc(name="café"),
    "declaration utf-16 over utf-8 text": '<?xml version="1.0" encoding="UTF-16"?>'
    + GOOD,
    "declaration ascii non-ascii": '<?xml version="1.0" encoding="ascii"?>'
    + voc(name="ü"),
    "declaration unknown encoding": '<?xml version="1.0" encoding="no-such"?>' + GOOD,
    "declaration version 1.1": '<?xml version="1.1"?>' + GOOD,
    "declaration after space": ' <?xml version="1.0"?>' + GOOD,
    "declaration no version": '<?xml encoding="utf-8"?>' + GOOD,
    "declaration standalone odd": '<?xml version="1.0" standalone="maybe"?>' + GOOD,
    "declaration twice": '<?xml version="1.0"?><?xml version="1.0"?>' + GOOD,
    "processing instruction": '<?php echo "x" ?>' + GOOD,
    "comment before": "<!-- a -->" + GOOD,
    "comment after": GOOD + "<!-- a -->",
    "comment inside": GOOD.replace("<size>", "<!-- c --><size>"),
    "comment inside text": voc(name="ca<!-- c -->t"),
    "comment with double dash": "<!-- a -- b -->" + GOOD,
    "comment ending dash": "<!-- a --->" + GOOD,
    "unterminated comment": "<!-- a " + GOOD,
    "doctype": "<!DOCTYPE annotation>" + GOOD,
    "doctype system": '<!DOCTYPE annotation SYSTEM "http://127.0.0.1/x.dtd">' + GOOD,
    "entity declaration": '<!DOCTYPE annotation [<!ENTITY e "boom">]>'
    + voc(name="&e;"),
    "billion laughs": '<!DOCTYPE a [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
    '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;"><!ENTITY d "&c;&c;&c;&c;&c;&c;&c;&c;&c;&c;">]>'
    + voc(name="&d;"),
    "external entity": '<!DOCTYPE a [<!ENTITY e SYSTEM "file:///etc/passwd">]>'
    + voc(name="&e;"),
    "parameter entity": '<!DOCTYPE a [<!ENTITY % p SYSTEM "http://x/p.dtd"> %p;]>'
    + GOOD,
    "undefined entity": voc(name="&nope;"),
    "predefined entities": voc(name="a&amp;b&lt;c&gt;d&quot;e&apos;f"),
    "char refs": voc(name="&#65;&#x42;&#67;"),
    "char ref cr": voc(name="a&#13;b"),
    "char ref nul": voc(name="a&#0;b"),
    "char ref control": voc(name="a&#1;b"),
    "char ref surrogate": voc(name="a&#xD800;b"),
    "char ref too big": voc(name="a&#x110000;b"),
    "char ref noncharacter": voc(name="a&#xFFFF;b"),
    "char ref empty": voc(name="a&#;b"),
    "char ref bad hex": voc(name="a&#xZZ;b"),
    "char ref uppercase x": voc(name="a&#X41;b"),
    "char ref huge": voc(name="a&#99999999999999999999;b"),
    "lone ampersand": voc(name="a & b"),
    "lone less-than": voc(name="a < b"),
    "greater-than": voc(name="a > b"),
    "cdata end in text": voc(name="a ]]> b"),
    "cdata": voc(name="<![CDATA[cat]]>"),
    "cdata with markup": voc(name="<![CDATA[<b>]]>"),
    "mixed content": GOOD.replace("<filename>a.jpg", "<filename>a<b/>.jpg"),
    "text after child": GOOD.replace("</filename>", "x</filename>").replace(
        "<filename>a.jpg", "<filename>a.jpg<x/>tail"
    ),
    "filename blank": GOOD.replace("a.jpg", "  "),
    "filename entity": GOOD.replace("a.jpg", "a&amp;b.jpg"),
    "filename missing": GOOD.replace("<filename>a.jpg</filename>", ""),
    "filename twice": GOOD.replace(
        "</filename>", "</filename><filename>b.jpg</filename>"
    ),
    "filename empty element": GOOD.replace("<filename>a.jpg</filename>", "<filename/>"),
    "attributes": GOOD.replace("<annotation>", "<annotation verified=\"yes\" x='1'>"),
    "attribute entity": GOOD.replace("<annotation>", '<annotation v="a&amp;b">'),
    "attribute lt": GOOD.replace("<annotation>", '<annotation v="a<b">'),
    "attribute duplicated": GOOD.replace("<annotation>", '<annotation a="1" a="2">'),
    "attribute no value": GOOD.replace("<annotation>", "<annotation a>"),
    "attribute unquoted": GOOD.replace("<annotation>", "<annotation a=1>"),
    "attribute no space": GOOD.replace("<annotation>", '<annotation a="1"b="2">'),
    "attribute spaces around equals": GOOD.replace(
        "<annotation>", '<annotation a = "1">'
    ),
    "attribute newline": GOOD.replace("<annotation>", '<annotation a="1\n2">'),
    "namespace default": GOOD.replace("<annotation>", '<annotation xmlns="urn:x">'),
    "namespace prefixed": GOOD.replace("annotation", "x:annotation").replace(
        "<x:annotation>", '<x:annotation xmlns:x="urn:x">'
    ),
    "namespace unbound": GOOD.replace("<filename>", "<x:filename>").replace(
        "</filename>", "</x:filename>"
    ),
    "xml prefix": GOOD.replace("<annotation>", '<annotation xml:lang="en">'),
    "other root": "<other><object/></other>",
    "other root malformed": "<other><object></other>",
    "root case": GOOD.replace("annotation", "Annotation"),
    "two roots": GOOD + GOOD,
    "text after root": GOOD + "x",
    "text before root": "x" + GOOD,
    "mismatched close": GOOD.replace("</filename>", "</name>"),
    "unclosed": GOOD.replace("</annotation>", ""),
    "truncated": GOOD[:-9],
    "extra close": GOOD + "</annotation>",
    "close with space": GOOD.replace("</filename>", "</filename >"),
    "open with space": GOOD.replace("<filename>", "<filename >"),
    "open space before slash": GOOD.replace("<depth>3</depth>", "<depth />"),
    "empty element nonempty close": GOOD.replace("<depth>3</depth>", "<depth></depth>"),
    "name with digit start": GOOD.replace("<depth>", "<1depth>").replace(
        "</depth>", "</1depth>"
    ),
    "name with dot": GOOD.replace("depth", "de.pth"),
    "name with dash": GOOD.replace("depth", "de-pth"),
    "name non-ascii": GOOD.replace("depth", "dépth"),
    "name underscore": GOOD.replace("depth", "_depth"),
    "no objects": "<annotation><filename>a.jpg</filename></annotation>",
    "object without name": "<annotation><object><bndbox><xmin>1</xmin><ymin>1</ymin><xmax>2</xmax><ymax>2</ymax></bndbox></object></annotation>",
    "object without bndbox": "<annotation><object><name>a</name></object></annotation>",
    "object name blank": voc(name="   "),
    "object name 100": voc(name="a" * 100),
    "object name 101": voc(name="a" * 101),
    "object name 100 astral": voc(name="\U0001f600" * 100),
    "object name 101 astral": voc(name="\U0001f600" * 101),
    "object name padded 100": voc(name="  " + "a" * 100 + "  "),
    "object name inner newline": voc(name="a\nb"),
    "object name inner crlf": voc(name="a\r\nb"),
    "object name nbsp": voc(name=" cat "),
    "object name zero-width": voc(name="​cat"),
    "object name ideographic space": voc(name="　cat　"),
    "object name rtl": voc(name="אב"),
    "object name nul": voc(name="a\x00b"),
    "object name control": voc(name="a\x01b"),
    "object name del": voc(name="a\x7fb"),
    "object name c1": voc(name="a\x85b"),
    "object name noncharacter": voc(name="a￾b"),
    "object name specials": voc(name="a�b"),
    "object name second name": "<annotation><object><name>a</name><name>b</name><bndbox><xmin>1</xmin><ymin>1</ymin><xmax>2</xmax><ymax>2</ymax></bndbox></object></annotation>",
    "object two bndbox": "<annotation><object><name>a</name><bndbox><xmin>x</xmin></bndbox><bndbox><xmin>1</xmin><ymin>1</ymin><xmax>2</xmax><ymax>2</ymax></bndbox></object></annotation>",
    "box padded": voc(
        box="<xmin> 1 </xmin><ymin>\n2\n</ymin><xmax>\t11</xmax><ymax>12 </ymax>"
    ),
    "box decimal": voc(
        box="<xmin>1.5</xmin><ymin>2.25</ymin><xmax>11.75</xmax><ymax>12.5</ymax>"
    ),
    "box exponent": voc(
        box="<xmin>1e0</xmin><ymin>2E0</ymin><xmax>1.1e1</xmax><ymax>1.2e+1</ymax>"
    ),
    "box leading dot": voc(
        box="<xmin>.5</xmin><ymin>.5</ymin><xmax>5.</xmax><ymax>+6</ymax>"
    ),
    "box negative": voc(
        box="<xmin>-5</xmin><ymin>-5</ymin><xmax>5</xmax><ymax>5</ymax>"
    ),
    "box missing field": voc(box="<xmin>1</xmin><ymin>2</ymin><xmax>11</xmax>"),
    "box duplicate field": voc(
        box="<xmin>1</xmin><xmin>9</xmin><ymin>2</ymin><xmax>11</xmax><ymax>12</ymax>"
    ),
    "box reversed": voc(
        box="<xmin>11</xmin><ymin>12</ymin><xmax>1</xmax><ymax>2</ymax>"
    ),
    "box zero width": voc(
        box="<xmin>1</xmin><ymin>2</ymin><xmax>1</xmax><ymax>12</ymax>"
    ),
    "box nan": voc(box="<xmin>nan</xmin><ymin>2</ymin><xmax>11</xmax><ymax>12</ymax>"),
    "box inf": voc(box="<xmin>1</xmin><ymin>2</ymin><xmax>inf</xmax><ymax>12</ymax>"),
    "box overflow": voc(
        box="<xmin>1</xmin><ymin>2</ymin><xmax>1e999</xmax><ymax>12</ymax>"
    ),
    "box underflow": voc(
        box="<xmin>0</xmin><ymin>0</ymin><xmax>1e-999</xmax><ymax>1</ymax>"
    ),
    "box underscore": voc(
        box="<xmin>1_0</xmin><ymin>2</ymin><xmax>11_0</xmax><ymax>12</ymax>"
    ),
    "box unicode digits": voc(
        box="<xmin>١</xmin><ymin>2</ymin><xmax>11</xmax><ymax>12</ymax>"
    ),
    "box fullwidth digits": voc(
        box="<xmin>１</xmin><ymin>2</ymin><xmax>11</xmax><ymax>12</ymax>"
    ),
    "box hex": voc(box="<xmin>0x1</xmin><ymin>2</ymin><xmax>11</xmax><ymax>12</ymax>"),
    "box comma": voc(
        box="<xmin>1,5</xmin><ymin>2</ymin><xmax>11</xmax><ymax>12</ymax>"
    ),
    "box words": voc(
        box="<xmin>abc</xmin><ymin>2</ymin><xmax>11</xmax><ymax>12</ymax>"
    ),
    "box empty": voc(box="<xmin></xmin><ymin>2</ymin><xmax>11</xmax><ymax>12</ymax>"),
    "box huge digits": voc(
        box="<xmin>1</xmin><ymin>2</ymin><xmax>" + "9" * 400 + "</xmax><ymax>12</ymax>"
    ),
    "box many digits": voc(
        box="<xmin>0.1000000000000000055511151231257827021181583404541015625</xmin><ymin>0</ymin><xmax>1</xmax><ymax>1</ymax>"
    ),
    "box nbsp padded": voc(
        box="<xmin> 1 </xmin><ymin>2</ymin><xmax>11</xmax><ymax>12</ymax>"
    ),
    "size twice first empty": "<annotation><size><depth>3</depth></size><size><width>5</width><height>6</height></size></annotation>",
    "size width only": "<annotation><size><width>5</width></size></annotation>",
    "size zero": "<annotation><size><width>0</width><height>0</height></size></annotation>",
    "size negative": "<annotation><size><width>-5</width><height>6</height></size></annotation>",
    "size float": "<annotation><size><width>5.0</width><height>6</height></size></annotation>",
    "size plus": "<annotation><size><width>+5</width><height>6</height></size></annotation>",
    "size padded": "<annotation><size><width> 5 </width><height>\n6\n</height></size></annotation>",
    "size leading zeros": "<annotation><size><width>007</width><height>006</height></size></annotation>",
    "size underscore": "<annotation><size><width>1_0</width><height>6</height></size></annotation>",
    "size unicode digits": "<annotation><size><width>٥</width><height>6</height></size></annotation>",
    "size huge": "<annotation><size><width>"
    + "9" * 30
    + "</width><height>6</height></size></annotation>",
    "size 19 digits": "<annotation><size><width>1234567890123456789</width><height>6</height></size></annotation>",
    "size 5000 digits": "<annotation><size><width>"
    + "9" * 5000
    + "</width><height>6</height></size></annotation>",
    "size second bad": "<annotation><size><width>5</width><height>x</height></size></annotation>",
    "size first bad second unsure": "<annotation><size><width>x</width><height>1_0</height></size></annotation>",
    "size nested wrong": "<annotation><x><size><width>5</width><height>6</height></size></x></annotation>",
    "invalid utf8": b"\xff\xfe<annotation/>",
    "invalid utf8 inside": b"<annotation><filename>\xc3\x28</filename></annotation>",
    "overlong utf8": b"<annotation><filename>\xc0\x80</filename></annotation>",
    "surrogate utf8": b"<annotation><filename>\xed\xa0\x80</filename></annotation>",
    "utf16 bytes": GOOD.encode("utf-16"),
    "nul byte": b"<annotation>\x00</annotation>",
    "form feed": "<annotation>\x0c</annotation>",
    "vertical tab in name": voc(name="a\x0bb"),
    "file separator in name": voc(name="a\x1cb"),
    "attribute value many": "<annotation "
    + " ".join(f'a{i}="{i}"' for i in range(100))
    + ">"
    + "</annotation>",
}


@pytest.mark.parametrize("name", list(EDGE_FILES))
def test_edge_files_read_the_same(name: str) -> None:
    raw = EDGE_FILES[name]
    same_voc(raw.encode() if isinstance(raw, str) else raw)


def test_valid_edge_files_are_handled_natively() -> None:
    for name in (
        "bom", "crlf", "cr only", "tabs", "declaration", "declaration single quotes",
        "declaration latin-1 over utf-8 text", "declaration utf-16 over utf-8 text",
        "comment before", "comment after", "predefined entities", "char refs",
        "attributes", "other root", "object name 100", "object name 100 astral",
        "box padded", "box decimal", "box exponent", "box leading dot", "box negative",
        "size padded", "size leading zeros", "size twice first empty", "filename missing",
        "object name nbsp", "object name ideographic space", "mixed content",
        "text after child", "no objects", "size zero", "size negative", "size float",
        "size width only", "filename twice",
    ):  # fmt: skip
        raw = EDGE_FILES[name]
        assert native_accepts(raw.encode() if isinstance(raw, str) else raw), name


def test_hostile_files_are_declined_and_reported_like_python() -> None:
    for name in ("doctype", "entity declaration", "billion laughs", "external entity",
                 "parameter entity", "undefined entity", "cdata", "unclosed"):  # fmt: skip
        raw = EDGE_FILES[name]
        data = raw.encode() if isinstance(raw, str) else raw
        assert not native_accepts(data), name
    entity = EDGE_FILES["entity declaration"]
    assert isinstance(entity, str)
    _, problems, _ = same_voc(entity.encode())
    assert [m for _, _, m in problems] == [
        "XML entities and external references are not allowed"
    ]


def test_deep_and_wide_documents_are_declined_cheaply() -> None:
    deep = "<a>" * 5000 + "</a>" * 5000
    wide = "<annotation>" + "<x/>" * 600_000 + "</annotation>"
    for doc in (deep, wide):
        started = time.perf_counter()
        assert not native_accepts(doc.encode())
        assert time.perf_counter() - started < 2
    same_voc(deep.encode())


def test_a_large_valid_file_is_still_read_natively() -> None:
    objects = "".join(
        f"<object><name>c{i % 7}</name><bndbox><xmin>{i}</xmin><ymin>1</ymin>"
        f"<xmax>{i + 5}</xmax><ymax>9</ymax></bndbox></object>"
        for i in range(5000)
    )
    data = f"<annotation>{objects}</annotation>".encode()
    assert native_accepts(data)
    summary, problems, _ = same_voc(data)
    assert problems == [] and len(summary[2]) == 5000


# every code point, as the class name's content and as padding around it
BMP = [c for c in range(0x10000) if not 0xD800 <= c <= 0xDFFF]


def test_every_bmp_character_in_a_class_name_reads_the_same() -> None:
    for start in range(0, len(BMP), 1):
        c = chr(BMP[start])
        for template in ("{c}", "x{c}y", "{c}x{c}"):
            data = voc(name=template.format(c=c)).encode()
            python, rust = both(lambda data=data: read_voc(data))
            assert rust == python, repr(c)


def test_every_character_as_padding_around_numbers_reads_the_same() -> None:
    for code in BMP:
        c = chr(code)
        for tag_text in (f"{c}5{c}", f"5{c}", f"{c}5.5"):
            data = voc(
                box=f"<xmin>{tag_text}</xmin><ymin>1</ymin><xmax>9</xmax><ymax>9</ymax>"
            ).encode()
            python, rust = both(lambda data=data: read_voc(data))
            assert rust == python, repr(c)
            sized = f"<annotation><size><width>{tag_text}</width><height>3</height></size></annotation>".encode()
            python, rust = both(lambda data=sized: read_voc(data))
            assert rust == python, repr(c)


def test_astral_and_boundary_characters_read_the_same() -> None:
    for code in (
        0x10000,
        0x1F600,
        0x10FFFD,
        0x10FFFE,
        0x10FFFF,
        0xFFFE,
        0xFFFF,
        0xFEFF,
        0xE000,
        0xFFFD,
    ):
        data = voc(name=f"a{chr(code)}b").encode()
        same_voc(data)


# --- hypothesis: generated documents ---------------------------------------------

NUMBERS = st.one_of(
    st.integers(-1000, 5000).map(str),
    st.floats(allow_nan=False, allow_infinity=False).map(repr),
    st.floats(-1e4, 1e4).map(lambda f: f"{f:.3f}"),
    st.sampled_from(
        [
            "",
            " ",
            "nan",
            "inf",
            "-inf",
            "1e999",
            "-1e999",
            "1_0",
            "٣",
            "0x10",
            "1,5",
            ".5",
            "5.",
            "+3",
            "-0",
            "1e5",
            "1E-2",
            " 12 ",
            "\t7\n",
            "12abc",
            "NaN",
            "Infinity",
            "１２",
            "0012",
            "-.5e+3",
            "9" * 30,
            "0.1",
            "1e-320",
            " 5 ",
            "5​",
            "--5",
            "+-5",
            "e5",
            "5e",
            ".",
        ]
    ),
)
TEXT_BITS = st.text(
    alphabet=st.one_of(
        st.sampled_from(
            list(" \t\n\r&<>\"'/[]!?-=;#xX0123456789abcdef 　\u0085 ​\x7f﻿\U0001f600é")
        ),
        st.characters(codec="utf-8", exclude_categories=("Cs",)),
    ),
    max_size=14,
)
NAMES = st.one_of(
    st.sampled_from(
        [
            "cat",
            "dog",
            "a b",
            " person ",
            "café",
            "x" * 100,
            "x" * 101,
            "&amp;",
            "&lt;&#65;",
        ]
    ),
    TEXT_BITS,
)
TAGS = st.sampled_from(["xmin", "ymin", "xmax", "ymax"])


def xml_char(c: str) -> bool:
    return c in "\t\n\r" or (c >= " " and c not in "\ufffe\uffff")


def escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


@st.composite
def boxes(draw: st.DrawFn, valid: bool) -> str:
    values = draw(st.tuples(NUMBERS, NUMBERS, NUMBERS, NUMBERS))
    if valid:
        x1, y1 = draw(st.integers(0, 500)), draw(st.integers(0, 500))
        values = (
            str(x1),
            str(y1),
            str(x1 + draw(st.integers(1, 500))),
            str(y1 + draw(st.integers(1, 500))),
        )
    fields = [
        f"<{t}>{v}</{t}>"
        for t, v in zip(("xmin", "ymin", "xmax", "ymax"), values, strict=True)
    ]
    if not valid:
        if draw(st.booleans()):
            fields = [f for f in fields if draw(st.integers(0, 9)) != 0]
        if draw(st.booleans()):
            fields = draw(st.permutations(fields))
        if draw(st.integers(0, 9)) == 0:
            fields.append(
                draw(st.sampled_from(["<xmin>9</xmin>", "<x/>", "<!-- c -->", "text"]))
            )
    return "".join(fields)


@st.composite
def documents(draw: st.DrawFn, valid: bool) -> str:
    parts: list[str] = []
    if draw(st.integers(0, 3)) == 0:
        parts.append(
            draw(
                st.sampled_from(
                    [
                        '<?xml version="1.0"?>',
                        '<?xml version="1.0" encoding="UTF-8"?>',
                        "<?xml version='1.0' encoding='latin-1' standalone='no'?>",
                    ]
                    if valid
                    else [
                        '<?xml version="1.0"?>',
                        '<?xml version="1.0" encoding="utf-16"?>',
                        '<?xml version="2.0"?>',
                        "<?xml?>",
                        ' <?xml version="1.0"?>',
                        '<?xml version="1.0" encoding="x y"?>',
                        "<!DOCTYPE annotation>",
                        '<!DOCTYPE a [<!ENTITY e "x">]>',
                        "<?pi?>",
                        "<!-- c -->",
                        "<!-- -- -->",
                    ]
                )
            )
        )
        parts.append(draw(st.sampled_from(["", "\n", " "])))
    root = draw(
        st.sampled_from(
            ["annotation"] * 6 + ([] if valid else ["other", "Annotation", "a:b"])
        )
    )
    attrs = draw(
        st.sampled_from(
            [""] * 4
            + [' verified="yes"', " a='1' b=\"2\""]
            + (
                []
                if valid
                else [' a="1" a="2"', ' xmlns="u"', " a", ' a="<"', ' a="&e;"']
            )
        )
    )
    parts.append(f"<{root}{attrs}>")
    if draw(st.booleans()):
        shown = draw(TEXT_BITS)
        if valid:
            shown = "".join(c for c in shown if xml_char(c))
        parts.append(f"<filename>{escape(shown)}</filename>")
    for _ in range(draw(st.integers(0, 2))):
        if draw(st.booleans()):
            w = str(draw(st.integers(1, 2000))) if valid else draw(NUMBERS)
            h = str(draw(st.integers(1, 2000))) if valid else draw(NUMBERS)
            parts.append(
                f"<size><width>{w}</width><height>{h}</height><depth>3</depth></size>"
            )
        else:
            parts.append("<size><depth>3</depth></size>")
    for _ in range(draw(st.integers(0, 5))):
        name = draw(st.sampled_from(["cat", "dog", "bird"]) if valid else NAMES)
        shown = name if valid else (escape(name) if draw(st.integers(0, 9)) else name)
        body = f"<name>{shown}</name>" if (valid or draw(st.integers(0, 9))) else ""
        bnd = (
            f"<bndbox>{draw(boxes(valid))}</bndbox>"
            if (valid or draw(st.integers(0, 9)))
            else ""
        )
        if not valid and draw(st.booleans()):
            body, bnd = bnd, body
        parts.append(f"<object>{body}{bnd}</object>")
    if not valid and draw(st.integers(0, 6)) == 0:
        parts.append(
            draw(
                st.sampled_from(
                    [
                        "<!-- c -->",
                        "<![CDATA[x]]>",
                        "<?pi x?>",
                        "tail",
                        "&e;",
                        "&#x41;",
                        "<x/>",
                    ]
                )
            )
        )
    parts.append(f"</{root}>" if valid or draw(st.integers(0, 12)) else "")
    if draw(st.integers(0, 8)) == 0:
        parts.append(
            draw(
                st.sampled_from(
                    ["<!-- end -->", "\n", " "]
                    if valid
                    else ["<!-- end -->", "\n", " ", "x", "<a/>"]
                )
            )
        )
    text = "".join(parts)
    if draw(st.integers(0, 4)) == 0:
        text = text.replace(
            "><", draw(st.sampled_from([">\n<", ">\r\n<", ">\t  <", ">\r<"]))
        )
    return text


@st.composite
def mutated(draw: st.DrawFn, text: str) -> bytes:
    data = bytearray(text.encode("utf-8", "surrogatepass"))
    for _ in range(draw(st.integers(0, 3))):
        if not data:
            break
        at = draw(st.integers(0, len(data) - 1))
        match draw(st.integers(0, 5)):
            case 0:
                del data[at : at + draw(st.integers(1, 6))]
            case 1:
                data[at:at] = draw(st.binary(max_size=4))
            case 2:
                data[at] = draw(st.integers(0, 255))
            case 3:
                data[at:] = b""
            case 4:
                data[at:at] = draw(
                    st.sampled_from(
                        [
                            b"<",
                            b">",
                            b"&",
                            b"]]>",
                            b"<!--",
                            b"-->",
                            b"\xef\xbb\xbf",
                            b'"',
                            b"'",
                            b"/",
                        ]
                    )
                )
            case _:
                data[at:at] = data[at : at + draw(st.integers(1, 40))]
    prefix = draw(st.sampled_from([b"", b"", b"", b"\xef\xbb\xbf"]))
    return prefix + bytes(data)


@FUZZ
@given(data=documents(valid=True).map(lambda t: t.encode("utf-8")))
def test_generated_valid_documents_are_native_and_equal(data: bytes) -> None:
    summary, problems, _ = same_voc(data)
    assert problems == []
    assert native_accepts(data), data
    assert summary is not None or b"<annotation" not in data


@FUZZ
@given(data=documents(valid=False).flatmap(mutated))
def test_generated_broken_documents_read_the_same(data: bytes) -> None:
    same_voc(data)


@FUZZ
@given(data=st.binary(max_size=300))
def test_random_bytes_read_the_same(data: bytes) -> None:
    same_voc(data)


@FUZZ
@given(data=documents(valid=False).map(lambda t: t.encode("utf-8")))
def test_native_only_answers_when_python_finds_no_problem(data: bytes) -> None:
    with mode("1"):
        fast = native.voc_read(data)
    if fast is not None:
        _, problems, _ = same_voc(data)
        assert problems == []


# --- the whole parser, pairing and all -----------------------------------------------


def parse_voc_archive(files: dict[str, bytes]) -> tuple[Any, ...]:
    archive = Archive(
        io.BytesIO(zip_bytes(files)),
        Limits(max_entries=10_000, max_unpacked_bytes=10**8),
    )
    problems = importers.Problems()
    parsed = importers.parse("voc", archive, problems)
    return (
        parsed.classes,
        [(i.path, i.split, i.declared_size, i.source, i.boxes) for i in parsed.images],
        [(p.file, p.location, p.message) for p in problems.items],
        problems.total,
    )


def test_whole_archives_parse_the_same() -> None:
    img = b"not decoded"
    cases = {
        "ok": {"a.jpg": img, "a.xml": GOOD.encode()},
        "stale filename": {"b.jpg": img, "a.xml": GOOD.encode()},
        "two annotations one image": {
            "a.jpg": img,
            "a.xml": GOOD.encode(),
            "Annotations/a.xml": GOOD.encode(),
        },
        "split folders": {
            "train/a.jpg": img,
            "val/a.jpg": img,
            "train/a.xml": GOOD.encode(),
            "val/a.xml": GOOD.encode(),
        },
        "bad and good": {
            "a.jpg": img,
            "b.jpg": img,
            "a.xml": b"<annotation",
            "b.xml": GOOD.replace("a.jpg", "b.jpg").encode(),
        },
        "other xml": {"a.jpg": img, "meta.xml": b"<note/>", "a.xml": GOOD.encode()},
        "no image": {"a.xml": GOOD.encode()},
        "entities": {"a.jpg": img, "a.xml": EDGE_FILES["entity declaration"].encode()},  # type: ignore[union-attr]
        "utf8 error": {"a.jpg": img, "a.xml": b"\xff"},
    }
    for files in cases.values():
        same(lambda files=files: parse_voc_archive(files))


# --- exporters -----------------------------------------------------------------------

CLASSES = ["cat", "dog", "bird"]


def image(
    *annotations: Annotation, name: str = "a.png", w: Any = 64, h: Any = 48
) -> AnnotatedImage:
    return AnnotatedImage(name, w, h, list(annotations))


def box_of(x: Any, y: Any, w: Any, h: Any) -> Box:
    return Box(x, y, w, h)


FLOAT_TABLE = [
    0.0, -0.0, 0.5, 1.5, 2.5, 3.5, -0.5, -1.5, -2.5, 0.49999999999999994, 1e-4, 9.999999999999999e-5,
    1.0000000000000002e-4, 1e-5, 5e-324, 2.2250738585072014e-308, 1e16, 9999999999999998.0,
    1e15, 123456789012345.6, 2.0**53, 2.0**53 + 2, 2.0**52 + 0.5, 9e15, 8999999999999999.0,
    9000000000000001.0, 1e22, 1e23, 1.7976931348623157e308, 0.1 + 0.2, 1 / 3, 2 / 3, 100.0, 99.99999999999999,
    1.2345e-7, 123.456, 64.0, 47.999999999999994, 0.000123, 4503599627370495.5, float("nan"), float("inf"),
    float("-inf"), 7, -7, 0, 2**26 - 1, 2**26, -(2**26), 2**53, True, False,
]  # fmt: skip


@pytest.mark.parametrize("value", FLOAT_TABLE, ids=repr)
def test_numbers_print_the_same_in_every_position(value: Any) -> None:
    for coords in (
        (value, 1.0, 5.0, 5.0),
        (1.0, value, 5.0, 5.0),
        (1.0, 1.0, value, 5.0),
        (1.0, 1.0, 5.0, value),
    ):
        try:
            box = box_of(*coords)
        except ValueError:
            continue
        img = image(Annotation("cat", box))
        same(lambda img=img: to_voc_xml(img))
        same(lambda img=img: to_coco([img], CLASSES))
        same(lambda img=img: export.to_yolo_txt(img, CLASSES))


def test_typical_exports_are_handled_natively() -> None:
    img = image(
        Annotation("cat", Box(1.5, 2.25, 10.0, 20.125)),
        Annotation("dog", Box(0.0, 0.0, 64.0, 48.0)),
    )
    with mode("1"):
        assert native.voc_write(img) is not None
        assert native.coco_json([img, img], CLASSES) is not None
    assert same(lambda: to_coco([img], CLASSES)).startswith('{"images": [{"id": 1')


def test_empty_and_odd_inputs_export_the_same() -> None:
    cases: list[Callable[[], Any]] = [
        lambda: to_coco([], []),
        lambda: to_coco([], CLASSES),
        lambda: to_coco([image()], CLASSES),
        lambda: to_voc_xml(image()),
        lambda: to_voc_xml(image(name="")),
        lambda: to_voc_xml(image(name="a<b>&c\"d'e\r\n\t\x00\x7fé\U0001f600.png")),
        lambda: to_coco(
            [image(name='a"b\\c\n\r\t\b\f\x00\x1f\x7fé \U0001f600\ud800.png')], CLASSES
        ),
        lambda: to_voc_xml(image(name="lone\ud800surrogate")),
        lambda: to_voc_xml(
            image(Annotation("a<&>\"'\ud800é", Box(1.0, 1.0, 2.0, 2.0)))
        ),
        lambda: to_coco(
            [image(Annotation("unknown", Box(1.0, 1.0, 2.0, 2.0)))], CLASSES
        ),
        lambda: to_coco(
            [image(Annotation("cat", Box(1.0, 1.0, 2.0, 2.0)))], ["cat", "cat"]
        ),
        lambda: to_coco(
            [image(Annotation("cat", Box(1.0, 1.0, 2.0, 2.0)))], ("cat", "dog")
        ),
        lambda: to_coco(
            [image(Annotation("cat", Box(1.0, 1.0, 2.0, 2.0)))], ["cat", 'dég"\\']
        ),
        lambda: to_voc_xml(
            image(Annotation("cat", Box(1.0, 1.0, 2.0, 2.0)), w=10**30, h=-5)
        ),
        lambda: to_voc_xml(
            image(Annotation("cat", Box(1.0, 1.0, 2.0, 2.0)), w=True, h=0)
        ),
        lambda: to_coco(
            [image(Annotation("cat", Box(1.0, 1.0, 2.0, 2.0)), w=10**30)], CLASSES
        ),
        lambda: export.to_yolo_txt(
            image(Annotation("cat", Box(1.0, 1.0, 2.0, 2.0)), w=0), CLASSES
        ),
        lambda: export.to_yolo_txt(
            image(Annotation("zzz", Box(1.0, 1.0, 2.0, 2.0))), CLASSES
        ),
        lambda: to_voc_xml(
            image(Annotation("cat", Box(np.float64(1.5), 1.0, 2.0, 2.0)))
        ),
        lambda: to_coco(
            [image(Annotation("cat", Box(np.float64(1.5), 1.0, 2.0, 2.0)))], CLASSES
        ),
        lambda: to_coco(
            [image(Annotation("cat", Box(np.float32(1.5), 1.0, 2.0, 2.0)))], CLASSES
        ),
        lambda: to_coco(
            [image(Annotation(np.str_("cat"), Box(1.0, 1.0, 2.0, 2.0)))], CLASSES
        ),
        lambda: to_coco(
            [image(Annotation("cat", Box(1.0, 1.0, 2.0, 2.0)))], np.array(CLASSES)
        ),
        lambda: to_coco((image(Annotation("cat", Box(1.0, 1.0, 2.0, 2.0))),), CLASSES),
        lambda: to_voc_xml(AnnotatedImage("a.png", 64, 48, ())),
        lambda: to_voc_xml(
            AnnotatedImage("a.png", 64, 48, (Annotation("cat", Box(1, 2, 3, 4)),))
        ),
        lambda: to_voc_xml(
            AnnotatedImage("a.png", 64, 48, [Annotation("cat", Box(1, 2, 3, 4))] * 3)
        ),
    ]
    for case in cases:
        same(case)


def test_list_subclasses_and_numpy_scalars_are_left_to_python() -> None:
    class Rows(list[Annotation]):
        pass

    img = AnnotatedImage(
        "a.png", 64, 48, Rows([Annotation("cat", Box(1.0, 1.0, 2.0, 2.0))])
    )
    with mode("1"):
        assert native.voc_write(img) is None
        assert (
            native.coco_json(
                [image(Annotation("cat", Box(np.float64(1.0), 1.0, 2.0, 2.0)))], CLASSES
            )
            is None
        )
    same(lambda: to_voc_xml(img))


def test_version_entries_are_identical_in_every_format() -> None:
    images = [
        export.VersionImage(
            "train", "a.png", "k1", 64, 48, [Annotation("cat", Box(1.5, 2.5, 3.0, 4.0))]
        ),
        export.VersionImage(
            "val", "a.png", "k2", 64, 48, [Annotation("dog", Box(0.1, 0.2, 0.3, 0.4))]
        ),
        export.VersionImage("test", "b<&>.png", "k3", 10, 10, []),
    ]
    for fmt in ("coco", "yolo", "voc"):
        same(
            lambda fmt=fmt: [  # type: ignore[misc]
                (e.path, getattr(e, "text", getattr(e, "storage_key", None)))
                for e in version_entries(fmt, images, CLASSES)  # type: ignore[arg-type]
            ]
        )


# hypothesis: random images


@st.composite
def numbers(draw: st.DrawFn) -> Any:
    return draw(
        st.one_of(
            st.floats(allow_nan=True, allow_infinity=True),
            st.floats(-1000, 1000),
            st.floats(0.001, 5000).map(lambda f: round(f, 3)),
            st.integers(0, 2**64 - 1).map(
                lambda bits: struct.unpack("<d", struct.pack("<Q", bits))[0]
            ),
            st.integers(-(2**27), 2**27),
            st.sampled_from(FLOAT_TABLE),
        )
    )


TEXTS = st.text(
    alphabet=st.one_of(
        st.characters(codec="utf-8"),
        st.characters(min_codepoint=0xD800, max_codepoint=0xDFFF),
        st.sampled_from(list("\"\\/<>&'\n\r\t\b\f\x00\x1f\x7f\x80 é")),
    ),
    max_size=8,
)


@st.composite
def annotated_images(draw: st.DrawFn) -> AnnotatedImage:
    anns = []
    for _ in range(draw(st.integers(0, 4))):
        try:
            box = Box(
                draw(numbers()), draw(numbers()), draw(numbers()), draw(numbers())
            )
        except (ValueError, TypeError):
            continue
        anns.append(
            Annotation(draw(st.one_of(st.sampled_from(CLASSES + ["zzz"]), TEXTS)), box)
        )
    size = st.one_of(st.integers(-5, 5000), st.integers(-(2**70), 2**70), st.booleans())
    return AnnotatedImage(
        draw(st.one_of(st.sampled_from(["a.png", ""]), TEXTS)),
        draw(size),
        draw(size),
        draw(st.sampled_from([anns, tuple(anns)])),
    )


CLASS_LISTS = st.one_of(
    st.just(CLASSES),
    st.lists(st.sampled_from(CLASSES + ["zzz"]), max_size=5),
    st.lists(TEXTS, max_size=4).map(lambda c: [*c, "cat", "dog", "bird"]),
)


@FUZZ
@given(img=annotated_images(), classes=CLASS_LISTS)
def test_random_exports_are_identical(img: AnnotatedImage, classes: list[str]) -> None:
    same(lambda: to_voc_xml(img))
    same(lambda: to_coco([img, img], classes))
    same(lambda: export.to_yolo_txt(img, classes))


@st.composite
def typical_images(draw: st.DrawFn) -> AnnotatedImage:
    anns = [
        Annotation(
            draw(st.sampled_from(CLASSES)),
            Box(
                draw(st.floats(0, 640)), draw(st.floats(0, 480)),
                draw(st.floats(0.01, 300)), draw(st.floats(0.01, 300)),
            ),
        )
        for _ in range(draw(st.integers(0, 8)))
    ]  # fmt: skip
    return AnnotatedImage(draw(st.sampled_from(["a.png", "café 中.jpg", "x&y<z>.png", "q\"b\\.png"])),
                          draw(st.integers(1, 5000)), draw(st.integers(1, 5000)), anns)  # fmt: skip


@FUZZ
@given(img=typical_images())
def test_typical_random_exports_are_native_and_identical(img: AnnotatedImage) -> None:
    same(lambda: to_voc_xml(img))
    same(lambda: to_coco([img], CLASSES))
    with mode("1"):
        assert native.voc_write(img) is not None
        assert native.coco_json([img], CLASSES) is not None


def test_random_doubles_print_like_python() -> None:
    """A million bit patterns through COCO's float printing and VOC's rounding."""
    rng = np.random.default_rng(12345)
    bits = rng.integers(0, 2**64, size=200_000, dtype=np.uint64)
    values = [
        v for v in bits.view(np.float64).tolist() if v == v and abs(v) != float("inf")
    ]
    pools = [
        values,
        [float(f"{v % 1000:.6f}") for v in values[:50_000]],
        [round(v % 700, 2) for v in values[:50_000]],
    ]
    for pool in pools:
        for start in range(0, len(pool), 4):
            chunk = pool[start : start + 4]
            if len(chunk) < 4 or min(chunk[2:]) <= 0:
                continue
            img = image(Annotation("cat", Box(*chunk)))
            python, rust = both(
                lambda img=img: (to_coco([img], CLASSES), to_voc_xml(img))
            )
            assert rust == python, chunk


# --- dispatcher ----------------------------------------------------------------------


def test_modes_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    with mode("0"):
        assert not native.enabled()
        assert native.voc_read(GOOD.encode()) is None
    with mode("auto"):
        assert native.enabled()
    with mode("1"):
        assert native.enabled()
        assert native.voc_read(GOOD.encode()) is not None
    with pytest.raises(ValueError, match="FREEFLOW_NATIVE must be one of"):
        native.configure("yes")
    monkeypatch.setenv("FREEFLOW_NATIVE", " 0 ")
    native.configure()
    assert not native.enabled()
    monkeypatch.setenv("FREEFLOW_NATIVE", "AUTO")
    native.configure()
    assert native.enabled()
    monkeypatch.undo()
    native.configure()


def test_a_missing_module_means_python_and_mode_one_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(native, "_impl", None)
    native.configure("auto")
    assert not native.enabled() and not native.available()
    assert native.voc_read(b"x") is None
    assert native.voc_write(None) is None
    assert native.coco_json([], []) is None
    with pytest.raises(RuntimeError, match="not installed"):
        native.configure("1")
    monkeypatch.undo()
    native.configure()


def test_native_is_required_when_the_environment_says_so() -> None:
    if os.environ.get("FREEFLOW_NATIVE") == "1":
        assert native.available() and native.enabled()


def test_non_bytes_input_is_a_type_error_not_a_crash() -> None:
    import freeflow_native

    with pytest.raises(TypeError):
        freeflow_native.voc_read("not bytes")  # type: ignore[arg-type]
    assert freeflow_native.voc_write(object()) is None
    assert freeflow_native.coco_json(object(), []) is None
    assert freeflow_native.coco_json([], object()) is None


def test_importing_without_the_module_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib
    import sys

    monkeypatch.setitem(sys.modules, "freeflow_native", None)  # makes the import fail
    try:
        monkeypatch.setenv("FREEFLOW_NATIVE", "auto")
        reloaded = importlib.reload(native)
        assert not reloaded.available() and not reloaded.enabled()
        monkeypatch.setenv(
            "FREEFLOW_NATIVE", "1"
        )  # required but absent: refuse to start
        with pytest.raises(RuntimeError, match="not installed"):
            importlib.reload(native)
    finally:
        monkeypatch.undo()
        importlib.reload(native)
    assert native.available()


def test_sequences_other_than_list_and_tuple_are_declined() -> None:
    gen = (a for a in [Annotation("cat", Box(1.0, 1.0, 2.0, 2.0))])
    img = AnnotatedImage("a.png", 64, 48, gen)  # type: ignore[arg-type]
    with mode("1"):
        assert native.voc_write(img) is None
    seq: Sequence[Annotation] = [Annotation("cat", Box(1.0, 1.0, 2.0, 2.0))]
    assert (
        json.loads(to_coco([image(*seq)], CLASSES))["annotations"][0]["category_id"]
        == 1
    )
