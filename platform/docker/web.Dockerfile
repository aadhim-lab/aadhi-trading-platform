# The web app (Next.js, standalone output).
#
#   make contracts
#   docker build -f platform/docker/web.Dockerfile -t aadhi/web:<commit> .
#
# Build from the repository root after `make contracts`: the generated TypeScript client is
# not in git. This file has its own ignore list (web.Dockerfile.dockerignore).
ARG NODE_VERSION=22

FROM node:${NODE_VERSION}-slim AS build
ENV NEXT_TELEMETRY_DISABLED=1 CI=1
RUN corepack enable
WORKDIR /src
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
COPY packages/contracts/ts/package.json packages/contracts/ts/package.json
COPY packages/sdk/ts/package.json packages/sdk/ts/package.json
COPY apps/web/package.json apps/web/package.json
RUN pnpm install --frozen-lockfile --filter @aadhi/web...
COPY packages/brand packages/brand
COPY docs/user-guide.md docs/user-guide.md
COPY packages/contracts/ts packages/contracts/ts
COPY packages/sdk/ts packages/sdk/ts
COPY apps/web apps/web
RUN test -d packages/contracts/ts/src/generated \
    || (echo "Run 'make contracts' before building images" >&2; exit 1)
RUN pnpm --filter @aadhi/web build

FROM node:${NODE_VERSION}-slim
ARG COMMIT=unknown
# KEEP_ALIVE_TIMEOUT, in milliseconds, is longer than the edge uses a connection (service.Dockerfile).
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 AADHI_COMMIT=${COMMIT} \
    HOSTNAME=0.0.0.0 PORT=3000 KEEP_ALIVE_TIMEOUT=130000
WORKDIR /app
# The base image is only rebuilt now and then: take the fixes its system published since.
RUN apt-get update -q && apt-get -y -q upgrade && rm -rf /var/lib/apt/lists/*
RUN groupadd --system --gid 10001 aadhi && useradd --system --uid 10001 --gid aadhi --no-create-home aadhi
COPY --from=build /src/apps/web/.next/standalone ./
COPY --from=build /src/apps/web/.next/static ./apps/web/.next/static
COPY --from=build /src/apps/web/public ./apps/web/public
USER 10001:10001
EXPOSE 3000
HEALTHCHECK --interval=15s --timeout=3s --retries=3 \
  CMD ["node", "-e", "fetch('http://127.0.0.1:3000/sign-in').then(r=>process.exit(r.ok?0:1),()=>process.exit(1))"]
CMD ["node", "apps/web/server.js"]
