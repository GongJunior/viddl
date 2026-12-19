from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse
import datetime
import os
from threading import Lock
from yt_dlp import YoutubeDL
from yt_dlp.networking.impersonate import ImpersonateTarget
import appdata


class HeadlessYoutubeDL:
    def __init__(self, error_log: str) -> None:
        self.error_log = Path(error_log)
        self.error_log.parent.mkdir(parents=True, exist_ok=True)
        self.error_log.touch(exist_ok=True)
        self.final_filename: str | None = None

    def _log(self, level: str, message: str) -> None:
        with self.error_log.open("a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now()} - {level}: {message}\n")

    def debug(self, _message: str) -> None:
        del _message

    def info(self, message: str) -> None:
        self._log("INFO", message)

    def warning(self, message: str) -> None:
        self._log("WARNING", message)

    def error(self, message: str) -> None:
        self._log("ERROR", message)

    def progress_hook(self):
        started = set()
        lock = Lock()

        def hook(progress: dict) -> None:
            status = progress.get("status")
            if status not in ("downloading", "finished", "error"):
                return
            filename = progress.get("filename") or "(unknown file)"
            with lock:
                if status == "downloading" and filename not in started:
                    started.add(filename)
                    self.info(f"Transfer started: {filename}")
                elif status == "finished":
                    started.discard(filename)
                    if filename != "(unknown file)":
                        self.final_filename = Path(filename).name
                    self.info(f"Transfer finished: {filename}")
                elif status == "error":
                    started.discard(filename)
                    self.error(f"Transfer failed: {filename}")

        return hook


def move_to_onedrive():
    print("Onedrive not implemented yet.")


def move_to_3b():
    print("3b not implemented yet.")


output_options = {"local": "./vids", "onedrive": move_to_onedrive, "3b": move_to_3b}


class DL:
    def __init__(
        self,
        urls: list[str],
        output_option: str,
        run_as_test: bool,
        *,
        headless: bool = False,
        cookie_file: Path | None = None,
    ) -> None:
        self._ignore_errors = "only_download"

        self.urls = urls
        self.output_option = output_option
        self.run_as_test = run_as_test
        self.headless = headless
        self.cookie_file = cookie_file
        self.appsettings: dict = appdata.get_appsettings()
        self.runtime_paths = appdata.get_runtime_paths(self.appsettings)
        self.ffmpeg_path = self._get_ffmpeg_path()
        self._local_storage = self.runtime_paths["local_vid_storage"]
        self.error_log = self.runtime_paths["error_log"]
        self.logger = HeadlessYoutubeDL(self.error_log) if headless else None
        self.final_download_name: str | None = None
        self.download_succeeded = True

    def download_video(self) -> bool:
        if not self.headless:
            print(f"{datetime.datetime.now()} - Stating downloads...")

        if self.run_as_test:
            self._dl_test(self.urls, self.output_option)
            return True

        non_standard_urls = self._handle_non_standard_urls(self.urls)
        standard_urls = [u for u in self.urls if u not in non_standard_urls]
        if standard_urls:
            if not self.headless:
                print(f"\n{datetime.datetime.now()} - Running standard extractor urls")
            self.dl_vids_w_options(standard_urls, self._get_dl_options())

        if self.logger:
            self.final_download_name = self.logger.final_filename
        if not self.headless:
            print(f"\n{datetime.datetime.now()} - Finished attempting urls")
        return self.download_succeeded

    def dl_vids_w_options(self, urls: list[str], options: dict) -> bool:
        if self.logger:
            for url in urls:
                host = urlparse(url).hostname or "(unknown host)"
                self.logger.info(f"Starting yt-dlp for {host}")
                url_options = {**options, "progress_hooks": [
                    *options.get("progress_hooks", []), self.logger.progress_hook()
                ]}
                try:
                    with YoutubeDL(cast(Any, url_options)) as ydl:
                        result = ydl.download([url])
                except Exception as e:
                    self.logger.error(f"Download failed for {host}: {e}")
                    raise
                if result:
                    self.logger.error(f"Download failed for {host} (yt-dlp exit code {result})")
                    self.download_succeeded = False
                else:
                    self.logger.info(f"yt-dlp completed successfully for {host}")
            return self.download_succeeded

        with YoutubeDL(cast(Any, options)) as ydl:
            try:
                ydl.download(urls)
                # output_options[output_option]()

            except Exception as e:
                print(f"{datetime.datetime.now()} - An processing error occurred: {e}")
                self.download_succeeded = False
        return self.download_succeeded

    def _get_ffmpeg_path(self) -> str:
        path = Path(self.runtime_paths["ffmpg"])
        if not path.is_dir():
            raise ValueError(f"ffmpeg_path does not exist or is not a directory: {path}")

        executable_suffix = ".exe" if os.name == "nt" else ""
        expected_files = {
            f"{name}{executable_suffix}" for name in ("ffmpeg", "ffplay", "ffprobe")
        }
        found_files = {file.name for file in path.iterdir() if file.is_file()}
        if not expected_files.issubset(found_files):
            raise ValueError(f"ffmpeg_path does not contain {', '.join(sorted(expected_files))}")

        return str(path)

    def _get_dl_options(self) -> dict:
        Path(self._local_storage).mkdir(parents=True, exist_ok=True)
        opts = {
            "ignoreerrors": self._ignore_errors,
            "paths": {"home": self._local_storage},
            "ffmpeg_location": self.ffmpeg_path,
        }
        if self.cookie_file:
            opts["cookiefile"] = str(self.cookie_file)
        if self.logger:
            opts.update({"logger": self.logger, "quiet": True, "noprogress": True})
        return opts

    def _handle_non_standard_urls(self, urls: list[str]) -> list[str]:
        if not self.headless:
            print("Handling non-standard URLs...")

        def get_forced_generic_options() -> dict:
            optns = self._get_dl_options()
            optns["force_generic_extractor"] = ["generic", "default"]
            return optns

        def get_simple_impersonate_options() -> dict:
            optns = self._get_dl_options()
            optns["impersonate"] = ImpersonateTarget(client="edge", os="windows")
            return optns
        
        def get_simple_cookie_options() -> dict:
            optns = self._get_dl_options()
            if self.cookie_file:
                return optns
            tuple_parts = self.appsettings["cookie_templates"]["generic"]
            optns["cookiesfrombrowser"] = tuple([None if p == "" else p for p in tuple_parts])
            return optns

        special_cases = {
            "forced_generic_sites": get_forced_generic_options,
            "simple_impersonate_sites": get_simple_impersonate_options,
            "cookie_sites": get_simple_cookie_options,
        }
        handled_urls = []

        for special_case in special_cases.keys():
            special_urls = [
                u
                for u in urls
                if urlparse(u).netloc in self.appsettings[special_case]
            ]

            if special_urls:
                if not self.headless:
                    print(f"\n{datetime.datetime.now()} - Running {special_case} urls")
                handled_urls += special_urls
                options = special_cases[special_case]()
                self.dl_vids_w_options(special_urls, options)

        return handled_urls

    def _dl_test(self, urls: list[str], output_option: str) -> None:
        if self.logger:
            self.logger.info(f"Test run: {len(urls)} URLs, output option {output_option}")
            return
        for url in urls:
            print(f"url={url} --- output_path=./vids")

        print(f"output_option={output_option}")
