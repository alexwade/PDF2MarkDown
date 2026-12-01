"""`radial serve`: a local viewer — original PDF beside the rendered MyST, plus the fidelity
report — with drag-and-drop conversion of new PDFs. Binds to 127.0.0.1 only."""

from __future__ import annotations

import json
import mimetypes
import re
import shutil
import subprocess
import threading
import time
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import unquote, urlparse

import pypdfium2 as pdfium

from .cli import convert_one, default_args, write_index
from .grobid import GrobidError, wait_until_alive
from .myst import slugify
from .pdf import PDFIUM_LOCK

MAX_UPLOAD = 60 * 1024 * 1024
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9\-]{0,80}$")


class State:
    def __init__(self, out: Path, grobid_url: str):
        self.out = out.resolve()
        self.grobid_url = grobid_url
        self.jobs: dict[str, dict] = {}
        self.convert_lock = threading.Lock()  # GROBID + crops: one paper at a time
        self.site_lock = threading.Lock()

    def grobid_version(self) -> str | None:
        try:
            return wait_until_alive(self.grobid_url, timeout=1.5)
        except GrobidError:
            return None

    # ------------------------------------------------------------ papers

    def papers(self) -> list[dict]:
        out = []
        for fj in self.out.glob("*/fidelity.json"):
            d = fj.parent
            if not (d / "source.pdf").exists():
                continue
            try:
                rep = json.loads(fj.read_text(encoding="utf-8"))
            except ValueError:
                continue
            out.append({"slug": d.name, "title": rep["meta"].get("title") or d.name,
                        "source": rep["meta"].get("source"), "score": rep.get("score"),
                        "pages": rep["meta"].get("pages"), "converted_at": rep["meta"].get("converted_at"),
                        "mtime": fj.stat().st_mtime})
        out.sort(key=lambda p: p["mtime"])
        return out

    def paper_dir(self, slug: str) -> Path | None:
        if not SLUG_RE.match(slug):
            return None
        d = (self.out / slug).resolve()
        return d if d.parent == self.out and d.is_dir() else None

    def thumbnail(self, d: Path) -> Path:
        thumb = d / "thumb.png"
        src = d / "source.pdf"
        with PDFIUM_LOCK:
            if thumb.exists() and thumb.stat().st_mtime >= src.stat().st_mtime:
                return thumb
            pdf = pdfium.PdfDocument(str(src))
            try:
                page = pdf[0]
                w, _ = page.get_size()
                page.render(scale=300 / w).to_pil().convert("RGB").save(thumb)
            finally:
                pdf.close()
        return thumb

    def site(self, d: Path) -> dict:
        """Build the MyST site JSON (`myst build --site`) once per article version."""
        pub = d / "publication"
        content = pub / "_build" / "site" / "content" / "index.json"
        art = pub / "article.md"
        with self.site_lock:
            if not content.exists() or content.stat().st_mtime < art.stat().st_mtime:
                exe = shutil.which("myst")
                if not exe:
                    raise RuntimeError("mystmd is not installed (npm install -g mystmd)")
                p = subprocess.run([exe, "build", "--site", "--ci"], cwd=pub, capture_output=True,
                                   text=True, timeout=300)
                if not content.exists():
                    raise RuntimeError("myst build failed:\n" + (p.stdout + p.stderr)[-2000:])
        return json.loads(content.read_text(encoding="utf-8"))

    # ------------------------------------------------------------ jobs

    def start_job(self, filename: str, data: bytes) -> str:
        job_id = uuid.uuid4().hex[:12]
        stem = slugify(Path(filename).stem) or "upload"
        updir = self.out / "_uploads"
        updir.mkdir(parents=True, exist_ok=True)
        pdf = updir / f"{stem}.pdf"
        pdf.write_bytes(data)
        job = {"id": job_id, "file": filename, "slug": stem, "stage": "queued", "started": time.time(),
               "stages": [], "error": None}
        self.jobs[job_id] = job
        threading.Thread(target=self._run_job, args=(job, pdf), daemon=True).start()
        return job_id

    def _run_job(self, job: dict, pdf: Path) -> None:
        def stage(name: str) -> None:
            job["stage"] = name
            job["stages"].append({"stage": name, "t": round(time.time() - job["started"], 1)})

        try:
            with self.convert_lock:
                stage("grobid-check")
                version = wait_until_alive(self.grobid_url, timeout=20)
                report = convert_one(pdf, self.out, default_args(grobid_url=self.grobid_url), version, stage)
                job["slug"] = report["slug"]
                stage("render")
                self.site(self.out / report["slug"])
                reports = []
                for p in self.papers():
                    try:
                        r = json.loads((self.out / p["slug"] / "fidelity.json").read_text(encoding="utf-8"))
                        r["slug"] = p["slug"]
                        reports.append(r)
                    except (OSError, ValueError):
                        pass
                write_index(self.out, reports)
            stage("done")
        except GrobidError as e:
            job["error"] = f"GROBID is not reachable at {self.grobid_url}: {e}"
            job["stage"] = "error"
        except Exception as e:  # report any failure to the page
            job["error"] = f"{type(e).__name__}: {e}"
            job["stage"] = "error"


