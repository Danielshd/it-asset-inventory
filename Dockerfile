FROM python:3.15-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATABASE_PATH=/data/inventory.db

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY inventory ./inventory
RUN pip install --no-cache-dir .

# Run as a non-root user; the SQLite database lives on the /data volume
RUN useradd --create-home --uid 10001 app && mkdir /data && chown app /data
USER 10001
VOLUME ["/data"]

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health')"
CMD ["inventory", "serve", "--host", "0.0.0.0", "--port", "8080"]
