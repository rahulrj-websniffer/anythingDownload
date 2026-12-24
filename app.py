"""Web app that fetches YouTube / YouTube Music links and hands the file to the browser."""
import os
import re
import secrets
import shutil
import threading
import time
import uuid
import webbrowser
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

from flask import Flask, jsonify, make_response, render_template, request, send_file
from waitress import serve
from yt_dlp import YoutubeDL
from yt_dlp.utils import remove_terminal_sequences, sanitize_filename

PORT = int(os.environ.get("PORT", 8765))
HOST = os.environ.get("HOST", "127.0.0.1")
# Files wait here until the user saves them, then get deleted.
WORK_DIR = Path(os.environ.get("WORK_DIR", Path(__file__).parent / "work")).expanduser().resolve()
KEEP_SECONDS = int(os.environ.get("KEEP_MINUTES", 60)) * 60
MAX_ACTIVE = 3  # unfinished downloads per visitor
PUBLIC_FIELDS = ("id", "title", "kind", "state", "status", "percent", "speed", "eta", "item",
                 "file", "size", "note", "error")

HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}
VIDEO_QUALITIES = {"best", "2160", "1440", "1080", "720", "480", "360"}
AUDIO_QUALITIES = {"320", "192", "128"}

app = Flask(__name__)
# Only answer to known names, so other websites can't reach the app via DNS tricks.
# Render sets RENDER_EXTERNAL_HOSTNAME to the service's own onrender.com name.
app.config["TRUSTED_HOSTS"] = ["127.0.0.1", "localhost"] + [
    h.strip() for h in (os.environ.get("ALLOWED_HOSTS", "").split(",")
                        + [os.environ.get("RENDER_EXTERNAL_HOSTNAME", "")]) if h.strip()]

pool = ThreadPoolExecutor(max_workers=2)
jobs = {}  # id -> job dict, in insertion order
lock = threading.Lock()


def valid_url(url):
    try:
        parsed = urlparse(url)
        return parsed.scheme in ("http", "https") and parsed.hostname in HOSTS
    except ValueError:
        return False


def update(job_id, **fields):
    with lock:
        jobs[job_id].update(fields)


class ErrorCollector:
    """yt-dlp logger that keeps errors, so skipped playlist items get reported."""

    def __init__(self):
        self.errors = []

    def debug(self, msg):
        pass

    def warning(self, msg):
        print("yt-dlp:", msg)

    def error(self, msg):
        self.errors.append(clean_error(msg))


def clean_error(err):
    return remove_terminal_sequences(str(err)).removeprefix("ERROR: ").strip()


def is_single(url):
    parsed = urlparse(url)
    return parsed.hostname == "youtu.be" or parsed.path.startswith(
        ("/watch", "/shorts/", "/live/", "/embed/"))


def build_options(url, kind, quality, job_dir):
    opts = {
        "noplaylist": True,  # watch?v=X&list=Y downloads only X
        "quiet": True,
        "noprogress": True,
        "ignoreerrors": "only_download",  # one bad playlist item doesn't stop the rest
        "windowsfilenames": True,
        "js_runtimes": {"deno": {}, "node": {}},
        "paths": {"home": str(job_dir)},
    }
    # Number playlist items so they stay in order.
    name = ("" if is_single(url) else "%(playlist_autonumber)03d - ") + "%(title).150B [%(id)s]"
    if kind == "mp3":
        opts |= {
            "format": "bestaudio/best",
            "writethumbnail": True,
            "outtmpl": {"default": f"{name}.%(ext)s", "pl_thumbnail": ""},
            "postprocessors": [
                {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": quality},
                {"key": "FFmpegMetadata"},
                {"key": "FFmpegThumbnailsConvertor", "format": "jpg", "when": "before_dl"},
                {"key": "EmbedThumbnail"},
            ],
        }
    else:
        res = "res" if quality == "best" else f"res:{quality}"
        opts |= {
            "format": "bv*+ba/b",
            # Resolution first, then the codecs that play everywhere.
            "format_sort": [res, "fps", "vcodec:h264", "acodec:m4a"],
            "merge_output_format": "mp4",
            "outtmpl": {"default": f"{name} %(height)sp.%(ext)s"},
            "postprocessors": [
                {"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"},
                {"key": "FFmpegMetadata"},
            ],
        }
    return opts


def run_job(job_id, url, kind, quality):
    log = ErrorCollector()
    job_dir = WORK_DIR / job_id

    def on_progress(d):
        info = d.get("info_dict", {})
        fields = {"title": info.get("title") or url}
        if info.get("n_entries"):
            fields["item"] = f"{info.get('playlist_autonumber')}/{info['n_entries']}"
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            part = "audio" if info.get("vcodec") == "none" else "video"
            fields |= {
                "status": f"Downloading {part}",
                "percent": round(100 * d.get("downloaded_bytes", 0) / total, 1) if total else None,
                "speed": d.get("speed"),
                "eta": d.get("eta"),
            }
        update(job_id, **fields)

    def on_postprocess(d):
        if d["status"] == "started" and d["postprocessor"] != "MoveFiles":
            update(job_id, status="Converting", percent=None, speed=None, eta=None)

    try:
        update(job_id, state="running", status="Fetching info")
        job_dir.mkdir(parents=True, exist_ok=True)
        opts = build_options(url, kind, quality, job_dir) | {
            "logger": log,
            "progress_hooks": [on_progress],
            "postprocessor_hooks": [on_postprocess],
        }
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)

        entries = info.get("entries") if info else None
        items = [e for e in (entries if entries is not None else [info]) if e]
        files = [
            Path(f["filepath"])
            for item in items
            for f in item.get("requested_downloads") or []
            if f.get("filepath") and Path(f["filepath"]).exists()
        ]
        if not files:
            raise RuntimeError(log.errors[-1] if log.errors else "Nothing was downloaded.")
        title = info.get("title") or url
        if len(files) > 1:
            update(job_id, status="Zipping", percent=None, speed=None, eta=None)
        path = package(job_dir, files, title)
        note = f"{len(log.errors)} problem(s), last: {log.errors[-1]}" if log.errors else None
        update(job_id, state="done", status="Ready", percent=100, speed=None, eta=None, title=title,
               path=path, file=path.name, size=path.stat().st_size, note=note, finished=time.time())
    except Exception as e:  # shown to the user in the job list
        update(job_id, state="error", status="Failed", percent=None, speed=None, eta=None,
               error=clean_error(e), finished=time.time())
        shutil.rmtree(job_dir, ignore_errors=True)