def make_handler(state: State):

    class H(BaseHTTPRequestHandler):
        server_version = "radial"

        def log_message(self, fmt, *a):  # quieter console
            if "/api/jobs/" not in (a[0] if a else ""):
                super().log_message(fmt, *a)

        def _send(self, body: bytes, ctype: str, status: int = 200, cache: bool = False) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=3600" if cache else "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, status: int = 200) -> None:
            self._send(json.dumps(obj, ensure_ascii=False).encode(), "application/json", status)

        def _file(self, p: Path, cache: bool = False) -> None:
            if not p.is_file():
                return self._json({"error": "not found"}, 404)
            ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            self._send(p.read_bytes(), ctype, cache=cache)

        def do_GET(self) -> None:  # noqa: N802
            path = unquote(urlparse(self.path).path)
            parts = [p for p in path.split("/") if p]
            try:
                if not parts:  # read per request so edits to the page show up on reload
                    page = resources.files("radial").joinpath("web/viewer.html").read_bytes()
                    return self._send(page, "text/html; charset=utf-8")
                if parts == ["api", "papers"]:
                    return self._json({"papers": state.papers(), "grobid": state.grobid_url,
                                       "grobid_version": state.grobid_version()})
                if len(parts) == 3 and parts[:2] == ["api", "jobs"]:
                    job = state.jobs.get(parts[2])
                    return self._json(job) if job else self._json({"error": "unknown job"}, 404)
                if len(parts) >= 2 and parts[0] in ("pdf", "thumb", "paper", "site", "md"):
                    d = state.paper_dir(parts[1])
                    if d is None:
                        return self._json({"error": "unknown paper"}, 404)
                    if parts[0] == "pdf":
                        return self._file(d / "source.pdf")
                    if parts[0] == "thumb":
                        return self._file(state.thumbnail(d), cache=False)
                    if parts[0] == "md":
                        return self._send((d / "publication" / "article.md").read_bytes(),
                                          "text/plain; charset=utf-8")
                    if parts[0] == "paper":
                        report = json.loads((d / "fidelity.json").read_text(encoding="utf-8"))
                        try:
                            site, site_err = state.site(d), None
                        except Exception as e:
                            site, site_err = None, str(e)
                        return self._json({"slug": d.name, "report": report, "site": site, "site_error": site_err})
                    if parts[0] == "site" and len(parts) == 3:  # optimised figure files
                        pub = (d / "publication" / "_build" / "site" / "public").resolve()
                        f = (pub / parts[2]).resolve()
                        if f.parent != pub:
                            return self._json({"error": "bad path"}, 400)
                        return self._file(f, cache=True)
                return self._json({"error": "not found"}, 404)
            except Exception as e:
                return self._json({"error": f"{type(e).__name__}: {e}"}, 500)

        def do_POST(self) -> None:  # noqa: N802
            if urlparse(self.path).path != "/api/upload":
                return self._json({"error": "not found"}, 404)
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > MAX_UPLOAD:
                return self._json({"error": f"upload must be 1 byte – {MAX_UPLOAD // 2**20} MB"}, 413)
            data = self.rfile.read(n)
            if not data.startswith(b"%PDF"):
                return self._json({"error": "that file is not a PDF"}, 415)
            name = unquote(self.headers.get("X-Filename") or "upload.pdf")
            return self._json({"job": state.start_job(name, data)}, 202)

    return H


def serve(out: Path, port: int, grobid_url: str, open_browser: bool = False) -> int:
    out.mkdir(parents=True, exist_ok=True)
    state = State(out, grobid_url)
    for p in out.glob("*/fidelity.json"):  # older runs saved no copy of the source PDF
        if not (p.parent / "source.pdf").exists():
            print(f"note: {p.parent.name} has no source.pdf — re-run `radial convert` to include it")
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(state))
    url = f"http://127.0.0.1:{port}/"
    try:
        v = wait_until_alive(grobid_url, timeout=3)
        print(f"GROBID {v} at {grobid_url}")
    except GrobidError:
        print(f"warning: GROBID not reachable at {grobid_url} — viewing works, drag-and-drop conversion won't")
    print(f"radial viewer: {url}  (Ctrl-C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0
