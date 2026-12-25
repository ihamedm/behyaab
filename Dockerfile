# Behyaab API image (CPU only, Python 3.12)
FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
COPY tasks ./tasks
COPY migrations ./migrations
RUN pip install --no-cache-dir .

EXPOSE 8000

CMD ["sh", "-c", "python -m behyaab.db migrate && exec uvicorn behyaab.main:app --host 0.0.0.0 --port 8000"]
