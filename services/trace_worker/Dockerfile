FROM python:3.11-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

COPY pyproject.toml ./
COPY packages ./packages
COPY services/trace_worker ./services/trace_worker

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir . && \
    pip install --no-cache-dir -e ./packages

ENV PYTHONPATH=/app/packages:/app/services/trace_worker
CMD ["python", "-m", "trace_worker_app.worker"]
