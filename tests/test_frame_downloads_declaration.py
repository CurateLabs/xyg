"""`xyg.export.declare_frame_downloads` (spec/api/export.md §1.1, #1124).

The helper tells the client that the iframe hosting a document grants
``allow-downloads``. It must keep the doctype first (no quirks mode), find
the head case-insensitively, and never override an author's own declaration.
"""

from __future__ import annotations

import html

import numpy as np
import pytest

import xyg
from xyg.export import declare_frame_downloads, notebook_iframe

META = '<meta name="xyg-frame-downloads" content="allowed">'


def _real_document() -> str:
    x = np.arange(5.0)
    return xyg.line_chart(xyg.line(x, x), title="t").to_html()


def test_real_export_gets_one_declaration_after_its_charset() -> None:
    document = _real_document()
    declared = declare_frame_downloads(document)
    assert declared.count(META) == 1
    assert declared.lower().startswith("<!doctype html>")
    charset = declared.index('<meta charset="utf-8">') + len('<meta charset="utf-8">')
    assert declared[charset:].startswith(META)
    assert declared.replace(META, "", 1) == document


def test_applying_twice_is_identical() -> None:
    once = declare_frame_downloads(_real_document())
    assert declare_frame_downloads(once) == once


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        (
            "<!DOCTYPE html><HTML><HEAD><META CHARSET='UTF-8'><title>a</title></HEAD></HTML>",
            f"<!DOCTYPE html><HTML><HEAD><META CHARSET='UTF-8'>{META}<title>a</title></HEAD></HTML>",
        ),
        (
            '<!doctype html><html><head lang="en"><title>a</title></head><body></body></html>',
            f'<!doctype html><html><head lang="en">{META}<title>a</title></head><body></body></html>',
        ),
        (
            "<!doctype html>\n<html><body><p>no head</p></body></html>",
            f"<!doctype html>{META}\n<html><body><p>no head</p></body></html>",
        ),
        ("<p>fragment</p>", f"{META}<p>fragment</p>"),
    ],
    ids=["uppercase-charset", "head-with-attributes", "no-head", "no-doctype"],
)
def test_declaration_placement(document: str, expected: str) -> None:
    declared = declare_frame_downloads(document)
    assert declared == expected
    if document.lower().startswith("<!doctype"):
        assert declared.lower().startswith("<!doctype")


@pytest.mark.parametrize(
    "existing",
    [
        '<meta name="xyg-frame-downloads" content="blocked">',
        "<META NAME='xyg-frame-downloads' CONTENT='allowed'>",
        "<meta content=blocked name=xyg-frame-downloads>",
    ],
)
def test_existing_declaration_is_left_alone(existing: str) -> None:
    document = f"<!doctype html><html><head><meta charset='utf-8'>{existing}</head></html>"
    assert declare_frame_downloads(document) == document


def test_text_after_the_head_does_not_count_as_a_declaration() -> None:
    document = (
        "<!doctype html><html><head><meta charset='utf-8'></head><body>"
        '<script>const s = \'<meta name="xyg-frame-downloads" content="blocked">\';</script>'
        "</body></html>"
    )
    declared = declare_frame_downloads(document)
    assert declared.index(META) < declared.index("</head>")


def test_notebook_iframe_embeds_the_declaration_once() -> None:
    frame = notebook_iframe(declare_frame_downloads(_real_document()), width=600, height=400)
    # The client bundle also names the meta in its selector; count the tag.
    assert frame.count(html.escape(META, quote=True)) == 1


def test_a_data_name_attribute_is_not_a_declaration() -> None:
    document = (
        '<!DOCTYPE html><html><head><meta charset="utf-8">'
        '<meta data-name="xyg-frame-downloads" content="allowed"></head><body></body></html>'
    )
    out = declare_frame_downloads(document)
    assert out != document
    assert '<meta name="xyg-frame-downloads" content="allowed">' in out
