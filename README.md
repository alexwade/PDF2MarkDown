# PDF2MarkDown

**Convert scholarly PDFs to [MyST Markdown](https://mystmd.org), and measure how faithfully each one was converted.**

`pdf2myst` runs a PDF through [GROBID](https://github.com/grobidOrg/grobid) and writes a standard MyST project: `article.md`, `references.bib`, cropped figures and `myst.yml`. It then produces a **fidelity report**. Element by element (title, authors, affiliations, abstract, sections, body text, figures, tables, equations, references, citations…), the report shows what survived the conversion and what didn't. It is checked against the PDF itself, not against GROBID's own output.

The goal is to **test PDF → MyST conversion**: to see where it works, where it breaks, and by how much. A local viewer puts the original PDF beside the rendered MyST, with the report underneath. You can drop any PDF on it to convert it.

![Viewer: original PDF on the left, rendered MyST on the right](docs/viewer.png)

---

## Contents

- [How it works](#how-it-works)
- [Quick start](#quick-start)
- [Requirements](#requirements)
- [Usage](#usage): [convert](#convert-pdfs) · [view](#the-viewer)
- [Output](#output)
- [The fidelity report](#the-fidelity-report)
- [Example results](#example-results)
- [GROBID notes](#grobid-notes)
- [Troubleshooting](#troubleshooting)
- [Known limitations](#known-limitations)
- [Repository layout](#repository-layout)
- [Development](#development)
- [Roadmap](#roadmap)
- [Licence](#licence)

---

## How it works

```mermaid
flowchart LR
    PDF[/PDF/] --> G["GROBID 0.9.1<br/>(Docker)"]
    G -->|TEI XML + coordinates| P["tei.py<br/>document model"]
    P --> W["myst.py<br/>MyST writer"]
    PDF -->|page renders| W
    W --> M["myst/<br/>article.md · references.bib<br/>figures/ · myst.yml"]
    M --> V["validate.py<br/>myst build --site"]
    PDF -->|text layer, pdfplumber| F["fidelity.py<br/>independent PDF probe"]
    M --> F
    V --> F
    F --> R["fidelity.md / .json"]
    M --> S["pdf2myst serve<br/>viewer"]
    R --> S
```

1. **GROBID** extracts the structure: header metadata, sections, paragraphs, citation callouts, figures, tables, formulas, footnotes and the parsed reference list. Each item comes with PDF coordinates. Crossref consolidation (on by default) adds DOIs.
2. **The MyST writer** produces standard MyST: frontmatter, headings, paragraphs, citations (`[@key]`) and cross-references. It crops figures, image-only tables and display equations from the PDF pages at 200 dpi, and writes `references.bib`.
3. **Validation** runs `myst build --site`. That parses the article, validates the frontmatter, and resolves cross-references and citations.
4. **The fidelity checker** reads the PDF's text layer separately with pdfplumber. It handles multi-column layouts, small caps, running headers and footers, and multiple reference lists. It compares that independent read with what was emitted and grades each element ✅ ⚠️ ❌.

## Quick start

### With Docker

Docker Desktop needs at least 6–8 GB of memory (Settings → Resources), because GROBID 0.9's models need about 4 GB.

```bash
git clone https://github.com/alexwade/PDF2MarkDown.git && cd PDF2MarkDown
docker compose up -d grobid                     # pulls grobid/grobid:0.9.1-crf (~0.5 GB, arm64 + amd64)
docker compose ps                               # wait for "healthy" (~30–60 s)

examples/fetch-examples.sh                      # four CC BY sample papers
docker compose run --rm pdf2myst convert examples/ -o out
open out/index.md                               # summary; per-paper detail in out/<paper>/fidelity.md
```

### With local Python (needed for the viewer)

```bash
docker compose up -d grobid
python3 -m venv .venv && .venv/bin/pip install -e '.[test]'
npm install -g mystmd                           # validates and renders MyST

examples/fetch-examples.sh
.venv/bin/pdf2myst convert examples/ -o out
.venv/bin/pdf2myst serve -o out --open          # http://127.0.0.1:8765
```

## Requirements

| Component | Version | Needed for |
|---|---|---|
| Docker | Desktop with ≥ 6 GB RAM | GROBID |
| GROBID | `grobid/grobid:0.9.1-crf` (official image, pulled by compose) | PDF → TEI |
| Python | ≥ 3.10 | the `pdf2myst` CLI. Dependencies: requests, lxml, PyYAML, pypdfium2, pdfplumber, Pillow, rapidfuzz |
| mystmd | ≥ 1.13 (`npm i -g mystmd`) | validation and the viewer's rendering. Included in the Docker image |

## Usage

### Convert PDFs

```
pdf2myst convert INPUT... [-o OUT]

  INPUT                        PDF files, or folders of PDFs
  -o, --out DIR                output folder (default: out)
  --grobid-url URL             default http://localhost:8070 (env GROBID_URL)
  --equations image|latex      display equations as cropped images (default, faithful)
                               or LaTeX rebuilt from GROBID's text (editable, needs review)
  --tables auto|image|structured
                               list-table from GROBID's cells when the grid is clean (auto),
                               always a cropped image, or always a list-table
  --license SPDX               licence for the frontmatter, e.g. CC-BY-4.0
                               (default: detected from the PDF)
  --split-subtitle             split "Title: Subtitle" into title + subtitle
  --no-consolidate             skip Crossref lookups (faster, fewer DOIs)
  --no-provenance-note         omit the "About this version" note
  --validate myst|none         run `myst build --site` (default: myst)
  --reuse-tei                  redo conversion and report from a saved grobid.tei.xml
  --dpi N                      crop resolution (default 200)
```

### The viewer

```bash
pdf2myst serve [-o out] [--port 8765] [--grobid-url URL] [--open]
```

The viewer is a single local page, served on `127.0.0.1` only.

- **Thumbnail strip:** every converted paper in `out/`, with its fidelity score. Click one to load it.
- **Left pane:** the original PDF.
- **Right pane:** the MyST, rendered from the tree that `myst build --site` produces. Numbered citations, the reference list, cross-references, figures, tables and math (KaTeX) all appear. **Source** shows the raw `article.md`.
- **Fidelity report:** below the panes; each row expands for details.
- **Drop a PDF** on the left pane, or click **Add a PDF**. It displays immediately while the pipeline runs with live progress, then joins the strip. Uploads are kept in `out/_uploads/`.

![Fidelity report in the viewer](docs/fidelity-report.png)

You can also preview a converted project with mystmd itself: `cd out/<paper>/myst && myst start`.

## Output

```
out/
├── index.md / index.json            # one row per paper: score + ✅ ⚠️ ❌ per element
├── _uploads/                        # PDFs dropped into the viewer
└── <paper-slug>/
    ├── source.pdf                   # copy of the input
    ├── grobid.tei.xml               # raw GROBID output (--reuse-tei)
    ├── fidelity.md / fidelity.json  # the report
    └── myst/                        # ← the MyST project
        ├── article.md
        ├── references.bib
        ├── myst.yml
        ├── figures/                 # fig-N.png, tbl-N.png, eq-N.png
        └── _build/                  # mystmd site build (used by the viewer)
```

What's in `article.md`:

| Part | MyST |
|---|---|
| Metadata | YAML frontmatter: `title`, `subtitle`, `abstract`, `authors` (`orcid`, `email`, `corresponding`, `affiliations`), `affiliations`, `keywords`, `license` (SPDX), `date`, `bibliography` |
| Provenance | `:::{note} About this version`: source DOI and GROBID version |
| Sections | `## 1 Introduction`, `### 1.1 …`: numbering as in the PDF |
| Citations | `[@key]`, `[@a; @b]` or narrative `@key` → `references.bib` (with DOIs where found) |
| Figures | `:::{figure} figures/fig-1.png` with `:label:`, `:alt:` and the caption (its own "Fig. 1." prefix removed) |
| Tables | `:::{list-table}` with `:header-rows: 1`, or a cropped image with `:kind: table` |
| Equations | `{image}` with `:label: eq-N` and the formula text as alt text, or a `{math}` block |
| Cross-references | `[Fig. 2](#fig-2)`: original wording, now a link |
| Footnotes | `[^n]` |

## The fidelity report

Each element gets ✅ ok, ⚠️ partial, ❌ fail, ➖ n/a or ℹ️ info. The **score** is the mean over graded elements, with ok = 1, partial = ½ and fail = 0. The PDF side always comes from pdfplumber's independent read.

| Element | Measured in the PDF by | Flags |
|---|---|---|
| Title | Largest glyphs on page 1, plus PDF metadata | Low similarity; text merged in (banners, notices) |
| Subtitle | `Title: Subtitle` pattern | Info only; see `--split-subtitle` |
| Authors | Surnames on pages 1–2; person-like names in the author block | Missing authors, organisations extracted as people |
| Affiliations | Institution strings on pages 1–2 | None extracted; authors not linked to one |
| Abstract | Text after "Abstract" | Truncated, merged or mismatched |
| Keywords | "Keywords / Index terms" | Label present, nothing extracted |
| Section headings | PDF bookmarks; otherwise size, bold, numbering, small caps, run-in bold heads, appendix headings (ignores theorem labels, CRediT roles, journal sidebars) | Low recall or precision; lists missing and extra headings |
| Body text | Running text without headers, footers or references, compared as 5-word shingles | Coverage < 93% (partial) or < 80% (fail); shows the longest dropped passages |
| Figures & images | `Figure N` / `Fig. N` caption labels | Uncaptured figures, blank or tiny crops, empty captions |
| Tables | `Table N` caption labels | As for figures; notes list-table vs image |
| Equations | Right-aligned `(N)` numbers | Missing numbered equations; LaTeX mode is always ⚠️ |
| References | `[n]`, `n.` or author–year entries, across all reference lists | Count off by > 5%; unparsed entries; entries never cited (MyST lists only cited references) |
| In-text citations | GROBID callouts | Callouts not linked to an entry |
| Cross-references | Figure, table and equation callouts | Unlinked callouts |
| Footnotes | Footnote callouts | Unlinked callouts |
| Back matter | Acknowledgements, funding, data availability, appendix | Present in the PDF, missing from the output |
| Metadata & licence | Licence statement in the PDF text (mapped to SPDX) | Stated in the PDF but not emitted, or emitted differently |
| Validation | `myst build --site` | Errors (fail) or warnings (partial) |

These are heuristics, so read a ❌ as "go and look". The viewer puts the PDF beside the output for exactly that. Scanned PDFs have no text layer and need OCR first.

## Example results

All example papers are **CC BY 4.0**; `examples/fetch-examples.sh` downloads them. They were converted with **GROBID 0.8.2**, and scores are expected to rise with 0.9.1, which adds extraction of figures, tables and equations from appendices.

| Paper | Source | Pages | Score | What the report caught |
|---|---|---|---|---|
| Stochastic Failure Dynamics in a Model Peptidoglycan Mesh… | arXiv [2611.34610](https://arxiv.org/abs/2611.34610) | 43 | 89 | 51/51 references; figures and equations matched |
| Robustness and Performance of Linear Solvers for Cardiovascular FSI | arXiv [2611.38580](https://arxiv.org/abs/2611.38580) | 24 | 83 | 36/36 references; rebuilt tables need checking |
| Epidemic reproduction numbers in spatial networks | PLOS Comput Biol [10.1371/journal.pcbi.1014947](https://doi.org/10.1371/journal.pcbi.1014947) | 19 | 73 | No affiliations extracted; 35/36 numbered equations |
| Bayesian Neural Factor Copula Model for Spatial Data | arXiv [2611.36610](https://arxiv.org/abs/2611.36610) | 81 | 69 | Both tables missed; only 41% of author–year citations linked |

All four pass `myst build --site`.

## GROBID notes

- **Image:** `grobid/grobid:0.9.1-crf`, the official multi-arch image on Docker Hub. This repo doesn't ship its own GROBID image; compose pulls the pinned tag.
- **What 0.9.x adds:** native **arm64** images, so Apple Silicon no longer needs emulation; retrained models; figures, tables and equations from appendices; and URL extraction from PDF annotations. 0.9.1 makes output deterministic (pdfalto 0.6.2) and adds rootless images. The image includes `curl`, so the compose healthcheck works.
- **Deep-learning models:** `GROBID_IMAGE=grobid/grobid:0.9.1-full docker compose up -d grobid` gives somewhat better accuracy, but the image is amd64-only, about 15 GB, and slow without a GPU.
- **Crossref:** for heavy use, set a polite-pool `mailto` in GROBID's `grobid.yaml`, or pass `--no-consolidate`.
- **Another port:** `GROBID_PORT=8071 docker compose up -d grobid`, then pass `--grobid-url http://localhost:8071`.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| GROBID container exits with **137** at start | Out of memory. Give Docker Desktop 6–8 GB |
| `port is already allocated` on 8070 | Another GROBID is running. Use `GROBID_PORT=8071` and `--grobid-url` |
| `GROBID not reachable` | Wait for `docker compose ps` to show *healthy*; the first start takes 30–60 s |
| HTTP 503 from GROBID | It's busy; pdf2myst retries with back-off automatically |
| Viewer pane says *mystmd is not installed* | `npm install -g mystmd`, and make sure `myst` is on the `PATH` of the shell that runs `pdf2myst serve` |
| First view of a paper takes ~30 s | mystmd downloads its site template on the first build; later views are instant |
| `myst build --html` fails | A known issue in mystmd's theme renderer, unrelated to the content. pdf2myst uses `--site` |

## Known limitations

- **Inline math** in running text comes out as plain Unicode (`x i ∈ R G`), because GROBID doesn't mark it up. Display equations are images, or best-effort LaTeX.
- **Run-in bold headings** ("**Overview.** The model…") stay inside paragraphs.
- **Text styling:** most bold and italic is lost.
- **Figure crops** use GROBID's regions; check them in the viewer. Figures GROBID misses are reported, not recovered.
- **Rebuilt tables** come from GROBID's cell grid, which can be garbled for complex tables. Use `--tables image` when it is.
- **Supplementary items** (Figure S1, Table S2) aren't counted.

## Repository layout

```
PDF2MarkDown/
├── src/pdf2myst/
│   ├── cli.py          # `pdf2myst convert` / `pdf2myst serve`
│   ├── grobid.py       # GROBID REST client
│   ├── tei.py          # TEI XML → document model
│   ├── model.py        # dataclasses: Document, Figure, Formula, BibEntry, …
│   ├── myst.py         # MyST + BibTeX writer, figure/equation crops
│   ├── licence.py      # licence statement → SPDX id
│   ├── pdf.py          # pypdfium2 rendering; pdfplumber probe (columns, small caps, captions)
│   ├── fidelity.py     # per-element checks and report writer
│   ├── validate.py     # mystmd validation
│   ├── server.py       # local viewer server (stdlib only)
│   └── web/viewer.html # viewer page (MyST AST renderer)
├── tests/              # offline tests (TEI fixture → MyST, licence mapping)
├── docs/               # screenshots
├── examples/           # fetch-examples.sh downloads CC BY sample PDFs (not committed)
├── .github/workflows/  # CI: offline tests on Python 3.10 and 3.12
├── Dockerfile          # converter image: Python + pdf2myst + mystmd
├── docker-compose.yml  # grobid + pdf2myst
├── LICENSE             # Apache-2.0
└── pyproject.toml
```

## Development

```bash
.venv/bin/pip install -e '.[test]'
.venv/bin/python -m pytest -q                                  # offline: no GROBID needed
.venv/bin/pdf2myst convert examples/ -o out --reuse-tei        # iterate on writer/report without GROBID
docker build -t pdf2myst:dev .                                  # converter image
```

`--reuse-tei` is the fast loop. Once GROBID has run, changes to the writer, the PDF probe or the report re-run in seconds.

**Concurrency note:** pdfium isn't thread-safe. Every pypdfium2 call goes through `pdf.PDFIUM_LOCK`, so keep it that way if you add rendering code to the server.

**Examples policy:** use only CC BY (or CC0) papers as examples and in screenshots, never ND (no-derivatives) licences, since the outputs are derivatives.

## Roadmap

- [ ] Re-run the examples on GROBID 0.9.1 and compare scores with 0.8.2
- [ ] Optional LaTeX OCR for display equations, so they're editable rather than images
- [ ] Recover run-in headings from bold spans in the PDF
- [ ] A batch report across many papers (score distributions per element)
- [ ] An HTML version of `fidelity.md` for sharing without the viewer

## Licence

Copyright 2026 Alex Wade. Licensed under the [Apache License, Version 2.0](LICENSE).

Third-party components keep their own licences:

- GROBID: Apache-2.0
- mystmd: MIT
- pdfplumber: MIT
- pypdfium2: Apache-2.0 / BSD-3-Clause
- KaTeX: MIT, loaded from cdnjs by the viewer

The example papers and the paper shown in the screenshots are CC BY 4.0 and belong to their authors.
