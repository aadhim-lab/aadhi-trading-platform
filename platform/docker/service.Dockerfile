# One image recipe for every Python service.
#
#   make contracts
#   docker build -f platform/docker/service.Dockerfile --build-arg SERVICE=risk -t aadhi/risk:<commit> .
#
# Build from the repository root after `make contracts`: the generated contract code is not
# in git, so it must exist in the build context. Images are tagged with the commit, never
# `latest` (Version 3.0 section 16.2).
ARG PYTHON_VERSION=3.12

FROM python:${PYTHON_VERSION}-slim AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/opt/venv \
    PIP_DISABLE_PIP_VERSION_CHECK=1
RUN pip install --no-cache-dir uv==0.11.32
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY packages/contracts/python packages/contracts/python
COPY packages/sdk/python packages/sdk/python
COPY services services
COPY adapters adapters
RUN test -f packages/contracts/python/src/aadhi_contracts/_generated/models.py \
    || (echo "Run 'make contracts' before building images" >&2; exit 1)
ARG SERVICE
# The service and everything its pyproject.toml names, at the locked versions: outside
# packages and the packages of this repository alike (an adapter, another service's code).
RUN uv sync --frozen --no-dev --no-editable --no-cache --package "aadhi-${SERVICE}"
# Only this service's migrations go into its image (a service may have none yet).
RUN mkdir -p /src/migrations \
 && if [ -d "services/${SERVICE}/migrations" ]; then cp -r "services/${SERVICE}/migrations/." /src/migrations/; fi

FROM python:${PYTHON_VERSION}-slim
ARG SERVICE
ARG COMMIT=unknown
ENV AADHI_SERVICE=${SERVICE} AADHI_COMMIT=${COMMIT} AADHI_ENV=production \
    PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
# The base image is only rebuilt now and then: take the fixes its system published since.
RUN apt-get update -q && apt-get -y -q upgrade && rm -rf /var/lib/apt/lists/*
# Nothing is installed in a running service, so its image needs no installer.
RUN python -m pip uninstall -y -q --root-user-action=ignore pip && rm -rf /usr/local/lib/python*/ensurepip
RUN groupadd --system --gid 10001 aadhi && useradd --system --uid 10001 --gid aadhi --no-create-home aadhi
COPY --from=build /opt/venv /opt/venv
# The brand file (name, domain, notices) and each service's database migrations travel in
# the image, so a release is one immutable thing and a rollback brings back matching files.
COPY packages/brand/brand.json /app/brand/brand.json
COPY --from=build /src/migrations /app/migrations
ENV AADHI_BRAND_FILE=/app/brand/brand.json AADHI_MIGRATIONS_DIR=/app/migrations
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]
# The edge uses a connection again for up to two minutes. The service keeps it longer, or a
# request that arrives just as it is closed would be lost (502).
CMD ["sh", "-c", "exec uvicorn aadhi_${AADHI_SERVICE}.main:app --host 0.0.0.0 --port 8000 --no-server-header --timeout-keep-alive 130"]
