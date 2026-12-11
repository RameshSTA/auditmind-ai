# syntax=docker/dockerfile:1
#
# Web (Next.js) image — the BFF the browser talks to. Multi-stage: the build
# stage compiles the app, the runtime stage ships only the standalone output
# plus a non-root user. Pinned to an exact version tag (22.14.0-alpine), never
# a floating `22-alpine` or `latest`.
#
# NOTE: `output: "standalone"` must be set in next.config for the runtime
# stage's `.next/standalone` copy to exist — if the build fails with "no such
# file or directory: .next/standalone", that is the missing config, not a
# Dockerfile bug.

FROM node:22.14.0-alpine AS build

WORKDIR /build
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
# NEXT_PUBLIC_* values are inlined at build time; the BFF's server-side
# AUDITMIND_API_BASE_URL is read at runtime, so it is set on the container
# (see infra/azure/main.bicep), not here.
RUN npm run build

# ---------------------------------------------------------------------------

FROM node:22.14.0-alpine AS runtime

# The node base image already ships a non-root `node` user and group at uid/gid 1000.

WORKDIR /app
COPY --from=build /build/.next/standalone ./
COPY --from=build /build/.next/static ./.next/static
COPY --from=build /build/public ./public

USER node

EXPOSE 3000
ENV PORT=3000
# Docker sets HOSTNAME to the container id, and Next's standalone server binds to $HOSTNAME — so
# without this it listens on one interface only and `localhost` (the healthcheck) cannot reach it.
ENV HOSTNAME=0.0.0.0
ENV NODE_ENV=production

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD wget -qO- http://127.0.0.1:3000/ > /dev/null 2>&1 || exit 1

CMD ["node", "server.js"]
