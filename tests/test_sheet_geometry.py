"""Printed answer sheets must never have overlapping text or text running over box outlines."""
from __future__ import annotations

import pytest

from omr_exam.sheets import generate_sheet_pdf
from omr_exam.templates import TEMPLATES, build_from_template

fitz = pytest.importorskip("fitz")


def _edges(page):
    edges = []
    for drawing in page.get_drawings():
        if drawing.get("color") is None:          # fill-only shapes (row stripes, corner marks) have no outline
            continue
        for item in drawing["items"]:
            if item[0] == "re":
                r = item[1]
                edges += [fitz.Rect(r.x0, r.y0, r.x1, r.y0), fitz.Rect(r.x0, r.y1, r.x1, r.y1),
                          fitz.Rect(r.x0, r.y0, r.x0, r.y1), fitz.Rect(r.x1, r.y0, r.x1, r.y1)]
            elif item[0] == "l":
                a, b = item[1], item[2]
                edges.append(fitz.Rect(min(a.x, b.x), min(a.y, b.y), max(a.x, b.x), max(a.y, b.y)))
    return edges


def _problems(path):
    out = []
    doc = fitz.open(str(path))
    for page in doc:
        words = [(fitz.Rect(w[:4]), w[4]) for w in page.get_text("words")]
        edges = _edges(page)
        for i, (a, ta) in enumerate(words):
            core = fitz.Rect(a.x0 + 0.3, a.y0 + 1.0, a.x1 - 0.3, a.y1 - 1.0)   # ignore font side-bearings
            for b, tb in words[i + 1:]:
                if core.intersects(fitz.Rect(b.x0 + 0.3, b.y0 + 1.0, b.x1 - 0.3, b.y1 - 1.0)):
                    out.append(f"text overlap: {ta!r} / {tb!r}")
            for e in edges:
                if abs(e.width) < 0.01 or abs(e.height) < 0.01:
                    e = fitz.Rect(e.x0 - 0.05, e.y0 - 0.05, e.x1 + 0.05, e.y1 + 0.05)
                if core.intersects(e):
                    out.append(f"text crosses an outline: {ta!r} at {tuple(round(v) for v in a)}")
                    break
            if a.x0 < 0 or a.y0 < 0 or a.x1 > page.rect.x1 or a.y1 > page.rect.y1:
                out.append(f"text off page: {ta!r}")
    return out


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda t: t.name)
def test_every_template_prints_without_overlaps(template, tmp_path):
    subjects = ["Physics", "Chemistry"] if template.question_count >= 25 else ["Science"]
    config = build_from_template(template, title="Sreedhar Testign New", class_name="Mitakshra",
                                 subjects=subjects, fields=["name", "class"])
    assert _problems(generate_sheet_pdf(config, tmp_path / "a.pdf")) == []


def test_long_text_logo_and_field_variants_do_not_overlap(tmp_path):
    import cv2
    import numpy as np

    logo = tmp_path / "logo.png"
    cv2.imwrite(str(logo), np.full((90, 200, 3), 120, np.uint8))
    long_title = "An extremely long mock examination title with many words " * 2
    for fields in ([], ["name"], ["class"], ["name", "class"]):
        for use_logo in (False, True):
            config = build_from_template(TEMPLATES[1], title=long_title, class_name="Class 10 Section A",
                                         subjects=["Economy", "Polity", "Science & Technology"], fields=fields)
            path = generate_sheet_pdf(config, tmp_path / "b.pdf", institute="A Very Long Institute Name Pvt Ltd",
                                      logo=logo if use_logo else None)
            assert _problems(path) == [], (fields, use_logo)


def test_qualifyias_format_header_footer_and_fields(tmp_path):
    config = build_from_template(TEMPLATES[7], title="FLT 1", class_name="UPSC", subjects=["GS"], test_code="1001")
    path = generate_sheet_pdf(config, tmp_path / "q.pdf")
    doc = fitz.open(str(path))
    text = doc[0].get_text()
    for expected in ("Gandhi Nagar", "Hyderabad, Telangana 500080", "QUALIFY IAS", "STUDENT NAME",
                     "TEST CODE", "SET CODE", "ROLL NUMBER", "SIGNATURE OF INVIGILATOR"):
        assert expected in text
    assert "CLASS" not in text
    assert "FLT 1" not in text
    assert "FLT 1" not in (doc.metadata.get("title") or "")
    page = doc[0]
    assert page.rect.width == pytest.approx(595.28, abs=0.5) and page.rect.height == pytest.approx(841.89, abs=0.5)
    layout = __import__("omr_exam.layout", fromlist=["x"]).create_layout(config)
    assert len([b for b in layout.bubbles if b.group == "subject"]) == 0
    tc_bubbles = [b for b in layout.bubbles if b.group == "test_code"]
    assert len(tc_bubbles) == 40
    assert {b.index for b in tc_bubbles} == {"0", "1", "2", "3"}
    assert {b.value for b in tc_bubbles} == {str(d) for d in range(10)}


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda t: str(getattr(t, "key", t))[:20])
def test_test_code_box_is_printed_only_when_the_test_has_a_code(tmp_path, template):
    from omr_exam.layout import create_layout

    def make(**extra):
        return build_from_template(template, title="T", class_name="C", subjects=["GS"], fields=["name"], **extra)

    without, with_code = make(), make(test_code="1001")
    path = generate_sheet_pdf(without, tmp_path / "without.pdf")
    with fitz.open(str(path)) as doc:
        assert all("TEST CODE" not in page.get_text() for page in doc)
    assert _problems(path) == []
    path = generate_sheet_pdf(with_code, tmp_path / "with.pdf")
    with fitz.open(str(path)) as doc:
        assert "TEST CODE" in doc[0].get_text()
    assert _problems(path) == []
    # Everything else stays put, so already printed sheets still read after a code is added or removed.
    a, b = create_layout(without), create_layout(with_code)
    assert not any(x.group == "test_code" for x in a.bubbles)
    assert list(a.bubbles) == [x for x in b.bubbles if x.group != "test_code"]
    assert a.name_box == b.name_box
