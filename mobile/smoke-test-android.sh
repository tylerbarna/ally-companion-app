#!/usr/bin/env bash
# Install the built APK on a throwaway emulator, open it, and fail if it crashes. Runs on a GitHub Linux machine.
set -euo pipefail
apk="$1"
package="io.allycompanion.mobile"
image="system-images;android-34;default;x86_64"
sdk="$ANDROID_HOME/cmdline-tools/latest/bin"
# Without this, avdmanager and the emulator can look for the virtual phone in different folders.
export ANDROID_AVD_HOME="$HOME/.android/avd"
mkdir -p "$ANDROID_AVD_HOME"

yes | "$sdk/sdkmanager" --install "$image" "emulator" "platform-tools" >/dev/null || true
echo no | "$sdk/avdmanager" create avd --force --name smoke --package "$image" --device pixel_6 >/dev/null
# The default virtual phone wants more than 7 GB of disk. One small app needs far less.
sed -i '/^disk.dataPartition.size/d' "$ANDROID_AVD_HOME/smoke.avd/config.ini"
echo "disk.dataPartition.size=3G" >>"$ANDROID_AVD_HOME/smoke.avd/config.ini"
"$ANDROID_HOME/emulator/emulator" -avd smoke -no-window -no-audio -no-boot-anim -no-snapshot -gpu swiftshader_indirect >emulator.log 2>&1 &
emulator_pid=$!
trap '"$ANDROID_HOME/platform-tools/adb" emu kill >/dev/null 2>&1 || true' EXIT
adb="$ANDROID_HOME/platform-tools/adb"

booted=""
for _ in $(seq 1 100); do
  kill -0 "$emulator_pid" 2>/dev/null || break
  booted="$("$adb" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)"
  [ "$booted" = 1 ] && break
  sleep 3
done
if [ "$booted" != 1 ]; then
  echo "The virtual phone did not start. Its log ends with:"
  tail -40 emulator.log
  exit 1
fi
"$adb" install -r "$apk"
"$adb" logcat -G 16M  # room for all starts
"$adb" logcat -c
# A crash while a page is first drawn does not happen every time, so open the app often, each time as a new user.
running=yes
for start in 1 2 3 4 5 6 7 8; do
  "$adb" shell pm clear "$package" >/dev/null
  "$adb" shell am start -W -n "$package/.MainActivity"
  if [ "$start" = 1 ]; then sleep 25; else sleep 8; fi
  "$adb" shell pidof "$package" >/dev/null || { running=""; echo "Not running after start $start."; break; }
done
"$adb" exec-out screencap -p >android-smoke.png
"$adb" logcat -d >android-smoke.log
if [ -z "$running" ] || grep -E "FATAL EXCEPTION|ReactNativeJS.*(Error|Unhandled)" android-smoke.log; then
  echo "The app crashed or reported an error on start."
  grep -E "AndroidRuntime|ReactNativeJS" android-smoke.log | tail -40 || true
  exit 1
fi
echo "The app opened and kept running."
