"""Detect a licence statement in text and map it to an SPDX identifier (as MyST expects)."""

from __future__ import annotations

import re

# a licence statement as it appears in PDF text or GROBID's <availability>
LICENCE_RE = re.compile(
    r"(creativecommons\.org/(?:licenses/[a-z\-]+/\d\.\d|publicdomain/zero/1\.0)"
    r"|CC[- ]?BY(?:[- ](?:NC|ND|SA))*(?:[- ]?\d\.\d)?(?:\s+International)?"
    r"|CC0(?:[- ]1\.0)?"
    r"|Creative Commons (?:Attribution|Zero)(?:[- ](?:Non-?Commercial|No-?Derivatives?|Share-?Alike))*"
    r"(?:\s+(?:License|Licence|International))*(?:\s*\(?(?:CC[- ]BY[\w\- ]*)?\)?)?(?:\s*\d\.\d)?"
    r"|public domain dedication)", re.I)


def find_licence(text: str | None) -> str | None:
    """The first licence statement in `text`, whitespace-normalised."""
    m = LICENCE_RE.search(text or "")
    return re.sub(r"\s+", " ", m.group(0)).strip() if m else None


def spdx_from_text(text: str | None) -> tuple[str | None, bool]:
    """Map a licence statement to an SPDX id. Returns (spdx, version_assumed)."""
    t = (text or "").lower()
    if not t:
        return None, False
    if re.search(r"\bcc0\b|publicdomain/zero|creative commons zero|public domain dedication", t):
        return "CC0-1.0", False
    m = re.search(r"creativecommons\.org/licenses/([a-z\-]+)/(\d\.\d)", t)
    if m:
        return f"CC-{m.group(1).upper()}-{m.group(2)}", False
    if not re.search(r"\bcc[- ]?by\b|creative commons attribution", t):
        return None, False
    parts = ["BY"]
    if re.search(r"\bnc\b|non-?commercial", t):
        parts.append("NC")
    if re.search(r"\bnd\b|no-?deriv", t):
        parts.append("ND")
    elif re.search(r"\bsa\b|share-?alike", t):
        parts.append("SA")
    v = re.search(r"(\d\.\d)", t)
    return f"CC-{'-'.join(parts)}-{v.group(1) if v else '4.0'}", v is None
