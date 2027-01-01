#!/bin/bash
# Instalace nrote-core a kiosku na reTerminal DM (Raspberry Pi OS Bookworm, obraz Seeed).
#
#   sudo ./reterminal/deploy/install.sh machines/JS-240/machine.yaml
#
# Co udělá:
#   - nainstaluje balíčky (python3-venv, chromium, can-utils, curl),
#   - zkopíruje repozitář do /opt/nrote a vytvoří virtuální prostředí Pythonu,
#   - zkopíruje konfiguraci stroje do /etc/nrote/machine.yaml (zdroj pravdy zůstává v gitu),
#   - založí systémového uživatele nrote (skupiny dialout a input kvůli USB panelu a RFID čtečce),
#     data (uživatelé a karty) ukládá do /var/lib/nrote,
#   - zapne služby nrote-can (can0, bitrate z machine.yaml) a nrote-core,
#   - nastaví kiosk: po přihlášení do grafického sezení se otevře HMI přes celou obrazovku.
# Volitelně:  --readonly   zapne overlay (read-only kořenový systém) přes raspi-config – až po odladění!
#             --no-kiosk   bez kiosku (jen služba)
set -euo pipefail

if [[ $EUID -ne 0 ]]; then echo "Spusťte přes sudo."; exit 1; fi
CFG="${1:-}"; shift || true
READONLY=0; KIOSK=1
for a in "$@"; do
  case "$a" in --readonly) READONLY=1 ;; --no-kiosk) KIOSK=0 ;; *) echo "Neznámý přepínač $a"; exit 1 ;; esac
done
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
[[ -n "$CFG" && -f "$CFG" ]] || { echo "Zadejte cestu k machine.yaml, např. machines/JS-240/machine.yaml"; exit 1; }
CFG="$(realpath "$CFG")"
KIOSK_USER="${SUDO_USER:-pi}"
KIOSK_HOME="$(getent passwd "$KIOSK_USER" | cut -d: -f6)"

echo "== balíčky"
apt-get update -qq
BROWSER_PKG=chromium-browser
apt-cache show chromium >/dev/null 2>&1 && ! apt-cache show chromium-browser >/dev/null 2>&1 && BROWSER_PKG=chromium
apt-get install -y -qq python3-venv python3-pip can-utils curl rsync "$BROWSER_PKG"

echo "== uživatel nrote"
id nrote >/dev/null 2>&1 || useradd --system --home /opt/nrote --shell /usr/sbin/nologin nrote
usermod -aG dialout,input nrote
mkdir -p /var/lib/nrote && chown nrote:nrote /var/lib/nrote

if [[ -d /opt/nrote/reterminal && -d /opt/nrote/venv ]]; then
  echo "== záloha současné verze do /opt/nrote.prev"
  rm -rf /opt/nrote.prev && cp -a /opt/nrote /opt/nrote.prev
  cp -a /etc/nrote /opt/nrote.prev/etc-nrote 2>/dev/null || true
  for u in nrote-core nrote-can; do cp -a "/etc/systemd/system/$u.service" /opt/nrote.prev/ 2>/dev/null || true; done
fi

echo "== kopie do /opt/nrote"
mkdir -p /opt/nrote
rsync -a --delete --exclude .git --exclude venv --exclude '__pycache__' "$REPO/" /opt/nrote/
python3 -m venv /opt/nrote/venv
/opt/nrote/venv/bin/pip install -q --upgrade pip
/opt/nrote/venv/bin/pip install -q -r /opt/nrote/reterminal/requirements.txt
chown -R root:root /opt/nrote

echo "== konfigurace stroje"
mkdir -p /etc/nrote
install -m 0644 "$CFG" /etc/nrote/machine.yaml
(cd /opt/nrote/reterminal && /opt/nrote/venv/bin/python -m nrote_core check /etc/nrote/machine.yaml)
read -r CAN_IF CAN_BITRATE HTTP_PORT < <(/opt/nrote/venv/bin/python - <<'EOF'
import sys; sys.path.insert(0, "/opt/nrote/reterminal")
from nrote_core import config
c = config.load("/etc/nrote/machine.yaml")
print(c["can"]["interface"], c["can"]["bitrate"], c["hmi"]["http_port"])
EOF
)
printf 'CAN_IF=%s\nCAN_BITRATE=%s\n' "$CAN_IF" "$CAN_BITRATE" > /etc/nrote/can.env
sed "s/can0/$CAN_IF/g" /opt/nrote/reterminal/deploy/nrote-can.service > /etc/systemd/system/nrote-can.service
install -m 0644 /opt/nrote/reterminal/deploy/nrote-core.service /etc/systemd/system/nrote-core.service

