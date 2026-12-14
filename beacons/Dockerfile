# Build from the repository root, which also holds protocol:
#   docker build -f beacons/Dockerfile .
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app/beacons
COPY beacons/pyproject.toml beacons/README.md ./
COPY beacons/src/ ./src/
# Editable, because Beacons looks for protocol next to its own folder.
RUN pip install --no-cache-dir -e .
COPY protocol/companies.yaml /app/protocol/
COPY protocol/json-schema/*.json /app/protocol/json-schema/

USER 10001:10001
ENTRYPOINT ["beacons"]