def package(job_dir, files, title):
    """Return the one file to hand to the browser; several files become a zip."""
    if len(files) == 1:
        return files[0]
    target = job_dir / (sanitize_filename(title, restricted=False)[:150] + ".zip")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_STORED) as z:  # media is already compressed
        for f in files:
            z.write(f, f.name)
            f.unlink()  # free space as we go
    return target


def remove_expired():
    now = time.time()
    with lock:
        old = [i for i, j in jobs.items() if j["finished"] and now - j["finished"] > KEEP_SECONDS]
        for job_id in old:
            del jobs[job_id]
    for job_id in old:
        shutil.rmtree(WORK_DIR / job_id, ignore_errors=True)


def cleanup_loop():
    while True:
        time.sleep(60)
        remove_expired()


def remove_leftovers():
    """Jobs live in memory, so job folders from an earlier run are orphans."""
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    for d in WORK_DIR.iterdir():
        if d.is_dir() and re.fullmatch(r"[0-9a-f]{32}", d.name):
            shutil.rmtree(d, ignore_errors=True)


def owner():
    """Anonymous visitor id, so people sharing the server only see their own downloads."""
    return request.cookies.get("visitor") or None


@app.get("/")
def index():
    res = make_response(render_template("index.html", keep_minutes=KEEP_SECONDS // 60))
    if not owner():
        res.set_cookie("visitor", secrets.token_urlsafe(24), max_age=365 * 86400,
                       httponly=True, samesite="Lax")
    return res


@app.get("/api/jobs")
def list_jobs():
    me = owner()
    with lock:
        return jsonify([{k: j.get(k) for k in PUBLIC_FIELDS}
                        for j in reversed(jobs.values()) if me and j["owner"] == me])


@app.post("/api/jobs")
def create_job():
    data = request.get_json()  # requires a JSON content type, which blocks cross-site forms
    me = owner()
    if not me:
        return jsonify(error="Please enable cookies and reload the page."), 400
    if not isinstance(data, dict):
        return jsonify(error="Invalid request."), 400
    url = str(data.get("url", "")).strip()
    kind, quality = data.get("kind"), str(data.get("quality"))
    if "://" not in url:
        url = "https://" + url
    if not valid_url(url):
        return jsonify(error="Please paste a YouTube or YouTube Music link."), 400
    allowed = {"mp4": VIDEO_QUALITIES, "mp3": AUDIO_QUALITIES}.get(kind, ())
    if quality not in allowed:
        return jsonify(error="Unknown format or quality."), 400
    job_id = uuid.uuid4().hex
    with lock:
        if sum(j["owner"] == me and not j["finished"] for j in jobs.values()) >= MAX_ACTIVE:
            return jsonify(error=f"You already have {MAX_ACTIVE} downloads in progress."), 429
        jobs[job_id] = {"id": job_id, "owner": me, "title": url, "kind": kind, "state": "queued",
                        "status": "Queued", "percent": None, "finished": None}
    pool.submit(run_job, job_id, url, kind, quality)
    return jsonify(id=job_id), 201


@app.get("/api/jobs/<job_id>/file")
def job_file(job_id):
    with lock:
        job = jobs.get(job_id)
        path = job.get("path") if job and job["owner"] == owner() else None
    if not path or not path.exists():
        return "This download has expired. Please start it again.", 404
    return send_file(path, as_attachment=True, download_name=path.name)


if __name__ == "__main__":
    if not shutil.which("ffmpeg"):
        raise SystemExit("ffmpeg is required. Install it with: sudo apt install ffmpeg")
    remove_leftovers()
    threading.Thread(target=cleanup_loop, daemon=True).start()
    address = f"http://127.0.0.1:{PORT}"
    print(f"AnythingDownload is running at {address} (Ctrl+C to stop)", flush=True)
    if not os.environ.get("NO_BROWSER"):
        threading.Timer(1, webbrowser.open, [address]).start()
    serve(app, host=HOST, port=PORT, threads=16)
