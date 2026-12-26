# syntax=docker/dockerfile:1
# Production image for OpenGunstore, in two halves:
#   framework  Frappe + ERPNext + HRMS + CRM with their front ends built. Depends on the pins below and on
#              nothing else in this repository, so its layers stay the same until a pin moves.
#   backend    our three apps on top (ffl_core, ffl_integrations, ffl_woo_sync): one small layer per commit.
# CI (.github/workflows/release-image.yml, scripts/ci/build_image.py) keeps `framework` in the registry, tagged by
# a hash of its part of this file and the pins, and passes it in as a build context. Without that context a plain
# build makes both halves; no registry is needed.
#
# hrms (Frappe HR) is only fetched and built here; a store's site gets it with `bench install-app hrms`. crm
# (Frappe CRM) is required by ffl_core and installed on every site.
#
# The build context MUST be the repo root (apps/ and deploy/prod/ are copied from it). The stack runs linux/amd64
# only (its compose files pin it), so on an ARM machine (Apple Silicon, ARM servers) build for that platform:
#   docker build --platform linux/amd64 -f deploy/prod/Dockerfile -t <registry>/<image>:<tag> .

# Every pin has its one source in deploy/prod/frappe-refs.env; these defaults, for a bare `docker build`, are held
# to it by scripts/ci/test_ci_scripts.py.
ARG FRAPPE_IMAGE_TAG=v16.67.1

# ---- framework: neither of its two stages may read the build context (build_image.py refuses it) ----
FROM frappe/build:${FRAPPE_IMAGE_TAG} AS framework-build

ARG FRAPPE_PATH=https://github.com/frappe/frappe
ARG ERPNEXT_REMOTE=https://github.com/frappe/erpnext
ARG HRMS_REMOTE=https://github.com/frappe/hrms
ARG CRM_REMOTE=https://github.com/frappe/crm

USER frappe

# --skip-assets: everything is built once, by the `bench build` below.
ARG FRAPPE_REF=v16.67.1
ARG ERPNEXT_REF=v16.64.0
RUN bench init \
    --frappe-branch=${FRAPPE_REF} \
    --frappe-path=${FRAPPE_PATH} \
    --no-procfile \
    --no-backups \
    --skip-redis-config-generation \
    --skip-assets \
    --verbose \
    /home/frappe/frappe-bench && \
  cd /home/frappe/frappe-bench && \
  bench get-app --skip-assets --branch=${ERPNEXT_REF} erpnext ${ERPNEXT_REMOTE}

# Its own layer, ARG declared only here: an hrms bump must not rebuild frappe + erpnext.
ARG HRMS_REF=v16.61.0
RUN cd /home/frappe/frappe-bench && \
  bench get-app --skip-assets --branch=${HRMS_REF} hrms ${HRMS_REMOTE}

ARG CRM_REF=v16.10.0
RUN cd /home/frappe/frappe-bench && \
  bench get-app --skip-assets --branch=${CRM_REF} crm ${CRM_REMOTE}

# The built assets live in assets/, outside sites/ (a volume in production): sites/assets is the same link the
# entrypoint makes at every start, so `bench build --app` works on top of this stage as it does in a container.
# --force: never the prebuilt assets a Frappe release may carry. FRAPPE_DOCKER_BUILD: no Redis here to tell.
# A front end's own node modules are only needed to rebuild it, which a running container never does (ext-replay.sh
# builds extensions only); they are more than a third of the bench. What those extension builds and Studio's app
# builds do use stays: the apps' top-level node_modules, frappe's island-toolchain and studio/frontend.
RUN cd /home/frappe/frappe-bench && \
  FRAPPE_DOCKER_BUILD=1 bench build --force && \
  test -f apps/crm/crm/www/crm.html && \
  echo "{}" > sites/common_site_config.json && \
  mv sites/assets assets && \
  ln -s /home/frappe/frappe-bench/assets sites/assets && \
  mkdir -p apps-ext && \
  find apps -mindepth 1 -path "*/.git" -prune -exec rm -rf {} + && \
  rm -rf apps/crm/node_modules apps/crm/frontend/node_modules \
    apps/erpnext/banking/node_modules apps/erpnext/islands/node_modules \
    apps/hrms/frontend/node_modules apps/hrms/roster/node_modules apps/hrms/islands/node_modules \
    apps/frappe/flow/node_modules

FROM frappe/base:${FRAPPE_IMAGE_TAG} AS framework

USER frappe
COPY --from=framework-build --chown=frappe:frappe /home/frappe/frappe-bench /home/frappe/frappe-bench
WORKDIR /home/frappe/frappe-bench

# ---- the store's own CRM pages (/conversations): bench build does not know them, Vite writes them into ffl_core's public folder ----
FROM framework AS crm-ui

# The whole app, not crm_ui alone: the pages import files they share with it (ffl_core/crm/draft_text.js).
COPY --chown=frappe:frappe apps/ffl_core apps/ffl_core
RUN cd apps/ffl_core/crm_ui && \
  yarn install --frozen-lockfile && \
  yarn build && \
  test -f ../ffl_core/public/crm_ui/.vite/manifest.json

# ---- backend: the runtime image (also serves frontend/websocket/workers) ----
FROM framework AS backend

COPY --chown=frappe:frappe apps/ffl_core         apps/ffl_core
COPY --chown=frappe:frappe apps/ffl_integrations apps/ffl_integrations
COPY --chown=frappe:frappe apps/ffl_woo_sync     apps/ffl_woo_sync

RUN ./env/bin/pip install --no-cache-dir \
    -e apps/ffl_core -e apps/ffl_integrations -e apps/ffl_woo_sync && \
  { [ -z "$(tail -c1 sites/apps.txt)" ] || echo >> sites/apps.txt; } && \
  printf 'ffl_core\nffl_integrations\nffl_woo_sync\n' >> sites/apps.txt && \
  FRAPPE_DOCKER_BUILD=1 bench build --apps ffl_core,ffl_integrations,ffl_woo_sync && \
  rm sites/assets

COPY --from=crm-ui --chown=frappe:frappe \
  /home/frappe/frappe-bench/apps/ffl_core/ffl_core/public/crm_ui apps/ffl_core/ffl_core/public/crm_ui

VOLUME [ \
  "/home/frappe/frappe-bench/sites", \
  "/home/frappe/frappe-bench/logs" \
]

COPY --chmod=755 deploy/prod/main-entrypoint.sh /usr/local/bin/entrypoint.sh
COPY --chmod=755 deploy/prod/ext-replay.sh deploy/prod/ext-reload.sh /usr/local/bin/
COPY deploy/prod/gunicorn.conf.py /etc/gunicorn.conf.py

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]

# gunicorn.conf.py: trust the frontend nginx's X-Forwarded-Proto (and only that
# header) so the request scheme reads https — Frappe builds the OAuth issuer and
# endpoints from it. Details in the file.
CMD [ \
  "/home/frappe/frappe-bench/env/bin/gunicorn", \
  "--config=/etc/gunicorn.conf.py", \
  "--chdir=/home/frappe/frappe-bench/sites", \
  "--bind=0.0.0.0:8000", \
  "--threads=4", \
  "--workers=2", \
  "--worker-class=gthread", \
  "--worker-tmp-dir=/dev/shm", \
  "--timeout=120", \
  "--preload", \
  "frappe.app:application" \
]
