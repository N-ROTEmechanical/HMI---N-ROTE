#!/bin/bash
# N-ROTE Connect, instalace na Raspberry Pi nebo reTerminal. Spouštějte přes sudo:
#   install.sh [--interface eth0] [--web] [--wifi | --hotspot] [--keep-ip] [--hw-watchdog]
#   install.sh --rollback     návrat k předchozí verzi
#   install.sh --uninstall    odstraní vše a vrátí síť systému
#
#   --web       testovací stránka na portu 8088
#   --wifi      když panel není na Wi-Fi, vytvoří vlastní síť N-ROTE-panel
#   --hotspot   vytvoří vlastní síť, i když panel na Wi-Fi je
#   --keep-ip   adresu portu PROFINET dál spravuje systém, ne TIA a PLC
set -euo pipefail
umask 022 # the service reads these files as another user
here=$(cd "$(dirname "$0")" && pwd)
root=${DESTDIR:-}            # for tests: nothing is started
opt=$root/opt/nrote-connect
etc=$root/etc/nrote-connect
units=$root/etc/systemd/system
nmconf=$root/etc/NetworkManager/conf.d/90-nrote-connect.conf
dhcpcd=$root/etc/dhcpcd.conf
hotspot=nrote-hotspot
isolate=$root/etc/NetworkManager/dispatcher.d/90-nrote-hotspot
ssid=N-ROTE-panel
modules=$root/etc/modules-load.d/nrote-connect.conf
iface='' keep_ip='' watchdog='' web='' wifi='' action=install
usage() { sed -n '2,11p' "$0"; exit 2; }
while [ $# -gt 0 ]; do
	case $1 in
	--interface) [ $# -ge 2 ] || usage; iface=$2; shift ;;
	--keep-ip) keep_ip=1 ;;
	--hw-watchdog) watchdog=1 ;;
	--web) web=1 ;;
	--wifi) wifi=${wifi:-auto} ;;
	--hotspot) wifi=hotspot ;;
	--rollback) action=rollback ;;
	--uninstall) action=uninstall ;;
	*) usage ;;
	esac
	shift
done
die() { echo "CHYBA: $*" >&2; exit 1; }
[ -n "$root" ] || [ "$(id -u)" = 0 ] || die "spusťte přes sudo"
live() { [ -n "$root" ] || "$@"; }
active() { systemctl is-active --quiet "$1"; }
address() { ip -4 -o addr show dev "$1" scope global 2>/dev/null | awk '{print $4; exit}'; }

# Waits until the service reports READY; systemctl fails otherwise.
restart() {
	live systemctl restart nrote-profinet.service || return 1
	[ ! -e "$units/nrote-web.service" ] || live systemctl restart nrote-web.service
}
point() { ln -sfn "$1" "$opt/current.new" && mv -T "$opt/current.new" "$opt/current"; }
configured() { sed -n "s/.*\"$1\": *\"\{0,1\}\([^\",]*\).*/\1/p" "$etc/$2" | head -1; }

