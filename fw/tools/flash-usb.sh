#!/bin/sh
# Nahrání FW do CAN modulu N-ROTE přes USB-C (vestavěný zavaděč STM32 USB DFU).
#
#   brew install dfu-util          (jednou, macOS)
#   ./flash-usb.sh light           # maják / LED pásek
#   ./flash-usb.sh button          # tlačítkový modul
#   ./flash-usb.sh touch           # dotykové kolečko
#   ./flash-usb.sh cesta/k/souboru.bin
#
# Deska musí být v zavaděči:
#   - nový (prázdný) čip: stačí připojit USB-C,
#   - už nahraný čip: držet BOOT, krátce stisknout RESET (nebo připojit USB), pustit BOOT.
set -eu

DIR=$(cd "$(dirname "$0")" && pwd)
case "${1:-}" in
    light|button|touch)
        BIN="$DIR/../build/nrote-$1.bin"
        [ -f "$BIN" ] || BIN="$DIR/nrote-$1.bin" ;;
    "")
        echo "Použití: $0 light|button|touch|soubor.bin" >&2; exit 2 ;;
    *)
        BIN="$1" ;;
esac
[ -f "$BIN" ] || { echo "Soubor $BIN nenalezen (spusť nejdřív make, nebo dej .bin vedle skriptu)." >&2; exit 1; }
case "$BIN" in *.nfw) echo "Soubor .nfw je pro nahrání po CAN. Přes USB patří .bin." >&2; exit 1 ;; esac
command -v dfu-util >/dev/null || { echo "Chybí dfu-util: brew install dfu-util" >&2; exit 1; }

echo "Čekám na desku v režimu USB DFU (0483:df11)..."
i=0
until dfu-util -l 2>/dev/null | grep -q "0483:df11"; do
    i=$((i + 1))
    if [ "$i" -ge 30 ]; then
        echo "Deska se nepřihlásila. Drž BOOT, stiskni RESET, pusť BOOT a zkus znovu." >&2
        exit 1
    fi
    sleep 1
done

echo "Nahrávám $BIN ..."
dfu-util -d 0483:df11 -a 0 -s 0x08000000:leave -D "$BIN"
echo
echo "Hotovo. Po prvním nahrání se modul jednou sám restartuje (zapne tlačítko BOOT)."
