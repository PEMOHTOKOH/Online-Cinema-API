FROM golang:1.25-alpine AS builder
RUN CGO_ENABLED=0 GOBIN=/out go install github.com/minio/minio@RELEASE.2025-10-15T17-29-55Z

FROM alpine:3.23
COPY --from=builder /out/minio /usr/local/bin/minio
RUN mkdir /data && chown 10002:10002 /data
USER 10002:10002
ENTRYPOINT ["minio"]
CMD ["server", "/data"]
