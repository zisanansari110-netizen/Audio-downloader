from __future__ import annotations

import http.client
import ipaddress
import logging
import os
import re
import secrets
import socket
import ssl
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Callable
from urllib.parse import urljoin, urlsplit
from xml.sax.saxutils import escape

from flask import Flask, g, jsonify, render_template, request, send_file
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
MAX_CONCURRENT_CONVERSIONS = 2
MP3_BITRATE_OPTIONS = {"128k", "192k", "320k"}
WAV_CODEC_OPTIONS = {"pcm_s16le", "pcm_s24le"}

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES + 1024 * 1024
app.config["JSON_SORT_KEYS"] = False
app.logger.setLevel(logging.INFO)

_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()
_conversion_slots = threading.BoundedSemaphore(MAX_CONCURRENT_CONVERSIONS)


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host: str, port: int, connect_ip: str):
        super().__init__(host, port, timeout=45)
        self.connect_ip = connect_ip

    def connect(self) -> None:
        self.sock = socket.create_connection(
            (self.connect_ip, self.port),
            self.timeout,
        )


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, port: int, connect_ip: str):
        self.ssl_context = ssl.create_default_context()
        super().__init__(host, port, timeout=45, context=self.ssl_context)
        self.connect_ip = connect_ip

    def connect(self) -> None:
        sock = socket.create_connection(
            (self.connect_ip, self.port),
            self.timeout,
        )
        self.sock = self.ssl_context.wrap_socket(sock, server_hostname=self.host)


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
    g.csp_nonce = secrets.token_urlsafe(16)
    _cleanup_old_files()


@app.after_request
def add_security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    nonce = getattr(g, "csp_nonce", "")
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "img-src 'self' data: https://pagead2.googlesyndication.com; "
        "media-src 'self' blob:; "
        "style-src 'self'; "
        f"script-src 'nonce-{nonce}' 'self' https://www.googletagmanager.com "
        "https://pagead2.googlesyndication.com; "
        "connect-src 'self' https://www.google-analytics.com https://analytics.google.com "
        "https://stats.g.doubleclick.net https://pagead2.googlesyndication.com; "
        "frame-src 'self' https://googleads.g.doubleclick.net "
        "https://tpc.googlesyndication.com; "
        "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
    )
    return response


@app.context_processor
def add_seo_template_context():
    base_url = _canonical_base_url()
    return {
        "canonical_url": f"{base_url}{request.path}",
        "site_base_url": base_url,
        "csp_nonce": getattr(g, "csp_nonce", ""),
    }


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


def _validate_public_dns(hostname: str) -> tuple[str, ...]:
    normalized = _public_hostname(hostname)
    try:
        records = socket.getaddrinfo(normalized, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError("This media hostname could not be resolved.") from exc
    if not records:
        raise ValueError("This media hostname could not be resolved.")
    addresses = []
    for record in records:
        ip = record[4][0]
        try:
            address = ipaddress.ip_address(ip)
        except ValueError as exc:
            raise ValueError("This media hostname resolved to an invalid address.") from exc
        if not address.is_global:
            raise ValueError("Private and non-public media hosts are not accepted.")
        if ip not in addresses:
            addresses.append(ip)
    return tuple(addresses)


def _open_pinned_response(
    parsed,
    hostname: str,
    addresses: tuple[str, ...],
) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    connection_type = (
        _PinnedHTTPSConnection if parsed.scheme.lower() == "https" else _PinnedHTTPConnection
    )
    target = parsed.path or "/"
    if parsed.query:
        target = f"{target}?{parsed.query}"
    host_header = f"{hostname}:{port}" if parsed.port is not None else hostname
    last_error = None

    for address in addresses:
        connection = connection_type(hostname, port, address)
        try:
            connection.request(
                "GET",
                target,
                headers={
                    "Host": host_header,
                    "User-Agent": "ANILA-Audio-Downloader/1.0",
                    "Accept": "video/*, audio/*",
                },
            )
            return connection, connection.getresponse()
        except (http.client.HTTPException, OSError) as exc:
            connection.close()
            last_error = exc

    if last_error is not None:
        raise last_error
    raise OSError("The media hostname did not resolve to a public address.")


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
        title="ANILA Audio Converter | MP3, WAV & Video",
        description=(
            "Convert your own videos to MP3 or WAV audio, or to MP4, MOV, MKV, or WebM. "
            "Upload a file or use an authorized direct media link with ANILA Audio."
        ),
    )


