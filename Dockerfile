# dtaostats Part 2 backend  -  one well-known trusted base image, numpy the only runtime dep.
FROM python:3.12-slim

# Non-root, read-only-friendly: app code owned by root, data written to a mounted volume.
RUN useradd --create-home --uid 10001 dtaostats
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY dtaostats ./dtaostats
USER dtaostats

# Point at the owner's archive node (ws/http JSON-RPC) via DTAOSTATS_RPC_URL.
# Archive node JSON-RPC (HTTP on :9944). Override for a different address; a public
# archive endpoint also works for a standalone run.
ENV DTAOSTATS_RPC_URL=http://host.docker.internal:9944
VOLUME ["/data"]
# One JSON/CSV per finalized block, with 1d/1w/4w yield projections refreshed periodically.
ENTRYPOINT ["python", "-m", "dtaostats"]
CMD ["serve", "--out", "/data"]