echo "== hlídání zaseknutí a trvalý záznam událostí"
mkdir -p /etc/systemd/system.conf.d /etc/systemd/journald.conf.d
printf '[Manager]\nRuntimeWatchdogSec=10\n' > /etc/systemd/system.conf.d/nrote-watchdog.conf      # hardwarový watchdog počítače
printf '[Journal]\nStorage=persistent\nSystemMaxUse=200M\nSyncIntervalSec=30s\n' > /etc/systemd/journald.conf.d/nrote.conf
systemctl daemon-reexec
systemctl restart systemd-journald

echo "== služby"
systemctl daemon-reload
systemctl enable nrote-can.service nrote-core.service
if ip link show "$CAN_IF" >/dev/null 2>&1; then
  systemctl restart nrote-can.service
else
  echo "   POZOR: rozhraní $CAN_IF neexistuje (chybí overlay CAN reTerminalu DM?) – nrote-core poběží bez CAN modulů."
fi
systemctl restart nrote-core.service

if [[ $KIOSK -eq 1 ]]; then
  echo "== kiosk pro uživatele $KIOSK_USER"
  install -m 0755 /opt/nrote/reterminal/deploy/nrote-kiosk.sh /usr/local/bin/nrote-kiosk
  URL="http://127.0.0.1:${HTTP_PORT}/?kiosk=1"
  # labwc (Bookworm od 2024)
  mkdir -p "$KIOSK_HOME/.config/labwc"
  touch "$KIOSK_HOME/.config/labwc/autostart"
  grep -q nrote-kiosk "$KIOSK_HOME/.config/labwc/autostart" || echo "NROTE_URL='$URL' /usr/local/bin/nrote-kiosk &" >> "$KIOSK_HOME/.config/labwc/autostart"
  # wayfire (starší Bookworm)
  if [[ -f "$KIOSK_HOME/.config/wayfire.ini" ]] && ! grep -q nrote-kiosk "$KIOSK_HOME/.config/wayfire.ini"; then
    if grep -q '^\[autostart\]' "$KIOSK_HOME/.config/wayfire.ini"; then
      sed -i "/^\[autostart\]/a nrote = env NROTE_URL='$URL' /usr/local/bin/nrote-kiosk" "$KIOSK_HOME/.config/wayfire.ini"
    else
      printf "\n[autostart]\nnrote = env NROTE_URL='%s' /usr/local/bin/nrote-kiosk\n" "$URL" >> "$KIOSK_HOME/.config/wayfire.ini"
    fi
  fi
  # X11 / LXDE
  mkdir -p "$KIOSK_HOME/.config/autostart"
  cat > "$KIOSK_HOME/.config/autostart/nrote-kiosk.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=N-ROTE HMI
Exec=env NROTE_URL=$URL /usr/local/bin/nrote-kiosk
X-GNOME-Autostart-enabled=true
EOF
  chown -R "$KIOSK_USER": "$KIOSK_HOME/.config"
  # automatické přihlášení do grafického sezení
  command -v raspi-config >/dev/null && raspi-config nonint do_boot_behaviour B4 || true
fi

if [[ $READONLY -eq 1 ]]; then
  echo "== read-only kořenový systém (overlay)"
  raspi-config nonint enable_overlayfs
  echo "   Změny konfigurace pak jen po: sudo raspi-config nonint disable_overlayfs && reboot"
  echo "   POZOR: v režimu overlay se neukládají ani změny uživatelů a karet v /var/lib/nrote."
fi

echo
[[ -d /opt/nrote.prev ]] && echo "Návrat na předchozí verzi:  sudo /opt/nrote/reterminal/deploy/rollback.sh"
echo "Hotovo. Stav:  systemctl status nrote-core   Log:  journalctl -u nrote-core -f"
echo "HMI:  http://127.0.0.1:${HTTP_PORT}/?kiosk=1   Servis:  http://127.0.0.1:${HTTP_PORT}/service"
if [[ ! -s /var/lib/nrote/users.json ]]; then
  echo "Není založen žádný uživatel. Přiložte kartu ke čtečce (displej ukáže její číslo) a spusťte:"
  echo "  cd /opt/nrote/reterminal && sudo /opt/nrote/venv/bin/python -m nrote_core add-user /etc/nrote/machine.yaml --name 'Jméno' --card ČÍSLO"
  echo "  sudo systemctl restart nrote-core"
fi
echo "Restartujte reTerminal, aby se spustil kiosk."
