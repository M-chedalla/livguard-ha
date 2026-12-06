#!/usr/bin/env bash
# Installs or updates the LivGuard Lithium Battery integration for Home Assistant.
#
#   wget -qO- https://raw.githubusercontent.com/M-chedalla/livguard-ha/main/install.sh | bash
#
# Run it on the Home Assistant machine. It finds the config folder on its own;
# to choose one, pass it:  ... | bash -s -- /path/to/config
# To install a particular version:  ... | bash -s -- /path/to/config v0.4.1
set -euo pipefail

REPO="M-chedalla/livguard-ha"
DOMAIN="livguard"

say() { printf '%s\n' "$*"; }
die() { printf 'Error: %s\n' "$*" >&2; exit 1; }

fetch() {  # fetch URL [OUTPUT]
    if command -v curl >/dev/null 2>&1; then
        if [ -n "${2:-}" ]; then curl -fsSL "$1" -o "$2"; else curl -fsSL "$1"; fi
    elif command -v wget >/dev/null 2>&1; then
        if [ -n "${2:-}" ]; then wget -qO "$2" "$1"; else wget -qO- "$1"; fi
    else
        die "needs curl or wget"
    fi
}

find_config() {
    for dir in "${1:-}" /config /homeassistant "${HOME:-/root}/.homeassistant" "$PWD"; do
        [ -n "$dir" ] && [ -f "$dir/configuration.yaml" ] && { printf '%s\n' "$dir"; return; }
    done
    return 1
}

CONFIG="$(find_config "${1:-}")" || die "couldn't find Home Assistant's config folder (the one with configuration.yaml). Pass it as an argument: ... | bash -s -- /path/to/config"
command -v tar >/dev/null 2>&1 || die "needs tar"

TAG="${2:-}"
if [ -z "$TAG" ]; then
    TAG="$(fetch "https://api.github.com/repos/$REPO/releases/latest" \
        | sed -n 's/.*"tag_name": *"\([^"]*\)".*/\1/p' | head -n 1)"
    [ -n "$TAG" ] || die "couldn't look up the latest release on GitHub"
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

say "Downloading $REPO $TAG ..."
fetch "https://github.com/$REPO/archive/refs/tags/$TAG.tar.gz" "$TMP/src.tar.gz" \
    || die "couldn't download $TAG"
tar -xzf "$TMP/src.tar.gz" -C "$TMP"
SRC="$(find "$TMP" -mindepth 3 -maxdepth 3 -type d -path "*/custom_components/$DOMAIN" | head -n 1)"
[ -n "$SRC" ] && [ -f "$SRC/manifest.json" ] || die "the download doesn't contain custom_components/$DOMAIN"

DEST="$CONFIG/custom_components/$DOMAIN"
mkdir -p "$CONFIG/custom_components"
if [ -d "$DEST" ]; then
    say "Replacing the existing $DEST"
    rm -rf "$DEST"
fi
cp -R "$SRC" "$DEST"

say "Installed LivGuard Lithium Battery $TAG into $DEST"
say "Now restart Home Assistant (Settings -> System -> Restart)."
