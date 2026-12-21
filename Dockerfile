FROM python:3.11-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd -m app && mkdir -p /data/media && chown -R app /app /data/media
USER app
EXPOSE 8000
# Render injects $PORT; locally it falls back to 8000. ensure-admin is a no-op unless ADMIN_EMAIL/ADMIN_PASSWORD are set.
CMD ["sh", "-c", "alembic upgrade head && python -m app.cli ensure-admin && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
