FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN groupadd --system heatops \
    && useradd --system --gid heatops --create-home heatops

COPY pyproject.toml README.md ./
COPY src ./src
COPY config ./config
COPY alembic.ini ./
COPY migrations ./migrations

RUN python -m pip install --upgrade pip \
    && python -m pip install .

USER heatops

EXPOSE 8000

CMD ["uvicorn", "heatops.main:app", "--host", "0.0.0.0", "--port", "8000"]
