# Build stage: compile static binaries with the Go toolchain.
FROM golang:1.27.5 AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/ingest ./cmd/ingest \
 && CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/synth ./cmd/synth \
 && mkdir -p /out/data

# Run stage: just the binaries on a minimal image (no shell, no package manager), as a non-root user.
FROM gcr.io/distroless/static-debian12:nonroot
WORKDIR /app
COPY --from=build /out/ingest /out/synth /usr/local/bin/
# /app/data is owned by the runtime user, so a fresh Docker volume mounted there is writable.
COPY --from=build --chown=65532:65532 /out/data /app/data
EXPOSE 8081
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s CMD ["/usr/local/bin/ingest", "-healthcheck"]
ENTRYPOINT ["/usr/local/bin/ingest"]
