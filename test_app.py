import html
import io
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import unittest
from html.parser import HTMLParser
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import urlsplit
from xml.etree import ElementTree

import imageio_ffmpeg

import app as anila


class _PageLinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.ids = set()

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if attributes.get("id"):
            self.ids.add(attributes["id"])
        if tag == "a" and attributes.get("href"):
            self.links.append(attributes["href"])


def _raise_test_server_error():
    raise RuntimeError("sensitive internal details")


anila.app.add_url_rule(
    "/__test/server-error",
    endpoint="test_server_error",
    view_func=_raise_test_server_error,
)


class AnilaAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_root = tempfile.TemporaryDirectory()
        cls.sample_video = Path(cls.temp_root.name) / "sample.mp4"
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=64x64:d=1:r=5",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=1",
                "-shortest",
                "-c:v",
                "mpeg4",
                "-c:a",
                "aac",
                "-pix_fmt",
                "yuv420p",
                "-y",
                str(cls.sample_video),
            ],
            check=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        cls.video_bytes = cls.sample_video.read_bytes()

    @classmethod
    def tearDownClass(cls):
        cls.temp_root.cleanup()

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_upload_dir = anila.UPLOAD_DIR
        self.original_converted_dir = anila.CONVERTED_DIR
        anila.UPLOAD_DIR = Path(self.temp_dir.name) / "uploads"
        anila.CONVERTED_DIR = Path(self.temp_dir.name) / "converted"
        anila.UPLOAD_DIR.mkdir()
        anila.CONVERTED_DIR.mkdir()
        self.client = anila.app.test_client()
        anila.app.config["TESTING"] = True
        anila.app.config["PROPAGATE_EXCEPTIONS"] = False

    def tearDown(self):
        anila.UPLOAD_DIR = self.original_upload_dir
        anila.CONVERTED_DIR = self.original_converted_dir
        self.temp_dir.cleanup()

    def test_supported_url_is_classified_without_fetching_metadata(self):
        response = self.client.post(
            "/api/check-url",
            json={"url": "https://www.youtube.com/watch?v=example"},
        )
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["platform"], "YouTube")
        self.assertFalse(body["metadata_available"])
        self.assertFalse(body["downloadable"])
        self.assertEqual(body["official_content_url"], "https://www.youtube.com/watch?v=example")

    def test_homepage_uses_flask_audio_and_video_tools(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"ANILA AUDIO", response.data)
        self.assertIn(b'id="audio-downloader"', response.data)
        self.assertIn(b'id="video-converter"', response.data)
        self.assertIn(b'id="sourceUrl"', response.data)
        self.assertIn(b'id="videoOutputFormat"', response.data)
        self.assertIn(b'name="google-adsense-account"', response.data)
        self.assertIn(b'https://audio-downloader-free.onrender.com/', response.data)
        self.assertIn(b'G-048VQV6G7X', response.data)
        self.assertNotIn(b"Soundform Studio", response.data)

    def test_homepage_has_original_conversion_guides_and_format_comparison(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("How to convert an authorized MP4 to MP3", page)
        self.assertIn("How to convert a video into WAV", page)
        self.assertIn("MP3 and WAV compared", page)
        self.assertIn("Use media you have permission to process", page)
        self.assertIn("What happens to your files", page)
        self.assertIn("Google Analytics 4", page)
        self.assertIn('<table class="comparison-table">', page)
        self.assertIn('<th scope="col">MP3</th>', page)
        self.assertIn('href="/privacy"', page)
        self.assertIn('href="/copyright"', page)
        self.assertGreater(len(re.sub(r"<[^>]+>", " ", page)), 6000)

    def test_information_pages_contain_substantive_content(self):
        minimum_sections = {
            "/about": 5,
            "/contact": 3,
            "/privacy": 5,
            "/terms": 5,
            "/copyright": 4,
        }
        for path, section_count in minimum_sections.items():
            with self.subTest(path=path):
                page = self.client.get(path).get_data(as_text=True)
                self.assertGreaterEqual(page.count('<section><h2>'), section_count)
                self.assertIn('class="related-pages"', page)
                self.assertIn('href="/"', page)
        contact_page = self.client.get("/contact").get_data(as_text=True)
        self.assertIn("@_zishan_110 on Instagram", contact_page)
        self.assertNotIn("For the site operator", contact_page)
        self.assertNotIn("Before offering this service", contact_page)
        self.assertNotRegex(contact_page, r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")

    def test_optional_contact_email_and_support_url_env_vars(self):
        with patch.dict(
            os.environ,
            {
                "CONTACT_EMAIL": "support@example.com",
                "SUPPORT_URL": "https://buymeacoffee.com/anila-example",
            },
        ):
            contact_page = self.client.get("/contact").get_data(as_text=True)
            home_page = self.client.get("/").get_data(as_text=True)
        self.assertIn('href="mailto:support@example.com"', contact_page)
        self.assertIn('href="https://buymeacoffee.com/anila-example"', home_page)

    def test_ad_verification_script_ads_txt_and_csp_are_configured(self):
        for path in ("/", "/about", "/contact", "/privacy", "/terms", "/copyright"):
            with self.subTest(path=path):
                response = self.client.get(path)
                page = response.get_data(as_text=True)
                csp = response.headers.get("Content-Security-Policy", "")
                self.assertIn('name="google-adsense-account" content="ca-pub-4473151747640960"', page)
                self.assertIn("https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=ca-pub-4473151747640960", page)
                self.assertIn("https://pagead2.googlesyndication.com", csp)
                self.assertIn("https://www.googletagmanager.com", csp)
                self.assertIn("frame-src", csp)
                self.assertNotIn("For the site operator", page)
                self.assertNotIn("recommends that the operator", page)
        ads_txt = self.client.get("/ads.txt")
        self.assertEqual(ads_txt.status_code, 200)
        self.assertEqual(ads_txt.mimetype, "text/plain")
        self.assertEqual(
            ads_txt.get_data(as_text=True).strip(),
            "google.com, pub-4473151747640960, DIRECT, f08c47fec0942fa0",
        )
        privacy_page = self.client.get("/privacy").get_data(as_text=True)
        self.assertIn("Google AdSense", privacy_page)
        self.assertIn("adssettings.google.com", privacy_page)

    def test_dmca_redirects_and_404_is_branded_for_html_or_json_for_api(self):
        dmca = self.client.get("/dmca")
        self.assertEqual(dmca.status_code, 301)
        self.assertTrue(dmca.headers["Location"].endswith("/copyright"))
        missing_html = self.client.get("/does-not-exist")
        self.assertEqual(missing_html.status_code, 404)
        self.assertIn(b"Page not found", missing_html.data)
        self.assertIn(b'content="noindex"', missing_html.data)
        self.assertIn(b"ANILA", missing_html.data)
        missing_api = self.client.get("/api/does-not-exist")
        self.assertEqual(missing_api.status_code, 404)
        self.assertIn("error", missing_api.get_json())

    def test_seo_tool_landing_pages_have_valid_metadata_and_faq_schema(self):
        seen_titles = set()
        seen_descriptions = set()
        for slug, page_data in anila.SEO_TOOL_PAGES.items():
            with self.subTest(slug=slug):
                response = self.client.get(page_data["path"])
                self.assertEqual(response.status_code, 200)
                body = response.get_data(as_text=True)
                self.assertIn(f"<title>{html.escape(page_data['title'])}</title>", body)
                seen_titles.add(page_data["title"])
                self.assertGreaterEqual(len(page_data["description"]), 80)
                self.assertLessEqual(len(page_data["description"]), 160)
                seen_descriptions.add(page_data["description"])
                self.assertIn(f'href="{page_data["cta_href"]}"', body)
                schema_match = re.search(
                    r'<script type="application/ld\+json">(.*?)</script>',
                    body,
                )
                self.assertIsNotNone(schema_match)
                schema = json.loads(schema_match.group(1))
                types = {item["@type"] for item in schema["@graph"]}
                self.assertEqual(types, {"WebPage", "FAQPage"})
        self.assertEqual(len(seen_titles), len(anila.SEO_TOOL_PAGES))
        self.assertEqual(len(seen_descriptions), len(anila.SEO_TOOL_PAGES))

    def test_rendered_internal_links_and_fragment_targets_resolve(self):
        pages = ("/", "/about", "/contact", "/privacy", "/terms", "/copyright")
        page_bodies = {
            path: self.client.get(path).get_data(as_text=True)
            for path in pages
        }
        route_cache = dict(page_bodies)
        for source_path, page in page_bodies.items():
            parser = _PageLinkParser()
            parser.feed(page)
            for href in parser.links:
                target = urlsplit(href)
                if target.scheme or target.netloc or not target.path:
                    continue
                destination = target.path
                with self.subTest(source=source_path, href=href):
                    if destination not in route_cache:
                        response = self.client.get(destination)
                        self.assertEqual(response.status_code, 200)
                        route_cache[destination] = response.get_data(as_text=True)
                    if target.fragment:
                        self.assertIn(f'id="{target.fragment}"', route_cache[destination])

    def test_rendered_pages_have_unique_https_seo_metadata_and_internal_links(self):
        pages = {
            "/": "ANILA Audio Converter | MP3, WAV & Video",
            "/about": "About ANILA Audio Downloader",
            "/contact": "Contact ANILA Audio Downloader",
            "/privacy": "Privacy Policy | ANILA Audio",
            "/terms": "Terms of Service | ANILA Audio",
            "/copyright": "Copyright Policy | ANILA Audio",
        }
        descriptions = set()
        for path, title in pages.items():
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                page = response.get_data(as_text=True)
                expected_url = f"https://audio-downloader-free.onrender.com{path}"
                self.assertIn(f'<title>{html.escape(title)}</title>', page)
                self.assertIn(f'<link rel="canonical" href="{expected_url}">', page)
                self.assertIn(f'<meta property="og:url" content="{expected_url}">', page)
                self.assertIn('property="og:image"', page)
                description = re.search(r'<meta name="description" content="([^"]+)">', page)
                self.assertIsNotNone(description)
                description_text = html.unescape(description.group(1))
                self.assertGreaterEqual(len(description_text), 80)
                self.assertLessEqual(len(description_text), 160)
                descriptions.add(description_text)
                self.assertIn('href="/about"', page)
                self.assertIn('href="/privacy"', page)
        self.assertEqual(len(descriptions), len(pages))
        brand_image = self.client.get("/static/brand.svg")
        self.assertEqual(brand_image.status_code, 200)
        self.assertEqual(brand_image.mimetype, "image/svg+xml")
        brand_image.close()

        og_image = self.client.get("/static/og-image.png")
        self.assertEqual(og_image.status_code, 200)
        self.assertEqual(og_image.mimetype, "image/png")
        og_image.close()

        apple_icon = self.client.get("/static/apple-touch-icon.png")
        self.assertEqual(apple_icon.status_code, 200)
        self.assertEqual(apple_icon.mimetype, "image/png")
        apple_icon.close()

        manifest = self.client.get("/static/manifest.webmanifest")
        self.assertEqual(manifest.status_code, 200)
        manifest_data = json.loads(manifest.get_data(as_text=True))
        self.assertEqual(manifest_data["name"], "ANILA Audio Converter")
        manifest.close()

        with patch.dict(os.environ, {"GOOGLE_SITE_VERIFICATION": "verify-token-123"}):
            verified_home = self.client.get("/").get_data(as_text=True)
        self.assertIn('name="google-site-verification" content="verify-token-123"', verified_home)

        home_page = self.client.get("/").get_data(as_text=True)
        schema_match = re.search(
            r'<script type="application/ld\+json">(.*?)</script>',
            home_page,
        )
        self.assertIsNotNone(schema_match)
        schema = json.loads(schema_match.group(1))
        graph_types = {item["@type"] for item in schema["@graph"]}
        self.assertEqual(graph_types, {"WebSite", "WebPage"})
        self.assertNotIn("aggregateRating", schema_match.group(1))
        self.assertNotIn('"review"', schema_match.group(1))

    def test_robots_and_sitemap_list_only_https_indexable_pages(self):
        expected_urls = {
            f"https://audio-downloader-free.onrender.com{path}"
            for path in (
                "/",
                "/about",
                "/contact",
                "/privacy",
                "/terms",
                "/copyright",
                *[page["path"] for page in anila.SEO_TOOL_PAGES.values()],
            )
        }
        robots = self.client.get("/robots.txt")
        self.assertEqual(robots.mimetype, "text/plain")
        self.assertIn("User-agent: *\nAllow: /", robots.get_data(as_text=True))
        self.assertIn("Sitemap: https://audio-downloader-free.onrender.com/sitemap.xml", robots.get_data(as_text=True))

        sitemap = self.client.get("/sitemap.xml")
        self.assertEqual(sitemap.mimetype, "application/xml")
        xml = ElementTree.fromstring(sitemap.data)
        namespace = {"sitemap": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        urls = {
            node.text
            for node in xml.findall("sitemap:url/sitemap:loc", namespace)
        }
        self.assertEqual(urls, expected_urls)

    def test_public_base_url_is_normalized_to_https_for_seo_urls(self):
        with patch.dict(os.environ, {"PUBLIC_BASE_URL": "http://seo.example.test/"}):
            page = self.client.get("/about").get_data(as_text=True)
            robots = self.client.get("/robots.txt").get_data(as_text=True)
            sitemap = self.client.get("/sitemap.xml").get_data(as_text=True)
        self.assertIn('rel="canonical" href="https://seo.example.test/about"', page)
        self.assertIn("Sitemap: https://seo.example.test/sitemap.xml", robots)
        self.assertIn("https://seo.example.test/about", sitemap)
        self.assertNotIn("http://seo.example.test", page + robots + sitemap)

    def test_direct_media_url_is_classified_as_authorized_downloadable_link(self):
        response = self.client.post(
            "/api/check-url",
            json={"url": "https://media.example.com/authorized-video.mp4"},
        )
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["platform"], "Direct media link")
        self.assertTrue(body["downloadable"])

    def test_social_link_is_never_accepted_as_direct_conversion(self):
        response = self.client.post(
            "/api/convert-link",
            json={"url": "https://www.youtube.com/watch?v=example", "format": "mp3", "authorized": True},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("direct authorized", response.get_json()["error"].lower())

    def test_direct_link_requires_permission_confirmation(self):
        response = self.client.post(
            "/api/convert-link",
            json={"url": "https://media.example.com/authorized-video.mp4", "format": "mp3"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("permission", response.get_json()["error"].lower())

    def test_invalid_and_private_urls_are_rejected(self):
        for value in ("not a url", "file:///C:/Windows/win.ini", "http://localhost/", "http://127.0.0.1/"):
            with self.subTest(value=value):
                response = self.client.post("/api/check-url", json={"url": value})
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.get_json())

    def test_url_endpoints_reject_non_string_values(self):
        for value in (None, 42, ["https://example.com/video.mp4"]):
            with self.subTest(value=value):
                checked = self.client.post("/api/check-url", json={"url": value})
                converted = self.client.post(
                    "/api/convert-link",
                    json={"url": value, "format": "mp3", "authorized": True},
                )
                self.assertEqual(checked.status_code, 400)
                self.assertEqual(converted.status_code, 400)

    def test_dns_validation_returns_public_ips_and_rejects_mixed_answers(self):
        public_record = (0, 0, 0, "", ("8.8.8.8", 0))
        private_record = (0, 0, 0, "", ("127.0.0.1", 0))
        with patch("app.socket.getaddrinfo", return_value=[public_record]):
            self.assertEqual(anila._validate_public_dns("media.example.com"), ("8.8.8.8",))
        with patch("app.socket.getaddrinfo", return_value=[public_record, private_record]):
            with self.assertRaisesRegex(ValueError, "Private and non-public"):
                anila._validate_public_dns("media.example.com")

    def test_pinned_http_connection_uses_the_validated_ip(self):
        with patch("app.socket.create_connection", return_value=io.BytesIO()) as connect:
            connection = anila._PinnedHTTPConnection("media.example.com", 80, "8.8.8.8")
            connection.connect()
            connect.assert_called_once_with(("8.8.8.8", 80), connection.timeout)
            connection.close()

    def test_pinned_https_connection_preserves_hostname_for_certificate_checks(self):
        with patch("app.socket.create_connection", return_value=io.BytesIO()) as connect:
            with patch("app.ssl.create_default_context") as create_context:
                wrapped_socket = io.BytesIO()
                create_context.return_value.wrap_socket.return_value = wrapped_socket
                connection = anila._PinnedHTTPSConnection("media.example.com", 443, "8.8.8.8")
                connection.connect()
                connect.assert_called_once_with(("8.8.8.8", 443), connection.timeout)
                create_context.return_value.wrap_socket.assert_called_once_with(
                    connect.return_value,
                    server_hostname="media.example.com",
                )
                self.assertIs(connection.sock, wrapped_socket)
                connection.close()

    def test_direct_media_fetch_downloads_from_pinned_source_after_redirect(self):
        media = b"authorized test media"

        class MediaHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/redirect.mp4":
                    self.send_response(302)
                    self.send_header("Location", "/authorized.mp4")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(media)))
                self.end_headers()
                self.wfile.write(media)

            def log_message(self, _format, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), MediaHandler)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        destination = Path(self.temp_dir.name) / "authorized.mp4"
        source_url = f"http://media.example.com:{server.server_port}/redirect.mp4"
        try:
            with patch("app._validate_public_dns", return_value=("127.0.0.1",)):
                content_type, filename = anila._fetch_direct_media(source_url, destination)
            self.assertEqual(content_type, "video/mp4")
            self.assertEqual(filename, "authorized.mp4")
            self.assertEqual(destination.read_bytes(), media)
        finally:
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=3)

    def test_legal_pages_and_sitemap_are_available(self):
        for path in ("/about", "/contact", "/privacy", "/terms", "/copyright", "/robots.txt", "/sitemap.xml"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)

    def test_instagram_profile_link_and_avatar_are_available(self):
        for path in ("/", "/about"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(b'href="https://www.instagram.com/_zishan_110/"', response.data)
                self.assertIn(b'src="/static/instagram-profile.jpg"', response.data)
                self.assertIn(b"@_zishan_110", response.data)

        avatar = self.client.get("/static/instagram-profile.jpg")
        self.assertEqual(avatar.status_code, 200)
        self.assertEqual(avatar.mimetype, "image/jpeg")
        self.assertTrue(avatar.data.startswith(b"\xff\xd8\xff"))

    def test_unhandled_server_error_has_generic_json_response(self):
        response = self.client.get("/__test/server-error")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.get_json(), {"error": "The server could not complete this request. Please try again."})

    def test_missing_ffmpeg_returns_helpful_service_error(self):
        with patch.dict(os.environ, {"ANILA_FFMPEG_PATH": str(Path(self.temp_dir.name) / "missing.exe")}):
            response = self.client.post(
                "/api/convert",
                data={"format": "mp3", "file": (io.BytesIO(self.video_bytes), "sample.mp4")},
                content_type="multipart/form-data",
            )
        self.assertEqual(response.status_code, 503)
        self.assertIn("ANILA_FFMPEG_PATH", response.get_json()["error"])
        self.assertEqual(list(anila.UPLOAD_DIR.iterdir()), [])

    def test_upload_and_conversion_produce_previewable_downloadable_audio(self):
        for output_format, expected_mime in (("mp3", "audio/mpeg"), ("wav", "audio/wav")):
            with self.subTest(output_format=output_format):
                response = self.client.post(
                    "/api/convert",
                    data={
                        "format": output_format,
                        "file": (io.BytesIO(self.video_bytes), "sample.mp4"),
                    },
                    content_type="multipart/form-data",
                )
                self.assertEqual(response.status_code, 202)
                job_id = response.get_json()["job_id"]
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    job_response = self.client.get(f"/api/jobs/{job_id}")
                    job = job_response.get_json()
                    if job["state"] in {"done", "error"}:
                        break
                    time.sleep(0.1)
                self.assertEqual(job["state"], "done", job.get("error"))
                self.assertGreater(job["output_size"], 0)

                preview = self.client.get(job["file_url"])
                self.assertEqual(preview.status_code, 200)
                self.assertEqual(preview.mimetype, expected_mime)
                preview.close()

                head = self.client.head(f"{job['file_url']}?download=1")
                self.assertEqual(head.status_code, 200)
                self.assertEqual(head.mimetype, expected_mime)
                self.assertEqual(int(head.headers["Content-Length"]), job["output_size"])
                head.close()

                download = self.client.get(f"{job['file_url']}?download=1")
                self.assertEqual(download.status_code, 200)
                self.assertIn("attachment", download.headers["Content-Disposition"])
                self.assertGreater(len(download.data), 0)
                download.close()

                attachment = self.client.get(f"/api/download/{job_id}/{output_format}")
                self.assertEqual(attachment.status_code, 200)
                self.assertEqual(attachment.mimetype, expected_mime)
                self.assertIn("attachment", attachment.headers["Content-Disposition"])
                self.assertGreater(len(attachment.data), 0)
                attachment.close()

    def test_video_upload_converts_to_each_supported_container(self):
        expected_mime_types = {
            "mp4": "video/mp4",
            "mov": "video/quicktime",
            "mkv": "video/x-matroska",
            "webm": "video/webm",
        }
        for output_format, expected_mime in expected_mime_types.items():
            with self.subTest(output_format=output_format):
                response = self.client.post(
                    "/api/convert",
                    data={
                        "format": output_format,
                        "file": (io.BytesIO(self.video_bytes), "sample.mp4"),
                    },
                    content_type="multipart/form-data",
                )
                self.assertEqual(response.status_code, 202)
                job_id = response.get_json()["job_id"]
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    job = self.client.get(f"/api/jobs/{job_id}").get_json()
                    if job["state"] in {"done", "error"}:
                        break
                    time.sleep(0.1)
                self.assertEqual(job["state"], "done", job.get("error"))
                self.assertGreater(job["output_size"], 0)

                output_path = anila.CONVERTED_DIR / f"{job_id}.{output_format}"
                inspected = subprocess.run(
                    [anila._ffmpeg_executable(), "-hide_banner", "-i", str(output_path)],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                expected_codec = "vp8" if output_format == "webm" else "h264"
                self.assertIn(f"video: {expected_codec}", inspected.stderr.lower())

                download = self.client.get(f"/api/download/{job_id}/{output_format}")
                self.assertEqual(download.status_code, 200)
                self.assertEqual(download.mimetype, expected_mime)
                self.assertIn("attachment", download.headers["Content-Disposition"])
                self.assertGreater(len(download.data), 0)
                download.close()

    def test_missing_empty_and_invalid_download_files_are_rejected(self):
        job_id = "a" * 32
        with anila._jobs_lock:
            anila._jobs[job_id] = {
                "state": "done",
                "format": "mp3",
                "filename": "sample",
                "updated_at": time.time(),
            }
        try:
            missing = self.client.get(f"/api/files/{job_id}/mp3?download=1")
            self.assertEqual(missing.status_code, 404)
            self.assertIn("error", missing.get_json())

            empty_path = anila.CONVERTED_DIR / f"{job_id}.mp3"
            empty_path.touch()
            empty = self.client.get(f"/api/files/{job_id}/mp3?download=1")
            self.assertEqual(empty.status_code, 404)
            self.assertIn("empty", empty.get_json()["error"].lower())

            empty_attachment = self.client.get(f"/api/download/{job_id}/mp3")
            self.assertEqual(empty_attachment.status_code, 404)
            self.assertIn("empty", empty_attachment.get_json()["error"].lower())

            invalid = self.client.get("/api/files/not-a-job/mp3?download=1")
            self.assertEqual(invalid.status_code, 404)
        finally:
            with anila._jobs_lock:
                anila._jobs.pop(job_id, None)

    def test_failed_conversion_returns_error_and_never_exposes_audio(self):
        response = self.client.post(
            "/api/convert",
            data={"format": "mp3", "file": (io.BytesIO(b"not a video"), "broken.mp4")},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 202)
        job_id = response.get_json()["job_id"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            job = self.client.get(f"/api/jobs/{job_id}").get_json()
            if job["state"] in {"done", "error"}:
                break
            time.sleep(0.1)
        self.assertEqual(job["state"], "error")
        self.assertTrue(job["error"])
        self.assertEqual(self.client.get(f"/api/files/{job_id}/mp3").status_code, 404)

    def test_unsupported_upload_type_is_rejected(self):
        response = self.client.post(
            "/api/convert",
            data={"format": "mp3", "file": (io.BytesIO(b"not media"), "sample.exe")},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(anila.UPLOAD_DIR.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