@app.get("/about")
def about():
    return render_template(
        "page.html",
        title="About ANILA Audio Downloader",
        description=(
            "Learn how ANILA Audio converts authorized video files, which formats it supports, "
            "and how temporary media processing works."
        ),
        content=[
            (
                "What ANILA does",
                "ANILA is a Flask application for converting video files into MP3 or WAV audio, or into MP4, MOV, MKV, and WebM video. It provides upload progress, conversion status, an audio preview, and temporary downloads. It does not provide accounts, cloud libraries, batch queues, or media hosting.",
            ),
            (
                "How conversion works",
                "The application sends an uploaded video to its server and processes it with FFmpeg. Audio extraction selects the first available audio stream; MP3 can be encoded at 128, 192, or 320 kb/s, while WAV can use uncompressed 16-bit or 24-bit PCM. Video output uses H.264 for MP4, MOV, and MKV, or VP8 for WebM. Codec support can vary with the input.",
            ),
            (
                "Supported sources and limits",
                "Video uploads may use 3GP, AVI, M4V, MKV, MOV, MP4, MPEG, MPG, OGV, TS, WebM, or WMV extensions. Files are limited to 200 MB. Audio extraction requires a video stream and a readable audio track; video conversion requires a video stream.",
            ),
            (
                "A deliberate boundary for social platforms",
                "YouTube and Instagram links are recognized so that visitors can open the official platform page, but their media is not fetched. ANILA does not bypass DRM, login requirements, privacy settings, or platform download controls. A direct public media file is accepted only after the visitor confirms permission.",
            ),
            (
                "Temporary processing, not permanent storage",
                "The uploaded source is removed when its conversion job finishes or fails. Generated files are eligible for cleanup after 24 hours; cleanup runs when the server receives requests, so removal is best-effort and a Render restart may remove files sooner. See the Privacy Policy for the full details.",
            ),
        ],
    )


@app.get("/contact")
def contact():
    return render_template(
        "page.html",
        title="Contact ANILA Audio Downloader",
        description=(
            "Find ANILA Audio's currently published contact option and practical guidance "
            "for reporting a technical problem."
        ),
        content=[
            (
                "Current contact option",
                "There is no contact form, published email address, or guaranteed support response for this deployment. The site currently links to the public Instagram profile @zishan_110; use that existing profile if you wish, but its owner may not accept or answer support requests.",
            ),
            (
                "For the site operator",
                "Before offering this service as a supported product, publish a monitored contact method here and confirm that it can receive technical, privacy, and copyright-related notices. No business address, response time, or support commitment is stated because none is configured in this project.",
            ),
            (
                "Reporting a technical issue",
                "Include the page or feature, browser and operating system, selected input and output formats, approximate file size, and the exact error message. Do not send media files, passwords, private links, or other sensitive information unless the operator has explicitly provided a secure channel.",
            ),
        ],
    )


@app.get("/privacy")
def privacy():
    return render_template(
        "page.html",
        title="Privacy Policy | ANILA Audio",
        description=(
            "Learn how ANILA Audio processes uploaded media and URLs, retains generated files, "
            "uses browser storage, and configures Google Analytics."
        ),
        content=[
            (
                "Uploaded files and converted output",
                "When you upload a video, the file is sent to the Flask server for processing with FFmpeg. The server accepts files up to 200 MB and removes the source upload when the conversion job finishes, including failed conversion attempts. The generated output is stored temporarily in the application's converted-files directory and is eligible for cleanup after 24 hours. Cleanup runs on incoming requests, so deletion is best-effort rather than a guaranteed timed erasure. Render Free restarts may discard temporary files sooner.",
            ),
            (
                "Pasted URLs",
                "The URL-check action sends the submitted URL to this server for syntax checks and platform classification; it does not fetch media or metadata. YouTube, Instagram, and general website URLs are not downloaded. If you confirm that you have permission, a direct public media URL with a supported video-file extension may be fetched by this server over HTTP or HTTPS, subject to public-host validation, the 200 MB limit, and a five-minute download limit. The source is then processed and removed like an upload.",
            ),
            (
                "Browser storage",
                "Audio conversion history and the selected color theme are saved in this browser's local storage. History contains the output filename, format, size, creation time, and temporary job identifierâ€”not the media bytes. Clearing site storage removes these browser-side entries. Video conversions are not added to that audio history.",
            ),
            (
                "Analytics, advertising, and hosting",
                "The page loads a Google Analytics 4 tag configured with measurement ID G-048VQV6G7X and an AdSense Auto Ads script for publisher ca-pub-4473151747640960. Google may receive usage and technical data according to the tag configuration, account settings, consent choices, and Google's applicable terms and privacy disclosures. Whether and where ads appear is controlled by the approved AdSense account and site configuration. The hosting provider may process request and operational logs. The site operator should review AdSense eligibility, consent requirements, and provider terms and update this notice when configuration changes.",
            ),
            (
                "No account or third-party media API",
                "This application has no user account system and does not send submitted media to a paid conversion API. The server itself receives uploaded files and authorized direct-media URLs for the conversion work described above. Do not submit confidential content to a service unless you trust its operator and hosting environment.",
            ),
        ],
    )


