#!/bin/bash
# N-ROTE Connect, zkouška PROFINET na panelu. Spuštění: sudo bash <tento soubor>
# Další možnosti: --uninstall, --hotspot, --interface eth1, --help
set -eu
# The system decides, not the processor: a 64-bit kernel also runs the 32-bit
# build and the other way round, but the service only allows its own kind.
arch=$(dpkg --print-architecture 2>/dev/null || uname -m)
case $arch in
arm64 | aarch64) arch=arm64 ;;
armhf | armv7l) arch=arm ;;
amd64 | x86_64) arch=amd64 ;;
esac
[ "${1:-}" != --which ] || { echo "$arch"; exit; }
[ "$(id -u)" = 0 ] || { echo "Spusťte: sudo bash $0" >&2; exit 1; }
tmp=$(mktemp -d -p /var/tmp)
trap 'rm -rf "$tmp"' EXIT
line=$(awk '/^__DATA__$/ {print NR + 1; exit}' "$0")
tail -n "+$line" "$0" > "$tmp/kit.tar.gz"
echo "@SHA256@  $tmp/kit.tar.gz" | sha256sum --quiet -c - || { echo "CHYBA: soubor se nahrál poškozený, nahrajte ho znovu." >&2; exit 1; }
tar -C "$tmp" --warning=no-timestamp -xzf "$tmp/kit.tar.gz"
if [ ! -d "$tmp/$arch" ]; then
	echo "CHYBA: soubor není pro tento systém ($arch)." >&2
	exit 1
fi
[ "${1:-}" = --uninstall ] || set -- --web --wifi "$@"
bash "$tmp/$arch/install.sh" "$@"
exit
__DATA__
