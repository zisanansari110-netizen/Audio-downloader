from __future__ import annotations

import ipaddress
import logging
import os
import re
import socket
import subprocess
import threading
import time
import uuid
from typing import Callable
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.sax.saxutils import escape

from flask import Flask, jsonify, render_template, request, send_file
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.utils import secure_filename


BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"
CONVERTED_DIR = BASE_DIR / "converted"
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
MAX_URL_LENGTH = 2048
UPLOAD_EXTENSIONS = {
    ".3gp", ".avi", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg",
    ".mpg", ".ogv", ".ts", ".webm", ".wmv",
}
AUDIO_OUTPUT_FORMATS = {"mp3", "wav"}
VIDEO_OUTPUT_FORMATS = {"mp4", "mov", "mkv", "webm"}
OUTPUT_FORMATS = AUDIO_OUTPUT_FORMATS | VIDEO_OUTPUT_FORMATS
OUTPUT_MIME_TYPES = {
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "mp4": "video/mp4",
    "mov": "video/quicktime",
    "mkv": "video/x-matroska",
    "webm": "video/webm",
}
OUTPUT_RETENTION_SECONDS = 24 * 60 * 60
CONVERSION_TIMEOUT_SECONDS = 20 * 60

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES + 1024 * 1024
app.config["JSON_SORT_KEYS"] = False
app.logger.setLevel(logging.INFO)

_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _ffmpeg_executable() -> str:
    configured = os.environ.get("ANILA_FFMPEG_PATH")
    if configured:
        candidate = Path(configured).expanduser()
        if candidate.is_file():
            return str(candidate)
        raise FileNotFoundError("The configured ANILA_FFMPEG_PATH file does not exist.")

    try:
        import imageio_ffmpeg

        executable = imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError) as exc:
        raise FileNotFoundError(
            "FFmpeg is unavailable. Install the project requirements or configure ANILA_FFMPEG_PATH."
        ) from exc

    if not Path(executable).is_file():
        raise FileNotFoundError("The bundled FFmpeg executable could not be found.")
    return executable


def _cleanup_old_files() -> None:
    cutoff = time.time() - OUTPUT_RETENTION_SECONDS
    for folder in (UPLOAD_DIR, CONVERTED_DIR):
        try:
            entries = tuple(folder.iterdir())
        except OSError:
            app.logger.exception("Could not inspect temporary media directory %s", folder)
            continue
        for path in entries:
            if not path.is_file() or path.name == ".gitkeep":
                continue
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                app.logger.warning("Could not remove expired media file %s", path)

    with _jobs_lock:
        expired_jobs = [
            job_id
            for job_id, job in _jobs.items()
            if job["updated_at"] < cutoff and job["state"] in {"done", "error"}
        ]
        for job_id in expired_jobs:
            _jobs.pop(job_id, None)


@app.before_request
def cleanup_expired_media() -> None:
    _cleanup_old_files()


@app.after_request
def add_security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; media-src 'self' blob:; "
        "style-src 'self'; script-src 'self' https://www.googletagmanager.com; "
        "connect-src 'self' https://www.google-analytics.com https://analytics.google.com "
        "https://stats.g.doubleclick.net; "
        "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
    )
    return response


def _public_hostname(hostname: str) -> str:
    try:
        normalized = hostname.rstrip(".").encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ValueError("This URL has an invalid hostname.") from exc

    if not normalized or len(normalized) > 253:
        raise ValueError("This URL has an invalid hostname.")
    if normalized == "localhost" or normalized.endswith((".localhost", ".local", ".internal")):
        raise ValueError("Local and private-network URLs are not accepted.")

    try:
        address = ipaddress.ip_address(normalized)
    except ValueError:
        address = None
    if address is not None:
        if not address.is_global:
            raise ValueError("Private and non-public IP addresses are not accepted.")
        raise ValueError("Use a public website hostname instead of an IP address.")

    labels = normalized.split(".")
    if len(labels) < 2 or any(
        not label or len(label) > 63 or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label)
        for label in labels
    ):
        raise ValueError("Enter a complete website address, such as https://example.com/video.")
    return normalized


