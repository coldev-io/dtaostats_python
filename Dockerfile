FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY dtaostats/ dtaostats/

# Unprivileged user; the data directory must be writable by it (see README).
RUN useradd --uid 1000 --create-home dtaostats && mkdir /data && chown dtaostats /data
USER dtaostats

# Healthy while dtaostats.json keeps being refreshed (loop mode).
HEALTHCHECK --interval=60s --timeout=5s --start-period=120s CMD \
    python -c "import os,sys,time; sys.exit(time.time() - os.path.getmtime('/data/dtaostats.json') > 600)"

ENTRYPOINT ["python", "-m", "dtaostats", "--out", "/data"]
