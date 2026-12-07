FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml readme.md ./
COPY src/ ./src/
RUN pip install --no-cache-dir .

USER 10001:10001
EXPOSE 8080

# --timeout must stay above tug.deadline.REQUEST_TIMEOUT (currently 240s), or Gunicorn
# kills a worker mid-request before Tug's own deadline can return its timeout response.
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--threads", "4", "--timeout", "250", "tug.app:create_app()"]
