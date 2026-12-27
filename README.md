# ANILA AUDIO

ANILA AUDIO is a Flask application for converting authorized video files into MP3/WAV audio or MP4/MOV/MKV/WebM video. The responsive interface is rendered from `templates/` and uses the existing FFmpeg-backed job API.

## Run locally

Requirements: Python 3.10 or newer. The `imageio-ffmpeg` dependency supplies FFmpeg; no separate paid service or API key is required.

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python app.py
```

Open `http://127.0.0.1:5000`. To use another FFmpeg executable, set `ANILA_FFMPEG_PATH` to its path. The canonical URL defaults to `https://audio-downloader-free.onrender.com`; set `PUBLIC_BASE_URL` to the public site origin when deploying a different domain. Canonical, sitemap, and robots URLs always use HTTPS.

## Deploy

Deploy the existing Flask app with a WSGI server, for example:

```text
gunicorn app:app
```

The app uses the existing `uploads/` and `converted/` directories for temporary media. Keep those directories writable and use an ephemeral filesystem in production. Uploaded source files are removed after conversion; generated files are automatically expired after 24 hours. Render Free instances can restart or sleep, so in-memory conversion jobs are not persistent across restarts.

## Use and supported formats

- **Audio downloader:** Convert an authorized direct, public video-file URL or upload a video you own/have permission to process. Audio output is MP3 or WAV.
- **Video converter:** Upload MP4, MOV, MKV, WebM, AVI, M4V, or another listed FFmpeg-readable input and choose MP4, MOV, MKV, or WebM output.
- Uploads and direct media files are limited to 200 MB. Conversion time and supported codecs depend on the FFmpeg build and Render resources.
- YouTube, Instagram, and general website URLs are only checked and linked to their official site. ANILA does not retrieve social media content or bypass login protections, DRM, access controls, or platform download restrictions. Direct-link processing requires an explicit permission confirmation.
- Do not upload confidential media to a service you do not control.

## Routes and checks

Existing About, Contact, Privacy, Terms, Copyright, `robots.txt`, and `sitemap.xml` routes remain available. Run the Flask tests with:

```powershell
python -m unittest -v
```