# The wired port of the board; eth0 wins when there are more.
wired() {
	local n found=''
	for n in /sys/class/net/*; do
		if [ ! -e "$n/device" ] || [ -e "$n/phy80211" ]; then continue; fi
		case ${n##*/} in
		eth0) echo eth0; return ;;
		eth* | en*) found=${found:-${n##*/}} ;;
		esac
	done
	echo "$found"
}

# Somebody works over SSH through this port and would lose the connection.
ssh_through() {
	local a
	a=$(address "$1")
	[ -n "$a" ] && command -v ss >/dev/null && [ -n "$(ss -Htn state established "( sport = :22 ) and src ${a%/*}")" ]
}

# Takes the port away from the system's network management.
release_port() {
	if [ -n "$root" ] || [ -d /etc/NetworkManager ]; then
		mkdir -p "${nmconf%/*}"
		printf '# The PLC assigns the address of this port (N-ROTE Connect).\n[keyfile]\nunmanaged-devices+=interface-name:%s\n' "$1" > "$nmconf"
		if [ -z "$root" ] && active NetworkManager; then
			nmcli general reload conf
			nmcli device set "$1" managed no || true
			sleep 1 # NetworkManager removes its address
		fi
	fi
	if [ -e "$dhcpcd" ] && ! grep -q '^# N-ROTE Connect$' "$dhcpcd"; then
		printf '# N-ROTE Connect\ndenyinterfaces %s\n' "$1" >> "$dhcpcd"
		[ -n "$root" ] || ! active dhcpcd || systemctl restart dhcpcd
	fi
}

return_port() {
	if [ -e "$nmconf" ]; then
		rm -f "$nmconf"
		[ -z "$1" ] || live ip -4 addr flush dev "$1" scope global || true
		if [ -z "$root" ] && active NetworkManager; then
			nmcli general reload conf
			[ -z "$1" ] || nmcli device set "$1" managed yes || true
		fi
	fi
	if [ -e "$dhcpcd" ] && grep -q '^# N-ROTE Connect$' "$dhcpcd"; then
		sed -i '/^# N-ROTE Connect$/,+1d' "$dhcpcd"
		[ -n "$root" ] || ! active dhcpcd || systemctl restart dhcpcd
	fi
}

wifi_device() {
	local n
	for n in /sys/class/net/*; do [ ! -e "$n/phy80211" ] || { echo "${n##*/}"; return; }; done
}

# Makes the panel reachable over Wi-Fi before the cable goes to the PLC.
setup_wifi() {
	local dev country
	dev=$(wifi_device)
	[ -n "$dev" ] || die "panel nemá Wi-Fi. Spusťte bez --wifi a stránku otevřete jinou cestou."
	if [ "$wifi" = auto ] && [ -n "$(address "$dev")" ]; then
		echo "Wi-Fi: panel už je připojený, zůstává jak je."
		return
	fi
	if ! command -v nmcli >/dev/null || ! active NetworkManager; then
		die "panel není na Wi-Fi a systém nemá NetworkManager. Připojte ho k Wi-Fi (sudo raspi-config, System Options, Wireless LAN) a spusťte instalaci znovu."
	fi
	command -v dnsmasq >/dev/null || [ -x /usr/sbin/dnsmasq ] ||
		die "pro vlastní Wi-Fi chybí balíček dnsmasq-base. Připojte panel k Wi-Fi nebo spusťte: sudo apt install dnsmasq-base"
	! ssh_through "$dev" || die "jste připojeni přes Wi-Fi, kterou by --hotspot vypnul. Spusťte ho z klávesnice nebo přes kabel."
	# Raspberry Pi OS blocks the radio until a country is set.
	if command -v raspi-config >/dev/null; then
		country=$(raspi-config nonint get_wifi_country 2>/dev/null || true)
		[ -n "$country" ] || raspi-config nonint do_wifi_country CZ || true
	fi
	! command -v rfkill >/dev/null || rfkill unblock wifi || true
	nmcli radio wifi on
	nmcli -t connection delete "$hotspot" >/dev/null 2>&1 || true
	isolate_hotspot
	nmcli connection add type wifi ifname "$dev" con-name "$hotspot" autoconnect yes ssid "$ssid" \
		802-11-wireless.mode ap 802-11-wireless.band bg 802-11-wireless.channel 6 \
		802-11-wireless-security.key-mgmt wpa-psk 802-11-wireless-security.proto rsn \
		802-11-wireless-security.pairwise ccmp 802-11-wireless-security.group ccmp 802-11-wireless-security.pmf 1 \
		802-11-wireless-security.psk "$(configured password web.json)" \
		ipv4.method shared ipv4.addresses 10.42.0.1/24 ipv6.method disabled >/dev/null
	for _ in 1 2 3 4 5; do
		! nmcli --wait 20 connection up "$hotspot" >/dev/null 2>&1 || return 0
		sleep 2 # the radio has just been switched on
	done
	nmcli connection up "$hotspot" || true
	nmcli -t connection delete "$hotspot" >/dev/null || true
	die "vlastní Wi-Fi nejde spustit. Připojte panel k existující Wi-Fi a spusťte instalaci znovu."
}

# Sharing switches routing on. Whoever joins the panel's Wi-Fi may open the
# page but must not reach the PLC network behind the panel, nor the reverse.
isolate_hotspot() {
	mkdir -p "${isolate%/*}"
	cat > "$isolate" <<-'EOF'
		#!/bin/sh
		# N-ROTE Connect: no routing between the panel's Wi-Fi and its other networks.
		[ "$2" = up ] && [ "$CONNECTION_ID" = nrote-hotspot ] || exit 0
		port=$(sed -n 's/.*"interface": *"\([^"]*\)".*/\1/p' /etc/nrote-connect/profinet.json 2>/dev/null)
		for n in "$1" $port; do echo 0 > "/proc/sys/net/ipv4/conf/$n/forwarding"; done
	EOF
	chmod 755 "$isolate"
	systemctl enable --quiet NetworkManager-dispatcher.service 2>/dev/null || true
}

addresses() {
	local dev a
	dev=$(wifi_device)
	[ -n "$dev" ] || return 0
	a=$(address "$dev")
	if nmcli -t -f NAME connection show --active 2>/dev/null | grep -qx "$hotspot"; then
		echo "  Wi-Fi:    $ssid"
		echo "  Heslo:    $(configured password web.json)   (Wi-Fi i stránka)"
		echo "  Stránka:  http://10.42.0.1:8088"
	else
		echo "  Stránka:  http://${a%/*}:8088   nebo http://$(hostname).local:8088"
		echo "            (počítač nebo mobil na stejné Wi-Fi)"
		echo "  Heslo:    $(configured password web.json)"
	fi
}

case $action in
rollback)
	prev=$(readlink "$opt/previous") || die "není předchozí verze"
	now=$(readlink "$opt/current")
	point "$prev"; ln -sfn "$now" "$opt/previous"
	restart
	echo "Běží verze: $prev"
	exit 0 ;;
uninstall)
	port=''
	[ ! -e "$etc/profinet.json" ] || port=$(configured interface profinet.json)
	live systemctl disable --now nrote-web.service nrote-profinet.service 2>/dev/null || true
	rm -f "$units/nrote-web.service" "$units/nrote-profinet.service" "$root/etc/systemd/system.conf.d/90-nrote-watchdog.conf"
	live systemctl daemon-reload
	return_port "$port"
	rm -rf "$opt" "$etc" "$root/var/lib/nrote-connect" "$root/var/lib/nrote-web" "$root/var/lib/private/nrote-web"
	rm -f "$isolate" "$modules"
	live userdel nrote-connect 2>/dev/null || true
	live groupdel nrote-connect 2>/dev/null || true # stays when it has members
	echo "N-ROTE Connect je odstraněný, port ${port:-Ethernet} zase spravuje systém."
	# Last, because it may end the connection of whoever runs this.
	[ -n "$root" ] || ! command -v nmcli >/dev/null || nmcli -t connection delete "$hotspot" >/dev/null 2>&1 || true
	exit 0 ;;
