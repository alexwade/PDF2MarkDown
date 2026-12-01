"""Validate a generated MyST project with mystmd."""

from __future__ import annotations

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
    # keep _build: `pdf2myst serve` renders from _build/site/content (gitignored)
    status = "fail" if code != 0 or errors else ("partial" if warns else "ok")
    return {"status": status, "summary": f"{len(errors)} errors, {len(warns)} warnings",
            "notes": f"myst build --site (exit {code})", "details": (errors + warns)[:25]}
