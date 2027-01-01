#!/bin/bash
# Vrátí verzi nrote-core, která běžela před poslední instalací. Uživatelé v /var/lib/nrote zůstanou.
# POZOR: když se změnil IfVersion nebo LayoutHash, musí se do PLC vrátit i odpovídající SCL.
#
#   sudo /opt/nrote/reterminal/deploy/rollback.sh
set -euo pipefail
main() {
  [[ $EUID -eq 0 ]] || { echo "Spusťte přes sudo."; exit 1; }
  [[ -d /opt/nrote.prev/reterminal ]] || { echo "Předchozí verze není uložená."; exit 1; }
  systemctl stop nrote-core.service
  rm -rf /opt/nrote.bad
  mv /opt/nrote /opt/nrote.bad
  mv /opt/nrote.prev /opt/nrote
  for u in nrote-core nrote-can; do
    [[ -f "/opt/nrote/$u.service" ]] && mv "/opt/nrote/$u.service" /etc/systemd/system/
  done
  [[ -d /opt/nrote/etc-nrote ]] && cp -a /opt/nrote/etc-nrote/. /etc/nrote/ && rm -rf /opt/nrote/etc-nrote
  systemctl daemon-reload
  systemctl start nrote-core.service
  echo "Vráceno. Nepovedená verze zůstala v /opt/nrote.bad."
  exit 0
}
main      # celý skript se musí načíst dřív, než přesune vlastní složku
