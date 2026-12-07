# The DataDraft API (FastAPI) for Fly.io. The web app deploys to Vercel separately and
# proxies /api/* here; the daily build runs in GitHub Actions. See docs/deploy.md.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

# Dependencies first so code-only changes reuse this layer.
COPY pyproject.toml README.md ./
RUN mkdir -p src/datadraft && touch src/datadraft/__init__.py \
    && pip install . && pip uninstall -y datadraft

COPY src ./src
RUN pip install --no-deps . && useradd --create-home --uid 10001 datadraft
USER datadraft

EXPOSE 8080
CMD ["datadraft", "serve", "--host", "0.0.0.0", "--port", "8080"]
