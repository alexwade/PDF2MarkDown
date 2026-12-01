"""Intermediate document model shared by the TEI parser, MyST writer and fidelity report."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Union


@dataclass
class Box:
    page: int  # 1-based
    x: float
    y: float  # PDF points, origin top-left (GROBID convention)
    w: float
    h: float

    @property
    def x1(self) -> float:
        return self.x + self.w

    @property
    def y1(self) -> float:
        return self.y + self.h


def parse_coords(s: str | None) -> list[Box]:
    boxes: list[Box] = []
    for part in (s or "").split(";"):
        bits = part.strip().split(",")
        if len(bits) != 5:
            continue
        try:
            p, x, y, w, h = int(bits[0]), *map(float, bits[1:])
        except ValueError:
            continue
        boxes.append(Box(p, x, y, w, h))
    return boxes


def union_on_main_page(boxes: list[Box]) -> Box | None:
    """Union of boxes on the page that holds most of the area."""
    if not boxes:
        return None
    area: dict[int, float] = {}
    for b in boxes:
        area[b.page] = area.get(b.page, 0) + b.w * b.h
    page = max(area, key=area.get)
    bs = [b for b in boxes if b.page == page]
    x0, y0 = min(b.x for b in bs), min(b.y for b in bs)
    x1, y1 = max(b.x1 for b in bs), max(b.y1 for b in bs)
    return Box(page, x0, y0, x1 - x0, y1 - y0)


# ---- inline content -------------------------------------------------------

@dataclass
class Text:
    text: str


@dataclass
class Cite:
    targets: list[str]  # TEI ids of biblStruct (b0, b1…); empty = unresolved
    text: str


@dataclass
class XRef:
    kind: str  # figure | table | formula | section
    target: str | None  # TEI xml:id, None = unresolved
    text: str


@dataclass
class FootRef:
    target: str | None
    text: str


@dataclass
class Link:
    href: str
    text: str


@dataclass
class Styled:
    style: str  # italic | bold | sup | sub
    children: list["Inline"]


@dataclass
class InlineMath:
    text: str


Inline = Union[Text, Cite, XRef, FootRef, Link, Styled, InlineMath]


# ---- blocks ---------------------------------------------------------------

@dataclass
class Heading:
    level: int  # 2 = top-level section in the article body
    text: str
    number: str | None = None
    tei_id: str | None = None


@dataclass
class Paragraph:
    inlines: list[Inline]


@dataclass
class FormulaBlock:
    id: str


@dataclass
class FigureBlock:
    id: str  # figure or table id


@dataclass
class ListBlock:
    items: list[list[Inline]]


Block = Union[Heading, Paragraph, FormulaBlock, FigureBlock, ListBlock]


# ---- objects ----------------------------------------------------------------

@dataclass
class Affiliation:
    id: str
    department: str | None = None
    institution: str | None = None
    laboratory: str | None = None
    city: str | None = None
    region: str | None = None
    country: str | None = None
    raw: str | None = None

    def display(self) -> str:
        parts = [self.laboratory, self.department, self.institution, self.city, self.country]
        s = ", ".join(p for p in parts if p)
        return s or (self.raw or "")


@dataclass
class Author:
    name: str
    given: str | None = None
    surname: str | None = None
    orcid: str | None = None
    email: str | None = None
    corresponding: bool = False
    affiliations: list[str] = field(default_factory=list)


@dataclass
class Figure:
    id: str
    kind: str  # figure | table
    label: str | None  # "1", "2a", "I"…
    head: str | None  # "Figure 1" / "Table 2" text GROBID found
    caption: list[Inline]
    boxes: list[Box]
    graphic_boxes: list[Box]
    rows: list[list[str]] | None = None  # tables only
    image_path: str | None = None  # relative to output dir, set by writer
    rendered_as: str | None = None  # image | list-table | missing


@dataclass
class Formula:
    id: str
    text: str
    label: str | None
    boxes: list[Box]
    image_path: str | None = None
    rendered_as: str | None = None  # image | latex


@dataclass
class Footnote:
    id: str
    n: str | None
    inlines: list[Inline]


@dataclass
class BibEntry:
    id: str  # TEI xml:id (b0…)
    key: str = ""  # BibTeX key assigned by the writer
    entry_type: str = "misc"
    title: str | None = None
    authors: list[str] = field(default_factory=list)  # "Surname, Given"
    journal: str | None = None
    booktitle: str | None = None
    year: str | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    publisher: str | None = None
    doi: str | None = None
    arxiv: str | None = None
    pmid: str | None = None
    url: str | None = None
    raw: str | None = None


@dataclass
class Document:
    title: str | None = None
    subtitle: str | None = None
    authors: list[Author] = field(default_factory=list)
    affiliations: list[Affiliation] = field(default_factory=list)
    abstract: list[Paragraph] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    doi: str | None = None
    date: str | None = None
    license_text: str | None = None
    license_url: str | None = None
    body: list[Block] = field(default_factory=list)
    back: list[Block] = field(default_factory=list)
    figures: dict[str, Figure] = field(default_factory=dict)
    formulas: dict[str, Formula] = field(default_factory=dict)
    footnotes: dict[str, Footnote] = field(default_factory=dict)
    bibliography: list[BibEntry] = field(default_factory=list)
    grobid_version: str | None = None
