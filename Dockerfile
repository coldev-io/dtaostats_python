FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml LICENSE README.md ./
COPY dtaostats ./dtaostats
RUN pip install --no-cache-dir . && rm -rf /root/.cache

# Run as an unprivileged user; files are written to /data (mounted from the host).
USER 65534:65534
ENV OUTPUT_DIR=/data PYTHONUNBUFFERED=1
CMD ["python", "-m", "dtaostats"]
