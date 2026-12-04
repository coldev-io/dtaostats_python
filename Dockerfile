FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY dtaostats ./dtaostats
RUN useradd --system --uid 1000 dtaostats && mkdir /data && chown dtaostats /data
USER dtaostats
ENV DTAOSTATS_OUT=/data PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "-m", "dtaostats"]
CMD ["run"]
