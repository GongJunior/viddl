import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from yt_dlp import YoutubeDL
from yt_dlp.downloader.common import FileDownloader

import dllib


class DownloadOutputTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        root = Path(self.temp_dir.name)
        ffmpeg = root / "ffmpeg"
        ffmpeg.mkdir()
        suffix = ".exe" if os.name == "nt" else ""
        for name in ("ffmpeg", "ffplay", "ffprobe"):
            (ffmpeg / f"{name}{suffix}").touch()
        self.settings = {
            "ffmpg": str(ffmpeg),
            "local_vid_storage": str(root / "videos"),
            "error_log": str(root / "logs" / "error.log"),
            "forced_generic_sites": [],
            "simple_impersonate_sites": [],
            "cookie_sites": [],
        }
        env_patch = patch.dict(os.environ, {"VIDDL_CONTAINER": "0"})
        settings_patch = patch("appdata.get_appsettings", return_value=self.settings)
        env_patch.start()
        settings_patch.start()
        self.addCleanup(env_patch.stop)
        self.addCleanup(settings_patch.stop)

    def test_script_uses_native_progress_and_does_not_create_log(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            downloader = dllib.DL([], "local", False)
            options = downloader._get_dl_options()
            self.assertNotIn("logger", options)
            with YoutubeDL(cast(Any, options)) as ydl:
                fd = FileDownloader(ydl, cast(Any, options))
                for downloaded in (25, 50):
                    fd.report_progress({
                        "status": "downloading",
                        "downloaded_bytes": downloaded,
                        "total_bytes": 100,
                        "info_dict": {},
                    })
                cast(Any, fd)._finish_multiline_status()

        self.assertEqual(stdout.getvalue().count("\r"), 2)
        self.assertEqual(stdout.getvalue().count("\n"), 1)
        self.assertFalse(Path(self.settings["error_log"]).exists())

    def test_headless_logger_suppresses_output_and_records_errors_and_warnings(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            downloader = dllib.DL([], "local", False, headless=True)
            options = downloader._get_dl_options()
            with YoutubeDL(cast(Any, options)) as ydl:
                ydl.to_screen("ordinary output")
                ydl.report_warning("test warning")
                ydl.report_error("test failure")

        log = Path(self.settings["error_log"]).read_text(encoding="utf-8")
        self.assertIn("WARNING: test warning", log)
        self.assertIn("ERROR: test failure", log)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "")

    def test_headless_records_each_result_without_console_output(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            downloader = dllib.DL(
                ["https://failed.example/video", "https://success.example/video"],
                "local", False, headless=True,
            )
            with patch("dllib.YoutubeDL") as factory:
                factory.return_value.__enter__.return_value.download.side_effect = [1, 0]
                downloader.download_video()

        log = Path(self.settings["error_log"]).read_text(encoding="utf-8")
        self.assertIn("Download failed for failed.example", log)
        self.assertIn("yt-dlp completed successfully for success.example", log)
        self.assertEqual(factory.call_count, 2)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "")

    def test_headless_progress_hook_logs_transfers_once_and_ignores_unknown_status(self):
        downloader = dllib.DL(["https://example.com/video"], "local", False, headless=True)
        with patch("dllib.YoutubeDL") as factory:
            def download(urls):
                self.assertEqual(urls, ["https://example.com/video"])
                hook = factory.call_args.args[0]["progress_hooks"][0]
                for event in (
                    {"status": "downloading", "filename": "video.part"},
                    {"status": "downloading", "filename": "video.part"},
                    {"status": "finished", "filename": "video.part"},
                    {"status": "finished", "filename": "already-present"},
                    {"status": "error"},
                    {"status": "other", "filename": "unknown"},
                ):
                    hook(event)
                return 0

            factory.return_value.__enter__.return_value.download.side_effect = download
            downloader.download_video()

        log = Path(self.settings["error_log"]).read_text(encoding="utf-8")
        self.assertIn("Starting yt-dlp for example.com", log)
        self.assertEqual(log.count("Transfer started: video.part"), 1)
        self.assertEqual(log.count("Transfer finished: video.part"), 1)
        self.assertIn("Transfer finished: already-present", log)
        self.assertNotIn("Transfer started: already-present", log)
        self.assertIn("Transfer failed: (unknown file)", log)
        self.assertNotIn("Transfer started: unknown", log)
        self.assertIn("yt-dlp completed successfully for example.com", log)

    def test_headless_hook_receives_real_yt_dlp_existing_file_event(self):
        downloader = dllib.DL(["https://example.com/video"], "local", False, headless=True)
        existing_file = Path(self.temp_dir.name) / "existing.mp4"
        existing_file.write_bytes(b"existing")
        real_youtube_dl = YoutubeDL
        stdout, stderr = io.StringIO(), io.StringIO()

        def fake_download(urls):
            self.assertEqual(urls, ["https://example.com/video"])
            options = cast(Any, factory.call_args.args[0])
            with real_youtube_dl(options) as ydl:
                fd = FileDownloader(ydl, options)
                for hook in cast(Any, ydl)._progress_hooks:
                    fd.add_progress_hook(hook)
                self.assertEqual(
                    fd.download(str(existing_file), {"id": "existing"}),
                    (True, False),
                )
            return 0

        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr), \
                patch("dllib.YoutubeDL") as factory:
            factory.return_value.__enter__.return_value.download.side_effect = fake_download
            downloader.download_video()

        log = Path(self.settings["error_log"]).read_text(encoding="utf-8")
        self.assertIn(f"Transfer finished: {existing_file}", log)
        self.assertNotIn("Transfer started:", log)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "")

    def test_headless_logs_and_propagates_unexpected_exception(self):
        downloader = dllib.DL(["https://example.com/video"], "local", False, headless=True)
        with patch("dllib.YoutubeDL") as factory:
            factory.return_value.__enter__.return_value.download.side_effect = RuntimeError("broken")
            with self.assertRaisesRegex(RuntimeError, "broken"):
                downloader.download_video()
        log = Path(self.settings["error_log"]).read_text(encoding="utf-8")
        self.assertIn("Download failed for example.com: broken", log)


if __name__ == "__main__":
    unittest.main()
