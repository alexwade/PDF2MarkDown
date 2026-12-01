# Radial

**Turn scholarly PDFs into MyST Markdown publications for [The Stacks](https://thestacks.org), and measure how faithfully each one was converted.**

Radial runs a PDF through [GROBID](https://github.com/grobidOrg/grobid) and writes a MyST project that The Stacks' publishing CLI, [`raven`](https://github.com/Astera-org/raven), accepts. It then produces a **fidelity report**: element by element (title, authors, affiliations, abstract, sections, body text, figures, tables, equations, references, citations…), it shows what survived the conversion and what didn't. The report is checked against the PDF itself, not against GROBID's own output.

A local viewer shows the original PDF beside the rendered MyST, with the report underneath. You can drop any PDF on it to convert it.

![Radial viewer: original PDF on the left, rendered MyST on the right](docs/viewer.png)

---

## Contents

- [How it works](#how-it-works)
- [Quick start](#quick-start)
- [Requirements](#requirements)
- [Usage](#usage): [convert](#convert-pdfs) · [view](#the-viewer) · [publish](#publish-to-the-stacks)
- [Output](#output)
- [The fidelity report](#the-fidelity-report)
- [Example results](#example-results)
- [GROBID notes](#grobid-notes)
- [Troubleshooting](#troubleshooting)
- [Known limitations](#known-limitations)
- [Repository layout](#repository-layout)
- [Development](#development)
- [Status and roadmap](#status-and-roadmap)

---

## How it works

```mermaid
flowchart LR
    PDF[/PDF/] --> G["GROBID 0.9.1<br/>(Docker)"]
    G -->|TEI XML + coordinates| P["tei.py<br/>document model"]
    P --> W["myst.py<br/>MyST writer"]
    PDF -->|page renders| W
    W --> PUB["publication/<br/>article.md · references.bib<br/>figures/ · myst.yml"]
    PUB --> V["validate.py<br/>myst build · raven --dry-run"]
    PDF -->|text layer, pdfplumber| F["fidelity.py<br/>independent PDF probe"]
    PUB --> F
    V --> F
    F --> R["fidelity.md / .json"]
    PUB --> S["radial serve<br/>viewer"]
    R --> S
    PUB -.->|raven pubs create| STACKS[(The Stacks)]
```

1. **GROBID** extracts the structure: header metadata, sections, paragraphs, citation callouts, figures, tables, formulas, footnotes and the parsed reference list. Each item comes with PDF coordinates. Crossref consolidation (on by default) adds DOIs.
2. **The MyST writer** emits frontmatter in the fields Raven's importer reads, along with headings, paragraphs, citations (`[@key]`) and cross-references. It crops figures, image-only tables and display equations from the PDF pages at 200 dpi and writes `references.bib`.
3. **Validation** runs `myst build --site`, which parses the article, validates the frontmatter and resolves references, and `raven pubs create --dry-run`, which validates locally and creates nothing on the server.
4. **The fidelity checker** reads the PDF's text layer separately with pdfplumber. It handles multi-column layouts, small caps, running headers and footers, and reference lists. It compares that independent read with what was emitted and grades each element ✅ ⚠️ ❌.

## Quick start

### With Docker

Docker Desktop needs at least 6–8 GB of memory (Settings → Resources), because GROBID 0.9's models need about 4 GB.

```bash
git clone https://github.com/alexwade/PDF2MarkDown.git && cd PDF2MarkDown
docker compose up -d grobid                     # pulls grobid/grobid:0.9.1-crf (~0.5 GB, arm64 + amd64)
docker compose ps                               # wait for "healthy" (~30–60 s)

mkdir -p papers && cp ~/Downloads/paper.pdf papers/
docker compose run --rm radial convert papers/ -o out
open out/index.md                               # summary; per-paper detail in out/<paper>/fidelity.md
```

### With local Python (needed for the viewer)

```bash
docker compose up -d grobid
python3 -m venv .venv && .venv/bin/pip install -e '.[test]'
npm install -g mystmd                           # renders and validates MyST

examples/fetch-examples.sh                      # two sample papers from arXiv
.venv/bin/radial convert examples/ -o out --validate myst,raven
.venv/bin/radial serve -o out --open            # http://127.0.0.1:8765
```

## Requirements

| Component | Version | Needed for |
|---|---|---|
| Docker | Desktop with ≥ 6 GB RAM | GROBID |
| GROBID | `grobid/grobid:0.9.1-crf` (official image, pulled by compose) | PDF → TEI |
| Python | ≥ 3.10 | the `radial` CLI. Dependencies: requests, lxml, PyYAML, pypdfium2, pdfplumber, Pillow, rapidfuzz |
| mystmd | ≥ 1.13 (`npm i -g mystmd`) | `--validate myst` and the viewer's rendering. Included in the Docker image |
| raven | [releases](https://github.com/Astera-org/raven/releases) | `--validate raven` and publishing (optional) |

## Usage

### Convert PDFs

```
radial convert INPUT... [-o OUT]

  INPUT                        PDF files, or folders of PDFs
  -o, --out DIR                output folder (default: out)
  --grobid-url URL             default http://localhost:8070 (env GROBID_URL)
  --equations image|latex      display equations as cropped images (default, faithful)
                               or LaTeX rebuilt from GROBID's text (editable, needs review)
  --tables auto|image|structured
                               list-table from GROBID's cells when the grid is clean (auto),
                               always a cropped image, or always a list-table
  --pub-type TYPE              Stacks publication type added as the first keyword
                               (Result, Method, Idea, Observation, Perspective, …)
  --license CC-BY-4.0|CC0-1.0  set the licence; only if you hold the rights
  --split-subtitle             split "Title: Subtitle" into title + subtitle
  --no-consolidate             skip Crossref lookups (faster, fewer DOIs)
  --no-provenance-note         omit the "About this version" note
  --validate myst,raven|none   external validation (default: myst)
  --reuse-tei                  redo conversion and report from a saved grobid.tei.xml
  --dpi N                      crop resolution (default 200)
```

### The viewer

```bash
radial serve [-o out] [--port 8765] [--grobid-url URL] [--open]
```

The viewer is a single page in The Stacks' visual style, served on `127.0.0.1` only.

- **Thumbnail strip:** every converted paper in `out/`, with its fidelity score. Click one to load it.
- **Left pane:** the original PDF.
- **Right pane:** the MyST, rendered from the tree that `myst build --site` produces, the same tree The Stacks renders. Numbered citations, the reference list, cross-references, figures, tables and math all appear. **Source** shows the raw `article.md`.
- **Fidelity report:** below the panes; each row expands for details.
- **Drop a PDF** on the left pane, or click **Add a PDF**. It displays immediately while the pipeline runs with live progress, then joins the strip. Uploads are kept in `out/_uploads/`.

![Fidelity report in the viewer](docs/fidelity-report.png)

### Publish to The Stacks

Publishing registers DOIs and can't be undone. Work through these steps, and check the fidelity report first.

```bash
cd out/<paper>/publication
raven auth login                                   # in a real terminal
raven pubs create . --page article.md --dry-run    # local validation
raven pubs create . --page article.md              # creates a private draft
raven pubs push   . --page article.md              # after edits
raven pubs publish . --page article.md --dry-run   # then publish only when sure
```

- **Rights:** The Stacks publishes only CC-BY-4.0 or CC0-1.0. Most PDFs don't qualify: bioRxiv often uses CC BY-NC-ND, and journal PDFs are usually all rights reserved. Radial writes `license:` only when it finds a compatible licence in the source, or when you pass `--license`. The report flags restrictive licences.
- **Byline:** authors appear on it only if they match a Stacks user by ORCID or email.
- **References:** The Stacks builds the reference list from cited works only. The report lists bibliography entries that are never cited, because they will be dropped.

## Output

```
out/
├── index.md / index.json            # one row per paper: score + ✅ ⚠️ ❌ per element
├── _uploads/                        # PDFs dropped into the viewer
└── <paper-slug>/
    ├── source.pdf                   # copy of the input
    ├── grobid.tei.xml               # raw GROBID output (--reuse-tei)
    ├── fidelity.md / fidelity.json  # the report
    └── publication/                 # ← the MyST project for raven
        ├── article.md
        ├── references.bib
        ├── myst.yml
        ├── figures/                 # fig-N.png, tbl-N.png, eq-N.png
        └── _build/                  # mystmd site build (used by the viewer; ignored by raven)
```

What's in `article.md`:

| Part | MyST |
|---|---|
| Metadata | YAML frontmatter: `title`, `subtitle`, `abstract` (shown as **Purpose** on The Stacks), `authors` (`orcid`, `email`, `corresponding`, `affiliations`), `affiliations`, `keywords` (which become Stacks tags), `license`, `date`, `bibliography` |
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
| Title | Largest glyphs on page 1, plus PDF metadata | Low similarity; text merged in (banners, permission notices) |
| Subtitle | `Title: Subtitle` pattern | Info only; see `--split-subtitle` |
| Authors | Surnames on pages 1–2; person-like names in the author block | Missing authors, organisations extracted as people |
| Affiliations | Institution strings on pages 1–2 | None extracted; authors not linked to one |
| Abstract | Text after "Abstract" | Truncated, merged or mismatched |
| Keywords | "Keywords / Index terms" | Label present, nothing extracted |
| Section headings | PDF bookmarks; otherwise size, bold, numbering, small caps, run-in bold heads, appendix headings | Low recall or precision; lists missing and extra headings |
| Body text | Running text without headers, footers or references, compared as 5-word shingles | Coverage < 93% (partial) or < 80% (fail); shows the longest dropped passages |
| Figures & images | `Figure N` / `Fig. N` caption labels | Uncaptured figures, blank or tiny crops, empty captions |
| Tables | `Table N` caption labels | As for figures; notes list-table vs image |
| Equations | Right-aligned `(N)` numbers | Missing numbered equations; LaTeX mode is always ⚠️ |
| References | `[n]`, `n.` or author–year entries (approximate) | Count off by > 5%; unparsed or uncited entries |
| In-text citations | GROBID callouts | Callouts not linked to an entry |
| Cross-references | Figure, table and equation callouts | Unlinked callouts |
| Footnotes | Footnote callouts | Unlinked callouts |
| Back matter | Acknowledgements, funding, data availability, appendix | Present in the PDF, missing from the output |
| Metadata & licence | Licence statements in the PDF text | NC/ND/SA terms, or no licence |
| Validation | `myst build --site`, `raven --dry-run` | Errors (fail) or warnings (partial) |

These are heuristics, so read a ❌ as "go and look". The viewer puts the PDF beside the output for exactly that. Scanned PDFs have no text layer and need OCR first.

## Example results

These are four test papers, converted with **GROBID 0.8.2**. Only the two arXiv papers can be downloaded with `examples/fetch-examples.sh`; the other two PDFs aren't redistributed here. Scores are expected to rise with 0.9.1, which adds extraction of figures, tables and equations from appendices.

| Paper | Layout | Score | What the report caught |
|---|---|---|---|
| Attention Is All You Need (arXiv 1706.03762) | NeurIPS, 1 column | 85 | Google's permission notice merged into the title; "Google Brain" extracted as an author; Illia Polosukhin missing |
| Counterfactual framework… (bioRxiv) | LNCS, 1 column | 79 | Figure 3 and Table 4 missed; run-in bold subheadings flattened; licence is CC-BY-NC-ND, so it can't go on The Stacks |
| WSDM Cup 2016 | ACM, 2 columns | 68 | No affiliations; results table missed |
| An Image is Worth 16x16 Words (arXiv 2010.11929) | ICLR, small caps | 56 | 9 of 13 figures and 7 of 8 numbered equations missed (mostly in the appendix) |

All four pass `myst build` and `raven pubs create --dry-run`.

## GROBID notes

- **Image:** `grobid/grobid:0.9.1-crf`, the official multi-arch image on Docker Hub. This repo doesn't ship its own GROBID image; compose pulls the pinned tag. (The images moved from `lfoppiano/grobid` to the official `grobid/` organisation.)
- **What 0.9.x adds:** native **arm64** images, so Apple Silicon no longer needs emulation; retrained models; figures, tables and equations from appendices; and URL extraction from PDF annotations. 0.9.1 makes output deterministic (pdfalto 0.6.2) and adds rootless images. The image now includes `curl`, so the compose healthcheck works.
- **Deep-learning models:** `GROBID_IMAGE=grobid/grobid:0.9.1-full docker compose up -d grobid` gives somewhat better accuracy, but the image is amd64-only, about 15 GB, and slow without a GPU.
- **Crossref:** for heavy use, set a polite-pool `mailto` in GROBID's `grobid.yaml`, or pass `--no-consolidate`.
- **Another port:** `GROBID_PORT=8071 docker compose up -d grobid`, then pass `--grobid-url http://localhost:8071`.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| GROBID container exits with **137** at start | Out of memory. Give Docker Desktop 6–8 GB |
| `port is already allocated` on 8070 | Another GROBID is running. Use `GROBID_PORT=8071` and `--grobid-url` |
| `GROBID not reachable` | Wait for `docker compose ps` to show *healthy*; the first start takes 30–60 s |
| HTTP 503 from GROBID | It's busy; radial retries with back-off automatically |
| Viewer pane says *mystmd is not installed* | `npm install -g mystmd`, and make sure `myst` is on the `PATH` of the shell that runs `radial serve` |
| First view of a paper takes ~30 s | mystmd downloads its site template on the first build; later views are instant |
| `myst build --html` fails | A known issue in mystmd's theme renderer, unrelated to the content. Radial uses `--site` |
| `raven` validation shows *n/a* | Not installed, or not logged in for non-dry-run commands |

## Known limitations

- **Inline math** in running text comes out as plain Unicode (`x i ∈ R G`), because GROBID doesn't mark it up. Display equations are images, or best-effort LaTeX.
- **Run-in bold headings** ("**Overview.** The model…") stay inside paragraphs.
- **Text styling:** most bold and italic is lost.
- **Figure crops** use GROBID's regions; check them in the viewer. Figures GROBID misses are reported, not recovered.
- **Rebuilt tables** come from GROBID's cell grid, which can be garbled for complex tables. Use `--tables image` when it is.
- **Supplementary items** (Figure S1, Table S2) aren't counted.

## Repository layout

```
radial/
├── src/radial/
│   ├── cli.py          # `radial convert` / `radial serve`
│   ├── grobid.py       # GROBID REST client
│   ├── tei.py          # TEI XML → document model
│   ├── model.py        # dataclasses: Document, Figure, Formula, BibEntry, …
│   ├── myst.py         # MyST + BibTeX writer, figure/equation crops
│   ├── pdf.py          # pypdfium2 rendering; pdfplumber probe (columns, small caps, captions)
│   ├── fidelity.py     # per-element checks and report writer
│   ├── validate.py     # mystmd and raven validation
│   ├── server.py       # local viewer server (stdlib only)
│   └── web/viewer.html # viewer page (The Stacks styling, MyST AST renderer)
├── tests/              # offline tests (TEI fixture → MyST)
├── docs/               # screenshots
├── examples/           # fetch-examples.sh downloads sample PDFs (not committed)
├── .github/workflows/  # CI: offline tests on Python 3.10 and 3.12
├── Dockerfile          # converter image: Python + radial + mystmd
├── docker-compose.yml  # grobid + radial
├── LICENSE             # Apache-2.0
└── pyproject.toml
```

## Development

```bash
.venv/bin/pip install -e '.[test]'
.venv/bin/python -m pytest -q                                  # offline: no GROBID needed
.venv/bin/radial convert examples/ -o out --reuse-tei          # iterate on writer/report without GROBID
docker build -t radial:dev .                                    # converter image
```

`--reuse-tei` is the fast loop. Once GROBID has run, changes to the writer, the PDF probe or the report re-run in seconds.

**Concurrency note:** pdfium isn't thread-safe. Every pypdfium2 call goes through `pdf.PDFIUM_LOCK`, so keep it that way if you add rendering code to the server.

## Status and roadmap

Version 0.2.0 is a working prototype. Next:

- [ ] Re-run the examples on GROBID 0.9.1 (needs Docker memory raised) and compare scores with 0.8.2
- [ ] Optional LaTeX OCR for display equations (for example a pix2tex-style model), so equations are editable rather than images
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

The example PDFs belong to their authors and publishers, and the screenshots show pages of a bioRxiv preprint (CC-BY-NC-ND 4.0) for illustration.
