# A second machine for the rehearsal of a move (platform/ci/stack-check.sh): Ubuntu with its
# own Docker, on the pipeline's machine. It never runs anywhere else.
FROM docker:29-dind AS docker
FROM ubuntu:24.04
RUN apt-get update -q && apt-get install -y -q --no-install-recommends \
  ca-certificates curl git iproute2 iptables openssh-client openssh-server openssl pigz procps python3 socat xz-utils \
  && rm -rf /var/lib/apt/lists/*
COPY --from=docker /usr/local/ /usr/local/
VOLUME /var/lib/docker
ENTRYPOINT ["dockerd-entrypoint.sh"]
