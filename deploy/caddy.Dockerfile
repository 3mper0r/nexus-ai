# NEXUS AI edge image: the official Caddy image, pinned by digest, plus Alpine security
# updates on top, the same policy as the API, web and database images. Added 2026-12-01
# when OpenSSL 3.5.9-r0 in the base (CVE-2026-124709, fixed in 3.5.9-r2) became a
# fixable HIGH finding before upstream rebuilt the image. The Caddyfile is mounted at run
# time; nothing is copied in. The literal FROM line keeps Dependabot proposing updates.
FROM caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0
ARG VERSION=dev
LABEL org.opencontainers.image.title="nexus-caddy" \
      org.opencontainers.image.version="${VERSION}"
RUN apk upgrade --no-cache
