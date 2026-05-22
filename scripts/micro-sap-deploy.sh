#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="${MICRO_SAP_REPO_DIR:-/root/sap-integration-service}"
APP_DIR="$REPO_DIR/sap_integration_service"
VENV_DIR="$APP_DIR/venv"
PYTHON="$VENV_DIR/bin/python"
PIP="$VENV_DIR/bin/pip"
HEALTH_URL="${MICRO_SAP_HEALTH_URL:-http://127.0.0.1:8010/health/}"

log() {
  printf '[micro-sap] %s\n' "$*"
}

log "atualizando repositorio"
git -C "$REPO_DIR" pull --ff-only

if [[ ! -x "$PYTHON" ]]; then
  log "criando virtualenv"
  python3 -m venv "$VENV_DIR"
fi

log "instalando dependencias"
"$PIP" install -r "$APP_DIR/requirements.txt"

log "validando Django"
(
  cd "$APP_DIR"
  "$PYTHON" manage.py check
  "$PYTHON" manage.py migrate --noinput
  "$PYTHON" manage.py collectstatic --noinput
)

log "atualizando systemd/autostart"
"$REPO_DIR/scripts/micro-sap-install-systemd.sh"

log "reiniciando servicos"
systemctl restart sap-integration.service
systemctl restart sap-integration-celery-worker.service
systemctl restart sap-integration-celery-beat.service

log "verificando health em $HEALTH_URL"
if command -v curl >/dev/null 2>&1; then
  curl -fsS "$HEALTH_URL" >/dev/null
else
  "$PYTHON" - "$HEALTH_URL" <<'PY'
import sys
from urllib.request import urlopen

with urlopen(sys.argv[1], timeout=10) as response:
    if response.status >= 400:
        raise SystemExit(response.status)
PY
fi

systemctl --no-pager --lines=0 status \
  sap-integration.service \
  sap-integration-celery-worker.service \
  sap-integration-celery-beat.service

log "deploy concluido"
