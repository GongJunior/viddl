from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse

import appdata
from api_services.crypto import ApiCookieCipher, InvalidEncryptedCookies
from api_services.download_jobs import (
    DownloadWorker,
    InvalidDownloadRequest,
    JobCannotBeCancelled,
)
from api_services.models import DownloadRequest, DownloadResponse, DownloadsSummary

cipher = ApiCookieCipher()
dlp = DownloadWorker(cipher)


@asynccontextmanager
async def lifespan(_: FastAPI):
    dlp.start()
    try:
        yield
    finally:
        dlp.stop()


app = FastAPI(lifespan=lifespan)


@app.get("/api/test")
def read_root() -> dict[str, str]:
    return {"message": "Hello, World!"}


@app.get("/api/public-key", response_class=PlainTextResponse)
def get_public_key() -> str:
    return cipher.public_key_armor()


@app.get("/api/downloads")
def get_download_status(active_only: bool = False) -> DownloadsSummary:
    return dlp.summary(active_only=active_only)


@app.get("/api/downloads/{job_id}")
def get_download_status_by_id(job_id: int) -> DownloadResponse:
    try:
        return dlp.get_job(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Download job not found") from exc


@app.delete("/api/downloads/{job_id}", status_code=202)
def cancel_download_job(job_id: int) -> DownloadResponse:
    try:
        return dlp.cancel(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Download job not found") from exc
    except JobCannotBeCancelled as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/downloads", status_code=202)
def add_download_requests(download_request: DownloadRequest) -> DownloadResponse:
    if download_request.encrypted_cookies:
        try:
            cipher.decrypt(download_request.encrypted_cookies)
        except InvalidEncryptedCookies as exc:
            raise HTTPException(
                status_code=422, detail=f"Invalid encrypted_cookies: {exc}"
            ) from exc

    settings = appdata.get_appsettings()
    try:
        return dlp.submit(
            download_request.urls,
            download_request.storage_option,
            settings.get("cookie_sites", []),
            download_request.encrypted_cookies,
        )
    except InvalidDownloadRequest as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
