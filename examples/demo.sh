#!/usr/bin/env bash
# Hardware-free tour: three simulated cartridges, configuration drift, one firmware update.
set -euo pipefail

work="$(mktemp -d)"
export U2PCTL_CONFIG="$work/config.toml" U2PCTL_STATE_DIR="$work/state" U2PCTL_CACHE_DIR="$work/cache"

u2pctl simulate --fleet demo --write-config "$U2PCTL_CONFIG" >"$work/ready.json" &
simulator=$!
trap 'kill "$simulator" 2>/dev/null; rm -rf "$work"' EXIT
until [ -s "$work/ready.json" ]; do sleep 0.1; done
U2PCTL_RELEASES_URL="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["releases_url"])' "$work/ready.json")"
export U2PCTL_RELEASES_URL

run() { printf '\n$ u2pctl %s\n' "$*"; u2pctl "$@"; }

run discover
run --all inventory
run --device workshop config export "$work/standard.json"
run --all config diff "$work/standard.json"
run --all config apply "$work/standard.json" --dry-run
run --all config apply "$work/standard.json" --save --yes
run --all firmware check
run --device breadbin firmware upgrade --version 3.16 --backup-dir "$work/backups"
run --device breadbin simctl complete-update /Usb0/firmware/update_v3.16.u2p
run --device breadbin firmware verify --version 3.16
run --all firmware status
