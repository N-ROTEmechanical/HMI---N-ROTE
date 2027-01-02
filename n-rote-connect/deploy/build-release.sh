#!/bin/sh
# Builds the installation package: deploy/build-release.sh [amd64|arm64|arm]
set -eu
cd "$(dirname "$0")/.."
arch=${1:-arm64}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
for c in nrote-profinet nrote-web nrote-plcsim nrote-scan; do
	CGO_ENABLED=0 GOOS=linux GOARCH=$arch go build -trimpath -ldflags='-s -w' -o "$tmp/pkg/$c" "./cmd/$c"
done
version=$(go run ./cmd/nrote-profinet -version | cut -d' ' -f2)
name=nrote-connect-$version-$arch
mv "$tmp/pkg" "$tmp/$name"
echo "$version" > "$tmp/$name/VERSION"
mkdir -p "$tmp/$name/licenses" "$tmp/$name/sdk"
cp deploy/install.sh deploy/nrote-profinet.service deploy/nrote-web.service config/profinet.json "$tmp/$name/"
cp -r gsdml plc docs "$tmp/$name/"
cp -r sdk/python "$tmp/$name/sdk/"
find "$tmp/$name" -name __pycache__ -prune -exec rm -rf {} +
cp vendor/github.com/otfabric/go-profinet/LICENSE "$tmp/$name/licenses/go-profinet-MIT.txt"
cp "$(go env GOROOT)/LICENSE" "$tmp/$name/licenses/go-BSD-3-Clause.txt"
(cd "$tmp/$name" && find . -type f ! -name SHA256SUMS | sort | xargs sha256sum > SHA256SUMS)
mkdir -p dist
tar -C "$tmp" --owner=0 --group=0 -czf "dist/$name.tar.gz" "$name"
echo "dist/$name.tar.gz"
