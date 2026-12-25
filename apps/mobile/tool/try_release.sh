#!/usr/bin/env bash
# Sign an unsigned release APK with a throwaway key, install it on the running emulator, wait for
# the sign-in screen and see that the app reaches its server. It reads the words on the screen, because a release build refuses
# screenshots (MainActivity). Usage: try_release.sh <unsigned.apk> <folder for the results>
set -euo pipefail

apk="$1" out="$2" id="com.example.aadhi_mobile"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$out"
tools="$(find "$ANDROID_HOME/build-tools" -mindepth 1 -maxdepth 1 | sort -V | tail -1)"

keytool -genkeypair -keystore "$work/throwaway.jks" -storepass throwaway -alias throwaway \
  -keyalg RSA -keysize 2048 -validity 1 -dname CN=throwaway
"$tools/zipalign" -p -f 4 "$apk" "$work/app.apk"
"$tools/apksigner" sign --ks "$work/throwaway.jks" --ks-pass pass:throwaway "$work/app.apk"

# Writes what is on the screen to screen.xml.
look() {
  adb shell uiautomator dump /sdcard/screen.xml >/dev/null 2>&1 || true
  adb pull /sdcard/screen.xml "$out/screen.xml" >/dev/null 2>&1 || true
}

wait_for() {
  for _ in $(seq 1 30); do
    look
    if grep -qF "$1" "$out/screen.xml" 2>/dev/null; then return 0; fi
    sleep 2
  done
  adb logcat -d >"$out/log.txt"
  network >"$out/network.txt"
  echo "\"$1\" did not appear. On the screen:" >&2
  grep -oE '(text|content-desc)="[^"]+"' "$out/screen.xml" >&2 || true
  echo "The emulator's network:" >&2
  cut -c1-400 "$out/network.txt" >&2
  exit 1
}

# The emulator's networks. One that Android has tried and found working says VALIDATED.
network() { adb shell dumpsys connectivity 2>/dev/null | grep -F "NetworkAgentInfo{" || true; }

# An emulator can finish starting before its network works. When this gives up, the sign-in is
# still tried, and its result decides.
wait_for_network() {
  for _ in $(seq 1 30); do
    if network | grep -F "&VALIDATED" >/dev/null; then
      echo "The emulator's network works."
      return 0
    fi
    sleep 2
  done
  echo "Android has not found the emulator's network working after a minute." >&2
}

# Types into the first (1) or second (2) field on the screen.
type_into() {
  look
  local middle
  middle="$(python3 - "$out/screen.xml" "$1" <<'PY'
import re
import sys
from xml.etree import ElementTree

fields = [n for n in ElementTree.parse(sys.argv[1]).iter("node") if n.get("class") == "android.widget.EditText"]
left, top, right, bottom = map(int, re.findall(r"\d+", fields[int(sys.argv[2]) - 1].get("bounds")))
print((left + right) // 2, (top + bottom) // 2)
PY
)"
  # shellcheck disable=SC2086
  adb shell input tap $middle
  sleep 1
  adb shell input text "$2"
}

adb install "$work/app.apk"
adb shell am start -W -n "$id/.MainActivity"
wait_for "Sign in"
echo "The release build shows the sign-in screen."

# Nobody has this address, so the server must refuse. Its answer shows that the app reaches the
# real server, over HTTPS, and reads what it says.
wait_for_network
type_into 1 "start-check@example.com"
type_into 2 "nobody-has-this-password"
adb shell input keyevent KEYCODE_ENTER
wait_for "Email or password is not correct."
echo "The release build reached its server, which refused an unknown person."
