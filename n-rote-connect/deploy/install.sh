#!/bin/bash
# Installs, updates or rolls back the PROFINET adapter of N-ROTE Connect.
#   sudo ./install.sh --interface eth0 [--keep-ip] [--hw-watchdog]
#   sudo ./install.sh --rollback
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
root=${DESTDIR:-}            # for tests: nothing is started
opt=$root/opt/nrote-connect
etc=$root/etc/nrote-connect
iface= keep_ip= watchdog= rollback=
usage() { sed -n '2,4p' "$0"; exit 2; }
while [ $# -gt 0 ]; do
	case $1 in
	--interface) [ $# -ge 2 ] || usage; iface=$2; shift ;;
	--keep-ip) keep_ip=1 ;;
	--hw-watchdog) watchdog=1 ;;
	--rollback) rollback=1 ;;
	*) usage ;;
	esac
	shift
done
[ -n "$root" ] || [ "$(id -u)" = 0 ] || { echo "run with sudo" >&2; exit 1; }
live() { [ -n "$root" ] || "$@"; }

# Waits until the service reports READY; systemctl fails otherwise.
restart() { live systemctl restart nrote-profinet.service; }
point() { ln -sfn "$1" "$opt/current.new" && mv -T "$opt/current.new" "$opt/current"; }

if [ -n "$rollback" ]; then
	prev=$(readlink "$opt/previous") || { echo "no previous version" >&2; exit 1; }
	now=$(readlink "$opt/current")
	point "$prev"; ln -sfn "$now" "$opt/previous"
	restart
	echo "running version: $prev"
	exit 0
fi

(cd "$here" && sha256sum --quiet -c SHA256SUMS) || { echo "the package is damaged" >&2; exit 1; }
"$here/nrote-profinet" -version >/dev/null || { echo "this package is for another processor ($(uname -m))" >&2; exit 1; }

first=
if [ ! -e "$etc/profinet.json" ]; then
	first=1
	[ -n "$iface" ] || { echo "first installation: --interface is required. Interfaces: $(ls /sys/class/net | tr '\n' ' ')" >&2; exit 1; }
	[ -n "$root" ] || [ -e "/sys/class/net/$iface" ] || { echo "no interface $iface" >&2; exit 1; }
fi

live bash -c 'id nrote-connect >/dev/null 2>&1 || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin nrote-connect'
[ -z "${SUDO_USER:-}" ] || [ "$SUDO_USER" = root ] || live usermod -aG nrote-connect "$SUDO_USER"

version=$(cat "$here/VERSION")-$(sha256sum "$here/nrote-profinet" | cut -c1-8)
mkdir -p "$opt/releases/$version" "$etc" "$root/etc/systemd/system"
cp -rT "$here" "$opt/releases/$version"

if [ -n "$first" ]; then
	# The address the interface has now becomes the factory address.
	addr= manage=true
	[ -n "$root" ] || addr=$(ip -4 -o addr show dev "$iface" scope global | awk '{print $4; exit}')
	[ -z "$keep_ip" ] || { manage=false; addr=; }
	sed -e "s|\"interface\": \"eth0\"|\"interface\": \"$iface\"|" -e "s|\"manage_ip\": true|\"manage_ip\": $manage|" \
		-e "s|\"address\": \"\"|\"address\": \"$addr\"|" "$here/profinet.json" > "$etc/profinet.json"
	if [ -z "$keep_ip" ] && { [ -n "$root" ] || [ -d /etc/NetworkManager ]; }; then
		mkdir -p "$root/etc/NetworkManager/conf.d"
		printf '# The PLC assigns the address of this port (N-ROTE Connect).\n[keyfile]\nunmanaged-devices+=interface-name:%s\n' "$iface" \
			> "$root/etc/NetworkManager/conf.d/90-nrote-connect.conf"
		live systemctl try-reload-or-restart NetworkManager || true
	fi
fi
"$opt/releases/$version/nrote-profinet" -check -config "$etc/profinet.json"

if [ -n "$watchdog" ]; then
	mkdir -p "$root/etc/systemd/system.conf.d"
	printf '[Manager]\nRuntimeWatchdogSec=14s\n' > "$root/etc/systemd/system.conf.d/90-nrote-watchdog.conf"
	live systemctl daemon-reexec
fi

old=$(readlink "$opt/current" || true)
cp "$here/nrote-profinet.service" "$root/etc/systemd/system/nrote-profinet.service"
point "releases/$version"
live systemctl daemon-reload
live systemctl enable --quiet nrote-profinet.service
if ! restart; then
	if [ -n "$old" ] && [ "$old" != "releases/$version" ]; then
		echo "the new version does not start, returning to $old" >&2
		point "$old"; restart
	fi
	echo "see: journalctl -u nrote-profinet -n 50" >&2
	exit 1
fi
[ -z "$old" ] || [ "$old" = "releases/$version" ] || ln -sfn "$old" "$opt/previous"

echo "installed: $version"
echo "configuration: $etc/profinet.json   log: journalctl -u nrote-profinet -f"
if [ -n "$first" ] && [ -z "$keep_ip" ]; then
	echo "NOTE: the PLC and TIA Portal now control the address of $iface. Use Wi-Fi or another port for SSH."
fi
