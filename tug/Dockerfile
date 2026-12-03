FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml readme.md ./
COPY src/ ./src/
RUN pip install --no-cache-dir .

USER 10001:10001
EXPOSE 8080
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--threads", "4", "--timeout", "180", "tug.app:create_app()"]
