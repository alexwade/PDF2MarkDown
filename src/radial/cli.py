"""radial command line: convert PDFs to Stacks-ready MyST and report conversion fidelity."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

from . import __version__
from .fidelity import ICON, FidelityChecker, now, write_reports
from .grobid import DEFAULT_URL, GrobidError, process_fulltext, wait_until_alive
from .myst import PUB_TYPES, MystWriter, WriteOptions, slugify
from .pdf import PdfProbe
from .tei import parse_tei
from .validate import myst_build, raven_dry_run


def default_args(**overrides) -> argparse.Namespace:
    """Options for programmatic use (e.g. the web viewer), matching the CLI defaults."""
    ns = argparse.Namespace(grobid_url=os.environ.get("GROBID_URL", DEFAULT_URL), equations="image",
                            tables="auto", pub_type=None, license=None, split_subtitle=False,
                            no_consolidate=False, no_provenance_note=False, validate=["myst"],
                            reuse_tei=False, dpi=200)
    for k, v in overrides.items():
        setattr(ns, k, v)
    return ns


def convert_one(pdf: Path, out_root: Path, args, grobid_version: str | None, progress=None) -> dict:
    step = progress or (lambda stage: None)
    slug = slugify(pdf.stem)
    paper_dir = out_root / slug
    pub_dir = paper_dir / "publication"
    if pub_dir.exists():
        shutil.rmtree(pub_dir)
    paper_dir.mkdir(parents=True, exist_ok=True)
    src_copy = paper_dir / "source.pdf"
    if pdf.resolve() != src_copy.resolve():
        shutil.copyfile(pdf, src_copy)

    tei_path = paper_dir / "grobid.tei.xml"
    if args.reuse_tei and tei_path.exists():
        tei = tei_path.read_text(encoding="utf-8")
    else:
        step("grobid")
        tei = process_fulltext(pdf, args.grobid_url, consolidate_header=not args.no_consolidate,
                               consolidate_citations=not args.no_consolidate)
        tei_path.write_text(tei, encoding="utf-8")

    step("myst")
    doc = parse_tei(tei)
    doc.grobid_version = doc.grobid_version or grobid_version
    opts = WriteOptions(equations=args.equations, tables=args.tables, pub_type=args.pub_type,
                        license=args.license, provenance_note=not args.no_provenance_note,
                        split_subtitle=args.split_subtitle, dpi=args.dpi)
    writer = MystWriter(doc, pdf, pub_dir, opts)
    writer.write()

    step("validate")
    validation = {}
    if "myst" in args.validate:
        validation["mystmd build"] = myst_build(pub_dir)
    if "raven" in args.validate:
        validation["raven dry run"] = raven_dry_run(pub_dir)

    step("fidelity")
    probe = PdfProbe.load(pdf)
    elements = FidelityChecker(doc, writer.stats, probe, pub_dir).run(validation)
    meta = {
        "source": pdf.name, "title": doc.title, "pages": probe.n_pages, "converted_at": now(),
        "grobid_version": doc.grobid_version, "radial_version": __version__,
        "publication": str(pub_dir.relative_to(out_root.parent) if out_root.parent in pub_dir.parents else pub_dir),
        "options": f"equations={opts.equations}, tables={opts.tables}, consolidate={'off' if args.no_consolidate else 'on'}",
    }
    report = write_reports(elements, paper_dir, meta, writer.stats.warnings)
    report["slug"] = slug
    return report


def write_index(out_root: Path, reports: list[dict]) -> None:
    names = [e["name"] for e in reports[0]["elements"]] if reports else []
    head = "| Paper | Score | " + " | ".join(names) + " |"
    sep = "|---|---|" + "---|" * len(names)
    rows = []
    for r in reports:
        by = {e["name"]: ICON[e["status"]] for e in r["elements"]}
        rows.append(f"| [{r['meta']['title'] or r['slug']}]({r['slug']}/fidelity.md) | {100 * r['score']:.0f} | "
                    + " | ".join(by.get(n, "") for n in names) + " |")
    (out_root / "index.md").write_text(
        "# radial conversion summary\n\n✅ ok · ⚠️ partial · ❌ fail · ➖ n/a · ℹ️ info\n\n"
        + "\n".join([head, sep] + rows) + "\n", encoding="utf-8")
    (out_root / "index.json").write_text(json.dumps(reports, indent=2, ensure_ascii=False), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="radial", description=__doc__)
    ap.add_argument("--version", action="version", version=f"radial {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("convert", help="convert PDFs to MyST publications + fidelity reports")
    c.add_argument("inputs", nargs="+", type=Path, help="PDF files or directories of PDFs")
    c.add_argument("-o", "--out", type=Path, default=Path("out"), help="output directory (default: out)")
    c.add_argument("--grobid-url", default=os.environ.get("GROBID_URL", DEFAULT_URL))
    c.add_argument("--equations", choices=["image", "latex"], default="image",
                   help="display equations as cropped images (faithful) or best-effort LaTeX (editable)")
    c.add_argument("--tables", choices=["auto", "image", "structured"], default="auto",
                   help="tables as list-table from GROBID cells, page crops, or auto-choose")
    c.add_argument("--pub-type", choices=PUB_TYPES, help="Stacks publication type, added as the first keyword")
    c.add_argument("--license", choices=["CC-BY-4.0", "CC0-1.0"],
                   help="set the licence (only if you hold the rights); otherwise taken from the PDF when compatible")
    c.add_argument("--split-subtitle", action="store_true", help="split 'Title: Subtitle' into title + subtitle")
    c.add_argument("--no-consolidate", action="store_true", help="skip Crossref consolidation (faster, fewer DOIs)")
    c.add_argument("--no-provenance-note", action="store_true", help="omit the 'About this version' note")
    c.add_argument("--validate", default="myst", help="comma list: myst,raven or 'none' (default: myst)")
    c.add_argument("--reuse-tei", action="store_true", help="reuse grobid.tei.xml from a previous run")
    c.add_argument("--dpi", type=int, default=200, help="render resolution for figure/equation crops")

    s = sub.add_parser("serve", help="local web viewer: PDF ↔ rendered MyST ↔ fidelity report, with drag-and-drop")
    s.add_argument("-o", "--out", type=Path, default=Path("out"), help="conversion output directory (default: out)")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--grobid-url", default=os.environ.get("GROBID_URL", DEFAULT_URL))
    s.add_argument("--open", action="store_true", help="open the page in a browser")

    args = ap.parse_args(argv)
    if args.cmd == "serve":
        from .server import serve
        return serve(args.out, args.port, args.grobid_url, args.open)
    args.validate = [] if args.validate == "none" else [v.strip() for v in args.validate.split(",") if v.strip()]

    pdfs: list[Path] = []
    for p in args.inputs:
        pdfs += sorted(p.glob("*.pdf")) if p.is_dir() else [p]
    pdfs = [p for p in pdfs if p.suffix.lower() == ".pdf" and p.exists()]
    if not pdfs:
        print("no PDFs found", file=sys.stderr)
        return 2

    version = None
    if not args.reuse_tei:
        try:
            version = wait_until_alive(args.grobid_url, timeout=240)
        except GrobidError as e:
            print(f"error: {e}\nstart it with: docker compose up -d grobid", file=sys.stderr)
            return 6
        print(f"GROBID {version} at {args.grobid_url}")

    args.out.mkdir(parents=True, exist_ok=True)
    reports, failed = [], 0
    for pdf in pdfs:
        print(f"→ {pdf.name} … ", end="", flush=True)
        try:
            r = convert_one(pdf, args.out, args, version)
        except Exception as exc:
            failed += 1
            print(f"FAILED: {exc}")
            continue
        reports.append(r)
        bad = [e["name"] for e in r["elements"] if e["status"] == "fail"]
        print(f"score {100 * r['score']:.0f}" + (f"  (fail: {', '.join(bad)})" if bad else ""))
    if reports:
        write_index(args.out, reports)
        print(f"\nsummary: {args.out / 'index.md'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
