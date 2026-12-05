FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /srv
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project
COPY app ./app
COPY seed ./seed
# Two malloc arenas instead of one per thread: with many worker threads, glibc otherwise
# keeps freed NumPy buffers in per-thread arenas and the process only grows.
ENV VERRIER_CACHE=/srv/cache PORT=8000 MALLOC_ARENA_MAX=2
EXPOSE 8000
CMD ["sh", "-c", "uv run --no-sync uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
