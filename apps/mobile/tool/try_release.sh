#!/usr/bin/env bash
# Sign an unsigned release APK with a throwaway key, install it on the running emulator and
# wait for the sign-in screen. Usage: try_release.sh <unsigned.apk> <folder for the results>
set -euo pipefail

apk="$1" out="$2" id="com.example.aadhi_mobile"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$out"

photograph() { # through a file on the emulator: sent directly, the picture arrived empty
  adb shell screencap -p /sdcard/screen.png
  adb pull /sdcard/screen.png "$out/screen.png" >/dev/null
}
tools="$(find "$ANDROID_HOME/build-tools" -mindepth 1 -maxdepth 1 | sort -V | tail -1)"

keytool -genkeypair -keystore "$work/throwaway.jks" -storepass throwaway -alias throwaway \
  -keyalg RSA -keysize 2048 -validity 1 -dname CN=throwaway
"$tools/zipalign" -p -f 4 "$apk" "$work/app.apk"
"$tools/apksigner" sign --ks "$work/throwaway.jks" --ks-pass pass:throwaway "$work/app.apk"

adb install "$work/app.apk"
adb shell am start -W -n "$id/.MainActivity"
for _ in $(seq 1 30); do
  adb shell uiautomator dump /sdcard/screen.xml >/dev/null 2>&1 || true
  adb pull /sdcard/screen.xml "$out/screen.xml" >/dev/null 2>&1 || true
  if grep -q "Sign in" "$out/screen.xml" 2>/dev/null; then
    sleep 2 # let the logo finish drawing
    photograph
    test -s "$out/screen.png"
    echo "The release build shows the sign-in screen."
    exit 0
  fi
  sleep 2
done
photograph
adb logcat -d >"$out/log.txt"
echo "The sign-in screen did not appear." >&2
exit 1
