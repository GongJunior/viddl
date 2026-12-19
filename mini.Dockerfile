FROM ghcr.io/astral-sh/uv:python3.14-alpine

RUN apk update && apk upgrade
RUN apk add deno
WORKDIR /ffmpeg
RUN wget -o /tmp/ffmpeg-dl.log \
    -O ffmpeg.tar.xz \
    https://github.com/yt-dlp/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-linux64-gpl.tar.xz
RUN tar -xvJf ffmpeg.tar.xz --strip-components=1 && rm ffmpeg.tar.xz

COPY . /app
RUN mkdir -p /app/secrets
WORKDIR /app
ENV UV_NO_DEV=1
ENV VIDDL_CONTAINER=1
VOLUME ["/app/vids", "/app/logs", "/app/secrets", "/app/data"]
RUN uv sync --locked
CMD [ "uv", "run", "fastapi", "run", \
    "--host", "0.0.0.0", \
    "--port", "8000", \
    "/app/api.py" ]