def _validate_public_dns(hostname: str) -> None:
    normalized = _public_hostname(hostname)
    try:
        records = socket.getaddrinfo(normalized, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError("This media hostname could not be resolved.") from exc
    if not records:
        raise ValueError("This media hostname could not be resolved.")
    for record in records:
        ip = record[4][0]
        try:
            address = ipaddress.ip_address(ip)
        except ValueError as exc:
            raise ValueError("This media hostname resolved to an invalid address.") from exc
        if not address.is_global:
            raise ValueError("Private and non-public media hosts are not accepted.")


def _parse_public_url(value: str):
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_URL_LENGTH:
        raise ValueError("Paste a complete URL (up to 2,048 characters).")
    value = value.strip()
    if any(ord(character) < 32 for character in value):
        raise ValueError("The URL contains invalid characters.")

    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Enter a valid http or https URL.") from exc

    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc or not hostname:
        raise ValueError("Enter a complete http or https URL.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URLs containing usernames or passwords are not accepted.")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("The URL contains an invalid port.")

    _public_hostname(hostname)
    return parsed, hostname.encode("idna").decode("ascii").lower()


def _classify_url(path: str, hostname: str) -> tuple[str, str | None]:
    host = hostname.lower()
    if host == "youtube.com" or host.endswith(".youtube.com") or host == "youtu.be":
        return "YouTube", "https://www.youtube.com/"
    if host == "instagram.com" or host.endswith(".instagram.com"):
        return "Instagram", "https://www.instagram.com/"
    suffix = Path(path.lower()).suffix
    if suffix in UPLOAD_EXTENSIONS:
        return "Direct media link", None
    return "Website link", None


@app.get("/")
def home():
    return render_template(
        "home.html",
        title="ANILA Audio and Video Converter",
        description="Convert videos you own to MP3, WAV, MP4, MOV, MKV, or WebM with ANILA Audio.",
        canonical_url=f"{_canonical_base_url()}/",
    )


@app.get("/about")
def about():
    return render_template(
        "page.html",
        title="About ANILA",
        description="A privacy-conscious audio conversion tool for media you are authorized to use.",
        content=[
            ("A simple, responsible audio workspace", "ANILA Audio Downloader converts local video files you own or have permission to process into MP3 or WAV audio."),
            ("Built around your files", "Conversion runs on this server using FFmpeg. Uploaded source files are removed when conversion finishes; converted files are automatically cleaned up after 24 hours."),
            ("Social links are not downloads", "You can validate a public link and open the platform’s official website. ANILA does not retrieve social media content or bypass login, DRM, access controls, or platform restrictions. Direct media links are processed only after you confirm that you have permission."),
        ],
    )


@app.get("/contact")
def contact():
    return render_template(
        "page.html",
        title="Contact",
        description="Contact information for ANILA Audio Downloader.",
        content=[
            ("Contact the project", "This self-hosted project does not include a contact form or an operator email address. For a deployed copy, the site owner should publish a monitored contact address here."),
            ("Report a technical issue", "When reporting an issue, include your browser, operating system, output format, and the error message. Do not send private media files or passwords."),
        ],
    )


@app.get("/privacy")
def privacy():
    return render_template(
        "page.html",
        title="Privacy Policy",
        description="How ANILA handles uploaded files and local browser preferences.",
        content=[
            ("Files and conversion", "Video files are sent to the server running this application to convert them. The original upload is deleted after the conversion attempt. Generated audio is kept temporarily and automatically deleted within 24 hours."),
            ("Links", "Pasted URLs are checked for basic syntax and platform classification. Social-platform and general website links are not fetched. A direct media URL is fetched only when you start conversion and confirm that you have permission; it is not sent to a third-party API."),
            ("Browser storage", "Conversion history and the selected theme are stored in your browser’s local storage. Clearing that browser data removes them."),
            ("Deployment", "This project does not add analytics, advertising scripts, accounts, or tracking cookies. A site operator may need to update this policy to describe hosting-provider logs and any services they add."),
        ],
    )


@app.get("/terms")
def terms():
    return render_template(
        "page.html",
        title="Terms of Service",
        description="Terms for using ANILA Audio Downloader.",
        content=[
            ("Use responsibly", "Only upload media that you own or are authorized to process. You are responsible for complying with applicable law, copyright, and the terms of the source platform."),
            ("No platform circumvention", "ANILA does not download content from YouTube, Instagram, or other social platforms. Do not use this tool to bypass login requirements, DRM, access controls, or download restrictions."),
            ("Availability and limits", "The software is provided as-is. The site operator can set upload and processing limits and may discontinue service. Do not upload sensitive or confidential material to a server you do not control."),
        ],
    )


@app.get("/copyright")
def copyright_policy():
    return render_template(
        "page.html",
        title="Copyright Policy",
        description="Copyright and permitted-use information for ANILA Audio Downloader.",
        content=[
            ("Respect copyright", "Use the converter only for material you created, material in the public domain, or material you have permission to process. A publicly accessible link does not by itself grant permission to download or convert the work."),
            ("Platform restrictions", "Use each platform’s official features and respect its terms. ANILA does not extract media from social links or circumvent technical restrictions."),
            ("Copyright concerns", "This self-hosted project has no designated takedown contact. A site operator should publish their legal contact and takedown procedure before offering the service publicly."),
        ],
    )


@app.get("/robots.txt")
def robots():
    base_url = _canonical_base_url()
    body = f"User-agent: *\nAllow: /\nSitemap: {base_url}/sitemap.xml\n"
    return body, 200, {"Content-Type": "text/plain; charset=utf-8"}


def _canonical_base_url() -> str:
    default_base_url = "https://audio-downloader-free.onrender.com"
    base_url = os.environ.get("PUBLIC_BASE_URL", default_base_url).strip().rstrip("/") or default_base_url
    try:
        parsed = urlsplit(base_url)
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("PUBLIC_BASE_URL must be a valid absolute URL.") from exc
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("PUBLIC_BASE_URL must be an http or https origin without a path or credentials.")
    return base_url


@app.get("/sitemap.xml")
def sitemap():
    configured_base = _canonical_base_url()
    paths = ("/", "/about", "/contact", "/privacy", "/terms", "/copyright")
    locations = "".join(
        f"<url><loc>{escape(configured_base)}{path}</loc></url>" for path in paths
    )
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{locations}</urlset>"
    )
    return body, 200, {"Content-Type": "application/xml; charset=utf-8"}


