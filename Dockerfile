# Official Python image + numpy from PyPI; nothing else is downloaded.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY dtaostats ./dtaostats

ENTRYPOINT ["python", "-m", "dtaostats"]
CMD ["run"]
