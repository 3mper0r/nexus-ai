# NEXUS AI web app (M6, ADR 0037). Build from the repository root:
#   docker build -f deploy/web.Dockerfile -t nexus-web .
# Next.js standalone output: the runtime image holds the server and its traced
# dependencies only (no dev dependencies, no source, no tests).

# Images are named literally (not through ARG) so Dependabot can propose updates (M6 audit
# F12). Node 24.22.3: the newest 24.x patch release (M6 audit).
FROM node:24.23.0-bookworm-slim@sha256:f3690d9da7fcdea20facb2f14f08cbd0f6e442164d8b4bae44f11e850597b48f AS build
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
# .npmrc comes with the manifest so engine-strict applies here too: an image whose Node
# major is outside package.json "engines" fails to build instead of shipping.
COPY apps/web/package.json apps/web/package-lock.json apps/web/.npmrc ./
RUN npm ci --no-audit --no-fund
COPY apps/web/ ./
RUN npm run build \
 && mkdir -p .next/standalone/.next \
 && cp -r .next/static .next/standalone/.next/static \
 && if [ -d public ]; then cp -r public .next/standalone/public; fi

FROM node:24.23.0-bookworm-slim@sha256:f3690d9da7fcdea20facb2f14f08cbd0f6e442164d8b4bae44f11e850597b48f AS runtime
ARG VERSION=dev
ARG REVISION=unknown
LABEL org.opencontainers.image.title="nexus-web" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.source="https://github.com/3mper0r/nexus-ai"
# Debian security updates on top of the pinned base (M6, A.5: fixable HIGH findings in
# PAM, zlib, zstd). The base stays pinned by digest; a release records its image digest.
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*
# npm, npx and corepack never run in production (node server.js) and carried the only
# fixable Node.js findings (undici, brace-expansion inside npm): removed.
# yarn likewise (M6 audit F10); and no setuid/setgid programs (F8).
RUN rm -rf /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/corepack \
      /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack \
      /opt/yarn-* /usr/local/bin/yarn /usr/local/bin/yarnpkg \
 && find / -xdev -perm /6000 -type f -exec chmod a-s {} +
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=0.0.0.0 \
    PORT=3000
COPY --from=build --chown=root:root /app/.next/standalone ./
# The image's own non-root user (uid 1000).
USER node
EXPOSE 3000
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=3 \
  CMD ["node", "-e", "fetch('http://127.0.0.1:3000/login').then(r => process.exit(r.ok ? 0 : 1)).catch(() => process.exit(1))"]
CMD ["node", "server.js"]
