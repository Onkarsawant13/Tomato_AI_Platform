FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml ./
COPY alembic.ini ./
COPY packages ./packages
COPY services ./services
RUN pip install --no-cache-dir .
EXPOSE 8001
CMD ["uvicorn", "control_plane_app.main:app", "--host", "0.0.0.0", "--port", "8001"]
