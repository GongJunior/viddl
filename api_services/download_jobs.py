from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
import queue
import random
import tempfile
from threading import Event, Lock, Thread, current_thread
import time
from typing import Callable
from urllib.parse import urlsplit

from api_services.crypto import ApiCookieCipher
from api_services.job_log import DownloadJobLog
from api_services.models import (
    DownloadItemCounts,
    DownloadItemResponse,
    DownloadJobSummary,
    DownloadResponse,
    DownloadsSummary,
    InvalidUrl,
    ItemStatus,
    JobStatus,
)


class InvalidDownloadRequest(ValueError):
    pass


class JobCannotBeCancelled(ValueError):
    pass


@dataclass
class DownloadItem:
    url: str
    log_id: int = 0
    status: ItemStatus = "pending"
    attempts: int = 0
    result: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


@dataclass
class DownloadJob:
    job_id: int
    storage_option: str
    downloads: list[DownloadItem]
    encrypted_cookies: str | None = None
    invalid_urls: list[InvalidUrl] = field(default_factory=list)
    status: JobStatus = "queued"
    cancellation_requested: bool = False
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    started_at: datetime | None = None
    finished_at: datetime | None = None


class DownloadWorker:
    def __init__(
        self,
        cipher: ApiCookieCipher,
        *,
        minimum_site_delay: float = 300,
        maximum_site_delay: float = 600,
        delay_random: Callable[[float, float], float] = random.uniform,
        sleeper: Callable[[float], None] = time.sleep,
        job_log: DownloadJobLog | None = None,
    ) -> None:
        self.cipher = cipher
        self.minimum_site_delay = minimum_site_delay
        self.maximum_site_delay = maximum_site_delay
        self.delay_random = delay_random
        self.sleeper = sleeper
        self.job_log = job_log or DownloadJobLog()
        self.jobs: dict[int, DownloadJob] = {}
        self.pending: queue.Queue[int] = queue.Queue()
        self.lock = Lock()
        self.stop_event = Event()
        self.thread: Thread | None = None
        self.next_job_id = self.job_log.next_job_id()
        self.previous_host: str | None = None
        self.consecutive_host_attempts = 0

    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = Thread(
            target=self._run, name="viddl-download-worker", daemon=True
        )
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread and self.thread is not current_thread():
            self.thread.join(timeout=2)

    def submit(
        self,
        urls: list[str],
        storage_option: str,
        cookie_sites: list[str],
        encrypted_cookies: str | None,
    ) -> DownloadResponse:
        downloads: list[DownloadItem] = []
        invalid_urls: list[InvalidUrl] = []
        cookie_hosts = {site.lower() for site in cookie_sites}

        for raw_url in urls:
            url = raw_url.strip()
            parsed = urlsplit(url)
            if parsed.scheme not in {"https"} or not parsed.hostname:
                invalid_urls.append(
                    InvalidUrl(url=url, reason="Expected an absolute http(s) URL")
                )
                continue
            if parsed.hostname.lower() in cookie_hosts and not encrypted_cookies:
                invalid_urls.append(
                    InvalidUrl(
                        url=url,
                        reason="Encrypted cookies are required for this site",
                    )
                )
                continue
            downloads.append(DownloadItem(url=url))

        if not downloads:
            details = "; ".join(f"{item.url}: {item.reason}" for item in invalid_urls)
            raise InvalidDownloadRequest(f"No valid download URLs. {details}")

        with self.lock:
            job_id = self.next_job_id
            self.next_job_id += 1
            job = DownloadJob(
                job_id=job_id,
                storage_option=storage_option,
                downloads=downloads,
                encrypted_cookies=encrypted_cookies,
                invalid_urls=invalid_urls,
            )
            records = self.job_log.add_downloads(
                job_id,
                [item.url for item in downloads],
                storage_option,
                job.created_at,
            )
            for item, record in zip(downloads, records, strict=True):
                item.log_id = record.id
            self.jobs[job_id] = job
        self.pending.put(job_id)
        return self._response(job)

    def get_job(self, job_id: int) -> DownloadResponse:
        persisted_job = self.job_log.get_job(job_id)
        with self.lock:
            job = self.jobs.get(job_id)
        if job is not None:
            return self._response(job)
        return persisted_job

    def cancel(self, job_id: int) -> DownloadResponse:
        with self.lock:
            job = self.jobs[job_id]
            if job.status in {"completed", "partial", "failed", "cancelled"}:
                raise JobCannotBeCancelled(
                    f"Job {job_id} is already in terminal status '{job.status}'"
                )

            job.cancellation_requested = True
            if job.status == "queued":
                self._cancel_pending_items(job)
                job.status = "cancelled"
                job.finished_at = datetime.now(UTC)
            else:
                job.status = "cancelling"
            return self._response(job)

    def summary(self, *, active_only: bool = False) -> DownloadsSummary:
        with self.lock:
            live_jobs = [
                self._response(job)
                for job in sorted(self.jobs.values(), key=lambda item: item.job_id)
            ]

        jobs_by_id = {job.job_id: job for job in live_jobs}
        for job_id in self.job_log.job_ids():
            if job_id not in jobs_by_id:
                jobs_by_id[job_id] = self.job_log.get_job(job_id)

        jobs = list(sorted(jobs_by_id.values(), key=lambda job: job.job_id))
        if active_only:
            jobs = [
                job
                for job in jobs
                if job.status in {"queued", "running", "cancelling"}
            ]
        completed = sum(
            job.status in {"completed", "partial", "failed", "cancelled"}
            for job in jobs
        )
        return DownloadsSummary(
            jobs=[self._summary(job) for job in jobs],
            total_jobs=len(jobs),
            completed_jobs=completed,
            pending_jobs=len(jobs) - completed,
        )

    @staticmethod
    def _summary(job: DownloadResponse) -> DownloadJobSummary:
        counts = {
            status: sum(download.status == status for download in job.downloads)
            for status in ("pending", "running", "cancelled", "completed", "failed")
        }
        return DownloadJobSummary(
            request_date=job.created_at,
            job_id=job.job_id,
            status=job.status,
            num_links_requested=job.num_links_requested,
            url_status_counts=DownloadItemCounts(
                pending=counts["pending"],
                running=counts["running"],
                cancelled=counts["cancelled"],
                completed=counts["completed"],
                failed=counts["failed"],
            ),
        )

    def _run(self) -> None:
        while not self.stop_event.is_set():
            try:
                job_id = self.pending.get(timeout=0.25)
            except queue.Empty:
                continue
            try:
                self._process_job(job_id)
            finally:
                self.pending.task_done()

    def _process_job(self, job_id: int) -> None:
        with self.lock:
            job = self.jobs[job_id]
            if job.status == "cancelled":
                return
            job.status = "running"
            job.started_at = datetime.now(UTC)

        cookie_path: Path | None = None
        try:
            if job.encrypted_cookies:
                plaintext = self.cipher.decrypt(job.encrypted_cookies)
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    suffix=".txt",
                    prefix="viddl-cookies-",
                    delete=False,
                ) as cookie_file:
                    cookie_file.write(plaintext)
                    cookie_path = Path(cookie_file.name)

            for item in job.downloads:
                with self.lock:
                    cancellation_requested = job.cancellation_requested
                    if cancellation_requested:
                        self._cancel_pending_items(job)
                if cancellation_requested:
                    continue
                self._process_item(job, item, cookie_path)
        finally:
            if cookie_path:
                try:
                    cookie_path.unlink()
                except FileNotFoundError:
                    pass
            with self.lock:
                if job.cancellation_requested:
                    self._cancel_pending_items(job)
                    job.status = "cancelled"
                    job.finished_at = datetime.now(UTC)
                else:
                    statuses = {item.status for item in job.downloads}
                    if statuses == {"completed"}:
                        job.status = "completed"
                    elif "completed" in statuses:
                        job.status = "partial"
                    else:
                        job.status = "failed"
                    job.finished_at = datetime.now(UTC)

    def _process_item(
        self, job: DownloadJob, item: DownloadItem, cookie_path: Path | None
    ) -> None:
        host = urlsplit(item.url).hostname or "(unknown host)"
        started_at = datetime.now(UTC)
        with self.lock:
            item.status = "running"
            item.attempts += 1
            item.started_at = started_at

        if self.previous_host == host and self.consecutive_host_attempts >= 2:
            delay = self.delay_random(
                self.minimum_site_delay, self.maximum_site_delay
            )
            self.sleeper(delay)
            self.consecutive_host_attempts = 0

        try:
            from dllib import DL

            self.job_log.mark_started(item.log_id, started_at)
            downloader = DL(
                [item.url],
                job.storage_option,
                False,
                headless=True,
                cookie_file=cookie_path,
            )
            succeeded = downloader.download_video()
            if not succeeded:
                raise RuntimeError("yt-dlp reported a download failure")
            item.status = "completed"
            item.result = "Download completed"
        except Exception as exc:
            item.status = "failed"
            item.result = str(exc) or exc.__class__.__name__
        finally:
            item.finished_at = datetime.now(UTC)
            final_filename = None
            if "downloader" in locals() and item.status == "completed":
                final_filename = downloader.final_download_name
            self.job_log.mark_finished(
                item.log_id,
                status=item.status,
                stopped_at=item.finished_at,
                passed=item.status == "completed",
                error_message=item.result if item.status == "failed" else None,
                final_filename=final_filename,
            )
            if self.previous_host == host:
                self.consecutive_host_attempts += 1
            else:
                self.previous_host = host
                self.consecutive_host_attempts = 1

    def _cancel_pending_items(self, job: DownloadJob) -> None:
        finished_at = datetime.now(UTC)
        for item in job.downloads:
            if item.status == "pending":
                item.status = "cancelled"
                item.result = "Job cancelled before download started"
                item.finished_at = finished_at
                self.job_log.mark_finished(
                    item.log_id,
                    status=item.status,
                    stopped_at=finished_at,
                    passed=None,
                    error_message=item.result,
                )

    @staticmethod
    def _response(job: DownloadJob) -> DownloadResponse:
        return DownloadResponse(
            job_id=job.job_id,
            status=job.status,
            num_links_requested=len(job.downloads),
            storage_option=job.storage_option,
            downloads=[
                DownloadItemResponse(
                    url=item.url,
                    status=item.status,
                    attempts=item.attempts,
                    result=item.result,
                    started_at=item.started_at,
                    finished_at=item.finished_at,
                )
                for item in job.downloads
            ],
            invalid_urls=list(job.invalid_urls),
            created_at=job.created_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
        )
