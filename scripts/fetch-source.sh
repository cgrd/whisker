#!/bin/bash
# SPDX-License-Identifier: MIT
# Downloads a source tarball, checks its SHA-256 and unpacks it into the current directory.
# Extra URLs are mirrors of the same file, tried in order when a download fails or doesn't match.
#
#   fetch-source.sh https://zlib.net/fossils/zlib-1.4.tar.gz <sha256> [mirror-url...]
set -euo pipefail

usage="usage: fetch-source.sh <https-url> <sha256> [mirror-url...]"
url="${1:?$usage}"
sha256="${2:?$usage}"
shift 2
file="$(basename "$url")"

for source in "$url" "$@"; do
    if curl -fsSL --proto '=https' --proto-redir '=https' --retry 2 -o "$file" "$source"; then
        if echo "$sha256  $file" | sha256sum -c --quiet -; then
            tar -xf "$file"
            rm -f "$file"
            exit 0
        fi
        # zlib.net has served something else with a 200; never unpack it, but a mirror may be fine
        echo "checksum mismatch for $source" >&2
    else
        echo "download failed: $source" >&2
    fi
    rm -f "$file"
done
exit 1