@app.post("/api/check-url")
def check_url():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(error="Send the URL as JSON in a field named 'url'."), 400
    try:
        parsed, hostname = _parse_public_url(payload.get("url"))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400

    platform, official_home = _classify_url(parsed.path, hostname)
    direct_media = platform == "Direct media link"
    return jsonify(
        valid=True,
        platform=platform,
        submitted_url=parsed.geturl(),
        official_content_url=parsed.geturl() if platform in {"YouTube", "Instagram"} else None,
        official_home=official_home,
        metadata_available=False,
        downloadable=direct_media,
        download_format="mp3",
        message=(
            "Direct media link recognized. Confirm you own the video or have permission to download it."
            if direct_media
            else "Link format checked. No media or metadata was fetched. Use the platform’s official site "
                 "for public information; to convert authorized media, upload a local video file."
        ),
    )


def _fetch_direct_media(
    url_value: str,
    destination: Path,
    progress_callback: Callable[[int, int | None], None] | None = None,
) -> tuple[str, str]:
    parsed, hostname = _parse_public_url(url_value)
    platform, _ = _classify_url(parsed.path, hostname)
    if platform != "Direct media link":
        raise ValueError("Only direct authorized video/media links are accepted here.")

    current_url = parsed.geturl()
    for redirect_count in range(4):
        redirected, redirected_hostname = _parse_public_url(current_url)
        _validate_public_dns(redirected_hostname)

        request = Request(
            current_url,
            headers={
                "User-Agent": "ANILA-Audio-Downloader/1.0",
                "Accept": "video/*, audio/*",
            },
            method="GET",
        )
        try:
            response = build_opener(_NoRedirectHandler()).open(request, timeout=45)
            status = getattr(response, "status", response.getcode())
            if status not in range(200, 300):
                raise ValueError(f"The media server returned HTTP {status}.")
            content_type = (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            content_length = None
            content_length_header = response.headers.get("Content-Length")
            if content_length_header:
                try:
                    content_length = int(content_length_header)
                except ValueError as exc:
                    raise ValueError("The media server returned an invalid content length.") from exc
                if content_length <= 0:
                    raise ValueError("The direct media link is empty.")
                if content_length > MAX_UPLOAD_BYTES:
                    raise ValueError("The direct media file exceeds the 200 MB limit.")

            downloaded = 0
            deadline = time.monotonic() + 5 * 60
            with destination.open("wb") as output_file:
                while True:
                    if time.monotonic() > deadline:
                        raise TimeoutError("Direct media download exceeded the 5-minute limit.")
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    downloaded += len(chunk)
                    if downloaded > MAX_UPLOAD_BYTES:
                        raise ValueError("The direct media file exceeds the 200 MB limit.")
                    output_file.write(chunk)
                    if progress_callback:
                        progress_callback(downloaded, content_length)
            if downloaded == 0:
                raise ValueError("The direct media link returned an empty file.")
            return content_type, Path(parsed.path).name or "authorized-media"
        except HTTPError as exc:
            if exc.code in {301, 302, 303, 307, 308}:
                location = exc.headers.get("Location")
                if not location:
                    raise ValueError("The media server returned an invalid redirect.") from exc
                base_url = redirected.geturl()
                from urllib.parse import urljoin
                current_url = urljoin(base_url, location)
                exc.close()
                continue
            raise ValueError(f"The media server returned HTTP {exc.code}.") from exc
        except (URLError, TimeoutError, OSError) as exc:
            if isinstance(exc, TimeoutError):
                raise
            raise ValueError("Could not download the direct media link. It may be unavailable or restricted.") from exc

    raise ValueError("The direct media link redirected too many times.")


@app.post("/api/convert-link")
def convert_link():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(error="Send the direct media URL as JSON."), 400
    output_format = str(payload.get("format", "mp3")).lower()
    if output_format not in AUDIO_OUTPUT_FORMATS:
        return jsonify(error="Choose MP3 or WAV as the output format."), 400

    url_value = payload.get("url")
    try:
        parsed, hostname = _parse_public_url(url_value)
        platform, _ = _classify_url(parsed.path, hostname)
        if platform != "Direct media link":
            raise ValueError("Only direct authorized video/media links are accepted.")
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    if payload.get("authorized") is not True:
        return jsonify(error="Confirm that you own this video or have permission to download and convert it."), 400
    try:
        _validate_public_dns(hostname)
        ffmpeg = _ffmpeg_executable()
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except FileNotFoundError as exc:
        return jsonify(error=str(exc)), 503

    job_id = uuid.uuid4().hex
    extension = Path(parsed.path.lower()).suffix or ".mp4"
    upload_path = UPLOAD_DIR / f"{job_id}{extension}"
    output_path = CONVERTED_DIR / f"{job_id}.{output_format}"
    original_filename = secure_filename(Path(parsed.path).name) or "authorized-media"
    stem = Path(original_filename).stem[:80] or "anila-audio"

    job = {
        "state": "queued",
        "progress": 0,
        "message": "Downloading authorized media link.",
        "error": None,
        "filename": stem,
        "format": output_format,
        "updated_at": time.time(),
    }
    with _jobs_lock:
        _jobs[job_id] = job

    def download_and_convert():
        try:
            _set_job(job_id, state="downloading", progress=2, message="Downloading authorized media.")
            def update_download_progress(downloaded: int, total: int | None) -> None:
                progress = min(25, 2 + int(downloaded * 23 / total)) if total else 2
                _set_job(job_id, progress=progress, message="Downloading authorized media.")

            _fetch_direct_media(parsed.geturl(), upload_path, update_download_progress)
            _convert_job(job_id, upload_path, output_path, output_format, ffmpeg, progress_offset=25)
        except (ValueError, TimeoutError, RuntimeError) as exc:
            upload_path.unlink(missing_ok=True)
            output_path.unlink(missing_ok=True)
            _set_job(job_id, state="error", progress=0, message="", error=str(exc))
        except Exception:
            app.logger.exception("Unexpected direct-link conversion error for job %s", job_id)
            upload_path.unlink(missing_ok=True)
            output_path.unlink(missing_ok=True)
            _set_job(job_id, state="error", progress=0, message="", error="Could not process this direct media link.")

    threading.Thread(
        target=download_and_convert,
        daemon=True,
        name=f"anila-link-{job_id[:8]}",
    ).start()
    return jsonify(job_id=job_id, state="queued"), 202


def _probe_media(ffmpeg: str, input_path: Path, require_audio: bool = True) -> float | None:
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", str(input_path)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("The video could not be inspected within the time limit.") from exc
    except OSError as exc:
        raise RuntimeError("FFmpeg could not be started.") from exc

    diagnostic = f"{result.stdout}\n{result.stderr}"
    if not re.search(r"Stream #.*: Video:", diagnostic, re.IGNORECASE):
        raise ValueError("Choose a supported video file; audio-only files are not accepted.")
    if require_audio and not re.search(r"Stream #.*: Audio:", diagnostic, re.IGNORECASE):
        raise ValueError("No readable audio track was found in this video.")

    duration_match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", diagnostic)
    if not duration_match:
        return None
    hours, minutes, seconds = duration_match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _set_job(job_id: str, **updates) -> None:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is not None:
            job.update(updates)
            job["updated_at"] = time.time()


def _read_ffmpeg_progress(progress_path: Path, duration: float | None) -> int | None:
    try:
        contents = progress_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    matches = re.findall(r"out_time_ms=(\d+)", contents)
    if matches and duration and duration > 0:
        seconds = int(matches[-1]) / 1_000_000
        return max(1, min(99, int(seconds / duration * 100)))
    return None


def _convert_job(
    job_id: str,
    upload_path: Path,
    output_path: Path,
    output_format: str,
    ffmpeg: str,
    progress_offset: int = 0,
) -> None:
    progress_path = CONVERTED_DIR / f"{job_id}.progress"
    log_path = CONVERTED_DIR / f"{job_id}.log"
    process = None
    started = time.monotonic()
    try:
        is_video_output = output_format in VIDEO_OUTPUT_FORMATS
        media_kind = "video" if is_video_output else "audio"
        _set_job(
            job_id,
            state="converting",
            progress=progress_offset + 3,
            message=f"Checking the video and {media_kind} track.",
        )
        duration = _probe_media(ffmpeg, upload_path, require_audio=not is_video_output)
        _set_job(job_id, progress=progress_offset + 8, message=f"Converting {media_kind}.")

        if output_format == "mp3":
            stream_args = ["-map", "0:a:0", "-vn", "-codec:a", "libmp3lame", "-b:a", "192k"]
        elif output_format == "wav":
            stream_args = ["-map", "0:a:0", "-vn", "-codec:a", "pcm_s16le"]
        elif output_format == "webm":
            stream_args = [
                "-map", "0:v:0", "-map", "0:a?",
                "-codec:v", "libvpx", "-deadline", "realtime", "-cpu-used", "5", "-b:v", "1M",
                "-codec:a", "libvorbis", "-q:a", "4",
            ]
        else:
            stream_args = [
                "-map", "0:v:0", "-map", "0:a?",
                "-codec:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
                "-codec:a", "aac", "-b:a", "128k",
            ]
            if output_format == "mp4":
                stream_args.extend(["-movflags", "+faststart"])
        command = [
            ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(upload_path), *stream_args, "-f", output_format if output_format != "mkv" else "matroska",
            "-progress", str(progress_path), "-nostats",
            str(output_path),
        ]
        with log_path.open("wb") as error_log:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=error_log,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            while process.poll() is None:
                if time.monotonic() - started > CONVERSION_TIMEOUT_SECONDS:
                    process.kill()
                    process.wait()
                    raise TimeoutError("Conversion exceeded the 20-minute processing limit.")
                progress = _read_ffmpeg_progress(progress_path, duration)
                if progress is None:
                    elapsed = time.monotonic() - started
                    progress = min(90, 8 + int(elapsed / 120 * 82))
                overall_progress = progress_offset + int((100 - progress_offset) * progress / 100)
                _set_job(job_id, progress=overall_progress, message=f"Converting {media_kind}.")
                time.sleep(0.35)

        if process.returncode != 0 or not output_path.is_file() or output_path.stat().st_size == 0:
            try:
                error_text = log_path.read_text(encoding="utf-8", errors="replace")[-1200:]
            except OSError:
                error_text = ""
            app.logger.info("FFmpeg conversion failed for job %s: %s", job_id, error_text)
            raise ValueError(
                "FFmpeg could not convert this file. Check that it is a supported video with the required tracks."
            )

        ready_message = "Your video is ready." if is_video_output else "Your audio is ready."
        _set_job(job_id, state="done", progress=100, message=ready_message, error=None)
    except (ValueError, TimeoutError, RuntimeError) as exc:
        output_path.unlink(missing_ok=True)
        _set_job(job_id, state="error", progress=0, message="", error=str(exc))
    except Exception:
        app.logger.exception("Unexpected conversion error for job %s", job_id)
        output_path.unlink(missing_ok=True)
        _set_job(
            job_id,
            state="error",
            progress=0,
            message="",
            error="An unexpected conversion error occurred. Please try another file.",
        )
    finally:
        upload_path.unlink(missing_ok=True)
        progress_path.unlink(missing_ok=True)
        log_path.unlink(missing_ok=True)


@app.post("/api/convert")
def convert():
    try:
        ffmpeg = _ffmpeg_executable()
    except FileNotFoundError as exc:
        return jsonify(error=str(exc)), 503

    output_format = request.form.get("format", "").lower()
    if output_format not in OUTPUT_FORMATS:
        return jsonify(error="Choose MP3, WAV, MP4, MOV, MKV, or WebM as the output format."), 400

    uploaded = request.files.get("file")
    if uploaded is None or not uploaded.filename:
        return jsonify(error="Choose a video file to convert."), 400

    original_name = secure_filename(uploaded.filename)
    extension = Path(original_name).suffix.lower()
    if not original_name or extension not in UPLOAD_EXTENSIONS:
        return jsonify(error="Choose a video file with a supported extension (MP4, MOV, MKV, WebM, AVI, or M4V)."), 400

    job_id = uuid.uuid4().hex
    upload_path = UPLOAD_DIR / f"{job_id}{extension}"
    output_path = CONVERTED_DIR / f"{job_id}.{output_format}"
    try:
        uploaded.save(upload_path)
        if upload_path.stat().st_size == 0:
            upload_path.unlink(missing_ok=True)
            return jsonify(error="The selected file is empty."), 400
        if upload_path.stat().st_size > MAX_UPLOAD_BYTES:
            upload_path.unlink(missing_ok=True)
            return jsonify(error="The selected file exceeds the 200 MB limit."), 413
    except OSError:
        upload_path.unlink(missing_ok=True)
        app.logger.exception("Could not store an uploaded media file")
        return jsonify(error="The server could not save this upload. Please try again."), 500

    job = {
        "state": "queued",
        "progress": 0,
        "message": "Upload received. Preparing conversion.",
        "error": None,
        "filename": Path(original_name).stem[:80] or "anila-audio",
        "format": output_format,
        "updated_at": time.time(),
    }
    with _jobs_lock:
        _jobs[job_id] = job
    thread = threading.Thread(
        target=_convert_job,
        args=(job_id, upload_path, output_path, output_format, ffmpeg),
        daemon=True,
        name=f"anila-convert-{job_id[:8]}",
    )
    thread.start()
    return jsonify(job_id=job_id, state="queued"), 202


@app.get("/api/jobs/<job_id>")
def get_job(job_id: str):
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        return jsonify(error="Conversion job not found."), 404
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None:
            return jsonify(error="Conversion job not found or expired."), 404
        public_job = {
            key: job[key]
            for key in ("state", "progress", "message", "error", "filename", "format")
        }
    if public_job["state"] == "done":
        public_job["file_url"] = f"/api/files/{job_id}/{public_job['format']}"
        output_path = CONVERTED_DIR / f"{job_id}.{public_job['format']}"
        try:
            public_job["output_size"] = output_path.stat().st_size
        except OSError:
            public_job["output_size"] = 0
    return jsonify(public_job)


@app.get("/api/files/<job_id>/<output_format>")
def get_converted_file(job_id: str, output_format: str):
    if not re.fullmatch(r"[a-f0-9]{32}", job_id) or output_format not in OUTPUT_FORMATS:
        return jsonify(error="Converted file not found or expired."), 404
    path = CONVERTED_DIR / f"{job_id}.{output_format}"
    try:
        if not path.is_file() or path.stat().st_size <= 0:
            return jsonify(error="Converted media is missing, empty, or expired. Please convert the video again."), 404
    except OSError:
        app.logger.exception("Could not inspect converted media for job %s", job_id)
        return jsonify(error="The server could not access the converted file."), 500
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None or job["state"] != "done" or job["format"] != output_format:
            return jsonify(error="Converted file not found or expired."), 404
        filename = f"{job['filename']}.{output_format}"
    response = send_file(
        path,
        mimetype=OUTPUT_MIME_TYPES[output_format],
        as_attachment=request.args.get("download") == "1",
        download_name=filename,
        conditional=True,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/download/<job_id>/<output_format>")
def download_converted_file(job_id: str, output_format: str):
    if not re.fullmatch(r"[a-f0-9]{32}", job_id) or output_format not in OUTPUT_FORMATS:
        return jsonify(error="Invalid download link."), 404
    path = CONVERTED_DIR / f"{job_id}.{output_format}"
    try:
        if not path.is_file():
            return jsonify(error="The converted file is missing or expired."), 404
        if path.stat().st_size <= 0:
            return jsonify(error="The converted file is empty. Convert the video again."), 404
    except OSError:
        app.logger.exception("Could not inspect download file for job %s", job_id)
        return jsonify(error="The server could not access the converted file."), 500

    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None or job["state"] != "done" or job["format"] != output_format:
            return jsonify(error="This converted audio is not ready for download."), 409
        filename = f"{job['filename']}.{output_format}"

    response = send_file(
        path,
        mimetype=OUTPUT_MIME_TYPES[output_format],
        as_attachment=True,
        download_name=filename,
        conditional=True,
    )
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.errorhandler(RequestEntityTooLarge)
def handle_upload_too_large(_error):
    return jsonify(error="The upload exceeds the 200 MB limit."), 413


@app.errorhandler(500)
def handle_server_error(_error):
    app.logger.exception("Unhandled server error")
    return jsonify(error="The server could not complete this request. Please try again."), 500


if __name__ == "__main__":
    UPLOAD_DIR.mkdir(exist_ok=True)
    CONVERTED_DIR.mkdir(exist_ok=True)
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")), debug=False)
