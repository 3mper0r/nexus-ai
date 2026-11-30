# NEXUS AI database image (M6 audit F11): the official pgvector image, pinned by digest,
# plus Debian security updates (fixable HIGH findings in PAM and zstd), the same policy
# as the API and web images. Data format and configuration are the official image's.
FROM pgvector/pgvector:0.8.7-pg17-bookworm@sha256:b513c48566e4777cd3370451400000c78eda6a08131d68f4c31d4a76f27bd8fd
ARG VERSION=dev
LABEL org.opencontainers.image.title="nexus-postgres" \
      org.opencontainers.image.version="${VERSION}"
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*
# Runs as the postgres user from the start (M6 audit F8, F11): the entrypoint then never
# needs gosu to drop root privileges, so gosu (a Go binary with unfixed Go standard
# library findings) is removed, and the container needs no Linux capabilities. Named
# volumes take the image's ownership of the data directory (postgres) on first use.
RUN rm -f /usr/local/bin/gosu \
 && find / -xdev -perm /6000 -type f -exec chmod a-s {} +
USER postgres
