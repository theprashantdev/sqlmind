FROM python:3.14-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SAMPLE_DB_PATH=/app/data/sample.db \
    SQLMIND_PROVIDER=offline

WORKDIR /app

RUN groupadd -r sqlmind && useradd -r -g sqlmind sqlmind

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY demo ./demo
COPY eval ./eval

RUN mkdir -p /app/data && python -m app.sample_data --path /app/data/sample.db \
    && chown -R sqlmind:sqlmind /app/data

USER sqlmind

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
