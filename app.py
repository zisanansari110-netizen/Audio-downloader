from __future__ import annotations

import http.client
import ipaddress
import logging
import os
import re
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

from flask import Flask, jsonify, redirect, render_template, request, send_file, url_for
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
    _cleanup_old_files()


ADSENSE_PUBLISHER_ID = os.environ.get("ADSENSE_PUBLISHER_ID", "pub-4473151747640960").strip() or "pub-4473151747640960"
INSTAGRAM_HANDLE = "@_zishan_110"
INSTAGRAM_URL = "https://www.instagram.com/_zishan_110/"

SEO_TOOL_PAGES: dict[str, dict] = {
    "mp4-to-mp3": {
        "path": "/mp4-to-mp3",
        "label": "MP4 to MP3",
        "title": "MP4 to MP3 Converter Online | ANILA Audio",
        "heading": "Convert MP4 to MP3",
        "eyebrow": "AUDIO EXTRACTOR · MP3 192 KB/S",
        "description": (
            "Extract clear 192 kb/s MP3 audio from your authorized MP4 videos online. "
            "No account needed, 200 MB upload limit, and automatic source cleanup."
        ),
        "cta_label": "Open MP3 Converter",
        "cta_href": "/#audio-downloader",
        "input_format": "MP4",
        "output_format": "MP3 (192 kb/s)",
        "steps": [
            "Open the Audio Downloader tool on ANILA Audio and choose the Upload a video tab.",
            "Select an MP4 video you own or have permission to convert (up to 200 MB).",
            "Choose MP3 · Compressed as the output format and start the conversion.",
            "Preview the finished audio directly in your browser, then click Download Audio to save it.",
        ],
        "highlights": [
            ("Why MP3?", "MP3 offers a small, universally compatible audio file that plays on every phone, laptop, car stereo, and podcast app."),
            ("Encoding details", "ANILA extracts the first readable audio track using FFmpeg and encodes it with libmp3lame at a balanced 192 kb/s bitrate."),
            ("File handling", "Your original video is deleted as soon as processing finishes. Converted files remain available temporarily for up to 24 hours."),
        ],
        "faqs": [
            ("Is converting MP4 to MP3 free?", "Yes. No account or subscription is required, and files up to 200 MB can be converted directly from the browser."),
            ("Can I convert YouTube or Instagram MP4 links?", "No. ANILA does not fetch media from YouTube or Instagram. Upload a video file you own or have permission to process."),
            ("What if my MP4 has no sound?", "Audio extraction requires a readable audio stream. Silent video files cannot be converted to MP3."),
        ],
    },
    "video-to-wav": {
        "path": "/video-to-wav",
        "label": "Video to WAV",
        "title": "Video to WAV Converter Online | ANILA Audio",
        "heading": "Convert Video to WAV",
        "eyebrow": "AUDIO EXTRACTOR · 16-BIT PCM WAV",
        "description": (
            "Convert authorized MP4, MOV, MKV, or WebM videos into uncompressed 16-bit PCM WAV audio. "
            "Ideal for video editing and clean post-production."
        ),
        "cta_label": "Open WAV Converter",
        "cta_href": "/#audio-downloader",
        "input_format": "MP4, MOV, MKV, WebM, AVI",
        "output_format": "WAV (16-bit PCM)",
        "steps": [
            "Open the Audio Downloader section and select the Upload a video tab.",
            "Choose a supported video file you own or are authorized to convert (up to 200 MB).",
            "Select WAV · Uncompressed from the output format menu.",
            "Wait for FFmpeg processing to complete, preview the track, and save your WAV file.",
        ],
        "highlights": [
            ("Why WAV?", "WAV stores uncompressed 16-bit PCM audio without adding another round of lossy compression, making it easier to edit in audio or video software."),
            ("File size note", "Uncompressed WAV files are much larger than MP3 files. Make sure you have enough storage space before saving long recordings."),
            ("Quality expectation", "Converting a compressed source to WAV preserves its existing audio accurately, though it cannot restore detail lost earlier."),
        ],
        "faqs": [
            ("Should I pick WAV or MP3?", "Pick WAV when you plan to edit the audio in a DAW or video editor. Pick MP3 for smaller files that are easy to share and listen to."),
            ("Which video formats work for WAV extraction?", "You can upload 3GP, AVI, M4V, MKV, MOV, MP4, MPEG, MPG, OGV, TS, WebM, and WMV files up to 200 MB."),
        ],
    },
    "mkv-to-mp4": {
        "path": "/mkv-to-mp4",
        "label": "MKV to MP4",
        "title": "MKV to MP4 Converter Online | ANILA Audio",
        "heading": "Convert MKV to MP4",
        "eyebrow": "VIDEO CONVERTER · H.264 + AAC",
        "description": (
            "Convert authorized MKV videos to widely compatible H.264 MP4 files with AAC audio online. "
            "Fast playback on phones, browsers, and editing apps."
        ),
        "cta_label": "Open Video Converter",
        "cta_href": "/#video-converter",
        "input_format": "MKV",
        "output_format": "MP4 (H.264 + AAC)",
        "steps": [
            "Go to the Video Converter section on ANILA Audio.",
            "Drop or select your authorized MKV video file (up to 200 MB).",
            "Keep MP4 · H.264 selected as the output format and click Convert Video.",
            "Track real-time progress and download your ready-to-share MP4 file.",
        ],
        "highlights": [
            ("Better compatibility", "MKV is flexible for archiving, but many phones, messaging apps, and editors prefer MP4. H.264 + AAC works almost everywhere."),
            ("Streaming-ready output", "ANILA writes MP4 files with faststart metadata enabled so playback starts quickly when uploaded or streamed."),
            ("Privacy & limits", "Source files are removed after processing finishes. Outputs are temporary and eligible for cleanup after 24 hours."),
        ],
        "faqs": [
            ("Does MKV to MP4 preserve audio?", "Yes, when your MKV file includes a readable audio stream, it is converted to AAC at 128 kb/s inside the MP4."),
            ("What is the maximum file size?", "You can upload MKV files up to 200 MB with a 20-minute FFmpeg processing limit."),
        ],
    },
    "mov-to-mp4": {
        "path": "/mov-to-mp4",
        "label": "MOV to MP4",
        "title": "MOV to MP4 Converter Online | ANILA Audio",
        "heading": "Convert MOV to MP4",
        "eyebrow": "VIDEO CONVERTER · H.264 + AAC",
        "description": (
            "Convert QuickTime MOV videos you own into universal H.264 MP4 files online. "
            "No signup required, faststart playback, and automatic cleanup."
        ),
        "cta_label": "Open Video Converter",
        "cta_href": "/#video-converter",
        "input_format": "MOV",
        "output_format": "MP4 (H.264 + AAC)",
        "steps": [
            "Open the Video Converter tool on ANILA Audio.",
            "Upload your authorized MOV video file (up to 200 MB).",
            "Select MP4 · H.264 as the output container and click Convert Video.",
            "Download the converted MP4 once processing reaches 100%.",
        ],
        "highlights": [
            ("Easier sharing", "MOV files from cameras and phones can be large and less compatible with Windows or web apps. Converting to MP4 simplifies sharing and uploads."),
            ("Clean encoding", "Videos are converted to standard yuv420p H.264 video with faststart enabled for reliable playback across devices."),
            ("No watermark", "ANILA never stamps watermarks onto your converted videos."),
        ],
        "faqs": [
            ("Can I convert silent MOV clips?", "Yes. Video conversion requires a video stream; an audio track is optional."),
            ("Are my videos stored permanently?", "No. Source uploads are deleted when conversion ends, and output files expire automatically."),
        ],
    },
    "webm-to-mp4": {
        "path": "/webm-to-mp4",
        "label": "WebM to MP4",
        "title": "WebM to MP4 Converter Online | ANILA Audio",
        "heading": "Convert WebM to MP4",
        "eyebrow": "VIDEO CONVERTER · H.264 + AAC",
        "description": (
            "Convert WebM clips into standard H.264 MP4 videos online for smooth editing and sharing "
            "on mobile devices and social platforms."
        ),
        "cta_label": "Open Video Converter",
        "cta_href": "/#video-converter",
        "input_format": "WebM",
        "output_format": "MP4 (H.264 + AAC)",
        "steps": [
            "Scroll to the Video Converter tool on ANILA Audio.",
            "Select an authorized WebM recording or clip (up to 200 MB).",
            "Choose MP4 · H.264 as your target format and click Convert Video.",
            "Save the resulting MP4 file when the conversion finishes.",
        ],
        "highlights": [
            ("Great for screen recordings", "Many browser-based recorders save clips as WebM. Converting to MP4 makes them ready for editors, WhatsApp, and mobile players."),
            ("Standard codecs", "Output uses H.264 (yuv420p) video and AAC audio so playback stays smooth on both desktop and mobile."),
            ("Simple workflow", "No software installs, no account signup, and clear progress reporting throughout processing."),
        ],
        "faqs": [
            ("Why won't my WebM open in my video editor?", "Some older editors and mobile apps do not fully support WebM containers or VP8/VP9 streams. Converting to H.264 MP4 solves that."),
            ("Is there a file size limit?", "Each uploaded WebM file can be up to 200 MB."),
        ],
    },
    "avi-to-mp4": {
        "path": "/avi-to-mp4",
        "label": "AVI to MP4",
        "title": "AVI to MP4 Converter Online | ANILA Audio",
        "heading": "Convert AVI to MP4",
        "eyebrow": "VIDEO CONVERTER · H.264 + AAC",
        "description": (
            "Modernize older authorized AVI videos by converting them to compact H.264 MP4 files online. "
            "Play smoothly on phones, TVs, and modern browsers."
        ),
        "cta_label": "Open Video Converter",
        "cta_href": "/#video-converter",
        "input_format": "AVI",
        "output_format": "MP4 (H.264 + AAC)",
        "steps": [
            "Open the Video Converter on ANILA Audio.",
            "Upload your authorized AVI video file (up to 200 MB).",
            "Select MP4 · H.264 and click Convert Video.",
            "Download your newly encoded MP4 file once conversion completes.",
        ],
        "highlights": [
            ("Smaller, modern format", "Legacy AVI files are often bulky and unsupported in web browsers. H.264 MP4 reduces clutter while preserving broad compatibility."),
            ("Browser & phone ready", "The converted MP4 uses yuv420p H.264 with faststart metadata and AAC audio when present."),
            ("Temporary storage", "Original AVI files are deleted immediately after conversion ends, and outputs are temporary."),
        ],
        "faqs": [
            ("Will all AVI files convert successfully?", "Most standard AVI files with readable video codecs convert cleanly. Heavily damaged or proprietary-codec files may fail."),
            ("Can I extract just the audio from an AVI?", "Yes. Use the Audio Downloader section on the homepage and choose MP3 or WAV."),
        ],
    },
}


