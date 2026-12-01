"""Minimal GROBID REST client (fulltext processing with coordinates)."""

from __future__ import annotations

import time
from pathlib import Path

import requests

DEFAULT_URL = "http://localhost:8070"

# Elements GROBID should attach PDF coordinates to. `figure` and `formula`
# are needed to crop images; `head` and `ref` help the fidelity report.
TEI_COORDINATES = ["figure", "formula", "head", "biblStruct", "persName", "s"]


class GrobidError(RuntimeError):
    pass


def wait_until_alive(url: str = DEFAULT_URL, timeout: float = 180) -> str:
    """Block until GROBID answers /api/isalive; return its version string."""
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            r = requests.get(f"{url}/api/isalive", timeout=5)
            if r.ok and r.text.strip().lower() == "true":
                v = requests.get(f"{url}/api/version", timeout=5)
                if not v.ok:
                    return "unknown"
                try:
                    return v.json().get("version", v.text.strip())
                except ValueError:
                    return v.text.strip()
        except requests.RequestException as exc:  # not up yet
            last = exc
        time.sleep(2)
    raise GrobidError(f"GROBID not reachable at {url} after {timeout:.0f}s ({last})")


def process_fulltext(
    pdf: Path,
    url: str = DEFAULT_URL,
    consolidate_header: bool = True,
    consolidate_citations: bool = True,
    timeout: float = 600,
    retries: int = 5,
) -> str:
    """Run processFulltextDocument and return the TEI XML string."""
    data = [
        ("consolidateHeader", "1" if consolidate_header else "0"),
        # 2 = consolidate and keep only the DOI/ids injected (fast, safe);
        # 1 = full metadata replacement from Crossref.
        ("consolidateCitations", "1" if consolidate_citations else "0"),
        ("includeRawCitations", "1"),
        ("includeRawAffiliations", "1"),
        ("segmentSentences", "0"),
    ] + [("teiCoordinates", c) for c in TEI_COORDINATES]

    for attempt in range(retries):
        with pdf.open("rb") as fh:
            r = requests.post(
                f"{url}/api/processFulltextDocument",
                files={"input": (pdf.name, fh, "application/pdf")},
                data=data,
                headers={"Accept": "application/xml"},
                timeout=timeout,
            )
        if r.status_code == 503:  # server busy: documented back-off signal
            time.sleep(2 * (attempt + 1))
            continue
        if r.status_code == 200:
            return r.text
        raise GrobidError(f"GROBID returned HTTP {r.status_code}: {r.text[:300]}")
    raise GrobidError("GROBID stayed busy (HTTP 503) after retries")
