<<<<<<< HEAD
# ANILA Audio Downloader

A responsive Flask website for converting local videos you own or are authorized to process into MP3 or WAV. FFmpeg runs on the server hosting the app. YouTube, Instagram, and other pasted links are only validated and classified; the server does not fetch link content or expose a social-media download option.

## Requirements

- Windows 10 or later
- Python 3.10+
- Internet access to install the Python packages on first setup

The `imageio-ffmpeg` package supplies the FFmpeg executable. You do not need to install FFmpeg separately for the default setup. To use your own FFmpeg binary, set `ANILA_FFMPEG_PATH` to its full path.

## Install and run on Windows PowerShell

From the project folder:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python app.py
```

If PowerShell prevents environment activation, either allow it for this terminal with `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` or invoke the environment's Python directly:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

Open <http://127.0.0.1:5000>. The development server binds to loopback only. Do not expose it directly to the public internet; use a production WSGI server, HTTPS, and an appropriately configured reverse proxy for deployment. Set `PUBLIC_BASE_URL` to the canonical HTTPS origin before publishing so sitemap and robots URLs are correct.

## Features

- Local video upload by file picker or drag-and-drop (200 MB maximum).
- MP3 and WAV conversion with FFmpeg, conversion progress, audio preview, and a download button that verifies the file before starting a streamed browser download.
- Safe filename handling, extension and audio/video stream checks, bounded FFmpeg execution, and automatic removal of source uploads after processing.
- Generated audio and stale temporary files are automatically cleaned up within 24 hours.
- URL syntax and public-host validation; YouTube and Instagram are recognized and the submitted official content URL can be opened. URL checks do not make a network request.
- Local browser history and theme preference, mobile navigation, accessibility affordances, and informational/privacy/legal pages.
- SEO metadata, `robots.txt`, and a dynamically generated `sitemap.xml`.

## Test

Install the requirements, then run:

```powershell
python -m unittest -v
```

The conversion tests create a short synthetic video with the bundled FFmpeg binary, upload it to the Flask test client, wait for the background conversion, and verify both output formats and file downloads. The tests also check URL validation, legal pages, and the helpful error response when FFmpeg is unavailable.

For manual browser testing:

1. Start the server and open `http://127.0.0.1:5000`.
2. Try a public YouTube URL and an Instagram URL in **Check a link**. The app identifies the platform and explains that media is not fetched. Try `file:///C:/Windows/win.ini`, `http://localhost/`, and malformed text; each should be rejected.
3. Use **Paste from clipboard**, **Copy link**, and **Clear URL**. Clipboard access requires a supported browser context (localhost is treated as secure by modern browsers).
4. Upload an authorized video under 200 MB by browsing or dragging it onto the drop area. Convert once as MP3 and once as WAV, monitor progress, preview the audio, download it, and reload the page to inspect local history.
5. Try a file with an unsupported extension, a file with no audio track, and a file over 200 MB. The app should show a useful error rather than create a download.
6. Toggle the theme, clear conversion history, open the mobile menu, and inspect About, Contact, Privacy, Terms, and Copyright.
7. Visit `/robots.txt` and `/sitemap.xml`. The sitemap defaults to `http://127.0.0.1:5000`; configure `PUBLIC_BASE_URL` for deployment.

## API and implementation notes

- `POST /api/check-url` validates a URL string and returns platform classification. It does not retrieve metadata or media.
- `POST /api/convert` accepts multipart fields `file` and `format` (`mp3` or `wav`) and returns a job ID.
- `GET /api/jobs/<job_id>` reports job status and progress.
- `GET /api/files/<job_id>/<format>` serves a preview; append `?download=1` to download.
- Conversion jobs are held in process memory. This is intended for a single local Flask process, not multi-worker production hosting.

No YouTube/Instagram API keys or official metadata API integrations are configured. Those would require the relevant platform API access, credentials, and compliance review. ANILA intentionally does not scrape or download those platforms.
=======
# Audio-downloader
Audio downloader website 
>>>>>>> b5d18afdf5e599221049dfc08e013bc140fa4f37