def _safe_support_url() -> str:
    raw = os.environ.get("SUPPORT_URL", "").strip()
    if not raw:
        return ""
    parsed = urlsplit(raw)
    if parsed.scheme.lower() in {"https", "http"} and parsed.netloc:
        return raw
    return ""


def _contact_email() -> str:
    raw = os.environ.get("CONTACT_EMAIL", "").strip()
    if raw and re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", raw):
        return raw
    return ""


@app.after_request
def add_security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "img-src 'self' data: https:; "
        "media-src 'self' blob:; "
        "style-src 'self' 'unsafe-inline'; "
        "script-src 'self' https://www.googletagmanager.com https://pagead2.googlesyndication.com "
        "https://partner.googleadservices.com https://tpc.googlesyndication.com "
        "https://ep2.adtrafficquality.google https://www.google.com; "
        "connect-src 'self' https://www.google-analytics.com https://region1.google-analytics.com "
        "https://analytics.google.com https://stats.g.doubleclick.net "
        "https://pagead2.googlesyndication.com https://googleads.g.doubleclick.net "
        "https://ep1.adtrafficquality.google https://ep2.adtrafficquality.google; "
        "frame-src 'self' https://googleads.g.doubleclick.net https://tpc.googlesyndication.com "
        "https://www.google.com https://ep2.adtrafficquality.google; "
        "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
    )
    return response


