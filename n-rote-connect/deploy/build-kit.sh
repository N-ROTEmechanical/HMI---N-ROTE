#!/bin/sh
# Builds one file for the test with a PLC: sudo bash nrote-reterminal-test-*.run
# It holds the packages for 64-bit and 32-bit Raspberry Pi OS.
#   deploy/build-kit.sh [arch...]
set -eu
cd "$(dirname "$0")/.."
[ $# -gt 0 ] || set -- arm64 arm
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/kit"
for a in "$@"; do
	f=$(deploy/build-release.sh "$a" | tail -1)
	mkdir "$tmp/kit/$a"
	tar -C "$tmp/kit/$a" --strip-components=1 -xzf "$f"
	version=$(cat "$tmp/kit/$a/VERSION")
done
tar -C "$tmp/kit" --owner=0 --group=0 -czf "$tmp/kit.tar.gz" .
out=dist/nrote-reterminal-test-$version.run
sed "s/@SHA256@/$(sha256sum "$tmp/kit.tar.gz" | cut -d' ' -f1)/" deploy/kit-header.sh > "$tmp/out"
cat "$tmp/kit.tar.gz" >> "$tmp/out"
mv "$tmp/out" "$out"
chmod 755 "$out"
echo "$out"
