FROM python:3.11-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

COPY pyproject.toml ./
COPY packages ./packages
COPY services/eval_worker ./services/eval_worker
COPY alembic.ini ./

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir . && \
    pip install --no-cache-dir -e ./packages

ENV PYTHONPATH=/app/packages:/app/services/eval_worker
CMD ["python", "-m", "eval_worker_app.runner"]
