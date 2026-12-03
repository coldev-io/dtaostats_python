FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY dtaostats dtaostats

ENV PYTHONUNBUFFERED=1 \
    OUT_DIR=/out
VOLUME /out

ENTRYPOINT ["python", "-m", "dtaostats"]
CMD ["run"]
