# Asysment AI Interviewer: Docker submission (JSON lines on stdin/stdout).
#
#     docker build -t submission .
#     python3 -m harness run --docker-image submission --script <script>
#
# The system uses the Python standard library only (no model, no packages), so the
# image is the organizers' pinned base image plus git. The base image is pinned by
# tag and digest; git comes from the base image's Debian release (see the example
# Dockerfile in the starter kit for why git is the one unpinned exception).
FROM python:3.11.18-slim-trixie@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && git config --system --add safe.directory '*'

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LLM_BACKEND=null

WORKDIR /app
COPY copilot /app/copilot

# Requests arrive on stdin, replies go to stdout; candidate data is read-only at /data.
ENTRYPOINT ["python", "-m", "copilot.stdio_main"]
