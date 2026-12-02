# python:3.12-slim, pinned by digest (update both together)
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

WORKDIR /app
COPY pyproject.toml LICENSE README.md ./
COPY dtaostats ./dtaostats
COPY docker-entrypoint.sh /usr/local/bin/
RUN pip install --no-cache-dir . && rm -rf /root/.cache

ENV OUTPUT_DIR=/data PYTHONUNBUFFERED=1
ENTRYPOINT ["sh", "/usr/local/bin/docker-entrypoint.sh"]
CMD ["python", "-m", "dtaostats"]
# Healthy while dtaostats.json is less than 5 minutes old.
HEALTHCHECK --interval=60s --timeout=5s --start-period=120s \
  CMD python -c "import os,sys,time; sys.exit(time.time() - os.path.getmtime('/data/dtaostats.json') > 300)"
