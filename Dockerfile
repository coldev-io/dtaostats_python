FROM python:3.11.14-slim-bookworm
WORKDIR /app
COPY dtaostats /app/dtaostats
COPY examples /app/examples
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN mkdir /app/output && chown 65532:65532 /app/output
USER 65532:65532
ENTRYPOINT ["python", "-m", "dtaostats.cli"]
CMD ["--interval", "120", "--output", "/app/output"]
