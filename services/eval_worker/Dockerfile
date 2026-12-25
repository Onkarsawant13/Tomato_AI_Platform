FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml ./
COPY alembic.ini ./
COPY packages ./packages
COPY services ./services
RUN pip install --no-cache-dir .
ENV PYTHONPATH=/app/packages:/app/services/eval_worker
CMD ["python", "-m", "eval_worker_app.runner"]
