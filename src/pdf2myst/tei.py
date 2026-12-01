"""Parse GROBID TEI XML into the pdf2myst document model."""

from __future__ import annotations

import re

from lxml import etree

from .model import (
    Affiliation, Author, BibEntry, Cite, Document, Figure, FigureBlock, FootRef,
    Footnote, Formula, FormulaBlock, Heading, Inline, InlineMath, Link, ListBlock,
    Paragraph, Styled, Text, XRef, parse_coords,
)

NS = {"t": "http://www.tei-c.org/ns/1.0"}
XML_ID = "{http://www.w3.org/XML/1998/namespace}id"
T = "{http://www.tei-c.org/ns/1.0}"

_ws = re.compile(r"\s+")


def norm(s: str | None) -> str:
    return _ws.sub(" ", s or "").strip()


def text_of(el) -> str:
    return norm("".join(el.itertext())) if el is not None else ""


def local(el) -> str:
    return etree.QName(el).localname if isinstance(el.tag, str) else ""


def first(el, path: str):
    r = el.xpath(path, namespaces=NS)
    return r[0] if r else None


# ---------------------------------------------------------------- inlines

def _inline_children(el) -> list[Inline]:
    out: list[Inline] = []
    if el.text:
        out.append(Text(el.text))
    for child in el:
        out.extend(_inline(child))
        if child.tail:
            out.append(Text(child.tail))
    return out


def _inline(el) -> list[Inline]:
    name = local(el)
    if name == "ref":
        rtype = el.get("type")
        target = (el.get("target") or "").strip()
        targets = [t.lstrip("#") for t in target.split() if t]
        txt = text_of(el)
        if rtype == "bibr":
            return [Cite(targets, txt)]
        if rtype in ("figure", "table", "formula", "section"):
            return [XRef(rtype, targets[0] if targets else None, txt)]
        if rtype == "foot":
            return [FootRef(targets[0] if targets else None, txt)]
        if rtype == "url" or target.startswith("http"):
            return [Link(target, txt)]
        return [Text(txt)]
    if name == "hi":
        rend = (el.get("rend") or "").lower()
        style = {"italic": "italic", "bold": "bold", "superscript": "sup", "subscript": "sub",
                 "sup": "sup", "sub": "sub"}.get(rend)
        kids = _inline_children(el)
        return [Styled(style, kids)] if style else kids
    if name == "formula":  # inline formula inside a paragraph
        return [InlineMath(text_of(el))]
    if name == "lb":
        return [Text(" ")]
    if name in ("label",):
        return []
    # unknown element: keep its text content
    return _inline_children(el)


def _clean_inlines(items: list[Inline]) -> list[Inline]:
    """Collapse whitespace, merge adjacent text, and group citation runs."""
    merged: list[Inline] = []
    for it in items:
        if isinstance(it, Text):
            if merged and isinstance(merged[-1], Text):
                merged[-1] = Text(merged[-1].text + it.text)
            else:
                merged.append(Text(it.text))
        else:
            merged.append(it)
    for i, it in enumerate(merged):
        if isinstance(it, Text):
            it.text = _ws.sub(" ", it.text)
    # group "Cite , Cite ; Cite" runs into one Cite
    out: list[Inline] = []
    i = 0
    while i < len(merged):
        it = merged[i]
        if isinstance(it, Cite) and it.targets:
            group = Cite(list(it.targets), it.text)
            j = i + 1
            while (j + 1 < len(merged) and isinstance(merged[j], Text)
                   and re.fullmatch(r"\s*[,;–-]?\s*", merged[j].text)
                   and isinstance(merged[j + 1], Cite) and merged[j + 1].targets):
                group.targets += merged[j + 1].targets
                group.text += merged[j].text + merged[j + 1].text
                j += 2
            out.append(group)
            i = j
        else:
            out.append(it)
            i += 1
    # strip brackets that wrapped a citation group: "[" Cite "]"
    for k, it in enumerate(out):
        if not (isinstance(it, Cite) and it.targets):
            continue
        prev = out[k - 1] if k > 0 else None
        nxt = out[k + 1] if k + 1 < len(out) else None
        if (isinstance(prev, Text) and isinstance(nxt, Text)
                and re.search(r"[\[(]\s*$", prev.text) and re.match(r"\s*[\])]", nxt.text)):
            prev.text = re.sub(r"\s*[\[(]\s*$", " ", prev.text)
            nxt.text = re.sub(r"^\s*[\])]", "", nxt.text)
    return [it for it in out if not (isinstance(it, Text) and it.text == "")]


