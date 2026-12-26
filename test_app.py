import io
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import imageio_ffmpeg

import app as anila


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
        self.assertNotIn(b"Soundform Studio", response.data)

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
                self.assertIn(b"@zishan_110", response.data)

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
