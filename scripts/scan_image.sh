#!/usr/bin/env bash
set -euo pipefail

image=${1:?usage: scan_image.sh <folder from podman save, or file from docker save> [<file for the list of its contents>]}
contents=${2:-}

version=0.77.0
case "$(uname -sm)" in
"Linux x86_64")
	name=Linux-64bit
	sha256=c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6
	;;
"Linux aarch64")
	name=Linux-ARM64
	sha256=fd74c0251b136a68532f1cdbe38c3a52c2da1b4f11b0b81f643babfbc36ca595
	;;
"Darwin arm64")
	name=macOS-ARM64
	sha256=83a0ed9b360e31c07b9bdfed3dadea01136f83fbe3b7f6f57112b2aa033783c5
	;;
"Darwin x86_64")
	name=macOS-64bit
	sha256=80418b41b3371b2013a28d438f6051e0d430ba6619a71efb4bcb423b367fdfd7
	;;
*)
	echo "scan_image: Trivy has no checksum here for $(uname -sm)" >&2
	exit 1
	;;
esac

tools=${XDG_CACHE_HOME:-$HOME/.cache}/sql-agent
trivy=$tools/trivy-$version-$sha256
if [ ! -x "$trivy" ]; then
	mkdir -p "$tools"
	work=$(mktemp -d "$tools/download.XXXXXX")
	trap 'rm -rf "$work"' EXIT
	file=trivy_${version}_$name.tar.gz
	curl -fsSL --retry 3 --output "$work/$file" "https://github.com/aquasecurity/trivy/releases/download/v$version/$file"
	(cd "$work" && echo "$sha256  $file" | shasum -a 256 --check --quiet)
	tar -xzf "$work/$file" -C "$work" trivy
	mv "$work/trivy" "$trivy"
fi

status=0
"$trivy" image --quiet --input "$image" --scanners vuln --severity HIGH,CRITICAL \
	--ignore-unfixed --exit-code 1 || status=1
"$trivy" image --quiet --input "$image" --scanners secret --exit-code 1 || status=1
[ "$status" = 0 ] || exit 1
if [ -n "$contents" ]; then
	"$trivy" image --quiet --input "$image" --format spdx-json --output "$contents"
fi
