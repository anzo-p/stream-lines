# Build from the repository root, which also holds protocol/json-schema:
#   docker build -f brook/Dockerfile .
FROM rust:1.100-bookworm AS build
WORKDIR /app/brook
COPY brook/Cargo.toml brook/Cargo.lock ./
COPY brook/src ./src
COPY protocol/json-schema/conversation.json /app/protocol/json-schema/
RUN cargo build --release --locked

FROM debian:bookworm-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*
# On Lambda the adapter passes requests to Brook's port and streams the replies back. Elsewhere it is idle.
COPY --from=public.ecr.aws/awsguru/aws-lambda-adapter:1.1.0@sha256:17cfd08eff1dfea3f6a9a1e9c65fdac80aa4919b6085e746615530f43f57d2f1 /lambda-adapter /opt/extensions/lambda-adapter
COPY --from=build /app/brook/target/release/brook /usr/local/bin/brook
ENV BROOK_LISTEN_ADDR=0.0.0.0:8080
EXPOSE 8080
USER 65532:65532
ENTRYPOINT ["/usr/local/bin/brook"]
