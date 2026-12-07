# market-stream container image.
#
# Build and run it with compose.yaml (see README.md, "Run on the NAS with Docker").
# The image copies the code that is checked out next to this file. It does not
# clone from GitHub, so the running code always matches `git log -1` on the host.
#
# The full (non-slim) image is required. psycopg 3 is installed without the
# [binary] extra, so it needs the system libpq that the full image provides.
FROM python:3.12-bookworm

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Install the requirements first. Docker reuses this layer until
# requirements.txt changes, so a code-only change rebuilds in seconds.
COPY requirements.txt .
RUN pip install -r requirements.txt

# Copy the code. .dockerignore keeps .env, market-stream.env, logs/, and .git
# out of the image, so no secret ends up in an image layer.
COPY . .

# helpers/logger.py writes to the relative path logs/. compose.yaml mounts a
# host folder here. The mkdir keeps a plain `docker run` working without it.
RUN mkdir -p /app/logs

CMD ["python", "main.py"]
