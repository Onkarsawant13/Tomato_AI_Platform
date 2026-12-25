FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml ./
COPY alembic.ini ./
COPY packages ./packages
COPY services ./services
RUN pip install --no-cache-dir .
ENV PYTHONPATH=/app/packages:/app/services/mcp_server
EXPOSE 8003
CMD ["uvicorn", "mcp_server_app.server:app", "--host", "0.0.0.0", "--port", "8003"]