esac

(cd "$here" && sha256sum --quiet -c SHA256SUMS) || die "balíček je poškozený, nahrajte ho znovu"
"$here/nrote-profinet" -version >/dev/null || die "balíček je pro jiný procesor ($(uname -m))"

first=
if [ ! -e "$etc/profinet.json" ]; then
	first=1
	[ -n "$iface" ] || [ -n "$root" ] || iface=$(wired)
	[ -n "$iface" ] || die "nenašel jsem port Ethernet, zadejte --interface. Porty: $(ls /sys/class/net | tr '\n' ' ')"
	[ -n "$root" ] || [ -e "/sys/class/net/$iface" ] || die "port $iface neexistuje"
fi

live bash -c 'getent group nrote-connect >/dev/null || groupadd --system nrote-connect; id nrote-connect >/dev/null 2>&1 || useradd --system --gid nrote-connect --no-create-home --shell /usr/sbin/nologin nrote-connect'
[ -z "${SUDO_USER:-}" ] || [ "$SUDO_USER" = root ] || live usermod -aG nrote-connect "$SUDO_USER"
mkdir -p "$etc" "$units"

if [ -n "$web$wifi" ] && [ ! -e "$etc/web.json" ]; then
	password=$(head -c 2000 /dev/urandom | LC_ALL=C tr -dc 'a-hjkmnp-z2-9' | cut -c1-10)
	(umask 077; printf '{\n  "listen": ":8088",\n  "password": "%s"\n}\n' "$password" > "$etc/web.json")
	live chgrp nrote-connect "$etc/web.json"
	chmod 640 "$etc/web.json"
