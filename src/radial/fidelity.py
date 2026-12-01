"""Per-element fidelity report: compares what radial emitted against an independent read
of the PDF text layer (pdfplumber), not against GROBID's own output."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image
from rapidfuzz import fuzz

from .model import Document, Heading, ListBlock, Paragraph
from .myst import WriteStats, plain
from .pdf import PdfProbe, is_blank, tokenize

OK, PARTIAL, FAIL, NA, INFO = "ok", "partial", "fail", "n/a", "info"

ORG_WORDS = re.compile(
    r"\b(universit\w*|institut\w*|research|brain|google|microsoft|meta|amazon|ibm|laborator\w*|lab|labs|"
    r"department|dept|cent(er|re)|school|college|hospital|inc|corp\w*|ltd|llc|gmbh|foundation|academy|"
    r"sciences?|medical|medicine|faculty|conference|proceedings|journal|street|avenue|road|way|"
    r"preprint|biorxiv|arxiv|abstract|copyright|license|licen[cs]e|version|posted|division|program\w*|"
    r"group|unit|national|clinic\w*|cancer|technology|engineering|computer|biology|the|of|and)\b", re.I)
LICENCE_RE = re.compile(
    r"(CC[- ]?BY(?:[- ](?:NC|ND|SA))*(?:[- ]?\d\.\d)?(?:\s+International)?|CC0(?:[- ]1\.0)?|"
    r"Creative Commons (?:Attribution|Zero)[\w\- ]{0,60}?\d\.\d(?: International)?|public domain dedication)", re.I)
NAME_RE = re.compile(
    r"\b[A-ZÀ-ÖØ-ÞŁŚŻ][a-zà-öø-ÿłńśźż'’\-]+(?:\s+(?:[A-Z]\.|[A-ZÀ-ÖØ-ÞŁŚŻ][a-zà-öø-ÿłńśźż'’\-]+)){1,3}\b")
ICON = {OK: "✅", PARTIAL: "⚠️", FAIL: "❌", NA: "➖", INFO: "ℹ️"}


@dataclass
class Element:
    name: str
    status: str
    pdf: str  # what the PDF shows (ground truth / estimate)
    output: str  # what radial emitted
    notes: str = ""
    details: list[str] = field(default_factory=list)


def _norm_head(s: str) -> str:
    s = re.sub(r"^\s*((\d+(\.\d+)*)|[IVX]+|[A-Z])\.?\s+", "", s)
    return re.sub(r"\s+", " ", s).strip().rstrip(".:").lower()


def _grade(frac: float, ok: float, partial: float) -> str:
    return OK if frac >= ok else PARTIAL if frac >= partial else FAIL


def _pct(x: float) -> str:
    return f"{100 * x:.0f}%"


class FidelityChecker:
    def __init__(self, doc: Document, stats: WriteStats, probe: PdfProbe, pub_dir: Path):
        self.doc = doc
        self.stats = stats
        self.probe = probe
        self.pub_dir = pub_dir
        self.front = probe.front_text(2)
        self.front_l = self.front.lower()
        self.elements: list[Element] = []

    # ------------------------------------------------------------ elements

    def title(self) -> None:
        got = self.doc.title or ""
        cands = [c for c in [self.probe.title, self.probe.metadata.get("Title", "")] if c and len(c) > 5]
        if not got:
            self.elements.append(Element("Title", FAIL, self.probe.title or "?", "(none)",
                                         "GROBID found no title"))
            return
        score = max((fuzz.ratio(got.lower(), c.lower()) for c in cands), default=0)
        note = f"similarity {score:.0f}/100 to the PDF's largest-font title line / metadata"
        if not cands:  # no usable title line: fall back to "appears on page 1"
            score = fuzz.partial_ratio(got.lower(), self.front_l)
            note = f"no title line detected; found in page-1 text {score:.0f}/100"
        det = []
        if cands and len(got) > 1.4 * len(self.probe.title or got):
            det.append("emitted title is much longer than the PDF title — GROBID may have merged "
                       "neighbouring text (banner, permission notice) into it")
        st = _grade(score / 100, 0.9, 0.7)
        self.elements.append(Element("Title", st, self.probe.title or "(no large-font title line)", got, note, det))

    def subtitle(self) -> None:
        sub = self.doc.subtitle
        title_block = self.probe.title
        hint = ": " in (self.doc.title or "") or ": " in title_block
        if sub:
            score = fuzz.partial_ratio(sub.lower(), self.front_l)
            self.elements.append(Element("Subtitle", _grade(score / 100, 0.9, 0.7), "—", sub, f"found in PDF {score:.0f}/100"))
        else:
            self.elements.append(Element(
                "Subtitle", INFO if hint else NA, "title contains ':'" if hint else "none detected", "(none)",
                "GROBID does not separate subtitles; use --split-subtitle to split 'Title: Subtitle'" if hint else ""))

    def authors(self) -> None:
        au = self.doc.authors
        if not au:
            self.elements.append(Element("Authors", FAIL, "?", "0", "no authors extracted"))
            return
        found, missing = [], []
        front_nospace = re.sub(r"\s+", "", self.front_l)
        for a in au:
            key = (a.surname or a.name.split()[-1]).lower()
            ok = key and (key in self.front_l or key.replace(" ", "") in front_nospace)
            (found if ok else missing).append(a.name)
        orgish = [a.name for a in au if ORG_WORDS.search(a.name)]
        missed = self._names_in_author_block(au)
        orcid = sum(1 for a in au if a.orcid)
        email = sum(1 for a in au if a.email)
        corr = sum(1 for a in au if a.corresponding)
        frac = (len(found) - len(orgish)) / len(au)
        st = _grade(frac, 1.0, 0.6)
        if st == OK and missed:
            st = PARTIAL
        det = [f"not found on pages 1–2: {', '.join(missing)}"] if missing else []
        if orgish:
            det.append(f"look like organisations, not people: {', '.join(orgish)}")
        if missed:
            det.append(f"names in the PDF author block that were not emitted: {', '.join(missed)}")
        det.append(f"names: {', '.join(a.name for a in au)}")
        self.elements.append(Element(
            "Authors", st, f"{len(au) - len(orgish) + len(missed)} (est.)", f"{len(au)} authors",
            f"{len(found)}/{len(au)} verified in PDF text; ORCID {orcid}, email {email}, corresponding {corr}", det))

    def _names_in_author_block(self, au) -> list[str]:
        """Person-like names between the title and the abstract on page 1 that match no emitted author."""
        title_ids = {id(ln) for ln in self.probe.title_lines}
        block, seen_title = [], False
        for ln in self.probe.lines:
            if ln.page != 1:
                break
            if id(ln) in title_ids:
                seen_title = True
                continue
            if not seen_title:
                continue
            if re.match(r"^\s*abstract\b", ln.text, re.I) or re.match(r"^\s*(\d+\.?\s+)?introduction\b", ln.text, re.I):
                break
            block.append(ln.text)
        text = re.sub(r"[\d\*†‡§¶,;∗⋆♯#]+", " ", " ".join(block))
        text = re.sub(r"\S+@\S+", " ", text)
        surnames = {(a.surname or a.name.split()[-1]).lower() for a in au}
        affs = " ".join(af.display().lower() + " " + (af.raw or "").lower() for af in self.doc.affiliations)
        aff_words = set(re.findall(r"[a-zà-ÿ]+", affs))
        out = []
        for m in NAME_RE.finditer(text):
            name = re.sub(r"\s+", " ", m.group(0)).strip()
            toks = [t.lower().strip(".") for t in name.split()]
            if ORG_WORDS.search(name) or any(t in surnames for t in toks) or name.lower() in affs \
                    or all(t in aff_words for t in toks) or len(set(toks)) == 1:
                continue
            if len(name) > 40:
                continue
            out.append(name)
        return list(dict.fromkeys(out))[:10]

    def affiliations(self) -> None:
        affs, au = self.doc.affiliations, self.doc.authors
        if not affs:
            st = FAIL if au else NA
            self.elements.append(Element("Affiliations", st, "?", "0", "no affiliations extracted"))
            return
        found = 0
        det = []
        for af in affs:
            probe = af.institution or af.department or af.raw or ""
            score = fuzz.partial_ratio(probe.lower(), self.front_l) if probe else 0
            found += score >= 85
            det.append(f"{af.id}: {af.display()}  (match {score:.0f})")
        linked = sum(1 for a in au if a.affiliations) / max(len(au), 1)
        frac = found / len(affs)
        st = OK if frac >= 0.9 and linked >= 0.9 else PARTIAL if frac >= 0.5 else FAIL
        self.elements.append(Element(
            "Affiliations", st, "institutions on pages 1–2", f"{len(affs)} affiliations",
            f"{found}/{len(affs)} verified in PDF; {_pct(linked)} of authors linked to one", det))

    def abstract(self) -> None:
        emitted = " ".join(plain(p.inlines) for p in self.doc.abstract)
        m = re.search(r"\babstract\b", self.front_l)
        has_heading = bool(m)
        if not emitted:
            self.elements.append(Element("Abstract", FAIL if has_heading else PARTIAL,
                                         "'Abstract' present" if has_heading else "no 'Abstract' label", "(none)"))
            return
        start = fuzz.partial_ratio(emitted[:250].lower(), self.front_l)
        end = fuzz.partial_ratio(emitted[-250:].lower(), self.front_l)
        ratio_note = ""
        if m:
            seg = self.front_l[m.end():]
            stop = re.search(r"\b(keywords|key words|index terms|introduction|1\s+introduction|background)\b", seg)
            seg = seg[: stop.start()] if stop else seg[: int(len(emitted) * 1.3)]
            if len(seg) > 100:
                ratio = len(emitted) / len(seg)
                ratio_note = f"; length vs PDF abstract block {ratio:.2f}×"
                if not 0.75 <= ratio <= 1.3:
                    start = min(start, 80)
        st = OK if min(start, end) >= 90 else PARTIAL if min(start, end) >= 70 else FAIL
        self.elements.append(Element("Abstract", st, "abstract block", f"{len(emitted.split())} words",
                                     f"start match {start:.0f}, end match {end:.0f}{ratio_note}"))

    def keywords(self) -> None:
        has = bool(re.search(r"\b(keywords|key words|index terms)\b", self.front_l))
        n = len(self.doc.keywords)
        if not has and not n:
            self.elements.append(Element("Keywords", NA, "none", "0"))
            return
        st = OK if (n and has) else PARTIAL if n else FAIL
        self.elements.append(Element("Keywords", st, "present" if has else "not labelled", f"{n}",
                                     ", ".join(self.doc.keywords[:12])))

    def sections(self) -> None:
        cands = self.probe.heading_candidates
        heads = [b.text for b in self.doc.body + self.doc.back if isinstance(b, Heading)]
        src = "PDF outline (bookmarks)" if len(self.probe.outline) >= 3 else "font/numbering heuristic"
        if not cands and not heads:
            self.elements.append(Element("Section headings", NA, "none", "0"))
            return
        nc = [_norm_head(c) for c in cands]
        nh = [_norm_head(h) for h in heads]
        hit_c = [c for c, n in zip(cands, nc) if any(fuzz.ratio(n, h) >= 85 for h in nh)]
        hit_h = [h for h, n in zip(heads, nh) if any(fuzz.ratio(n, c) >= 85 for c in nc)]
        recall = len(hit_c) / len(cands) if cands else 1.0
        precision = len(hit_h) / len(heads) if heads else 0.0
        st = OK if recall >= 0.9 and precision >= 0.8 else PARTIAL if recall >= 0.6 else FAIL
        det = []
        miss = [c for c in cands if c not in hit_c]
        extra = [h for h in heads if h not in hit_h]
        if miss:
            det.append("in PDF, not emitted: " + " | ".join(miss[:20]))
        if extra:
            det.append("emitted, not seen as PDF headings: " + " | ".join(extra[:20]))
        levels = {}
        for b in self.doc.body + self.doc.back:
            if isinstance(b, Heading):
                levels[b.level] = levels.get(b.level, 0) + 1
        det.append("emitted levels: " + ", ".join(f"{'#' * k}×{v}" for k, v in sorted(levels.items())))
        self.elements.append(Element(
            "Section headings", st, f"{len(cands)} ({src})", f"{len(heads)}",
            f"recall {_pct(recall)}, precision {_pct(precision)}", det))

    def _output_tokens(self) -> list[str]:
        d = self.doc
        parts = [d.title or "", d.subtitle or ""]
        parts += [a.name for a in d.authors] + [af.raw or af.display() for af in d.affiliations]
        parts += [plain(p.inlines) for p in d.abstract] + d.keywords
        for b in d.body + d.back:
            if isinstance(b, Heading):
                parts.append(f"{b.number or ''} {b.text}")
            elif isinstance(b, Paragraph):
                parts.append(plain(b.inlines))
            elif isinstance(b, ListBlock):
                parts += [plain(i) for i in b.items]
        for f in d.figures.values():
            parts.append(f"{f.head or ''} {plain(f.caption)}")
            if f.rows and f.rendered_as == "list-table":
                parts += [" ".join(r) for r in f.rows]
        parts += [f.text + " " + (f"({f.label})" if f.label else "") for f in d.formulas.values()]
        parts += [plain(fn.inlines) for fn in d.footnotes.values()]
        return tokenize("\n".join(parts))

    def body_text(self, n: int = 5) -> None:
        src = self.probe.body_tokens()
        out = self._output_tokens()
        if len(src) < 50:
            self.elements.append(Element("Body text", NA, f"{len(src)} words (no text layer? scanned PDF)",
                                         f"{len(out)} words", "PDF has little extractable text — OCR it first"))
            return
        out_sh = {tuple(out[i:i + n]) for i in range(len(out) - n + 1)}
        covered = [False] * len(src)
        for i in range(len(src) - n + 1):
            if tuple(src[i:i + n]) in out_sh:
                for k in range(i, i + n):
                    covered[k] = True
        cov = sum(covered) / len(src)
        src_sh = {tuple(src[i:i + n]) for i in range(len(src) - n + 1)}
        out_hit = sum(1 for i in range(len(out) - n + 1) if tuple(out[i:i + n]) in src_sh)
        precision = out_hit / max(len(out) - n + 1, 1)
        runs, i = [], 0
        while i < len(src):
            if not covered[i]:
                j = i
                while j < len(src) and not covered[j]:
                    j += 1
                if j - i >= 12:
                    runs.append((j - i, i))
                i = j
            else:
                i += 1
        runs.sort(reverse=True)
        det = [f"dropped ~{ln} words: “{' '.join(src[s:s + 30])}{' …' if ln > 30 else ''}”" for ln, s in runs[:8]]
        if precision < 0.9:
            det.append("output text not found in PDF layer is above 10% — check for garbled extraction "
                       "or Crossref-consolidated header fields")
        st = _grade(cov, 0.93, 0.8)
        self.elements.append(Element(
            "Body text", st, f"{len(src):,} words (excl. headers/footers, references)", f"{len(out):,} words",
            f"coverage {_pct(cov)} of PDF running text ({n}-word shingles); {_pct(precision)} of output traceable to PDF",
            det))

    def _objects(self, kind: str, name: str) -> None:
        pdf_labels = self.probe.caption_labels(kind)
        figs = [f for f in self.doc.figures.values() if f.kind == kind]
        out_labels = [(f.label or "").strip().rstrip(".:") for f in figs]
        if not pdf_labels and not figs:
            self.elements.append(Element(name, NA, "0", "0"))
            return
        norm = lambda s: s.lower().lstrip("0")
        missing = [l for l in pdf_labels if norm(l) not in {norm(o) for o in out_labels}]
        extra = [o or "(unlabelled)" for o in out_labels if norm(o) not in {norm(l) for l in pdf_labels}]
        det = []
        modes: dict[str, int] = {}
        bad_imgs, empty_caps = [], []
        for f in figs:
            modes[f.rendered_as or "?"] = modes.get(f.rendered_as or "?", 0) + 1
            if not f.caption:
                empty_caps.append(f.label or f.id)
            if f.rendered_as == "image" and f.image_path:
                p = self.pub_dir / f.image_path
                try:
                    with Image.open(p) as im:
                        if is_blank(im) or im.width < 40 or im.height < 40:
                            bad_imgs.append(f"{f.label or f.id} ({im.width}×{im.height})")
                except OSError:
                    bad_imgs.append(f"{f.label or f.id} (unreadable)")
        if missing:
            det.append(f"captioned in PDF but not emitted: {', '.join(missing)}")
        if extra:
            det.append(f"emitted but no matching PDF caption: {', '.join(extra)}")
        if bad_imgs:
            det.append(f"suspicious crops (tiny/blank): {', '.join(bad_imgs)}")
        if empty_caps:
            det.append(f"empty captions: {', '.join(empty_caps)}")
        if modes.get("missing"):
            det.append(f"{modes['missing']} emitted as warning placeholders (no image region)")
        expected = max(len(pdf_labels), 1)
        good = len(figs) - len(bad_imgs) - modes.get("missing", 0)
        frac = min(good, len(pdf_labels) - len(missing)) / expected if pdf_labels else (1.0 if good == len(figs) else 0.5)
        st = _grade(frac, 1.0, 0.6)
        if st == OK and (empty_caps or extra):
            st = PARTIAL
        if kind == "figure":
            det.append("crops are page renders of GROBID's figure region — check each against the PDF")
        mode_s = ", ".join(f"{k} {v}" for k, v in sorted(modes.items()))
        self.elements.append(Element(name, st, f"{len(pdf_labels)} captioned", f"{len(figs)} ({mode_s})",
                                     f"{len(pdf_labels) - len(missing)}/{len(pdf_labels)} PDF captions matched", det))

    def figures(self) -> None:
        self._objects("figure", "Figures & images")

    def tables(self) -> None:
        self._objects("table", "Tables")
        el = self.elements[-1]
        lt = [f for f in self.doc.figures.values() if f.kind == "table" and f.rendered_as == "list-table"]
        if lt:
            el.details.append(f"{len(lt)} rebuilt as editable list-table from GROBID cells — verify merged cells/headers")

    def equations(self) -> None:
        pdf_nums = self.probe.equation_numbers
        fs = list(self.doc.formulas.values())
        if not pdf_nums and not fs:
            self.elements.append(Element("Equations", NA, "0 numbered", "0"))
            return
        out_nums = {(f.label or "").strip("() ") for f in fs}
        missing = [n for n in pdf_nums if n not in out_nums]
        modes: dict[str, int] = {}
        for f in fs:
            modes[f.rendered_as or "?"] = modes.get(f.rendered_as or "?", 0) + 1
        det = []
        if missing:
            det.append(f"numbered in PDF but not emitted: ({'), ('.join(missing)})")
        unnumbered = sum(1 for f in fs if not f.label)
        if unnumbered:
            det.append(f"{unnumbered} unnumbered display equations emitted")
        if modes.get("latex"):
            det.append("LaTeX was reconstructed from GROBID's plain text (no structure for fractions, "
                       "sub/superscripts) — every equation needs manual review")
        if modes.get("image"):
            det.append("equations are images: faithful to the PDF, but not editable or searchable")
        det.append("inline math in running text is kept as plain text — GROBID does not mark it up")
        frac = (len(pdf_nums) - len(missing)) / len(pdf_nums) if pdf_nums else 1.0
        st = _grade(frac, 1.0, 0.6)
        if st == OK and modes.get("latex"):
            st = PARTIAL
        mode_s = ", ".join(f"{k} {v}" for k, v in sorted(modes.items()))
        self.elements.append(Element("Equations", st, f"{len(pdf_nums)} numbered", f"{len(fs)} ({mode_s})",
                                     f"{len(pdf_nums) - len(missing)}/{len(pdf_nums)} numbered equations matched", det))

    def references(self) -> None:
        n_pdf, method = self.probe.reference_count
        bib = self.doc.bibliography
        if not n_pdf and not bib:
            self.elements.append(Element("References", NA, "0", "0"))
            return
        with_doi = sum(1 for b in bib if b.doi)
        with_title = sum(1 for b in bib if b.title)
        uncited = [b.key for b in bib if b.key not in self.stats.citation_keys_used]
        frac = len(bib) / n_pdf if n_pdf else 0
        approx = "approximate" in method
        st = OK if 0.95 <= frac <= 1.05 else PARTIAL if 0.75 <= frac <= 1.25 else FAIL
        if approx and st == FAIL and bib:
            st = PARTIAL
        if st == OK and with_title < 0.9 * len(bib):
            st = PARTIAL
        det = [f"with DOI {with_doi}/{len(bib)}; parsed title {with_title}/{len(bib)}"]
        if uncited:
            det.append(f"{len(uncited)} entries never cited in the text — The Stacks publishes only cited "
                       f"entries, so these will be dropped: {', '.join(uncited[:15])}{' …' if len(uncited) > 15 else ''}")
        unparsed = [b.key for b in bib if not b.title]
        if unparsed:
            det.append(f"unparsed (raw text only): {', '.join(unparsed[:15])}")
        self.elements.append(Element("References", st, f"{n_pdf} ({method})", f"{len(bib)} BibTeX entries",
                                     f"{_pct(frac)} of PDF count", det))

    def citations(self) -> None:
        s = self.stats
        total = s.citations_linked + s.citations_unresolved
        if not total:
            self.elements.append(Element("In-text citations", NA if not self.doc.bibliography else FAIL,
                                         "—", "0", "no citation callouts detected"))
            return
        frac = s.citations_linked / total
        self.elements.append(Element(
            "In-text citations", _grade(frac, 0.95, 0.8), f"{total} callouts", f"{s.citations_linked} linked",
            f"{_pct(frac)} resolved to a bibliography entry; {s.citations_unresolved} left as plain text"))

    def crossrefs(self) -> None:
        x = self.stats.xrefs
        kinds = sorted({k for k, _ in x})
        if not kinds:
            self.elements.append(Element("Cross-references", NA, "—", "0"))
            return
        linked = sum(v for (k, s), v in x.items() if s == "linked")
        total = sum(x.values())
        notes = "; ".join(f"{k}: {x[(k, 'linked')]}/{x[(k, 'linked')] + x[(k, 'unresolved')]}" for k in kinds)
        self.elements.append(Element("Cross-references", _grade(linked / total, 0.9, 0.6),
                                     f"{total} callouts", f"{linked} linked", notes))

    def footnotes(self) -> None:
        n = len(self.doc.footnotes)
        s = self.stats
        if not n and not s.footnotes_unresolved:
            self.elements.append(Element("Footnotes", NA, "—", "0"))
            return
        st = OK if s.footnotes_unresolved == 0 else PARTIAL
        self.elements.append(Element("Footnotes", st, "—", f"{n}",
                                     f"{s.footnotes_linked} callouts linked, {s.footnotes_unresolved} unresolved"))

    def back_matter(self) -> None:
        heads = [b.text for b in self.doc.back if isinstance(b, Heading)]
        names = {"acknowledg": "Acknowledgements", "funding": "Funding", "data availability": "Data availability",
                 "author contributions": "Author contributions", "competing interest": "Competing interests",
                 "conflict of interest": "Conflict of interest", "appendix": "Appendix"}
        short = " ".join(ln.text.lower() for ln in self.probe.lines if ln.words <= 6)
        pdf_has = [k for k in names if k in short]
        got = " ".join(heads).lower()
        missing = [k for k in pdf_has if k not in got and not any(k in _norm_head(b.text) for b in self.doc.body if isinstance(b, Heading))]
        st = NA if not pdf_has and not heads else (OK if not missing else PARTIAL)
        self.elements.append(Element("Back matter", st, ", ".join(names[k] for k in pdf_has) or "none",
                                     ", ".join(heads) or "(none)",
                                     f"not found in output: {', '.join(names[k] for k in missing)}" if missing else ""))

    def metadata(self) -> None:
        s = self.stats
        m = LICENCE_RE.search(self.front)
        pdf_lic = re.sub(r"\s+", " ", m.group(0)).strip() if m else None
        det = [f"source DOI: {self.doc.doi or '(none found)'}", f"date: {self.doc.date or '(none)'}",
               f"licence statement in PDF text: {pdf_lic or '(none found)'}",
               f"licence detected by GROBID: {s.license_detected or '(none)'}",
               f"licence emitted: {s.license_emitted or '(left out)'}"]
        restrictive = bool(pdf_lic and re.search(r"\b(NC|ND|SA)\b|non-?commercial|no ?deriv", pdf_lic, re.I))
        if restrictive:
            det.append("source licence has NC/ND/SA terms — The Stacks only publishes CC-BY-4.0 or CC0-1.0; "
                       "republishing needs the rights holder's permission")
        st = FAIL if restrictive and s.license_emitted else PARTIAL if restrictive or not s.license_emitted else OK
        self.elements.append(Element("Metadata & licence", st, pdf_lic or s.license_detected or "none stated",
                                     s.license_emitted or "(left out)",
                                     "The Stacks accepts CC-BY-4.0 or CC0-1.0 only", det))

    def validation(self, results: dict | None) -> None:
        if not results:
            return
        for name, r in results.items():
            self.elements.append(Element(f"Validation: {name}", r["status"], "—", r.get("summary", ""),
                                         r.get("notes", ""), r.get("details", [])))

    # ------------------------------------------------------------ run / render

    def run(self, validation: dict | None = None) -> list[Element]:
        for fn in (self.title, self.subtitle, self.authors, self.affiliations, self.abstract, self.keywords,
                   self.sections, self.body_text, self.figures, self.tables, self.equations, self.references,
                   self.citations, self.crossrefs, self.footnotes, self.back_matter, self.metadata):
            try:
                fn()
            except Exception as exc:  # a broken check must not kill the report
                self.elements.append(Element(fn.__name__, FAIL, "—", "—", f"check crashed: {exc!r}"))
        self.validation(validation)
        return self.elements


def score(elements: list[Element]) -> float:
    graded = [e for e in elements if e.status in (OK, PARTIAL, FAIL)]
    if not graded:
        return 0.0
    return sum(1 if e.status == OK else 0.5 if e.status == PARTIAL else 0 for e in graded) / len(graded)


def write_reports(elements: list[Element], out_dir: Path, meta: dict, warnings: list[str]) -> dict:
    sc = score(elements)
    data = {"meta": meta, "score": round(sc, 3), "warnings": warnings,
            "elements": [asdict(e) for e in elements]}
    (out_dir / "fidelity.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def cell(s: str) -> str:
        return str(s).replace("|", "\\|").replace("\n", " ")

    lines = [f"# Fidelity report — {meta.get('title') or meta['source']}", "",
             f"- **Source:** `{meta['source']}` ({meta.get('pages', '?')} pages)",
             f"- **Converted:** {meta['converted_at']} with GROBID {meta.get('grobid_version') or '?'}, radial {meta['radial_version']}",
             f"- **Options:** {meta.get('options', '')}",
             f"- **Publication:** `{meta['publication']}`",
             f"- **Score:** {100 * sc:.0f}/100 (ok = 1, partial = ½, fail = 0, over graded elements)", "",
             "Ground truth is the PDF's own text layer read with pdfplumber, independent of GROBID. "
             "Counts marked as heuristic are estimates.", "",
             "| | Element | In PDF | In output | Notes |", "|---|---|---|---|---|"]
    for e in elements:
        lines.append(f"| {ICON[e.status]} | {cell(e.name)} | {cell(e.pdf)} | {cell(e.output)} | {cell(e.notes)} |")
    if warnings:
        lines += ["", "## Converter warnings", ""] + [f"- {w}" for w in warnings]
    det = [e for e in elements if e.details]
    if det:
        lines += ["", "## Details"]
        for e in det:
            lines += ["", f"### {ICON[e.status]} {e.name}", ""] + [f"- {d}" for d in e.details]
    (out_dir / "fidelity.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return data


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
