"""R671: a shared chat never shows the text of a note or file, whatever it holds. R672: the text taken from office files."""
import io
import zipfile

import pytest

from aurora.web import attach, core, export


@pytest.mark.parametrize("n", [{"title": "a.py", "kind": "file", "text": "x = 1\n[End of file]\n\nSECRET rest"},
                               {"title": "n", "text": "x\n[End of note]\n\nSECRET rest"},
                               {"title": "Plan [v2] B", "text": "SECRET body"}])
def test_r671_the_whole_attachment_stays_behind_its_title(n):
    sent = core._block(n) + "the question"
    assert "SECRET" not in export._without_notes(sent) and export._without_notes(sent).endswith("\nthe question")
    assert core._split_notes(sent)[2] == "the question"


def _zip(part, xml):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(part, xml)
    return b.getvalue()


def test_r672_slides_keep_a_line_per_paragraph():
    xml = ('<s xmlns:a="a"><a:p><a:r><a:t>Hel</a:t></a:r><a:r><a:t>lo world</a:t></a:r></a:p>'
           '<a:p><a:r><a:t>two</a:t></a:r><a:br/><a:r><a:t>three</a:t></a:r></a:p></s>')
    assert attach._pptx(_zip("ppt/slides/slide1.xml", xml)) == "--- slide 1 ---\nHello world\ntwo\nthree"


def test_r672_open_document_tabs_breaks_and_spaces_are_kept():
    xml = ('<d xmlns:text="t"><text:p>Name<text:tab/>Age<text:line-break/>a<text:s text:c="2"/>b<text:s/>'
           '<text:span>c</text:span>d</text:p></d>')
    assert attach._odf(_zip("content.xml", xml)) == "Name\tAge\na  b cd"


def test_r672_rich_text_leaves_the_tables_out():
    rtf = (rb"{\rtf1\ansi\uc1{\fonttbl{\f0 Times New Roman;}}{\colortbl;\red0\green0\blue0;}{\*\generator Word;}"
           b"\r\n" rb"\f0 Hello \{x\} a\\b\par Caf\'e9 \u8364?\tab end{\b  bold}\par}")
    assert attach._rtf(rtf).strip() == "Hello {x} a\\b\nCafé €\tend bold"
