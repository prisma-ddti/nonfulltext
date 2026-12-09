FROM debian:trixie-slim AS build

RUN apt-get update \
    && apt-get install -y --no-install-recommends poppler-utils qpdf \
    && rm -rf /var/lib/apt/lists/*

# Copy pdftotext, qpdf and their shared libraries into /out, at the canonical
# /usr/lib path, so the distroless /lib -> usr/lib symlink stays intact.
# glibc comes from the distroless base, so it is not copied.
RUN set -eu; \
    mkdir -p /out/usr/bin; \
    cp /usr/bin/pdftotext /usr/bin/qpdf /out/usr/bin/; \
    for lib in $(ldd /usr/bin/pdftotext /usr/bin/qpdf | awk '/=> \// { print $3 }' | sort -u); do \
        case "$(basename "$lib")" in \
            libc.so.*|libm.so.*|libpthread.so.*|libdl.so.*|librt.so.*|ld-linux*) continue ;; \
        esac; \
        dir="$(readlink -f "$(dirname "$lib")")"; \
        mkdir -p "/out$dir"; \
        cp -L "$lib" "/out$dir/"; \
    done

FROM gcr.io/distroless/python3-debian13:nonroot

LABEL org.opencontainers.image.source="https://github.com/prisma-ddti/nonfulltext" \
      org.opencontainers.image.description="Generates the public non-full-text version of a thesis PDF, with the discussion chapter removed." \
      org.opencontainers.image.licenses="Apache-2.0"

COPY --from=build /out/ /
COPY splitter.py metadata.py server.py /app/
COPY assets /app/assets/

WORKDIR /app
EXPOSE 8787
# Python as PID 1 ignores SIGTERM. server.py stops cleanly on SIGINT.
STOPSIGNAL SIGINT
ENTRYPOINT ["/usr/bin/python3", "/app/server.py", "--host", "0.0.0.0", "--port", "8787"]
