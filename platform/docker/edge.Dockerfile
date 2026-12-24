# The edge proxy: Caddy with the rate-limit module and the routing table of this commit.
#
#   make contracts && make edge-routes
#   docker build -f platform/docker/edge.Dockerfile -t aadhi/edge:<commit> .
#
# platform/edge/routes.caddy is generated from the API contract (never committed), so the
# proxy can only route what the contract of the same commit declares.
ARG CADDY_VERSION=2.11.9

FROM caddy:${CADDY_VERSION}-builder AS build
ARG CADDY_VERSION
# Pinned to a commit: the module has no recent tagged release.
RUN xcaddy build "v${CADDY_VERSION}" \
      --with github.com/mholt/caddy-ratelimit@5625512f24f6f59d6f64fb3aafe5eecff0b286db

FROM caddy:${CADDY_VERSION}
ARG COMMIT=unknown
ENV AADHI_COMMIT=${COMMIT}
# The base image is only rebuilt now and then: take the fixes its system published since.
RUN apk upgrade --no-cache
COPY --from=build /usr/bin/caddy /usr/bin/caddy
COPY platform/edge/Caddyfile platform/edge/routes.caddy /etc/caddy/
RUN caddy list-modules | grep -q '^http.handlers.rate_limit$' \
 && AADHI_SITE_ADDRESS=example.com AADHI_API_ADDRESS=api.example.com AADHI_ACME_EMAIL=ops@example.com \
    caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
EXPOSE 80 443 443/udp
HEALTHCHECK --interval=15s --timeout=3s --retries=3 \
  CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/healthz"]
CMD ["caddy", "run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]
