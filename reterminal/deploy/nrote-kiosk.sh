#!/bin/bash
# Kiosk: počká na nrote-core a otevře HMI přes celou obrazovku (spouští se z autostartu grafického sezení).
URL="${NROTE_URL:-http://127.0.0.1:8766/?kiosk=1}"
for i in $(seq 1 120); do
  curl -sf -o /dev/null "${URL%%\?*}api/ping" && break
  sleep 1
done
BROWSER=$(command -v chromium-browser || command -v chromium)
PROFILE="$HOME/.config/nrote-kiosk"
mkdir -p "$PROFILE"
# po pádu prohlížeče nechceme dialog „obnovit relaci“
sed -i 's/"exited_cleanly":false/"exited_cleanly":true/; s/"exit_type":"[^"]*"/"exit_type":"Normal"/' \
  "$PROFILE/Default/Preferences" 2>/dev/null || true
while true; do
  "$BROWSER" --kiosk --noerrdialogs --disable-infobars --no-first-run --disable-session-crashed-bubble \
    --disable-translate --disable-features=TranslateUI,Translate --overscroll-history-navigation=0 \
    --disable-pinch --check-for-update-interval=31536000 --password-store=basic \
    --user-data-dir="$PROFILE" --ozone-platform-hint=auto --touch-events=enabled "$URL"
  sleep 2   # prohlížeč spadl nebo byl zavřen – otevřít znovu
done
