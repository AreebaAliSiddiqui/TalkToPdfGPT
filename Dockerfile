FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=7860

WORKDIR /app

RUN useradd --create-home --shell /bin/bash appuser

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=appuser:appuser . .
RUN mkdir -p /app/data/uploads /app/chroma_db && chown -R appuser:appuser /app/data /app/chroma_db

USER appuser

EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"7860\")}/')" || exit 1

# For Flask production WSGI serving, override CMD with:
#   gunicorn --workers 2 --threads 4 --bind 0.0.0.0:${PORT:-5000} app:app
CMD ["python", "gradio_app.py"]
