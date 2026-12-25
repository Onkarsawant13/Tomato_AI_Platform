FROM python:3.11-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

COPY pyproject.toml ./
COPY packages ./packages
COPY services/refund_agent ./services/refund_agent

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir ".[agent]" && \
    pip install --no-cache-dir -e ./packages

ENV PYTHONPATH=/app/packages:/app/services/refund_agent
CMD ["uvicorn", "refund_agent_app.main:app", "--host", "0.0.0.0", "--port", "8002"]
