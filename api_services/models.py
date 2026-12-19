from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


JobStatus = Literal[
    "queued", "running", "cancelling", "cancelled", "completed", "partial", "failed"
]
ItemStatus = Literal["pending", "running", "cancelled", "completed", "failed"]


class DownloadRequest(BaseModel):
    urls: list[str] = Field(min_length=1)
    storage_option: str = "local"
    encrypted_cookies: str | None = Field(default=None, max_length=131072)


class InvalidUrl(BaseModel):
    url: str
    reason: str


class DownloadItemResponse(BaseModel):
    url: str
    status: ItemStatus
    attempts: int
    result: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class DownloadResponse(BaseModel):
    job_id: int
    status: JobStatus
    num_links_requested: int
    storage_option: str
    downloads: list[DownloadItemResponse]
    invalid_urls: list[InvalidUrl] = Field(default_factory=list)
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class DownloadItemCounts(BaseModel):
    pending: int
    running: int
    cancelled: int
    completed: int
    failed: int


class DownloadJobSummary(BaseModel):
    request_date: datetime
    job_id: int
    status: JobStatus
    num_links_requested: int
    url_status_counts: DownloadItemCounts


class DownloadsSummary(BaseModel):
    jobs: list[DownloadJobSummary]
    total_jobs: int
    completed_jobs: int
    pending_jobs: int
