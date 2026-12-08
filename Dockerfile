FROM hashicorp/terraform:1.17.3 AS terraform
FROM python:3.12-slim AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1
WORKDIR /opt/range
COPY requirements.lock .
RUN pip install -r requirements.lock && groupadd -g 10001 range && useradd -m -u 10001 -g range range
COPY app ./app
COPY labs ./labs
RUN mkdir -p /data && chown range:range /data
ENV LAB_DATA=/data LAB_CATALOG=/opt/range/labs
USER range
FROM base AS web
EXPOSE 8080
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]
FROM base AS worker
COPY --from=terraform /bin/terraform /usr/local/bin/terraform
CMD ["python", "-m", "app.worker"]
FROM worker AS test
USER root
RUN pip install pytest==9.0.3 httpx==0.28.1 ruff==0.15.2
COPY tests ./tests
USER range
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]