@app.get("/terms")
def terms():
    return render_template(
        "page.html",
        title="Terms of Service | ANILA Audio",
        description=(
            "Review ANILA Audio's terms for authorized media, supported conversion, platform "
            "restrictions, temporary files, and service availability."
        ),
        content=[
            (
                "Permission and lawful use",
                "Use the converter only for media that you created, that is available for your intended use under its license, or that you are otherwise authorized to process. You are responsible for complying with applicable copyright law, licenses, and the source service's terms. Public accessibility alone is not permission to download or convert a file.",
            ),
            (
                "Platform and access restrictions",
                "ANILA does not fetch YouTube or Instagram media and does not bypass DRM, login requirements, private-content controls, or download protections. Do not use the service to evade technical measures or access content without authorization.",
            ),
            (
                "Files, limits, and temporary availability",
                "Uploads and direct media files are limited to 200 MB. Direct-file retrieval is subject to a five-minute transfer limit, and an FFmpeg conversion is limited to 20 minutes. Source files are removed when a conversion attempt ends; generated results are temporary, eligible for cleanup after 24 hours, and may disappear sooner after a hosting restart.",
            ),
            (
                "Your files and service risks",
                "You remain responsible for keeping your own copies of source material and downloaded results. Do not upload confidential or sensitive media to a server you do not control. Conversion can fail because of file damage, unsupported codecs, resource limits, or hosting interruptions; availability and retention are not guaranteed.",
            ),
            (
                "Changes and contact",
                "The site operator may change limits, features, or availability. No paid service, service-level commitment, or guaranteed support response is offered by this project. See the Contact page for the contact option currently published by the deployment.",
            ),
        ],
    )


@app.get("/copyright")
def copyright_policy():
    return render_template(
        "page.html",
        title="Copyright Policy | ANILA Audio",
        description=(
            "Learn how copyright and platform permissions apply to ANILA Audio, and what "
            "contact information is currently available for rights concerns."
        ),
        content=[
            (
                "Use media you are allowed to process",
                "Only convert work you created, material whose license permits the intended use, public-domain material, or work for which you have permission. A working public URL does not establish ownership or grant a download or derivative-use right.",
            ),
            (
                "Respect source-platform controls",
                "Use the platform's official viewing, export, or download features and follow its terms. ANILA does not retrieve media from Instagram or YouTube, access private posts, defeat DRM, or bypass other download restrictions.",
            ),
            (
                "Temporary copies",
                "An authorized file is transferred to the server for processing. The original source file is removed when the conversion job ends; generated outputs are temporary and eligible for cleanup after 24 hours. These processing details do not expand the rights you have in the source work.",
            ),
            (
                "Rights concerns and contact details",
                "This project does not configure a formal copyright notice procedure or publish a legal email address or business address. The Contact page describes the only public profile currently linked by the site and recommends that the operator publish a monitored rights-contact channel before offering the service publicly. No response time or legal process is promised here.",
            ),
        ],
    )


@app.get("/robots.txt")
def robots():
    base_url = _canonical_base_url()
    body = f"User-agent: *\nAllow: /\nSitemap: {base_url}/sitemap.xml\n"
    return body, 200, {"Content-Type": "text/plain; charset=utf-8"}


@app.get("/ads.txt")
def ads_txt():
    body = "google.com, pub-4473151747640960, DIRECT, f08c47fec0942fa0\n"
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
    return f"https://{parsed.netloc}"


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
    url_value = payload.get("url")
    if not isinstance(url_value, str):
        return jsonify(error="Paste a complete URL in the 'url' field."), 400
    try:
        parsed, hostname = _parse_public_url(url_value)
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
            else "Link format checked. No media or metadata was fetched. Use the platformâ€™s official site "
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
    for _ in range(4):
        redirected, redirected_hostname = _parse_public_url(current_url)
        addresses = _validate_public_dns(redirected_hostname)
        try:
            connection, response = _open_pinned_response(
                redirected,
                redirected_hostname,
                addresses,
            )
            try:
                status = response.status
                if status in {301, 302, 303, 307, 308}:
                    location = response.headers.get("Location")
                    if not location:
                        raise ValueError("The media server returned an invalid redirect.")
                    current_url = urljoin(redirected.geturl(), location)
                    continue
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
                return content_type, Path(redirected.path).name or "authorized-media"
            finally:
                response.close()
                connection.close()
        except (http.client.HTTPException, TimeoutError, OSError) as exc:
            if isinstance(exc, TimeoutError):
                raise
            raise ValueError("Could not download the direct media link. It may be unavailable or restricted.") from exc

    raise ValueError("The direct media link redirected too many times.")


