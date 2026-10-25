FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY apps/api/requirements-dev.lock /tmp/requirements.lock
RUN pip install --no-cache-dir -r /tmp/requirements.lock
COPY apps/api/app ./app
COPY apps/api/alembic.ini apps/api/migrate.py ./
COPY apps/api/migrations ./migrations
COPY apps/api/tests/fixtures ./tests/fixtures

EXPOSE 8000
CMD ["sh", "-c", "python migrate.py upgrade && exec python -m uvicorn app.main:app --host 0.0.0.0 --port 8000"]
