# Build from the repository root, which also holds protocol/json-schema:
#   docker build -f tug/Dockerfile .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TUG_PROTOCOL_DIR=/app/protocol/json-schema
WORKDIR /app/tug
COPY tug/pyproject.toml tug/readme.md ./
COPY tug/src/ ./src/
RUN pip install --no-cache-dir .
COPY protocol/json-schema/*.json /app/protocol/json-schema/

USER 10001:10001
EXPOSE 8080

# --timeout must stay above tug.deadline.REQUEST_TIMEOUT (currently 600s), or Gunicorn
# kills a worker mid-request before Tug's own deadline can return its timeout response.
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--threads", "8", "--timeout", "610", "tug.app:create_app()"]
