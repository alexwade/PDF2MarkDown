"""Write a radial Document as a MyST project that `raven pubs create` accepts."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import __version__
from .model import (
    Cite, Document, Figure, FigureBlock, FootRef, Formula, FormulaBlock, Heading,
    Inline, InlineMath, Link, ListBlock, Paragraph, Styled, Text, XRef, union_on_main_page,
)
from .pdf import PdfRenderer, is_blank

STACKS_LICENSES = {"CC-BY-4.0", "CC0-1.0"}
EMAIL_RE = re.compile(r"[\w.+\-]+@[\w\-]+(\.[\w\-]+)+")
CAPTION_PREFIX_RE = re.compile(
    r"^\s*(?:Supplementary\s+)?(?:Figure|Fig\.?|FIGURE|FIG\.?|Table|TABLE)\s*[A-Z]?\d+[A-Za-z]?\s*[.:|—–-]?\s*")
PUB_TYPES = ["Dataset", "Idea", "Resource", "Method", "Negative data", "Informative failure",
             "Observation", "Open question", "Result", "Perspective"]


@dataclass
class WriteOptions:
    equations: str = "image"  # image | latex
    tables: str = "auto"  # auto | image | structured
    pub_type: str | None = None
    license: str | None = None  # override; must be a Stacks licence
    provenance_note: bool = True
    split_subtitle: bool = False
    dpi: int = 200


@dataclass
class WriteStats:
    citations_linked: int = 0
    citations_unresolved: int = 0
    citation_keys_used: set = field(default_factory=set)
    xrefs: Counter = field(default_factory=Counter)  # (kind, linked|unresolved)
    footnotes_linked: int = 0
    footnotes_unresolved: int = 0
    warnings: list[str] = field(default_factory=list)
    license_emitted: str | None = None
    license_detected: str | None = None


# ------------------------------------------------------------------ helpers

class _BlockDumper(yaml.SafeDumper):
    """Multi-line strings (the abstract) as YAML literal blocks."""


def _str_rep(dumper, data):
    style = "|" if "\n" in data else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)


_BlockDumper.add_representer(str, _str_rep)

_ESC = re.compile(r"([\\`*_\[\]<>$|~])")


def esc(s: str) -> str:
    return _ESC.sub(r"\\\1", s)


def esc_line_start(s: str) -> str:
    if re.match(r"^\s*([#>+\-%=]|:::|```)", s):
        return "\\" + s.lstrip()
    m = re.match(r"^(\d+)([.)])(\s)", s)
    if m:
        return f"{m.group(1)}\\{m.group(2)}{s[m.end() - 1:]}"
    return s


def slugify(s: str, maxlen: int = 60) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-").lower()
    return s[:maxlen].strip("-") or "paper"


def label_slug(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")


def plain(inl: list[Inline]) -> str:
    out = []
    for it in inl:
        if isinstance(it, Styled):
            out.append(plain(it.children))
        else:
            out.append(getattr(it, "text", ""))
    return re.sub(r"\s+", " ", "".join(out)).strip()


GREEK = {
    "α": r"\alpha", "β": r"\beta", "γ": r"\gamma", "δ": r"\delta", "ε": r"\epsilon", "ζ": r"\zeta",
    "η": r"\eta", "θ": r"\theta", "ι": r"\iota", "κ": r"\kappa", "λ": r"\lambda", "μ": r"\mu",
    "ν": r"\nu", "ξ": r"\xi", "π": r"\pi", "ρ": r"\rho", "σ": r"\sigma", "τ": r"\tau",
    "υ": r"\upsilon", "φ": r"\phi", "χ": r"\chi", "ψ": r"\psi", "ω": r"\omega", "Γ": r"\Gamma",
    "Δ": r"\Delta", "Θ": r"\Theta", "Λ": r"\Lambda", "Ξ": r"\Xi", "Π": r"\Pi", "Σ": r"\Sigma",
    "Φ": r"\Phi", "Ψ": r"\Psi", "Ω": r"\Omega", "∑": r"\sum", "∏": r"\prod", "∫": r"\int",
    "≤": r"\le", "≥": r"\ge", "≠": r"\ne", "≈": r"\approx", "×": r"\times", "·": r"\cdot",
    "∈": r"\in", "∞": r"\infty", "→": r"\to", "←": r"\leftarrow", "∂": r"\partial",
    "√": r"\sqrt", "±": r"\pm", "∼": r"\sim", "∝": r"\propto", "∀": r"\forall", "∃": r"\exists",
    "−": "-", "⊤": r"\top", "⊙": r"\odot", "⊗": r"\otimes", "⊕": r"\oplus", "∇": r"\nabla",
    "ℝ": r"\mathbb{R}", "∥": r"\|", "•": r"\bullet",
}


def text_to_latex(s: str) -> str:
    out = []
    for ch in s:
        if ch in GREEK:
            out.append(GREEK[ch] + " ")
        elif ch in "{}#%&_":
            out.append("\\" + ch)
        else:
            out.append(ch)
    return re.sub(r"\s+", " ", "".join(out)).strip()


# ------------------------------------------------------------------ writer

class MystWriter:
    def __init__(self, doc: Document, pdf_path: Path, out_dir: Path, opts: WriteOptions):
        self.doc = doc
        self.pdf_path = pdf_path
        self.out = out_dir
        self.opts = opts
        self.stats = WriteStats()
        self.labels: dict[str, str] = {}  # TEI id → MyST label
        self.bib_keys: dict[str, str] = {}  # TEI biblStruct id → BibTeX key
        self.foot_labels: dict[str, str] = {}
        self.placed: set[str] = set()
        self.renderer: PdfRenderer | None = None

    # -------------------------------------------------------------- labels

    def _assign_labels(self) -> None:
        used: set[str] = set()

        def uniq(base: str) -> str:
            lab, i = base, 2
            while lab in used:
                lab, i = f"{base}-{i}", i + 1
            used.add(lab)
            return lab

        nfig = ntab = 0
        for fid, fig in self.doc.figures.items():
            if fig.kind == "table":
                ntab += 1
                self.labels[fid] = uniq(f"tbl-{label_slug(fig.label) or ntab}")
            else:
                nfig += 1
                self.labels[fid] = uniq(f"fig-{label_slug(fig.label) or nfig}")
        for i, (fid, f) in enumerate(self.doc.formulas.items(), start=1):
            self.labels[fid] = uniq(f"eq-{label_slug(f.label) or i}")
        for blk in self.doc.body + self.doc.back:
            if isinstance(blk, Heading) and blk.tei_id:
                self.labels[blk.tei_id] = uniq(f"sec-{label_slug(blk.text)[:40]}")
        for i, (fid, fn) in enumerate(self.doc.footnotes.items(), start=1):
            self.foot_labels[fid] = label_slug(fn.n) or str(i)

        seen: Counter = Counter()
        for b in self.doc.bibliography:
            first = b.authors[0].split(",")[0] if b.authors else "anon"
            first = slugify(first).replace("-", "")[:20] or "anon"
            word = next((w for w in re.findall(r"[A-Za-z]{4,}", b.title or "")
                         if w.lower() not in {"with", "from", "that", "this", "their", "using", "towards"}), "")
            base = f"{first}{b.year or ''}{word.lower()}" or f"ref{len(seen) + 1}"
            seen[base] += 1
            key = base if seen[base] == 1 else f"{base}{chr(ord('a') + seen[base] - 1)}"
            b.key = key
            self.bib_keys[b.id] = key

    # -------------------------------------------------------------- inline

    def render_inlines(self, items: list[Inline]) -> str:
        out: list[str] = []
        for it in items:
            if isinstance(it, Text):
                out.append(esc(it.text))
            elif isinstance(it, Cite):
                keys = [self.bib_keys[t] for t in it.targets if t in self.bib_keys]
                if not keys:
                    self.stats.citations_unresolved += 1
                    out.append(esc(it.text))
                    continue
                self.stats.citations_linked += 1
                self.stats.citation_keys_used.update(keys)
                narrative = (len(keys) == 1 and re.match(r"^[A-Z][^\d\[\]]*\(?\d{4}[a-z]?\)?$", it.text.strip())
                             and "(" in it.text and not it.text.strip().startswith("("))
                out.append(f"@{keys[0]}" if narrative else "[" + "; ".join(f"@{k}" for k in keys) + "]")
            elif isinstance(it, XRef):
                lab = self.labels.get(it.target or "")
                self.stats.xrefs[(it.kind, "linked" if lab else "unresolved")] += 1
                out.append(f"[{esc(it.text)}](#{lab})" if lab else esc(it.text))
            elif isinstance(it, FootRef):
                lab = self.foot_labels.get(it.target or "")
                if lab:
                    self.stats.footnotes_linked += 1
                    out.append(f"[^{lab}]")
                else:
                    self.stats.footnotes_unresolved += 1
                    out.append(esc(it.text))
            elif isinstance(it, Link):
                href = it.href.strip()
                txt = it.text.strip()
                out.append(f"<{href}>" if not txt or txt == href else f"[{esc(txt)}]({href})")
            elif isinstance(it, Styled):
                inner = self.render_inlines(it.children).strip()
                if not inner:
                    continue
                if it.style == "italic":
                    out.append(f"*{inner}*")
                elif it.style == "bold":
                    out.append(f"**{inner}**")
                elif it.style in ("sup", "sub"):
                    raw = plain(it.children).replace("`", "")
                    out.append(f"{{{it.style}}}`{raw}`")
                else:
                    out.append(inner)
            elif isinstance(it, InlineMath):
                out.append(esc(it.text))
        s = "".join(out)
        s = re.sub(r"[ \t]+", " ", s)
        s = re.sub(r" ([,.;:)])", r"\1", s)
        return s.strip()

    def paragraph(self, inl: list[Inline]) -> str:
        return esc_line_start(self.render_inlines(inl))

    # -------------------------------------------------------------- objects

    def _crop_to(self, region, name: str) -> str | None:
        if region is None or self.renderer is None:
            return None
        img = self.renderer.crop(region)
        if is_blank(img):
            return None
        figdir = self.out / "figures"
        figdir.mkdir(parents=True, exist_ok=True)
        path = figdir / f"{name}.png"
        img.save(path, optimize=True)
        return f"figures/{name}.png"

    def _width_pct(self, region) -> str:
        pw, _ = self.renderer.page_size(region.page)
        text_w = max(pw - 2 * 54, 200)
        return f"{min(100, max(15, round(region.w / text_w * 100)))}%"

    def figure_md(self, fig: Figure) -> str:
        lab = self.labels[fig.id]
        # The Stacks/MyST number figures and tables themselves ("Figure 1:"), so drop the
        # caption's own "Fig. 1." / "Table 2:" prefix to avoid "Figure 1: Fig. 1. …"
        if fig.caption and isinstance(fig.caption[0], Text):
            fig.caption[0] = Text(CAPTION_PREFIX_RE.sub("", fig.caption[0].text, count=1))
        cap = self.render_inlines(fig.caption)
        alt = plain(fig.caption)[:300] or f"{fig.kind.title()} {fig.label or ''}".strip()
        alt = alt.replace("\n", " ")

        if fig.kind == "table" and fig.rows and self.opts.tables != "image":
            ncols = max(len(r) for r in fig.rows)
            full = sum(1 for r in fig.rows if len(r) == ncols)
            if self.opts.tables == "structured" or (len(fig.rows) >= 2 and ncols >= 2 and full / len(fig.rows) >= 0.6):
                fig.rendered_as = "list-table"
                lines = [f":::{{list-table}} {cap.replace(chr(10), ' ')}".rstrip(),
                         ":header-rows: 1", f":label: {lab}", ""]
                for r in fig.rows:
                    r = r + [""] * (ncols - len(r))
                    for j, cell in enumerate(r):
                        prefix = "* - " if j == 0 else "  - "
                        lines.append((prefix + esc(cell)).rstrip())
                lines.append(":::")
                return "\n".join(lines)

        region = union_on_main_page(fig.boxes) or union_on_main_page(fig.graphic_boxes)
        if region is not None and self.renderer is not None:
            region = self.renderer.strip_caption(region, fig.kind, fig.label)
        path = self._crop_to(region, lab)
        fig.image_path = path
        if not path:
            fig.rendered_as = "missing"
            self.stats.warnings.append(f"{fig.kind} {fig.label or fig.id}: no image region could be cropped")
            return (f"(" + lab + ")=\n:::{warning} " + f"{fig.kind.title()} {fig.label or ''} not extracted\n"
                    f"{cap or '(no caption)'}\n:::")
        fig.rendered_as = "image"
        kind_opt = "\n:kind: table" if fig.kind == "table" else ""
        return (f":::{{figure}} {path}\n:label: {lab}\n:alt: {alt}\n:width: {self._width_pct(region)}{kind_opt}\n\n"
                f"{cap}\n:::")

    def formula_md(self, f: Formula) -> str:
        lab = self.labels[f.id]
        if self.opts.equations == "latex" or not f.boxes:
            f.rendered_as = "latex"
            return f"```{{math}}\n:label: {lab}\n{text_to_latex(f.text)}\n```"
        region = union_on_main_page(f.boxes)
        path = self._crop_to(region, lab)
        if not path:
            f.rendered_as = "latex"
            return f"```{{math}}\n:label: {lab}\n{text_to_latex(f.text)}\n```"
        f.image_path = path
        f.rendered_as = "image"
        alt = (f"Equation ({f.label}): {f.text}" if f.label else f"Equation: {f.text}").replace("\n", " ")[:400]
        return f"```{{image}} {path}\n:label: {lab}\n:alt: {alt}\n:width: {self._width_pct(region)}\n:align: center\n```"

    # -------------------------------------------------------------- blocks

    def _xref_targets(self, items: list[Inline]) -> list[str]:
        out = []
        for it in items:
            if isinstance(it, XRef) and it.target:
                out.append(it.target)
            elif isinstance(it, Styled):
                out += self._xref_targets(it.children)
        return out

    def blocks_md(self, blocks) -> list[str]:
        parts: list[str] = []
        for blk in blocks:
            if isinstance(blk, Heading):
                lab = self.labels.get(blk.tei_id or "")
                text = esc(blk.text)
                if blk.number and not blk.text.startswith(blk.number):
                    text = f"{blk.number} {text}"
                parts.append((f"({lab})=\n" if lab else "") + "#" * blk.level + " " + text)
            elif isinstance(blk, Paragraph):
                parts.append(self.paragraph(blk.inlines))
                for tid in self._xref_targets(blk.inlines):
                    if tid in self.doc.figures and tid not in self.placed:
                        self.placed.add(tid)
                        parts.append(self.figure_md(self.doc.figures[tid]))
            elif isinstance(blk, FormulaBlock):
                parts.append(self.formula_md(self.doc.formulas[blk.id]))
            elif isinstance(blk, FigureBlock):
                if blk.id not in self.placed:
                    self.placed.add(blk.id)
                    parts.append(self.figure_md(self.doc.figures[blk.id]))
            elif isinstance(blk, ListBlock):
                parts.append("\n".join("- " + self.render_inlines(i) for i in blk.items))
        return [p for p in parts if p.strip()]

    # -------------------------------------------------------------- front matter

    def _license(self) -> str | None:
        if self.opts.license:
            self.stats.license_emitted = self.opts.license
            return self.opts.license
        detected = " ".join(filter(None, [self.doc.license_text, self.doc.license_url]))
        self.stats.license_detected = detected or None
        d = detected.lower()
        if re.search(r"cc[- ]?0|creativecommons\.org/publicdomain/zero", d):
            lic = "CC0-1.0"
        elif re.search(r"(cc[- ]by[- ]4\.0|creativecommons\.org/licenses/by/4\.0|attribution 4\.0)", d) \
                and not re.search(r"\b(nc|nd|sa)\b|noncommercial|no ?deriv|sharealike", d):
            lic = "CC-BY-4.0"
        else:
            lic = None
        if lic is None:
            self.stats.warnings.append(
                "No Stacks-compatible licence (CC-BY-4.0 / CC0-1.0) detected in the source; "
                "licence left out of the frontmatter — confirm rights before publishing "
                f"(detected: {detected[:120] or 'nothing'})")
        self.stats.license_emitted = lic
        return lic

    def frontmatter(self) -> dict:
        d = self.doc
        title, subtitle = d.title, d.subtitle
        if self.opts.split_subtitle and title and not subtitle and ": " in title:
            title, subtitle = (s.strip() for s in title.split(": ", 1))
        fm: dict = {"title": title or self.pdf_path.stem}
        if subtitle:
            fm["subtitle"] = subtitle
        if d.abstract:
            fm["abstract"] = "\n\n".join(self.render_inlines(p.inlines) for p in d.abstract) + "\n"
        authors = []
        for a in d.authors:
            entry: dict = {"name": a.name}
            if a.orcid:
                entry["orcid"] = a.orcid
            valid_email = bool(a.email and EMAIL_RE.fullmatch(a.email))
            if valid_email:
                entry["email"] = a.email
            elif a.email:
                self.stats.warnings.append(f"author {a.name}: dropped malformed email '{a.email}'")
            if a.corresponding and valid_email:  # MyST requires an email for corresponding authors
                entry["corresponding"] = True
            elif a.corresponding:
                self.stats.warnings.append(f"author {a.name}: marked corresponding but has no valid email — flag dropped")
            if a.affiliations:
                entry["affiliations"] = a.affiliations
            authors.append(entry)
        if authors:
            fm["authors"] = authors
        if d.affiliations:
            affs = []
            for af in d.affiliations:
                e: dict = {"id": af.id}
                if af.institution:
                    e["institution"] = af.institution
                if af.department:
                    e["department"] = af.department
                if af.laboratory and not af.department:
                    e["department"] = af.laboratory
                if af.city:
                    e["city"] = af.city
                if af.region:
                    e["state"] = af.region
                if af.country:
                    e["country"] = af.country
                if len(e) == 1:
                    e["name"] = af.raw or af.id
                affs.append(e)
            fm["affiliations"] = affs
        kws = [k[:255] for k in d.keywords]
        if self.opts.pub_type:
            kws = [self.opts.pub_type] + kws
        if kws:
            fm["keywords"] = list(dict.fromkeys(kws))
        lic = self._license()
        if lic:
            fm["license"] = lic
        if d.date and re.match(r"^\d{4}(-\d{2}){0,2}$", d.date):
            fm["date"] = d.date
        if d.bibliography:
            fm["bibliography"] = ["references.bib"]
        return fm

    # -------------------------------------------------------------- bibtex

    def bibtex(self) -> str:
        def val(s: str) -> str:
            s = s.replace("{", "").replace("}", "")
            return re.sub(r"(?<!\\)([&%#])", r"\\\1", s)

        out = []
        for b in self.doc.bibliography:
            fields: list[tuple[str, str]] = []
            title = b.title or b.raw
            if title:
                fields.append(("title", "{" + val(title) + "}"))
            if b.authors:
                fields.append(("author", val(" and ".join(b.authors))))
            for name in ("journal", "booktitle", "year", "volume", "pages", "publisher"):
                v = getattr(b, name)
                if v:
                    fields.append((name, val(v)))
            if b.issue:
                fields.append(("number", val(b.issue)))
            if b.doi:
                fields.append(("doi", val(b.doi)))
            if b.arxiv:
                fields += [("eprint", val(b.arxiv)), ("archiveprefix", "arXiv")]
            if b.pmid:
                fields.append(("pmid", val(b.pmid)))
            if b.url and not b.doi:
                fields.append(("url", val(b.url)))
            if not b.title and b.raw:
                fields.append(("note", "Unparsed reference (GROBID raw text)"))
            body = ",\n".join(f"  {k} = {{{v}}}" for k, v in fields)
            out.append(f"@{b.entry_type}{{{b.key},\n{body}\n}}")
        return "\n\n".join(out) + "\n"

    # -------------------------------------------------------------- main

    def write(self) -> Path:
        self.out.mkdir(parents=True, exist_ok=True)
        self.renderer = PdfRenderer(self.pdf_path, self.opts.dpi)
        try:
            self._assign_labels()
            fm = self.frontmatter()
            body: list[str] = []
            if self.opts.provenance_note:
                src = f"[{self.doc.doi}](https://doi.org/{self.doc.doi})" if self.doc.doi else f"`{self.pdf_path.name}`"
                body.append(":::{note} About this version\n"
                            f"Converted from the PDF of {src} with GROBID {self.doc.grobid_version or ''} "
                            f"and radial {__version__}. Equations{' are images' if self.opts.equations == 'image' else ' were reconstructed as LaTeX'}"
                            " and may need review.\n:::")
            body += self.blocks_md(self.doc.body)
            leftover = [f for fid, f in self.doc.figures.items() if fid not in self.placed]
            for f in leftover:
                self.placed.add(f.id)
                body.append(self.figure_md(f))
            body += self.blocks_md(self.doc.back)
            if self.doc.footnotes:
                notes = [f"[^{self.foot_labels[fid]}]: {self.render_inlines(fn.inlines)}"
                         for fid, fn in self.doc.footnotes.items()]
                body.append("\n".join(notes))
            # citations inside the abstract were rendered during frontmatter(); body now
            fm_yaml = yaml.dump(fm, Dumper=_BlockDumper, sort_keys=False, allow_unicode=True, width=1000)
            md = f"---\n{fm_yaml}---\n\n" + "\n\n".join(body) + "\n"
            (self.out / "article.md").write_text(md, encoding="utf-8")
            if self.doc.bibliography:
                (self.out / "references.bib").write_text(self.bibtex(), encoding="utf-8")
            myst_yml = {
                "version": 1,
                "project": {
                    "title": fm["title"],
                    **({"bibliography": ["references.bib"]} if self.doc.bibliography else {}),
                    "toc": [{"file": "article.md"}],
                },
                "site": {"template": "article-theme"},
            }
            (self.out / "myst.yml").write_text(
                "# Generated by radial. Preview: myst start    Stacks dry run: raven pubs create . --page article.md --dry-run\n"
                + yaml.safe_dump(myst_yml, sort_keys=False, allow_unicode=True), encoding="utf-8")
        finally:
            self.renderer.close()
        return self.out / "article.md"
