# The edge proxy: Caddy with the rate limiter, the web application firewall and the routing
# table of this commit.
#
#   make contracts && make edge-routes
#   docker build -f platform/docker/edge.Dockerfile -t aadhi/edge:<commit> .
#
# platform/edge/routes.caddy is generated from the API contract (never committed), so the
# proxy can only route what the contract of the same commit declares.
ARG CADDY_VERSION=2.11.9

FROM caddy:${CADDY_VERSION}-builder AS build
ARG CADDY_VERSION
# The firewall brings the OWASP Core Rule Set, compiled in: an update is a new version here.
# The rate limiter is pinned to a commit: it has no recent tagged release. The compression
# library is newer than the one this Caddy names, which has a known fault (GO-2026-6865).
RUN xcaddy build "v${CADDY_VERSION}" \
      --with github.com/klauspost/compress@v1.21.0 \
      --with github.com/mholt/caddy-ratelimit@5625512f24f6f59d6f64fb3aafe5eecff0b286db \
      --with github.com/corazawaf/coraza-caddy/v2@v2.7.1

FROM caddy:${CADDY_VERSION}
ARG COMMIT=unknown
ENV AADHI_COMMIT=${COMMIT}
# The base image is only rebuilt now and then: take the fixes its system published since.
RUN apk upgrade --no-cache
COPY --from=build /usr/bin/caddy /usr/bin/caddy
COPY platform/edge/Caddyfile platform/edge/waf.caddy platform/edge/routes.caddy /etc/caddy/
RUN caddy list-modules | grep -q "^http.handlers.rate_limit$" \
 && caddy list-modules | grep -q "^http.handlers.waf$" \
 && AADHI_SITE_ADDRESS=example.com AADHI_API_ADDRESS=api.example.com AADHI_ACME_EMAIL=ops@example.com \
    caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
EXPOSE 80 443 443/udp
HEALTHCHECK --interval=15s --timeout=3s --retries=3 \
  CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/healthz"]
CMD ["caddy", "run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]
