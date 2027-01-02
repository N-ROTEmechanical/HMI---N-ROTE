#!/bin/bash
# Checks that a kit picks the package of the installed system:
#   deploy/test-kit.sh dist/nrote-reterminal-test-*.run
set -euo pipefail
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
line=$(awk '/^__DATA__$/ {print NR + 1; exit}' "$1")
tail -n "+$line" "$1" | tar -C "$tmp" -xz
while read -r system want machine; do
	printf '#!/bin/sh\necho %s\n' "$system" > "$tmp/dpkg"
	chmod +x "$tmp/dpkg"
	got=$(PATH="$tmp:$PATH" bash "$1" --which)
	[ "$got" = "$want" ] || { echo "$system: picks $got" >&2; exit 1; }
	# ELF header: e_machine, little endian
	for b in nrote-profinet nrote-web; do
		[ "$(od -An -tx1 -j18 -N2 "$tmp/$want/$b" | tr -d ' ')" = "$machine" ] || { echo "$want/$b is for another processor" >&2; exit 1; }
	done
done <<-EOF
	arm64 arm64 b700
	armhf arm 2800
EOF
echo "kit: ok"
