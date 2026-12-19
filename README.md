# Viddl
App to download videos off the internet.
Should do the following:
    - accept url
    - save file locally
    - have an option to save file to specific location
    - have an option to move all local files to specific location
    - specific location can be remote

## Resources
[ytdl docs for python](https://github.com/yt-dlp/yt-dlp?tab=readme-ov-file#embedding-yt-dlp)
[ytdl cli options](https://github.com/yt-dlp/yt-dlp?tab=readme-ov-file#usage-and-options)

## Container paths

The container uses `/ffmpeg/bin` for ffmpeg, `/app/vids` for downloads, and
`/app/logs/error.log` for yt-dlp errors. Mount `/app/vids` and `/app/logs` as
host or named volumes to retain downloads and logs. API request records are
stored in `/app/data/download_jobs.sqlite3`; mount `/app/data` to persist them.
Mount the runtime settings
file at `/app/secrets/appsettings.json`; it is intentionally not copied into
the image.

For example:

```sh
docker run \
  -v viddl-videos:/app/vids \
  -v viddl-logs:/app/logs \
  -v viddl-data:/app/data \
  -v /host/path/appsettings.json:/app/secrets/appsettings.json:ro \
  -p 8000:8000 \
  viddl
```

When running the downloader as a local script (outside the container), the
`ffmpg`, `local_vid_storage`, and `error_log` paths come from
`secrets/appsettings.json`.

The CLI uses yt-dlp's normal terminal output. A future API download worker can
create `DL(..., headless=True)` to suppress downloader console output and log
warnings, errors, per-URL start and completion status, and per-file transfer
events to `error_log`. A transfer's first `downloading` event records its start;
`finished` can also mean the file already existed and occurs before
post-processing. Some failures occur before any transfer hook fires. A
successful per-URL status means yt-dlp returned successfully; it does not
necessarily mean a new file was downloaded. The API download endpoint is
queued and processed by a single background worker. API job state is currently
kept in memory, and its public endpoints are documented in
`agent_notes/api-architecture.md`.

## Next Steps
- add cookie access for specific sites
    - download firefox
    - use cookiesfrombrowser

## Notes