"""PDF access: page rendering / cropping (pypdfium2) and an independent text-layer probe
(pdfplumber) that the fidelity report uses as ground truth — it does not depend on GROBID."""

from __future__ import annotations

import re
import statistics
import threading
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

import pdfplumber
import pypdfium2 as pdfium
from PIL import Image, ImageStat

from .model import Box

# pdfium is not thread-safe: every pypdfium2 call in this process goes through this lock
PDFIUM_LOCK = threading.RLock()

LIGATURES = {"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st", "ﬆ": "st"}

FIG_CAPTION_RE = re.compile(r"^(?:Supplementary\s+)?(?:Figure|Fig\.?|FIGURE|FIG\.?)\s*(S?\d+[A-Za-z]?)\b\s*([:.|\-—–]|$)?")
TABLE_CAPTION_RE = re.compile(r"^(?:Supplementary\s+)?(?:Table|TABLE)\s*(S?\d+[A-Za-z]?|[IVXL]+)\b\s*([:.|\-—–]|$)?")
EQNUM_RE = re.compile(r"\((\d{1,3}[a-z]?)\)\s*$")
# bold run-in labels that are not section headings: theorem-like environments and CRediT roles
NOT_HEADING_RE = re.compile(
    r"^(theorem|lemma|proposition|corollary|definition|proof|remark|example|assumption|conjecture|claim)\b"
    r"|^(conceptualization|data curation|formal analysis|funding acquisition|investigation|methodology|"
    r"project administration|resources|software|supervision|validation|visualization|writing)\b", re.I)
# journal front-page sidebar labels (PLOS, eLife, …)
FRONT_LABEL_RE = re.compile(r"^(citation|editor|received|accepted|published|copyright|data availability( statement)?|"
                            r"funding|competing interests|open access|peer review|reviewed by)\b", re.I)
REF_HEAD_RE = re.compile(r"^(?:\d+\.?\s*)?(references|bibliography|literature cited|works cited|references and notes)\s*$", re.I)


def clean_text(s: str) -> str:
    for k, v in LIGATURES.items():
        s = s.replace(k, v)
    return unicodedata.normalize("NFKC", s)


# ============================================================ rendering

class PdfRenderer:
    def __init__(self, path: Path, dpi: int = 200):
        self.path = path
        self.dpi = dpi
        with PDFIUM_LOCK:
            self._pdf = pdfium.PdfDocument(str(path))
        self._pages: dict[int, Image.Image] = {}
        self._plumber = pdfplumber.open(str(path))
        self._words: dict[int, list[dict]] = {}

    def close(self) -> None:
        self._plumber.close()
        with PDFIUM_LOCK:
            self._pdf.close()

    def page_image(self, page: int) -> Image.Image:
        if page not in self._pages:
            with PDFIUM_LOCK:
                self._pages[page] = self._pdf[page - 1].render(scale=self.dpi / 72).to_pil().convert("RGB")
        return self._pages[page]

    def page_size(self, page: int) -> tuple[float, float]:
        with PDFIUM_LOCK:
            w, h = self._pdf[page - 1].get_size()
        return w, h

    def crop(self, box: Box, pad: float = 4) -> Image.Image:
        img = self.page_image(box.page)
        s = self.dpi / 72
        pw, ph = self.page_size(box.page)
        x0 = max(box.x - pad, 0) * s
        y0 = max(box.y - pad, 0) * s
        x1 = min(box.x1 + pad, pw) * s
        y1 = min(box.y1 + pad, ph) * s
        return img.crop((int(x0), int(y0), int(x1), int(y1)))

    def words(self, page: int) -> list[dict]:
        if page not in self._words:
            self._words[page] = self._plumber.pages[page - 1].extract_words(x_tolerance=1.5, y_tolerance=2)
        return self._words[page]

    def strip_caption(self, box: Box, kind: str, label: str | None) -> Box:
        """Cut a 'Figure N' / 'Table N' caption off the crop region: a caption below the
        graphic is cut from its first line down; one above is cut through its last line."""
        cap_re = FIG_CAPTION_RE if kind == "figure" else TABLE_CAPTION_RE
        ws = [w for w in self.words(box.page)
              if w["x1"] >= box.x - 2 and w["x0"] <= box.x1 + 2
              and box.y - 4 <= w["top"] <= box.y1 + 2]
        rows: list[list[dict]] = []
        for w in sorted(ws, key=lambda w: (w["top"], w["x0"])):
            if rows and abs(w["top"] - rows[-1][0]["top"]) <= 2:
                rows[-1].append(w)
            else:
                rows.append([w])
        for i, row in enumerate(rows):
            row.sort(key=lambda w: w["x0"])
            m = cap_re.match(clean_text(" ".join(w["text"] for w in row)))
            if not m or (label and m.group(1).lower().rstrip(".:") != label.lower().rstrip(".:")):
                continue
            top = min(w["top"] for w in row)
            rel = (top - box.y) / max(box.h, 1)
            if rel > 0.3:  # caption below the graphic
                return Box(box.page, box.x, box.y, box.w, max(top - box.y - 3, 10))
            # caption on top: follow its lines while the vertical gap stays line-like
            bottom = max(w["bottom"] for w in row)
            line_h = max(bottom - top, 6)
            for nxt in rows[i + 1:]:
                ntop = min(w["top"] for w in nxt)
                if ntop - bottom > 0.9 * line_h:
                    break
                bottom = max(w["bottom"] for w in nxt)
            new_y = bottom + 3
            if box.y1 - new_y > 20:
                return Box(box.page, box.x, new_y, box.w, box.y1 - new_y)
            return box
        return box