@app.context_processor
def add_seo_template_context():
    base_url = _canonical_base_url()
    return {
        "canonical_url": f"{base_url}{request.path}",
        "site_base_url": base_url,
        "contact_email": _contact_email(),
        "support_url": _safe_support_url(),
        "google_site_verification": os.environ.get("GOOGLE_SITE_VERIFICATION", "").strip(),
        "instagram_handle": INSTAGRAM_HANDLE,
        "instagram_url": INSTAGRAM_URL,
        "seo_tool_pages": list(SEO_TOOL_PAGES.values()),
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
                "The application sends an uploaded video to its server and processes it with FFmpeg. Audio extraction selects the first available audio stream; MP3 is encoded at 192 kb/s, while WAV uses uncompressed 16-bit PCM. Video output uses H.264 for MP4, MOV, and MKV, or VP8 for WebM. Codec support can vary with the input.",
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
    email = _contact_email()
    direct_channel = (
        f"You can reach the ANILA Audio team directly by email at {email} or via our public "
        f"Instagram profile {INSTAGRAM_HANDLE}."
        if email
        else (
            f"You can reach ANILA Audio through the official public Instagram profile "
            f"{INSTAGRAM_HANDLE} for general questions, feedback, and technical bug reports."
        )
    )
    return render_template(
        "page.html",
        title="Contact ANILA Audio Downloader",
        description=(
            "Contact ANILA Audio for technical help, feedback, privacy questions, "
            "or copyright notices regarding our audio and video conversion tools."
        ),
        content=[
            (
                "How to reach us",
                direct_channel,
            ),
            (
                "Reporting a technical issue",
                "To help us diagnose conversion problems quickly, include the page or tool used, your browser and operating system, the input and output formats, approximate file size, and the exact error message shown on screen.",
            ),
            (
                "Privacy and copyright inquiries",
                "Please avoid sending confidential media files, passwords, or private account links. For questions about data handling, temporary storage, or rights concerns, review the Privacy Policy and Copyright Policy alongside your message.",
            ),
        ],
    )


@app.get("/privacy")
def privacy():
    return render_template(
        "page.html",
        title="Privacy Policy | ANILA Audio",
        description=(
            "Learn how ANILA Audio processes uploaded media and URLs, retains temporary files, "
            "uses browser storage, Google Analytics 4, and Google AdSense."
        ),
        content=[
            (
                "Uploaded files and converted output",
                "When you upload a video, the file is sent to the server for processing with FFmpeg. Uploads are limited to 200 MB, and the source file is removed when the conversion job finishes or fails. Generated output files are stored temporarily and become eligible for automatic cleanup after 24 hours; hosting restarts may remove temporary files sooner.",
            ),
            (
                "Pasted URLs",
                "The URL-check action sends the submitted URL to the server for syntax checks and platform classification without fetching media or metadata. YouTube, Instagram, and general website URLs are never downloaded. After you confirm permission, a direct public video URL with a supported extension may be fetched over HTTP or HTTPS subject to public-host validation, the 200 MB limit, and a five-minute transfer limit, then removed after conversion.",
            ),
            (
                "Browser storage",
                "Recent audio conversion history and your chosen light or dark theme are saved locally in your browser's storage. History records the output filename, format, size, creation time, and temporary job identifier—never the media contents. Clearing site data removes these entries immediately.",
            ),
            (
                "Analytics and Google AdSense advertising",
                "This site uses Google Analytics 4 (measurement ID G-048VQV6G7X) to understand overall site usage and improve tool reliability. It also loads Google AdSense (publisher ID ca-pub-4473151747640960) to display advertisements that help keep the converter free to use. Third-party vendors, including Google, may use cookies to serve ads based on a visitor's prior visits to this or other websites. You can manage or opt out of personalized advertising through Google's Ad Settings at https://adssettings.google.com/.",
            ),
            (
                "Hosting logs and data safety",
                "Our hosting provider may process standard request and operational logs such as IP addresses, browser type, and timestamps for security and uptime. ANILA has no user account system and does not send your uploaded files to paid third-party conversion APIs. Do not upload sensitive or confidential media.",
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
                "You remain responsible for keeping your own copies of source material and downloaded results. Do not upload confidential or sensitive media. Conversion can fail because of file damage, unsupported codecs, resource limits, or hosting interruptions; availability and retention are not guaranteed.",
            ),
            (
                "Updates and contact",
                "We may update these terms, supported formats, or service limits as the site evolves. Continued use of ANILA Audio indicates acceptance of the current terms. Visit the Contact page if you have questions or need to report an issue.",
            ),
        ],
    )


@app.get("/copyright")
def copyright_policy():
    email = _contact_email()
    contact_sentence = (
        f"Rights holders may send notices to {email} or reach out via {INSTAGRAM_HANDLE} on Instagram."
        if email
        else f"Rights holders may send inquiries through the Contact page or via {INSTAGRAM_HANDLE} on Instagram."
    )
    return render_template(
        "page.html",
        title="Copyright Policy | ANILA Audio",
        description=(
            "Learn how copyright and platform permissions apply to ANILA Audio, and how to "
            "submit rights or DMCA-related concerns."
        ),
        content=[
            (
                "Use media you are allowed to process",
                "Only convert work you created, material whose license permits the intended use, public-domain material, or work for which you have permission. A working public URL does not establish ownership or grant a download or derivative-use right.",
            ),
            (
                "Respect source-platform controls",
                "Use each platform's official viewing, export, or download features and follow its terms. ANILA does not retrieve media from Instagram or YouTube, access private posts, defeat DRM, or bypass download restrictions.",
            ),
            (
                "Temporary copies",
                "An authorized file is transferred to the server solely for conversion. The original source file is removed when the conversion job ends, and generated outputs are temporary and eligible for cleanup after 24 hours. These processing details do not expand the rights you have in the source work.",
            ),
            (
                "DMCA and rights inquiries",
                f"ANILA respects intellectual property rights. {contact_sentence} Please include the relevant URL or details describing the concern, your contact information, and confirmation of your authority to act on behalf of the rights holder.",
            ),
        ],
    )


@app.get("/dmca")
def dmca_redirect():
    return redirect(url_for("copyright_policy"), code=301)


def _render_seo_tool_page(slug: str):
    page = SEO_TOOL_PAGES[slug]
    return render_template(
        "converter_guide.html",
        title=page["title"],
        description=page["description"],
        tool_page=page,
    )


for _seo_slug in SEO_TOOL_PAGES:
    app.add_url_rule(
        f"/{_seo_slug}",
        endpoint=f"seo_page_{_seo_slug.replace('-', '_')}",
        view_func=lambda slug=_seo_slug: _render_seo_tool_page(slug),
        methods=["GET"],
    )


@app.get("/ads.txt")
def ads_txt():
    body = f"google.com, {ADSENSE_PUBLISHER_ID}, DIRECT, f08c47fec0942fa0\n"
    return body, 200, {"Content-Type": "text/plain; charset=utf-8"}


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
    return f"https://{parsed.netloc}"


@app.get("/sitemap.xml")
def sitemap():
    configured_base = _canonical_base_url()
    paths = (
        "/",
        "/about",
        "/contact",
        "/privacy",
        "/terms",
        "/copyright",
        *[page["path"] for page in SEO_TOOL_PAGES.values()],
    )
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


@app.errorhandler(404)
def handle_not_found(_error):
    if request.path.startswith("/api/"):
        return jsonify(error="The requested resource was not found."), 404
    return (
        render_template(
            "error.html",
            title="Page Not Found | ANILA Audio",
            description="This page could not be found. Return to ANILA Audio to convert your media files.",
        ),
        404,
    )


@app.errorhandler(500)
def handle_server_error(_error):
    app.logger.exception("Unhandled server error")
    return jsonify(error="The server could not complete this request. Please try again."), 500


if __name__ == "__main__":
    UPLOAD_DIR.mkdir(exist_ok=True)
    CONVERTED_DIR.mkdir(exist_ok=True)
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")), debug=False)
