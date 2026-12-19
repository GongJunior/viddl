from dataclasses import dataclass
from datetime import UTC, datetime
import os
from pathlib import Path
from threading import Lock
from typing import cast

from sqlalchemy import Boolean, DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from sqlalchemy.pool import NullPool

from api_services.models import (
    DownloadItemResponse,
    DownloadResponse,
    ItemStatus,
    JobStatus,
)


DEFAULT_CONTAINER_DB_PATH = Path("/app/data/download_jobs.sqlite3")
DEFAULT_LOCAL_DB_PATH = Path("data/download_jobs.sqlite3")


class Base(DeclarativeBase):
    pass


class DownloadAttempt(Base):
    __tablename__ = "download_attempts"
    __table_args__ = (
        UniqueConstraint("job_id", "item_index"),
        Index("download_attempts_job_id_idx", "job_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(Integer, nullable=False)
    item_index: Mapped[int] = mapped_column(Integer, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(32), default="pending")
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime)
    passed: Mapped[bool | None] = mapped_column(Boolean)
    error_message: Mapped[str | None] = mapped_column(Text)
    final_filename: Mapped[str | None] = mapped_column(Text)


class DownloadJobRecord(Base):
    __tablename__ = "download_jobs"

    job_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    storage_option: Mapped[str] = mapped_column(String(64), default="local")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(UTC)
    )


@dataclass(frozen=True)
class PendingDownloadRecord:
    id: int
    job_id: int
    item_index: int
    url: str


class DownloadJobLog:
    def __init__(self, database_path: Path | None = None) -> None:
        if database_path is None:
            configured_path = os.environ.get("VIDDL_API_DB_PATH")
            if configured_path:
                database_path = Path(configured_path)
            elif os.environ.get("VIDDL_CONTAINER") == "1":
                database_path = DEFAULT_CONTAINER_DB_PATH
            else:
                database_path = DEFAULT_LOCAL_DB_PATH

        self.database_path = database_path
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(
            f"sqlite:///{self.database_path.as_posix()}",
            poolclass=NullPool,
        )
        self.lock = Lock()
        Base.metadata.create_all(self.engine)

    def next_job_id(self) -> int:
        with self.lock, Session(self.engine) as session:
            maximum_job_id = session.scalar(
                select(func.max(DownloadAttempt.job_id))
            )
            return (maximum_job_id or 0) + 1

    def job_ids(self) -> list[int]:
        with self.lock, Session(self.engine) as session:
            attempt_job_ids = set(
                session.scalars(
                    select(DownloadAttempt.job_id).distinct()
                ).all()
            )
            persisted_job_ids = set(
                session.scalars(select(DownloadJobRecord.job_id)).all()
            )
        return sorted(attempt_job_ids | persisted_job_ids)

    def add_downloads(
        self,
        job_id: int,
        urls: list[str],
        storage_option: str = "local",
        created_at: datetime | None = None,
    ) -> list[PendingDownloadRecord]:
        created_at = created_at or datetime.now(UTC)
        with self.lock, Session(self.engine) as session:
            session.add(
                DownloadJobRecord(
                    job_id=job_id,
                    storage_option=storage_option,
                    created_at=created_at,
                )
            )
            attempts = [
                DownloadAttempt(
                    job_id=job_id,
                    item_index=item_index,
                    url=url,
                    status="pending",
                )
                for item_index, url in enumerate(urls)
            ]
            session.add_all(attempts)
            session.flush()
            records = [
                PendingDownloadRecord(
                    id=attempt.id,
                    job_id=attempt.job_id,
                    item_index=attempt.item_index,
                    url=attempt.url,
                )
                for attempt in attempts
            ]
            session.commit()
            return records

    def get_job(self, job_id: int) -> DownloadResponse:
        with self.lock, Session(self.engine) as session:
            attempts = session.scalars(
                select(DownloadAttempt)
                .where(DownloadAttempt.job_id == job_id)
                .order_by(DownloadAttempt.item_index)
            ).all()
            job = session.get(DownloadJobRecord, job_id)

        if not attempts:
            raise KeyError(f"Download job {job_id} not found")

        status = self._job_status([attempt.status for attempt in attempts])
        started_times = [
            attempt.started_at
            for attempt in attempts
            if attempt.started_at is not None
        ]
        finished_times = [
            attempt.stopped_at
            for attempt in attempts
            if attempt.stopped_at is not None
        ]
        finished_at = (
            max(finished_times)
            if status in {"completed", "partial", "failed", "cancelled"}
            and len(finished_times) == len(attempts)
            else None
        )

        return DownloadResponse(
            job_id=job_id,
            status=status,
            num_links_requested=len(attempts),
            storage_option=job.storage_option if job is not None else "local",
            downloads=[
                DownloadItemResponse(
                    url=attempt.url,
                    status=self._item_status(attempt.status),
                    attempts=int(attempt.started_at is not None),
                    result=self._attempt_result(attempt),
                    started_at=attempt.started_at,
                    finished_at=attempt.stopped_at,
                )
                for attempt in attempts
            ],
            created_at=(
                job.created_at
                if job is not None
                else min(started_times)
                if started_times
                else datetime.fromtimestamp(0, UTC)
            ),
            started_at=min(started_times) if started_times else None,
            finished_at=finished_at,
        )

    @staticmethod
    def _job_status(statuses: list[str]) -> JobStatus:
        values = set(statuses)
        if "running" in values:
            return "running"
        if values == {"pending"}:
            return "queued"
        if values and values <= {"completed"}:
            return "completed"
        if values and values <= {"failed"}:
            return "failed"
        if values and values <= {"cancelled"}:
            return "cancelled"
        if "cancelled" in values and values <= {
            "completed",
            "failed",
            "cancelled",
        }:
            return "cancelled"
        if "completed" in values and values <= {"completed", "failed"}:
            return "partial"
        return "running"

    @staticmethod
    def _attempt_result(attempt: DownloadAttempt) -> str | None:
        if attempt.status == "completed":
            return attempt.final_filename or "Download completed"
        return attempt.error_message

    @staticmethod
    def _item_status(status: str) -> ItemStatus:
        if status in {"pending", "running", "cancelled", "completed", "failed"}:
            return cast(ItemStatus, status)
        raise ValueError(f"Unknown persisted download status: {status}")

    def mark_started(self, record_id: int, started_at: datetime) -> None:
        with self.lock, Session(self.engine) as session:
            attempt = session.get(DownloadAttempt, record_id)
            if attempt is None:
                raise KeyError(f"Download attempt {record_id} not found")
            attempt.status = "running"
            attempt.started_at = started_at
            session.commit()

    def mark_finished(
        self,
        record_id: int,
        *,
        status: str,
        stopped_at: datetime,
        passed: bool | None,
        error_message: str | None = None,
        final_filename: str | None = None,
    ) -> None:
        with self.lock, Session(self.engine) as session:
            attempt = session.get(DownloadAttempt, record_id)
            if attempt is None:
                raise KeyError(f"Download attempt {record_id} not found")
            attempt.status = status
            attempt.stopped_at = stopped_at
            attempt.passed = passed
            attempt.error_message = error_message
            attempt.final_filename = final_filename
            session.commit()