def is_blank(img: Image.Image) -> bool:
    if img.width < 8 or img.height < 8:
        return True
    return ImageStat.Stat(img.convert("L")).stddev[0] < 3


# ============================================================ probe (ground truth)

@dataclass
class Line:
    page: int
    text: str
    size: float
    bold: bool
    x0: float
    top: float
    words: int = 0
    bold_prefix: str = ""
    solo: bool = True  # only segment on its row (within its column)
    max_size: float = 0.0  # largest glyph (small-caps titles have big initials, small rest)


@dataclass
class PdfProbe:
    path: Path
    lines: list[Line] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)
    outline: list[tuple[int, str]] = field(default_factory=list)
    n_pages: int = 0

    @classmethod
    def load(cls, path: Path) -> "PdfProbe":
        probe = cls(path)
        with pdfplumber.open(str(path)) as pdf:
            probe.metadata = {k: v for k, v in (pdf.metadata or {}).items() if isinstance(v, str)}
            probe.n_pages = len(pdf.pages)
            for pno, page in enumerate(pdf.pages, start=1):
                probe.lines += _page_lines(page, pno)
        try:
            with PDFIUM_LOCK:
                pdf = pdfium.PdfDocument(str(path))
                probe.outline = [(item.level, item.title) for item in pdf.get_toc() if item.title]
                pdf.close()
        except Exception:
            probe.outline = []
        return probe

    # ---------------------------------------------------- derived views

    @cached_property
    def body_size(self) -> float:
        c: Counter = Counter()
        for ln in self.lines:
            c[round(ln.size * 2) / 2] += len(ln.text)
        return c.most_common(1)[0][0] if c else 10.0

    @cached_property
    def running_lines(self) -> set[str]:
        """Text repeated on ≥3 pages (headers/footers) or bare page numbers."""
        key = lambda t: re.sub(r"\d+", "#", t.lower()).strip()
        pages: dict[str, set[int]] = {}
        for ln in self.lines:
            pages.setdefault(key(ln.text), set()).add(ln.page)
        thresh = 3 if self.n_pages >= 4 else 99
        return {k for k, ps in pages.items() if len(ps) >= thresh} | {"#"}

    def is_running(self, ln: Line) -> bool:
        return re.sub(r"\d+", "#", ln.text.lower()).strip() in self.running_lines

    @cached_property
    def references_start(self) -> int | None:
        """Index into self.lines of the references heading (last match)."""
        idx = None
        for i, ln in enumerate(self.lines):
            if REF_HEAD_RE.match(ln.text.strip()) and ln.words <= 4:
                idx = i
        return idx

    @cached_property
    def appendix_start(self) -> int | None:
        """First appendix heading after the reference list, if any."""
        if self.references_start is None:
            return None
        for i in range(self.references_start + 1, len(self.lines)):
            ln = self.lines[i]
            t = ln.text.strip()
            if ln.words <= 8 and ln.solo and (
                    re.match(r"^(appendix|supplementary (material|information)|supporting information)\b", t, re.I)
                    or (t.isupper() and re.match(r"^[A-H]\.?\s+[A-Z]{3}", t) and ln.max_size >= self.body_size)):
                return i
        return None

    @cached_property
    def title_lines(self) -> list[Line]:
        p1 = [ln for ln in self.lines if ln.page == 1 and len(ln.text) > 3 and not self.is_running(ln)]
        if not p1:
            return []
        top = max(ln.max_size for ln in p1)
        out, started = [], False
        for ln in p1:
            if abs(ln.max_size - top) < 0.6:
                out.append(ln)
                started = True
            elif started:
                break
        return out

    @property
    def title(self) -> str:
        return " ".join(ln.text for ln in self.title_lines)

    def front_text(self, pages: int = 2) -> str:
        return " ".join(ln.text for ln in self.lines if ln.page <= pages)

    @cached_property
    def heading_candidates(self) -> list[str]:
        if len(self.outline) >= 3:
            heads = [t for lvl, t in self.outline]
            # drop the outline entry that is just the paper title
            return [h for h in heads if not (self.title and _close(h, self.title))]
        title_set = {id(ln) for ln in self.title_lines}
        end = len(self.lines)
        skip = range(0)  # the reference list itself; appendices after it are still scanned
        if self.references_start is not None:
            app = self.appendix_start
            skip = range(self.references_start, app if app is not None else len(self.lines))
        # skip the title/author block: everything on page 1 before the abstract label
        start = next((i for i, ln in enumerate(self.lines)
                      if ln.page <= 2 and re.match(r"^abstract\b", ln.text.strip(), re.I)), 0)
        out = []
        for i, ln in enumerate(self.lines[:end]):
            if i < start or i in skip:
                continue
            bp = ln.bold_prefix.strip()
            if bp and not NOT_HEADING_RE.match(bp) and not (ln.page == 1 and FRONT_LABEL_RE.match(bp)) and len(bp.split()) <= 10 and re.search(r"[A-Za-z]{3}", bp) \
                    and not FIG_CAPTION_RE.match(bp) and not TABLE_CAPTION_RE.match(bp) \
                    and not re.match(r"^(abstract|keywords|key words|proof|note|remark)\b", bp, re.I) \
                    and (bp.endswith((".", ":")) or re.match(r"^(\d+(\.\d+)*)\.?\s", bp)):
                out.append(bp.rstrip(".: "))
                continue
            t = ln.text.strip()
            if id(ln) in title_set or self.is_running(ln) or ln.words > 12 or len(t) < 3 or not ln.solo:
                continue
            if FIG_CAPTION_RE.match(t) or TABLE_CAPTION_RE.match(t) or not re.search(r"[A-Za-z]{3}", t):
                continue
            if t.endswith((",", ";")) or re.search(r"\b(et al|doi|http)", t, re.I):
                continue
            if NOT_HEADING_RE.match(t) or (ln.page == 1 and FRONT_LABEL_RE.match(t)):
                continue
            numbered = re.match(r"^(\d+(\.\d+)*|[IVX]+|[A-H](\.\d+)+)\.?\s+[A-Z]", t) \
                or (t.isupper() and re.match(r"^[A-H]\s+[A-Z]{3}", t))
            bigger = ln.size >= self.body_size + 0.8
            upper = t.isupper() and ln.words <= 6
            if (bigger and (ln.bold or numbered or ln.words <= 8)) or (ln.bold and (numbered or ln.words <= 6)) \
                    or (numbered and ln.size >= self.body_size and (ln.bold or upper)) or (upper and ln.bold) \
                    or (numbered and t.isupper() and ln.max_size >= self.body_size - 0.5):  # small-caps heads
                if t.lower().startswith(("abstract", "keywords", "key words")) or REF_HEAD_RE.match(t):
                    continue  # abstract → frontmatter; MyST rebuilds the reference list from citations
                out.append(t)
        return out

    def caption_labels(self, kind: str) -> list[str]:
        rx = FIG_CAPTION_RE if kind == "figure" else TABLE_CAPTION_RE
        seen: list[str] = []
        for ln in self.lines:
            m = rx.match(ln.text.strip())
            if not m:
                continue
            # require caption punctuation, or a bold label, to avoid in-text "Figure 3 shows…"
            if m.group(2) is None and not ln.bold:
                continue
            lab = m.group(1)
            if lab.upper().startswith("S"):
                continue  # supplementary items are counted separately/ignored
            if lab not in seen:
                seen.append(lab)
        return seen

    @cached_property
    def equation_numbers(self) -> list[str]:
        end = self.references_start if self.references_start is not None else len(self.lines)
        nums: list[str] = []
        for ln in self.lines[:end]:
            m = EQNUM_RE.search(ln.text)
            if not m:
                continue
            before = ln.text[: m.start()].rstrip()
            if re.search(r"(Eq|Eqs|Equation|equation|Eqn|and|see|in|of|from|by)\.?$", before):
                continue
            if m.group(1) not in nums:
                nums.append(m.group(1))
        # keep the longest run starting from 1 to avoid stray "(2019)"-like hits
        ints = sorted({int(re.match(r"\d+", n).group(0)) for n in nums})
        run = 0
        while run + 1 in ints:
            run += 1
        return [str(i) for i in range(1, run + 1)]

    @cached_property
    def reference_count(self) -> tuple[int, str]:
        """(count, method) for entries in the reference list(s). Papers with a supplement often
        have two lists (main text + supplement); entries in all of them are counted."""
        heads = [i for i, ln in enumerate(self.lines) if REF_HEAD_RE.match(ln.text.strip()) and ln.words <= 4]
        if not heads:
            return 0, "no references heading found"
        total, methods = 0, []
        for k, start in enumerate(heads):
            stop = heads[k + 1] if k + 1 < len(heads) else len(self.lines)
            lines = [ln for ln in self.lines[start + 1:stop] if not self.is_running(ln)]
            for i, ln in enumerate(lines):  # a section ends at an appendix-like heading
                if ln.words <= 6 and (re.match(r"^(appendix|supplementary|supporting information|a\s+appendix)\b", ln.text, re.I)
                                      or (ln.text.isupper() and re.match(r"^[A-H]\.?\s+[A-Z]{3}", ln.text))):
                    lines = lines[:i]
                    break
            n, method = self._count_entries(lines)
            total += n
            methods.append(method)
        method = methods[0] if len(set(methods)) == 1 else " + ".join(dict.fromkeys(methods))
        if len(heads) > 1:
            method += f", {len(heads)} lists"
        return total, method

    @staticmethod
    def _count_entries(lines: list[Line]) -> tuple[int, str]:
        bracket = {m.group(1) for ln in lines if (m := re.match(r"^\[(\d+)\]", ln.text))}
        if len(bracket) >= 3:
            return len(bracket), "numbered [n]"
        dotted = [int(m.group(1)) for ln in lines if (m := re.match(r"^(\d{1,3})\.\s+\S", ln.text))]
        if len(dotted) >= 3:
            ints = sorted(set(dotted))
            run = 0
            while run + 1 in ints:
                run += 1
            if run >= 3:
                return run, "numbered n."
        # author–year: an entry starts with "Surname, I." / "Surname I" after a line ending in '.'
        count, prev_end = 0, True
        for ln in lines:
            if prev_end and re.match(r"^[A-ZÀ-Ý][\w'’\-À-ÿ]+(?:\s[A-Z][\w'’\-]+)?,?\s+(?:[A-Z]\.|[A-Z][a-z]+|[A-Z]{1,3}\b)", ln.text):
                count += 1
            prev_end = ln.text.rstrip().endswith((".", ")")) or bool(re.search(r"(doi|https?)\S+$", ln.text))
        return count, "author–year heuristic (approximate)"

    def body_tokens(self) -> list[str]:
        """Word tokens of the running text, excluding headers/footers and the reference list."""
        end = self.references_start if self.references_start is not None else len(self.lines)
        text_parts = []
        for ln in self.lines[:end]:
            if self.is_running(ln):
                continue
            text_parts.append(ln.text)
        joined = "\n".join(text_parts)
        joined = re.sub(r"(\w)-\n(\w)", r"\1\2", joined)  # de-hyphenate line breaks
        return tokenize(joined)


