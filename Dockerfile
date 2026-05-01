FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir poetry==1.8.3 && \
    poetry config virtualenvs.create false

COPY pyproject.toml poetry.lock ./
RUN poetry install --only main --no-interaction --no-ansi --no-root

COPY apps/ apps/
COPY core/ core/

ENV PORT=8080
CMD uvicorn apps.main:app --host 0.0.0.0 --port ${PORT}
