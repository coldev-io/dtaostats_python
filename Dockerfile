# dtaostats backend image: the official Python image plus two pinned packages.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-compile -r requirements.txt

# Unprivileged default user of the image (plain `docker run`). Compose overrides it:
# root by default, so that ./out is always writable, or DTAOSTATS_UID:DTAOSTATS_GID.
RUN useradd --uid 1000 --user-group --no-create-home --shell /usr/sbin/nologin dtaostats

COPY dtaostats ./dtaostats
COPY tests ./tests
COPY scripts ./scripts
COPY SCHEMA.md ./

USER dtaostats
ENV DTAOSTATS_OUT_DIR=/out
# healthy while the output JSON is younger than 2 minutes (it is rewritten every block)
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
  CMD ["python", "-c", "import os,sys,time; p=os.path.join(os.environ.get('DTAOSTATS_OUT_DIR','.'),'dtaostats.json'); sys.exit(not os.path.exists(p) or time.time()-os.path.getmtime(p)>120)"]
CMD ["python", "-m", "dtaostats", "--loop"]
