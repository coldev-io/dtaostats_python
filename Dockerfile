# Standard library only: nothing to install.
FROM python:3.12-slim
WORKDIR /app
COPY dtaostats ./dtaostats
ENV PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "-m", "dtaostats"]
CMD ["--loop", "--out", "/data"]
