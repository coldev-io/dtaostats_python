# dtaostats backend image: the official Python image plus two pinned packages.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-compile -r requirements.txt

# Unprivileged default user; compose runs the container as DTAOSTATS_UID:DTAOSTATS_GID
# so the files in the output directory belong to the host user.
RUN useradd --uid 1000 --user-group --no-create-home --shell /usr/sbin/nologin dtaostats

COPY dtaostats ./dtaostats
COPY tests ./tests
COPY scripts ./scripts
COPY SCHEMA.md ./

USER dtaostats
ENV DTAOSTATS_OUT_DIR=/out
CMD ["python", "-m", "dtaostats", "--loop"]