# Bold fonts: named weights, plus TeX font families (CMBX, SFBX, LMRomanDemi, CMSSBX, …)
_BOLD = re.compile(r"bold|black|heavy|semibold|demi|medi|\.B$|-B$|BX\d*$|BX\d|CMB\d|SFB\w*\d", re.I)


def _page_lines(page, pno: int) -> list[Line]:
    """Column-aware lines built from words (pdfplumber's own line grouping merges columns and,
    with default tolerances, glues words together in tightly-kerned PDFs)."""
    words = page.extract_words(x_tolerance=1.5, y_tolerance=2, keep_blank_chars=False,
                               extra_attrs=["size", "fontname"])
    words.sort(key=lambda w: (w["top"], w["x0"]))
    # group by vertical overlap, not equal tops: small caps / superscripts sit a little lower/higher
    rows: list[list[dict]] = []
    span: list[float] = []  # [top, bottom] of the current row
    for w in words:
        if rows:
            ov = min(span[1], w["bottom"]) - max(span[0], w["top"])
            h = min(w["bottom"] - w["top"], span[1] - span[0])
            if ov > 0.5 * h and w["top"] - rows[-1][0]["top"] <= max(4.0, 0.4 * h):
                rows[-1].append(w)
                span = [min(span[0], w["top"]), max(span[1], w["bottom"])]
                continue
        rows.append([w])
        span = [w["top"], w["bottom"]]
    segs: list[list[dict]] = []
    for row in rows:
        row.sort(key=lambda w: w["x0"])
        cur = [row[0]]
        for w in row[1:]:
            gap = w["x0"] - cur[-1]["x1"]
            # a lone section number ("1", "2.3", "IV.") keeps the heading text that follows it
            numbered_head = len(cur) == 1 and re.fullmatch(r"(\d+(\.\d+)*|[IVX]+)\.?", cur[0]["text"]) \
                and gap < 40
            if gap > max(9.0, 1.1 * float(w["size"])) and not numbered_head:
                segs.append(cur)
                cur = [w]
            else:
                cur.append(w)
        segs.append(cur)

    mid = float(page.width) / 2

    def col(seg) -> str:
        x0, x1 = seg[0]["x0"], seg[-1]["x1"]
        if x1 <= mid + 6:
            return "L"
        if x0 >= mid - 6:
            return "R"
        return "S"

    cols = [col(s) for s in segs]
    two_col = sum(1 for c, s in zip(cols, segs) if c == "L" and len(s) >= 4) >= 6 and \
        sum(1 for c, s in zip(cols, segs) if c == "R" and len(s) >= 4) >= 6
    if two_col:
        # the column region starts at the first long line of running text; anything above
        # it (title, multi-column author blocks) is read top-to-bottom as a header region
        col_tops = [s[0]["top"] for c, s in zip(cols, segs) if c != "S" and len(s) >= 6]
        first_col = min(col_tops) if col_tops else 0
        cols = ["S" if s[0]["top"] < first_col - 1 else c for c, s in zip(cols, segs)]
        order = sorted(range(len(segs)), key=lambda i: (
            (0 if segs[i][0]["top"] < first_col else 3) if cols[i] == "S" else (1 if cols[i] == "L" else 2),
            segs[i][0]["top"], segs[i][0]["x0"]))
    else:
        order = sorted(range(len(segs)), key=lambda i: (segs[i][0]["top"], segs[i][0]["x0"]))

    # segments sharing a row within the same column are table cells, not headings
    row_peers: dict[int, int] = {}
    for i, s in enumerate(segs):
        row_peers[i] = sum(1 for j, t in enumerate(segs)
                           if j != i and abs(t[0]["top"] - s[0]["top"]) <= 2 and cols[j] == cols[i])

    out: list[Line] = []
    for i in order:
        seg = segs[i]
        # words that touch (gap < 0.8pt) are one word split by a font/size change, e.g. small caps
        parts = [seg[0]["text"]]
        for prev, w in zip(seg, seg[1:]):
            parts.append(("" if w["x0"] - prev["x1"] < 0.12 * float(w["size"]) else " ") + w["text"])
        text = clean_text("".join(parts))
        sizes = [float(w["size"]) for w in seg for _ in w["text"]]  # weight by characters
        bold_flags = [bool(_BOLD.search(w.get("fontname", ""))) for w in seg]
        nbold = sum(len(w["text"]) for w, b in zip(seg, bold_flags) if b)
        ln = Line(pno, text, statistics.median(sizes), nbold / max(sum(len(w["text"]) for w in seg), 1) > 0.8,
                  seg[0]["x0"], seg[0]["top"], len(text.split()))
        ln.max_size = max(sizes)
        # run-in heading: a bold prefix followed by regular text on the same line
        k = 0
        while k < len(seg) and bold_flags[k]:
            k += 1
        ln.bold_prefix = clean_text(" ".join(w["text"] for w in seg[:k])) if 0 < k < len(seg) else ""
        ln.solo = row_peers[i] == 0
        out.append(ln)
    return out


def tokenize(s: str) -> list[str]:
    s = clean_text(s).lower()
    return [t for t in re.findall(r"[a-z0-9]+", s) if len(t) >= 2]


def _close(a: str, b: str) -> bool:
    from rapidfuzz import fuzz
    return fuzz.ratio(a.lower(), b.lower()) >= 85
