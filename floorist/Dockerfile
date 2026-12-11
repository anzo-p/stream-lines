FROM rust:1.100-bookworm AS build
WORKDIR /app/floorist
COPY floorist/Cargo.toml floorist/Cargo.lock ./
COPY floorist/src ./src
COPY protocol/json-schema/datasets.json /app/protocol/json-schema/datasets.json
COPY protocol/json-schema/price-aggregate.v1.schema.json /app/protocol/json-schema/price-aggregate.v1.schema.json
RUN cargo build --release --locked

FROM debian:bookworm-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /app/floorist/target/release/floorist /usr/local/bin/floorist
USER 65532:65532
ENTRYPOINT ["/usr/local/bin/floorist"]
