FROM rust:1-alpine3.21 AS builder

RUN apk add --no-cache build-base pkgconfig git

WORKDIR /src
COPY Cargo.toml Cargo.lock ./
COPY crates ./crates
RUN cargo build --release --locked -p cotouch-cli

FROM alpine:3.21

RUN apk add --no-cache git libgcc libstdc++ \
    && git config --system --add safe.directory '*' \
    && addgroup -S cotouch \
    && adduser -S -G cotouch -h /home/cotouch cotouch \
    && mkdir -p /workspace \
    && chown -R cotouch:cotouch /workspace

COPY --from=builder /src/target/release/cotouch /usr/local/bin/cotouch

USER cotouch
WORKDIR /workspace

ENTRYPOINT ["cotouch", "mcp"]
