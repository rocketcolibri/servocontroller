#!/usr/bin/env bash
set -euo pipefail

SDK="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-$HOME/Android/Sdk}}"
ADB="$SDK/platform-tools/adb"
SERIAL="${1:-emulator-5554}"
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

command -v micropython >/dev/null || {
    echo "Install the Unix port first: sudo apt-get install micropython" >&2
    exit 1
}
if [[ "$SERIAL" != emulator-* ]]; then
    echo "Select an emulator, not a physical device: bash $0 emulator-5554" >&2
    exit 1
fi
"$ADB" -s "$SERIAL" get-state
if [[ "$("$ADB" -s "$SERIAL" shell getprop sys.boot_completed | tr -d '\r')" != 1 ]]; then
    echo "Wait for the emulator to finish booting, then run this script again." >&2
    exit 1
fi
PACKAGES="$("$ADB" -s "$SERIAL" shell pm list packages ch.hsr.rocketcolibri | tr -d '\r')"
if ! grep -qx 'package:ch.hsr.rocketcolibri' <<< "$PACKAGES"; then
    echo "RocketColibri is not installed on $SERIAL. Install the debug APK first:" >&2
    printf '  %q -s %q install -r %q\n' "$ADB" "$SERIAL" \
        "$HERE/../../rocketcolibri/app/build/outputs/apk/debug/app-debug.apk" >&2
    echo "Build it first if missing; see README.md, Linux / Android emulator simulation." >&2
    exit 1
fi
EMULATOR_IP="$("$ADB" -s "$SERIAL" shell ip -o -4 addr show scope global |
    awk 'NR == 1 {split($4, address, "/"); print address[1]}' | tr -d '\r')"
if [[ -z "$EMULATOR_IP" ]]; then
    echo "No emulator IPv4 address found; enable its network first." >&2
    exit 1
fi
API_LEVEL="$("$ADB" -s "$SERIAL" shell getprop ro.build.version.sdk | tr -d '\r')"
if (( API_LEVEL >= 37 )); then
    "$ADB" -s "$SERIAL" shell pm grant ch.hsr.rocketcolibri android.permission.ACCESS_LOCAL_NETWORK
fi

# Fail explicitly rather than replace another session's port forwarding.
REDIRECT="$("$ADB" -s "$SERIAL" emu redir add udp:30002:30001)"
printf '%s\n' "$REDIRECT"
if ! grep -qx 'OK' <<< "${REDIRECT//$'\r'/}"; then
    echo "Could not add UDP redirection. Inspect: $ADB -s $SERIAL emu redir list" >&2
    exit 1
fi
cleanup() {
    "$ADB" -s "$SERIAL" emu redir del udp:30002
}
trap cleanup EXIT

echo "In RocketColibri Wifi: receiver 10.0.2.2, port 30001, Autoconnect OFF."
echo "Enable Wi-Fi in the app, wait for observe mode, then enable operate mode."
cd "$HERE"
micropython simulate.py "$EMULATOR_IP"
