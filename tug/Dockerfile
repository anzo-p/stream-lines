# Build from the repository root, which also holds protocol:
#   docker build -f tug/Dockerfile .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TUG_PROTOCOL_DIR=/app/protocol
WORKDIR /app/tug
COPY tug/pyproject.toml ./
COPY tug/src/ ./src/
RUN pip install --no-cache-dir .
COPY protocol/conversations/*.json /app/protocol/conversations/
COPY protocol/datasets/*.json /app/protocol/datasets/
COPY protocol/companies.yaml /app/protocol/

USER 10001:10001
EXPOSE 8080

# Its timeout comes from protocol/conversations/settings.json, after Tug's own deadline.
CMD ["gunicorn", "--config", "python:tug.gunicorn_config", "tug.app:create_app()"]