fi
[ -z "$wifi" ] || live setup_wifi
if [ -n "$first" ] && [ -z "$keep_ip" ] && [ -z "$root" ] && ssh_through "$iface"; then
	echo
	echo "Jste připojeni přes $iface. Ten teď převezme PROFINET a spojení by spadlo uprostřed instalace."
	[ -z "$wifi" ] || { echo "Wi-Fi je připravená:"; addresses; }
	die "připojte se k panelu přes Wi-Fi a spusťte instalaci znovu."
fi

version=$(cat "$here/VERSION")-$(sha256sum < "$here/SHA256SUMS" | cut -c1-8)
mkdir -p "$opt/releases/$version"
[ "$here" = "$(readlink -f "$opt/releases/$version")" ] || cp -rT "$here" "$opt/releases/$version"

if [ -n "$first" ]; then
	# The address the interface has now becomes the factory address.
	addr='' manage=true
	[ -n "$root" ] || addr=$(address "$iface")
	[ -z "$keep_ip" ] || { manage=false; addr=; }
	sed -e "s|\"interface\": \"eth0\"|\"interface\": \"$iface\"|" -e "s|\"manage_ip\": true|\"manage_ip\": $manage|" \
		-e "s|\"address\": \"\"|\"address\": \"$addr\"|" "$here/profinet.json" > "$etc/profinet.json"
	[ -n "$keep_ip" ] || release_port "$iface"
	# The hotspot started before the port was known.
	[ ! -e "$isolate" ] || [ -n "$root" ] || echo 0 > "/proc/sys/net/ipv4/conf/$iface/forwarding"
fi
"$opt/releases/$version/nrote-profinet" -check -config "$etc/profinet.json" >/dev/null

if [ -n "$watchdog" ]; then
	mkdir -p "$root/etc/systemd/system.conf.d"
	printf '[Manager]\nRuntimeWatchdogSec=14s\n' > "$root/etc/systemd/system.conf.d/90-nrote-watchdog.conf"
	live systemctl daemon-reexec
fi

# PROFINET frames carry a priority tag (VLAN 0). Some network adapters drop
# them in hardware until the kernel's VLAN module has registered VLAN 0.
mkdir -p "${modules%/*}"
echo 8021q > "$modules"
live modprobe 8021q || echo "UPOZORNĚNÍ: modul 8021q chybí; některé síťové karty bez něj data z PLC nepřijmou." >&2

old=$(readlink "$opt/current" || true)
cp "$here/nrote-profinet.service" "$units/"
# A kernel with real-time group scheduling refuses the policy to services.
if [ -z "$root" ] && ! systemd-run --quiet --wait --collect -p CPUSchedulingPolicy=fifo -p CPUSchedulingPriority=40 true 2>/dev/null; then
	echo "UPOZORNĚNÍ: systém nepovolil přednostní běh služby, časy při zátěži budou horší." >&2
	sed -i '/^CPUScheduling/d' "$units/nrote-profinet.service"
fi
[ -z "$web" ] && [ ! -e "$units/nrote-web.service" ] || { web=1; cp "$here/nrote-web.service" "$units/"; }
point "releases/$version"
live systemctl daemon-reload
live systemctl enable --quiet nrote-profinet.service ${web:+nrote-web.service}
if ! restart; then
	if [ -n "$old" ] && [ "$old" != "releases/$version" ]; then
		echo "Nová verze se nespustila, vracím $old" >&2
		point "$old"; restart
	fi
	die "služba neběží, podrobnosti: journalctl -u nrote-profinet -u nrote-web -n 50"
fi
[ -z "$old" ] || [ "$old" = "releases/$version" ] || ln -sfn "$old" "$opt/previous"

sync # the panel may be switched off right away
port=$(configured interface profinet.json)
echo
echo "N-ROTE Connect $version běží."
echo "  PROFINET: port $port, MAC $(cat "/sys/class/net/$port/address" 2>/dev/null || echo '?')"
[ -z "$web" ] || live addresses
if grep -q '"manage_ip": true' "$etc/profinet.json"; then
	echo "  Adresu portu $port teď určuje TIA Portal a PLC. Přes SSH se připojujte po Wi-Fi."
fi
echo "  Odinstalace: sudo bash /opt/nrote-connect/current/install.sh --uninstall"