def inlines(el) -> list[Inline]:
    items = _clean_inlines(_inline_children(el))
    if items and isinstance(items[0], Text):
        items[0].text = items[0].text.lstrip()
    if items and isinstance(items[-1], Text):
        items[-1].text = items[-1].text.rstrip()
    return items


# ---------------------------------------------------------------- header

def _parse_affiliation(el) -> Affiliation:
    aff = Affiliation(id=el.get("key") or f"aff{id(el)}")
    for org in el.xpath("t:orgName", namespaces=NS):
        kind = org.get("type")
        val = text_of(org)
        if kind == "department" and not aff.department:
            aff.department = val
        elif kind == "institution" and not aff.institution:
            aff.institution = val
        elif kind == "laboratory" and not aff.laboratory:
            aff.laboratory = val
    addr = first(el, "t:address")
    if addr is not None:
        aff.city = text_of(first(addr, "t:settlement")) or None
        aff.region = text_of(first(addr, "t:region")) or None
        aff.country = text_of(first(addr, "t:country")) or None
    raw = first(el, "t:note[@type='raw_affiliation']")
    if raw is not None:
        aff.raw = re.sub(r"^\s*\S{0,3}\s+", "", text_of(raw)) if text_of(raw)[:1].isdigit() else text_of(raw)
    return aff


def _person_name(pers) -> tuple[str, str | None, str | None]:
    given = " ".join(text_of(f) for f in pers.xpath("t:forename", namespaces=NS)) or None
    surname = text_of(first(pers, "t:surname")) or None
    name = " ".join(p for p in (given, surname) if p) or text_of(pers)
    return name, given, surname


