#!/bin/bash
# N-ROTE Connect, zkouška PROFINET na panelu. Spuštění: sudo bash <tento soubor>
# Další možnosti: --uninstall, --hotspot, --interface eth1, --help
set -eu
[ "$(id -u)" = 0 ] || { echo "Spusťte: sudo bash $0" >&2; exit 1; }
tmp=$(mktemp -d -p /var/tmp)
trap 'rm -rf "$tmp"' EXIT
line=$(awk '/^__DATA__$/ {print NR + 1; exit}' "$0")
tail -n "+$line" "$0" > "$tmp/kit.tar.gz"
echo "@SHA256@  $tmp/kit.tar.gz" | sha256sum --quiet -c - || { echo "CHYBA: soubor se nahrál poškozený, nahrajte ho znovu." >&2; exit 1; }
tar -C "$tmp" -xzf "$tmp/kit.tar.gz"
for dir in "$tmp"/*/; do
	if "$dir/nrote-profinet" -version >/dev/null 2>&1; then
		[ "${1:-}" = --uninstall ] || set -- --web --wifi "$@"
		bash "$dir/install.sh" "$@"
		exit
	fi
done
echo "CHYBA: balíček není pro tento procesor ($(uname -m))." >&2
exit 1
__DATA__
