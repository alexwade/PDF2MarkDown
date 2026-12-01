"""Optional validation of a generated publication with external tools (mystmd, raven)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path


def _run(cmd: list[str], cwd: Path, timeout: int = 300) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout}s"


_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def myst_build(pub_dir: Path) -> dict:
    """Run `myst build --site` (parse, frontmatter validation, cross-refs, citations) and
    collect mystmd's ⛔️ errors and ⚠️ warnings. The HTML renderer is not needed for that."""
    exe = shutil.which("myst")
    if not exe:
        return {"status": "n/a", "summary": "myst not installed", "notes": "npm install -g mystmd"}
    code, out = _run([exe, "build", "--site", "--ci"], pub_dir)
    out = _ANSI.sub("", out)
    errors = [ln.strip() for ln in out.splitlines() if "⛔" in ln]
    warns = [ln.strip() for ln in out.splitlines() if "⚠" in ln]
    # keep _build: `radial serve` renders from _build/site/content (gitignored; raven ignores it)
    status = "fail" if code != 0 or errors else ("partial" if warns else "ok")
    return {"status": status, "summary": f"{len(errors)} errors, {len(warns)} warnings",
            "notes": f"myst build --site (exit {code})", "details": (errors + warns)[:25]}


def raven_dry_run(pub_dir: Path) -> dict:
    """Run `raven pubs create . --page article.md --dry-run --json` (no server-side changes)."""
    exe = shutil.which("raven")
    if not exe:
        return {"status": "n/a", "summary": "raven CLI not installed",
                "notes": "https://github.com/Astera-org/raven/releases"}
    code, out = _run([exe, "--json", "pubs", "create", ".", "--page", "article.md", "--dry-run"], pub_dir)
    details: list[str] = []
    summary_bits: list[str] = []
    data = None
    m = re.search(r"\{.*\}", out, re.S)
    if m:
        try:
            data = json.loads(m.group(0))
        except ValueError:
            data = None
    if isinstance(data, dict):
        ups = data.get("uploads") or []
        bibs = data.get("bibliography") or []
        summary_bits.append(f"{len(ups)} image uploads, {len(bibs)} bibliography file(s)")
        big = [u["file"] for u in ups if u.get("bytes", 0) > 16_000_000]
        if big:
            details.append(f"images over The Stacks' 16 MB limit: {', '.join(big)}")
        for w in data.get("warnings", []) or []:
            details.append(json.dumps(w, ensure_ascii=False)[:300])
        err = data.get("error") or data.get("message")
        if err:
            details.append(str(err)[:300])
        # anything raven printed outside the JSON (warnings go to stderr)
        rest = (out[: m.start()] + out[m.end():]).strip()
        details += [ln for ln in rest.splitlines() if ln.strip()][:15]
    else:
        details = [ln for ln in out.strip().splitlines()[:25]]
    status = {0: "ok", 3: "n/a"}.get(code, "fail")
    if status == "ok" and details:
        status = "partial"
    meaning = {0: "accepted", 2: "usage error", 3: "not logged in (raven auth login)", 5: "validation error",
               6: "network error"}.get(code, "error")
    return {"status": status, "summary": f"exit {code} ({meaning})" + (f"; {summary_bits[0]}" if summary_bits else ""),
            "notes": "dry run — checks local files/frontmatter; nothing is created on the server",
            "details": details}