@app.post("/api/convert-link")
def convert_link():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(error="Send the direct media URL as JSON."), 400
    url_value = payload.get("url")
    if not isinstance(url_value, str):
        return jsonify(error="Send a valid direct media URL."), 400
    output_format = str(payload.get("format", "mp3")).lower()
    if output_format not in AUDIO_OUTPUT_FORMATS:
        return jsonify(error="Choose MP3 or WAV as the output format."), 400
    audio_quality = str(payload.get("quality", "192k")).strip().lower()
    if output_format == "mp3":
        if audio_quality not in MP3_BITRATE_OPTIONS:
            return jsonify(error="Choose 128 kb/s, 192 kb/s, or 320 kb/s MP3 quality."), 400
    elif audio_quality not in WAV_CODEC_OPTIONS:
        audio_quality = "pcm_s16le"
        if payload.get("quality") not in {None, "", "16-bit", "pcm_s16le"}:
            return jsonify(error="Choose 16-bit or 24-bit WAV quality."), 400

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
        "quality": audio_quality,
        "updated_at": time.time(),
    }
    with _jobs_lock:
        _jobs[job_id] = job

    if not _conversion_slots.acquire(blocking=False):
        with _jobs_lock:
            _jobs.pop(job_id, None)
        return jsonify(error="The converter is busy. Please wait and try again."), 503

    def download_and_convert():
        try:
            _set_job(job_id, state="downloading", progress=2, message="Downloading authorized media.")
            def update_download_progress(downloaded: int, total: int | None) -> None:
                progress = min(25, 2 + int(downloaded * 23 / total)) if total else 2
                _set_job(job_id, progress=progress, message="Downloading authorized media.")

            _fetch_direct_media(parsed.geturl(), upload_path, update_download_progress)
            _convert_job(
                job_id,
                upload_path,
                output_path,
                output_format,
                ffmpeg,
                progress_offset=25,
                audio_quality=audio_quality,
            )
        except (ValueError, TimeoutError, RuntimeError) as exc:
            upload_path.unlink(missing_ok=True)
            output_path.unlink(missing_ok=True)
            _set_job(job_id, state="error", progress=0, message="", error=str(exc))
        except Exception:
            app.logger.exception("Unexpected direct-link conversion error for job %s", job_id)
            upload_path.unlink(missing_ok=True)
            output_path.unlink(missing_ok=True)
            _set_job(job_id, state="error", progress=0, message="", error="Could not process this direct media link.")
        finally:
            _conversion_slots.release()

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
    audio_quality: str = "192k",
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
            stream_args = ["-map", "0:a:0", "-vn", "-codec:a", "libmp3lame", "-b:a", audio_quality]
        elif output_format == "wav":
            stream_args = ["-map", "0:a:0", "-vn", "-codec:a", audio_quality]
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
    audio_quality = request.form.get("quality", "").strip().lower()
    if output_format == "mp3":
        if not audio_quality:
            audio_quality = "192k"
        if audio_quality not in MP3_BITRATE_OPTIONS:
            return jsonify(error="Choose 128 kb/s, 192 kb/s, or 320 kb/s MP3 quality."), 400
    elif output_format == "wav":
        if not audio_quality:
            audio_quality = "pcm_s16le"
        if audio_quality not in WAV_CODEC_OPTIONS:
            return jsonify(error="Choose 16-bit or 24-bit WAV quality."), 400
    else:
        audio_quality = "192k"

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
        "quality": audio_quality,
        "updated_at": time.time(),
    }
    with _jobs_lock:
        _jobs[job_id] = job
    if not _conversion_slots.acquire(blocking=False):
        upload_path.unlink(missing_ok=True)
        with _jobs_lock:
            _jobs.pop(job_id, None)
        return jsonify(error="The converter is busy. Please wait and try again."), 503

    def run_conversion():
        try:
            _convert_job(
                job_id,
                upload_path,
                output_path,
                output_format,
                ffmpeg,
                audio_quality=audio_quality,
            )
        finally:
            _conversion_slots.release()

    thread = threading.Thread(
        target=run_conversion,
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