def _parse_header(root, doc: Document) -> None:
    hdr = first(root, "t:teiHeader")
    doc.title = text_of(first(hdr, ".//t:titleStmt/t:title[@type='main']")) or \
        text_of(first(hdr, ".//t:titleStmt/t:title")) or None
    src = first(hdr, ".//t:sourceDesc/t:biblStruct")
    affs: dict[str, Affiliation] = {}
    if src is not None:
        for a in src.xpath("t:analytic/t:author", namespaces=NS):
            pers = first(a, "t:persName")
            if pers is None:
                continue
            name, given, surname = _person_name(pers)
            au = Author(name=name, given=given, surname=surname)
            au.email = text_of(first(a, "t:email")) or None
            orcid = text_of(first(a, "t:idno[@type='ORCID']"))
            if orcid:
                m = re.search(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", orcid)
                au.orcid = m.group(0) if m else None
            au.corresponding = "corresp" in (a.get("role") or "")
            for af in a.xpath("t:affiliation", namespaces=NS):
                aff = _parse_affiliation(af)
                if aff.id not in affs:
                    affs[aff.id] = aff
                au.affiliations.append(aff.id)
            doc.authors.append(au)
        doi = first(src, ".//t:idno[@type='DOI']")
        doc.doi = text_of(doi) or None
        date = first(src, ".//t:imprint/t:date[@when]")
        if date is not None:
            doc.date = date.get("when")
    if not doc.date:
        d = first(hdr, ".//t:publicationStmt/t:date[@when]")
        doc.date = d.get("when") if d is not None else None
    # renumber affiliation ids into stable, readable ones
    remap = {old: f"aff{i + 1}" for i, old in enumerate(affs)}
    for old, aff in affs.items():
        aff.id = remap[old]
        doc.affiliations.append(aff)
    for au in doc.authors:
        au.affiliations = list(dict.fromkeys(remap[a] for a in au.affiliations))
    lic = first(hdr, ".//t:publicationStmt/t:availability/t:licence")
    if lic is not None:
        doc.license_text = text_of(lic) or None
        doc.license_url = lic.get("target")
    avail = first(hdr, ".//t:publicationStmt/t:availability")
    if avail is not None and not doc.license_text:
        doc.license_text = text_of(avail) or None
    for p in hdr.xpath(".//t:profileDesc/t:abstract//t:p", namespaces=NS):
        il = inlines(p)
        if il:
            doc.abstract.append(Paragraph(il))
    doc.keywords = [text_of(t) for t in hdr.xpath(".//t:profileDesc/t:textClass/t:keywords/t:term",
                                                     namespaces=NS) if text_of(t)]
    if not doc.keywords:
        kw = text_of(first(hdr, ".//t:profileDesc/t:textClass/t:keywords"))
        if kw:
            doc.keywords = [k.strip() for k in re.split(r"[;,·•]", kw) if k.strip()]


# ---------------------------------------------------------------- body

def _heading_level(n: str | None) -> int:
    if not n:
        return 2
    depth = len([p for p in n.strip(".").split(".") if p])
    return min(2 + max(depth - 1, 0), 6)


BACK_DEFAULT_HEADS = {
    "acknowledgement": "Acknowledgements",
    "funding": "Funding",
    "availability": "Data availability",
    "annex": "Appendix",
    "author-contribution": "Author contributions",
    "contribution": "Author contributions",
    "conflict": "Competing interests",
}


def _walk_div(div, blocks: list, doc: Document, default_head: str | None = None) -> None:
    head = first(div, "t:head")
    if head is not None and text_of(head):
        n = head.get("n")
        blocks.append(Heading(_heading_level(n), text_of(head), n, div.get(XML_ID)))
    elif default_head:
        blocks.append(Heading(2, default_head))
    for child in div:
        name = local(child)
        if name == "p":
            il = inlines(child)
            if il:
                blocks.append(Paragraph(il))
        elif name == "formula":
            f = _parse_formula(child, len(doc.formulas))
            doc.formulas[f.id] = f
            blocks.append(FormulaBlock(f.id))
        elif name == "list":
            items = [inlines(i) for i in child.xpath("t:item", namespaces=NS)]
            items = [i for i in items if i]
            if items:
                blocks.append(ListBlock(items))
        elif name == "figure":
            fig = _parse_figure(child, len(doc.figures))
            doc.figures[fig.id] = fig
            blocks.append(FigureBlock(fig.id))
        elif name == "div":
            _walk_div(child, blocks, doc)
        elif name == "note" and child.get("place") == "foot":
            _add_footnote(child, doc)


def _parse_formula(el, idx: int) -> Formula:
    label_el = first(el, "t:label")
    label = text_of(label_el).strip("() ") if label_el is not None else None
    txt = norm("".join(t for t in [el.text or ""] + [
        (c.text or "") + (c.tail or "") if local(c) != "label" else (c.tail or "") for c in el
    ]))
    fid = el.get(XML_ID) or f"formula_x{idx}"
    return Formula(fid, txt, label or None, parse_coords(el.get("coords")))


def _parse_figure(el, idx: int) -> Figure:
    kind = "table" if el.get("type") == "table" else "figure"
    fid = el.get(XML_ID) or f"{kind}_x{idx}"
    label = text_of(first(el, "t:label")) or None
    head = text_of(first(el, "t:head")) or None
    desc = first(el, "t:figDesc")
    caption = inlines(desc) if desc is not None else []
    graphic_boxes = []
    for g in el.xpath("t:graphic", namespaces=NS):
        graphic_boxes += parse_coords(g.get("coords"))
    rows = None
    tbl = first(el, "t:table")
    if tbl is not None:
        rows = [[text_of(c) for c in r.xpath("t:cell", namespaces=NS)]
                for r in tbl.xpath("t:row", namespaces=NS)]
        rows = [r for r in rows if any(r)]
    return Figure(fid, kind, label, head, caption, parse_coords(el.get("coords")),
                  graphic_boxes, rows)


def _add_footnote(el, doc: Document) -> None:
    fid = el.get(XML_ID) or f"foot_x{len(doc.footnotes)}"
    doc.footnotes[fid] = Footnote(fid, el.get("n"), inlines(el))


# ---------------------------------------------------------------- bibliography

def _bib(el, idx: int) -> BibEntry:
    b = BibEntry(id=el.get(XML_ID) or f"b{idx}")
    analytic = first(el, "t:analytic")
    monogr = first(el, "t:monogr")
    a_title = text_of(first(analytic, "t:title")) if analytic is not None else ""
    m_title_el = first(monogr, "t:title") if monogr is not None else None
    m_title = text_of(m_title_el)
    m_level = m_title_el.get("level") if m_title_el is not None else None
    authors_src = analytic if analytic is not None and analytic.xpath("t:author", namespaces=NS) else monogr
    if authors_src is not None:
        for a in authors_src.xpath("t:author/t:persName", namespaces=NS):
            _, given, surname = _person_name(a)
            if surname:
                b.authors.append(f"{surname}, {given}" if given else surname)
    if a_title:
        b.title = a_title
        if m_level == "j":
            b.entry_type, b.journal = "article", m_title or None
        elif m_level == "m":
            b.entry_type, b.booktitle = "inproceedings", m_title or None
        else:
            b.entry_type, b.journal = "article", m_title or None
    else:
        b.title = m_title or None
        b.entry_type = "book" if m_level == "m" else "misc"
    if monogr is not None:
        imp = first(monogr, "t:imprint")
        if imp is not None:
            d = first(imp, "t:date")
            if d is not None:
                m = re.search(r"\d{4}", d.get("when") or text_of(d))
                b.year = m.group(0) if m else None
            for sc in imp.xpath("t:biblScope", namespaces=NS):
                unit = sc.get("unit")
                if unit == "volume":
                    b.volume = text_of(sc) or None
                elif unit == "issue":
                    b.issue = text_of(sc) or None
                elif unit == "page":
                    fr, to = sc.get("from"), sc.get("to")
                    b.pages = f"{fr}--{to}" if fr and to else (fr or text_of(sc) or None)
            b.publisher = text_of(first(imp, "t:publisher")) or None
    for idno in el.xpath(".//t:idno", namespaces=NS):
        typ, val = (idno.get("type") or "").upper(), text_of(idno)
        if typ == "DOI" and not b.doi:
            b.doi = val
        elif typ == "ARXIV" and not b.arxiv:
            b.arxiv = re.sub(r"^arXiv:\s*", "", val, flags=re.I)
        elif typ == "PMID" and not b.pmid:
            b.pmid = val
    ptr = first(el, ".//t:ptr[@target]")
    if ptr is not None:
        b.url = ptr.get("target")
    raw = first(el, "t:note[@type='raw_reference']")
    b.raw = text_of(raw) or None
    if b.arxiv and b.entry_type == "misc":
        b.entry_type = "article"
        b.journal = b.journal or f"arXiv preprint arXiv:{b.arxiv}"
    return b


# ---------------------------------------------------------------- entry point

def parse_tei(xml: str | bytes) -> Document:
    if isinstance(xml, str):
        xml = xml.encode("utf-8")
    root = etree.fromstring(xml, parser=etree.XMLParser(huge_tree=True, recover=True))
    doc = Document()
    app = first(root, ".//t:encodingDesc/t:appInfo/t:application")
    if app is not None:
        doc.grobid_version = app.get("version")
    _parse_header(root, doc)

    body = first(root, "t:text/t:body")
    if body is not None:
        for child in body:
            name = local(child)
            if name == "div":
                _walk_div(child, doc.body, doc)
            elif name == "figure":
                fig = _parse_figure(child, len(doc.figures))
                doc.figures[fig.id] = fig
            elif name == "note" and child.get("place") == "foot":
                _add_footnote(child, doc)
            elif name == "formula":
                f = _parse_formula(child, len(doc.formulas))
                doc.formulas[f.id] = f
                doc.body.append(FormulaBlock(f.id))
            elif name == "p":
                il = inlines(child)
                if il:
                    doc.body.append(Paragraph(il))

    back = first(root, "t:text/t:back")
    if back is not None:
        for div in back.xpath("t:div", namespaces=NS):
            typ = div.get("type") or ""
            if typ == "references":
                for i, bs in enumerate(div.xpath(".//t:listBibl/t:biblStruct", namespaces=NS)):
                    doc.bibliography.append(_bib(bs, i))
                continue
            has_head = first(div, ".//t:head") is not None
            _walk_div(div, doc.back, doc, None if has_head else BACK_DEFAULT_HEADS.get(typ, typ.title() or None))
        for note in back.xpath(".//t:note[@place='foot']", namespaces=NS):
            _add_footnote(note, doc)
        for fig in back.xpath("t:figure", namespaces=NS):
            f = _parse_figure(fig, len(doc.figures))
            doc.figures.setdefault(f.id, f)
    return doc
