FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b

RUN useradd --system --no-create-home dtaostats && install -d -o dtaostats /data
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY dtaostats/ dtaostats/
USER dtaostats
ENTRYPOINT ["python", "-m", "dtaostats"]
