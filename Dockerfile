FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY dtaostats/ dtaostats/

# The tool runs as this unprivileged user when it can write /data, else as
# root (docker/entrypoint.sh), so a bind-mounted ./data works as it is.
RUN useradd --uid 1000 --create-home dtaostats && mkdir /data && chown dtaostats /data
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh

# Healthy while dtaostats.json keeps being refreshed (loop mode).
HEALTHCHECK --interval=60s --timeout=5s --start-period=120s CMD \
    python -c "import os,sys,time; sys.exit(time.time() - os.path.getmtime('/data/dtaostats.json') > 600)"

ENTRYPOINT ["entrypoint.sh", "python", "-m", "dtaostats", "--out", "/data"]
