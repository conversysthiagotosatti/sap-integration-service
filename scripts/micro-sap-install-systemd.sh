#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="${MICRO_SAP_REPO_DIR:-/root/sap-integration-service}"
APP_DIR="$REPO_DIR/sap_integration_service"
VENV_DIR="$APP_DIR/venv"
ENV_FILE="$APP_DIR/.env"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Arquivo de ambiente nao encontrado: $ENV_FILE" >&2
  exit 1
fi

install -m 0644 /dev/stdin /etc/systemd/system/sap-integration.service <<UNIT
[Unit]
Description=SAP Integration Service (Django)
After=network-online.target postgresql.service redis-server.service
Wants=network-online.target postgresql.service redis-server.service

[Service]
Type=simple
WorkingDirectory=$APP_DIR
EnvironmentFile=$ENV_FILE
Environment=PYTHONUNBUFFERED=1
ExecStart=$VENV_DIR/bin/gunicorn core.wsgi:application --bind 127.0.0.1:8010 --workers 2 --access-logfile - --error-logfile -
Restart=always
RestartSec=5
KillSignal=SIGQUIT
TimeoutStopSec=30

[Install]
WantedBy=multi-user.target
UNIT

install -m 0644 /dev/stdin /etc/systemd/system/sap-integration-celery-worker.service <<UNIT
[Unit]
Description=SAP Integration Celery Worker
After=network-online.target redis-server.service postgresql.service sap-integration.service
Wants=network-online.target redis-server.service postgresql.service

[Service]
Type=simple
WorkingDirectory=$APP_DIR
EnvironmentFile=$ENV_FILE
Environment=PYTHONUNBUFFERED=1
ExecStart=$VENV_DIR/bin/celery -A core worker --loglevel=INFO
Restart=always
RestartSec=5
TimeoutStopSec=60

[Install]
WantedBy=multi-user.target
UNIT

install -m 0644 /dev/stdin /etc/systemd/system/sap-integration-celery-beat.service <<UNIT
[Unit]
Description=SAP Integration Celery Beat
After=network-online.target redis-server.service postgresql.service sap-integration.service
Wants=network-online.target redis-server.service postgresql.service

[Service]
Type=simple
WorkingDirectory=$APP_DIR
EnvironmentFile=$ENV_FILE
Environment=PYTHONUNBUFFERED=1
ExecStart=$VENV_DIR/bin/celery -A core beat --loglevel=INFO --schedule=$APP_DIR/celerybeat-schedule
Restart=always
RestartSec=5
TimeoutStopSec=60

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable sap-integration.service
systemctl enable sap-integration-celery-worker.service
systemctl enable sap-integration-celery-beat.service
