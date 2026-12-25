# Forge API service.
#
# NOTE: this image installs the docker CLI and the compose deployment mounts
# the host Docker socket so tasks can run in isolated containers. The api
# process therefore runs as root inside the container (standard pattern for
# socket-controlling services, e.g. Jenkins agents). Task containers
# themselves run unprivileged: caps dropped, no new privileges, resource
# caps, workspace-only writable mount. For deployments that must not touch
# the host engine, set FORGE_RUNNER=local (sandboxed subprocess, dev only).

FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends docker-cli ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY pyproject.toml ./

ENV FORGE_STORAGE_DIR=/var/lib/forge
ENV PYTHONUNBUFFERED=1

EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=5s --retries=5 --start-period=15s \
    CMD python -c "import urllib.request,sys; r=urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3); sys.exit(0 if r.status==200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]