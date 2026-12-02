#!/usr/bin/env bash
# Kindle for Linux setup, run by the Flatpak (its setup window, or `flatpak run
# io.github.andrew_behery.KindleForLinux --setup`): sets up the real Kindle Android app, tuned to
# open fast and stay small. Android runs in Google's Android emulator (KVM). No Google account, no
# Play Store. The Kindle app (Google Play's build) is downloaded and checked against Amazon's
# signing certificate before it's installed. Kindle's window is scrcpy, showing a virtual Android
# screen that resizes with the window.
#
#   install.sh                 set up (safe to rerun: finished steps are skipped)
#   install.sh --apk FILE      install Kindle from this APK instead of downloading it (still checked)
#   install.sh --check         only run the compatibility checks; change nothing
#   install.sh --no-launch     don't open Kindle at the end (the Flatpak's setup window)
#
# Everything lives in the Flatpak's own folders: nothing on the host changes, and no password is
# needed.
set -euo pipefail

here=$(dirname "$(readlink -f "$0")")
# shellcheck source=lib.sh
source "$here/lib.sh"

# The certificate Amazon signs the Kindle app with (SHA-256). Android refuses an APK whose
# signatures don't verify against the certificate inside it, so matching this proves who made it.
AMAZON_KINDLE_CERT=2f19adeb284eb36f7f07786152b9a1d14b21653203ad0b04ebbf9c73ab6d7625
KINDLE_APK_PAGE=https://www.apkmirror.com/apk/amazon-mobile-llc/amazon-kindle/

# Google's Android emulator and its Android 15 "Google APIs" image (the Google-free images have no
# ARM translation, and Kindle is ARM-only), pinned and SHA-256 checked. Google's terms apply:
# https://developer.android.com/studio/terms
EMU_VERSION=37.3.10
EMU_ZIP=emulator-linux_x64-16970787.zip
EMU_URL=https://dl.google.com/android/repository/$EMU_ZIP
EMU_SHA256=a4405349d8a9c52136ab7861e5331dc40e85574bd91cb8889a298a2ff4c52e26
EMU_IMAGE_DIR=system-images/android-35/google_apis/x86_64
EMU_IMAGE_VERSION=android-35-google_apis-r09
EMU_IMAGE_ZIP=google_apis-x86_64-35_r09.zip
EMU_IMAGE_URL=https://dl.google.com/android/repository/sys-img/google_apis/x86_64-35_r09.zip
EMU_IMAGE_SHA256=c67b9ba0ff5bc0eb6d046871bfa228af14d4d47b02f0cdae94f048e511b7566e
CACHE_DIR=${XDG_CACHE_HOME:-$HOME/.cache}/kindle-for-linux

apk_arg=""
check_only=0
no_launch=0
while (($#)); do
  case $1 in
    --check) check_only=1 ;;
    --no-launch) no_launch=1 ;;
    --apk)
      apk_arg=$(readlink -f "${2:?--apk needs a file}")
      shift
      ;;
    *) die "unknown option: $1" ;;
  esac
  shift
done

# The Kindle APK. Amazon publishes the app only through Google Play; APKMirror mirrors those
# builds, and getkindle.py downloads the newest. (Other stores carry its Fire tablet build, which
# ordinary Android refuses to install.) --apk FILE replaces the download; if the download fails,
# a suitable APK in the Downloads folder will do. apkcert.py --kindle checks Amazon's certificate
# and that it's the Play build with arm64 code.
kindle_apk_ok() { python3 "$here/apkcert.py" "$1" --kindle "$AMAZON_KINDLE_CERT" 2>/dev/null; }
find_kindle_apk() {
  local dir f
  dir=$(xdg-user-dir DOWNLOAD 2>/dev/null || true)
  [[ -d $dir ]] || dir=$HOME/Downloads
  [[ -d $dir ]] || return 1
  while IFS= read -r f; do
    if kindle_apk_ok "$f"; then
      echo "$f"
      return 0
    fi
  done < <(find "$dir" -maxdepth 2 -type f -iname '*.apk' -printf '%T@ %p\n' 2>/dev/null | sort -rn | head -n 30 | cut -d' ' -f2-)
  return 1
}
explain_kindle_apk() {
  cat >&2 <<EOF

    The Kindle app couldn't be downloaded automatically. To get it yourself:
    1. Open $KINDLE_APK_PAGE
    2. Pick the newest 8.x version (not 14.x: that's the Fire tablet build), then the
       variant for "arm64-v8a", and download the APK into your Downloads folder.
    3. Click "Choose Kindle APK…" (or rerun setup). The APK is checked against Amazon's signing certificate first.
EOF
}

# --- Preflight ---------------------------------------------------------------------------------

[[ -z $apk_arg || -f $apk_arg ]] || die "No such file: $apk_arg"

arch=$(uname -m)
[[ $arch == x86_64 ]] || die "Google's Android emulator needs an x86_64 computer; this one is $arch."

mode=$(display_mode)
[[ $mode != none ]] || die "Run this inside your desktop session, not over SSH or a text console."

mkdir -p "$STATE_DIR"
if ((!check_only)) && command -v flock >/dev/null; then
  exec 9>"$STATE_DIR/install.lock"
  flock -n 9 || die "Setup is already running in another window. Finish or close it first."
fi
LOG=$STATE_DIR/install.log
exec > >(exec 9>&-; tee -a "$LOG") 2>&1
printf '\n===== install.sh, %s =====\n' "$(date -Is)"

# KVM runs Android at near-native speed, and the emulator needs it.
if [[ ! -e /dev/kvm ]]; then
  if in_vm; then
    die "This virtual machine has no /dev/kvm. Enable nested virtualization (Intel VT-x / AMD-V)
  in the VM's settings so the Android emulator can run, then run this again."
  fi
  die "The Android emulator needs hardware virtualization (KVM), and /dev/kvm is missing.
  Turn on virtualization (Intel VT-x or AMD-V/SVM) in your BIOS/UEFI firmware settings, then run this again."
fi
# Most distros let everyone use KVM; others need the kvm group, which only the host can grant.
if [[ ! -r /dev/kvm || ! -w /dev/kvm ]]; then
  die "Your user account doesn't have permission to use /dev/kvm yet.
  Run this once in a terminal on your computer, then open Kindle again:
    sudo usermod -aG kvm \"$USER\" && sudo setfacl -m \"u:$USER:rw\" /dev/kvm
  (If setfacl isn't installed, log out and back in after usermod instead.)"
fi

mem_gb=$(awk '/MemTotal/ { printf "%d", $2 / 1048576 + 0.5 }' /proc/meminfo)
((mem_gb >= 6)) || warn "This computer has ${mem_gb} GB of RAM. The emulator holds about 2 GB while Android runs."
mkdir -p "$DATA_HOME"
free_gb=$(df -P "$DATA_HOME" | awk 'NR == 2 { printf "%d", $4 / 1048576 }')
if [[ ! -d $EMU_SDK/emulator ]]; then
  ((free_gb >= 9)) || die "The emulator needs at least 9 GB free in $DATA_HOME; there's ${free_gb} GB."
  ((free_gb >= 11)) || warn "Disk space in $DATA_HOME is tight (${free_gb} GB free)."
fi
for tool in curl unzip python3; do
  command -v "$tool" >/dev/null || die "$tool is missing from the Flatpak runtime; please report this."
done

say "Kindle for Linux"
note "Desktop: $mode"
if [[ $(emu_gpu) == host ]]; then drawing="the GPU"; else drawing="the CPU (SwiftShader)"; fi
note "Android: Google's Android emulator, drawing with $drawing"
note "Log: $LOG"
if [[ -n $apk_arg ]]; then
  note "Kindle app: $apk_arg"
else
  note "Kindle app: Google Play's build, from APKMirror (checked) if it isn't installed yet"
fi
if ((check_only)); then
  note "(--check: stopping before any change)"
  exit 0
fi

# Download to a file unless it's already there, and check its SHA-256 either way. Says what it's
# downloading first, and when it's checking: the setup window shows each line as what's
# happening now (and curl's percentages as its progress bar).
fetch_verified() { # url sha256 file what
  local url=$1 sum=$2 file=$3 what=$4
  if [[ -f $file ]] && echo "$sum  $file" | sha256sum -c --quiet - 2>/dev/null; then return 0; fi
  note "Downloading $what…"
  curl -fL --retry 3 --progress-bar "$url" -o "$file.part"
  note "Checking the download…"
  echo "$sum  $file.part" | sha256sum -c --quiet - || die "$(basename "$file") didn't match its checksum. Try again later."
  mv "$file.part" "$file"
}

# unzip, with how far along it is (bytes written of the archive's uncompressed size) as the same
# kind of percentage line curl draws: unpacking Android takes as long as a fast download, and
# without it the setup window would sit at the download's 100%.
unzip_progress() { # zip dir what
  local zip=$1 dir=$2 what=$3 total base now pid rc=0
  note "Unpacking $what…"
  total=$(unzip -Zt "$zip" 2>/dev/null | awk '{ print $3 }')
  base=$(du -sb "$dir" 2>/dev/null | cut -f1)
  unzip -q "$zip" -d "$dir" &
  pid=$!
  if [[ $total =~ ^[0-9]+$ && $base =~ ^[0-9]+$ ]] && ((total > 0)); then
    while kill -0 "$pid" 2>/dev/null; do
      now=$(du -sb "$dir" 2>/dev/null | cut -f1)
      [[ $now =~ ^[0-9]+$ ]] &&
        awk -v n="$((now - base))" -v t="$total" 'BEGIN { p = n * 100 / t; if (p > 99.9) p = 99.9; if (p < 0) p = 0; printf "\r%5.1f%%", p }'
      sleep 0.5
    done
  fi
  wait "$pid" || rc=$?
  ((rc != 0)) || printf '\r100.0%%\n'
  return "$rc"
}

# --- Kindle's window (scrcpy) ------------------------------------------------------------------

say "Kindle's window (scrcpy)"
[[ -x $SCRCPY_DIR/scrcpy && -x $SCRCPY_DIR/adb ]] || die "scrcpy is missing from the Flatpak ($SCRCPY_DIR); please report this."
note "$("$SCRCPY_DIR/scrcpy" --version 2>/dev/null | head -n1 | cut -d' ' -f1-2) (bundled in the Flatpak)."

# --- The Android emulator ----------------------------------------------------------------------

say "Google's Android emulator and Android 15 (about 2 GB to download)"
note "From Google, under the Android SDK License: https://developer.android.com/studio/terms"
mkdir -p "$CACHE_DIR" "$EMU_SDK/platforms" "$EMU_SDK/platform-tools"
if [[ $(cat "$EMU_SDK/emulator/kindle-for-linux.version" 2>/dev/null) == "$EMU_VERSION" ]]; then
  note "Emulator $EMU_VERSION is already installed."
else
  fetch_verified "$EMU_URL" "$EMU_SHA256" "$CACHE_DIR/$EMU_ZIP" "the Android emulator (1 of 2, 350 MB)"
  rm -rf "$EMU_SDK/emulator"
  unzip_progress "$CACHE_DIR/$EMU_ZIP" "$EMU_SDK" "the Android emulator" || die "Couldn't unpack the Android emulator."
  echo "$EMU_VERSION" >"$EMU_SDK/emulator/kindle-for-linux.version"
  rm -f "$CACHE_DIR/$EMU_ZIP"
fi
emu_prune
if [[ $(cat "$EMU_SDK/$EMU_IMAGE_DIR/kindle-for-linux.version" 2>/dev/null) == "$EMU_IMAGE_VERSION" ]]; then
  note "Android 15 ($EMU_IMAGE_VERSION) is already installed."
else
  fetch_verified "$EMU_IMAGE_URL" "$EMU_IMAGE_SHA256" "$CACHE_DIR/$EMU_IMAGE_ZIP" "Android 15 (2 of 2, 1.7 GB)"
  rm -rf "${EMU_SDK:?}/${EMU_IMAGE_DIR:?}"
  mkdir -p "$(dirname "$EMU_SDK/$EMU_IMAGE_DIR")"
  unzip_progress "$CACHE_DIR/$EMU_IMAGE_ZIP" "$(dirname "$EMU_SDK/$EMU_IMAGE_DIR")" "Android 15" ||
    die "Couldn't unpack Android 15. Is there about 6 GB free in your home folder?"
  echo "$EMU_IMAGE_VERSION" >"$EMU_SDK/$EMU_IMAGE_DIR/kindle-for-linux.version"
  rm -f "$CACHE_DIR/$EMU_IMAGE_ZIP"
fi
# The emulator calls adb itself: give it ours, so it talks to our adb server, not yours.
ln -sfn "$(adb_bin)" "$EMU_SDK/platform-tools/adb"
mkdir -p "$ADB_HOME/.android"
if [[ ! -f $ADB_HOME/.android/adbkey ]]; then
  kfl_adb keygen "$ADB_HOME/.android/adbkey" >/dev/null 2>&1 || die "Couldn't create an adb key."
  kfl_adb kill-server >/dev/null 2>&1 || true
fi

# The virtual device. 1.5-2 GB is ample once Google's background apps are off (Android then
# uses ~1 GB with Kindle open). No cameras or sensors. Its own screen only appears for
# signing in (Kindle has its own window otherwise): a phone shape with large text, readable
# even in a narrow tile.
cores=$(nproc)
((cores <= 4)) || cores=4
ram_mb=$(avd_ram_mb)
# Earlier versions named the device kindle-for-linux: keep its Android data under the new name.
if [[ -d $EMU_AVD_HOME/kindle-for-linux.avd && ! -e $EMU_AVD_HOME/$EMU_AVD.avd ]]; then
  stop_android
  mv "$EMU_AVD_HOME/kindle-for-linux.avd" "$EMU_AVD_HOME/$EMU_AVD.avd"
  rm -f "$EMU_AVD_HOME/kindle-for-linux.ini"
fi
mkdir -p "$EMU_AVD_HOME/$EMU_AVD.avd"
printf 'avd.ini.encoding=UTF-8\npath=%s\ntarget=android-35\n' "$EMU_AVD_HOME/$EMU_AVD.avd" >"$EMU_AVD_HOME/$EMU_AVD.ini"
cat >"$EMU_AVD_HOME/$EMU_AVD.avd/config.ini" <<EOF
AvdId=$EMU_AVD
avd.ini.displayname=Kindle for Linux
avd.ini.encoding=UTF-8
abi.type=x86_64
hw.cpu.arch=x86_64
hw.cpu.ncore=$cores
hw.ramSize=$ram_mb
disk.dataPartition.size=8G
image.sysdir.1=$EMU_IMAGE_DIR/
tag.id=google_apis
tag.display=Google APIs
target=android-35
PlayStore.enabled=false
hw.gpu.enabled=yes
hw.lcd.width=720
hw.lcd.height=1280
hw.lcd.density=320
hw.keyboard=yes
hw.mainKeys=no
hw.dPad=no
hw.trackBall=no
hw.camera.back=none
hw.camera.front=none
hw.audioInput=no
hw.accelerometer=no
hw.gyroscope=no
hw.gps=no
hw.sensors.proximity=no
hw.sensors.magnetic_field=no
hw.sensors.orientation=no
hw.sensors.temperature=no
hw.sensors.light=no
hw.sensors.pressure=no
hw.sensors.humidity=no
showDeviceFrame=no
fastboot.forceColdBoot=yes
EOF
note "Virtual device ready ($cores cores, $((ram_mb / 1024)).$(((ram_mb % 1024) * 10 / 1024)) GB)."

# --- Android settings --------------------------------------------------------------------------

say "Starting Android (the first start takes a minute or two)"
start_android 300 || die "Android didn't start. Details: $STATE_DIR/"

say "Tuning Android for reading"
if ! serial=$(android_connect 25); then
  note "Android didn't answer adb; restarting it once"
  stop_android
  start_android 180 || die "Android didn't restart. Details: $STATE_DIR/"
  serial=$(android_connect 60) || die "Couldn't connect to Android with adb. Details: $LOG"
fi
adb_shell() { kfl_adb -s "$serial" shell "$@"; }

ensure_emulator_trimmed "$serial"
# These live in Android's data, so they survive restarts and image switches: set them once.
# No window animations (pages and menus appear at once), and no
# screen sleep, which would blank the page you're reading (Android is paused whenever Kindle's
# window is closed, so this costs nothing).
tuned_key=android_tuned_emulator # (one Android per install; the key name predates that)
if [[ $(state_get "$tuned_key") != 2 ]]; then
  # shellcheck disable=SC2016
  adb_shell '
    for key in window_animation_scale transition_animation_scale animator_duration_scale; do
      settings put global "$key" 0
    done
    settings put system screen_off_timeout 2147483647
  ' || warn "Couldn't apply all Android display settings."
  state_set "$tuned_key" 2
fi
# Light or dark like the desktop (the launcher keeps them matched from then on).
state_set night_emulator ""
match_color_scheme "$serial"
note "Paused while Kindle is closed, no animations, no screen sleep, $(desktop_color_scheme || true) like your desktop."

# --- Kindle ------------------------------------------------------------------------------------

# Kindle's own icon, for the menu entry and the window: the sharpest bitmap in the APK, as PNG
# (works everywhere) when something can convert its WebP, else as it is.
save_kindle_icon() {
  local icon conv
  mkdir -p "$APP_DIR"
  icon=$(python3 "$here/apkicon.py" "$1" "$APP_DIR/kindle" 2>/dev/null) || return 0
  [[ $icon == *.webp ]] || return 0
  for conv in "magick $icon $APP_DIR/kindle.png" "convert $icon $APP_DIR/kindle.png" \
    "dwebp -quiet $icon -o $APP_DIR/kindle.png" "ffmpeg -loglevel error -y -i $icon $APP_DIR/kindle.png"; do
    if command -v "${conv%% *}" >/dev/null && $conv 2>/dev/null && [[ -s $APP_DIR/kindle.png ]]; then
      rm -f "$icon"
      return 0
    fi
  done
}

# Checks an APK is Amazon's Play build of Kindle: 0 = yes, else explains why not and exits.
check_kindle_apk() {
  local rc=0
  python3 "$here/apkcert.py" "$1" --kindle "$AMAZON_KINDLE_CERT" || rc=$?
  case $rc in
    0) note "Signed with Amazon's Kindle certificate; the Google Play build." ;;
    3 | 4) die "$(basename "$1") is the wrong build of Kindle (see above)." ;;
    *) die "$(basename "$1") is NOT signed by Amazon's Kindle certificate. Not installing it." ;;
  esac
}

had_kindle=""
[[ $(adb_shell pm path "$KINDLE_PKG" 2>/dev/null) != package:* ]] || had_kindle=1
if [[ -n $had_kindle && -z $apk_arg ]]; then
  note "Kindle is already installed."
else
  apk=$apk_arg downloaded=""
  if [[ -n $apk ]]; then
    say "Checking $(basename "$apk") is genuinely Amazon's Kindle"
    check_kindle_apk "$apk"
  else
    say "Downloading the Kindle app (Google Play's build, from APKMirror)"
    mkdir -p "$CACHE_DIR"
    apk=$CACHE_DIR/kindle.apk
    if version=$(python3 "$here/getkindle.py" "$apk"); then
      note "Kindle $version"
      check_kindle_apk "$apk"
      downloaded=1
    elif apk=$(find_kindle_apk); then
      note "Couldn't download it, but found one in your Downloads: $(basename "$apk")"
      note "Signed with Amazon's Kindle certificate; the Google Play build."
    else
      explain_kindle_apk
      die "Couldn't download the Kindle app. Everything else is set up, so the rerun is quick."
    fi
  fi
  say "Installing Kindle (Android prepares the app under ARM translation, which takes a minute)"
  # -r keeps an installed Kindle's data (your sign-in and books) when replacing it.
  out=$(timeout 600 env HOME="$ADB_HOME" "$(adb_bin)" -s "$serial" install -r "$apk" 2>&1 9>&-) || true
  if [[ $out != *Success* ]]; then
    last=${out##*$'\n'}
    die "Kindle didn't install${last:+: $last} (see $LOG)"
  fi
  note "Installed."
  [[ -n $had_kindle ]] || fresh_kindle=1 # a new Kindle starts signed out
  rm -f "$APP_DIR"/kindle.png "$APP_DIR"/kindle.webp # a new Kindle may bring a new icon
  save_kindle_icon "$apk"
  [[ -z $downloaded ]] || rm -f "$apk"
fi
if [[ ! -f $APP_DIR/kindle.png && ! -f $APP_DIR/kindle.webp ]]; then
  # Kindle was already installed: take the icon from Android's copy of the app.
  installed=$(adb_shell pm path "$KINDLE_PKG" 2>/dev/null | tr -d '\r' | sed -n 's/^package://p' | head -n1)
  if [[ -n $installed ]] && kfl_adb -s "$serial" pull "$installed" "$CACHE_DIR/installed.apk" >/dev/null 2>&1; then
    save_kindle_icon "$CACHE_DIR/installed.apk"
    rm -f "$CACHE_DIR/installed.apk"
  fi
fi

# Kindle's phone layout (used when the window is under 600 px tall, or narrow) locks itself to
# portrait, which leaves a wide window letterboxed: Kindle in a strip down the middle. Android's
# compatibility overrides make it follow the window instead: whatever orientation Kindle asks
# for becomes "the screen's own". Settle orientation overrides and runtime permissions in one
# adb session so prompts never appear unseen on Android's hidden screen.
adb_shell "
  for change in OVERRIDE_ANY_ORIENTATION OVERRIDE_UNDEFINED_ORIENTATION_TO_NOSENSOR; do
    am compat enable \"\$change\" '$KINDLE_PKG' >/dev/null || exit 1
  done
  pm grant '$KINDLE_PKG' android.permission.POST_NOTIFICATIONS >/dev/null 2>&1 || true
  for perm in BLUETOOTH_CONNECT BLUETOOTH_SCAN BLUETOOTH_ADVERTISE READ_PHONE_STATE READ_EXTERNAL_STORAGE; do
    pm revoke '$KINDLE_PKG' \"android.permission.\$perm\" >/dev/null 2>&1 || true
    pm set-permission-flags '$KINDLE_PKG' \"android.permission.\$perm\" user-set user-fixed >/dev/null 2>&1 || true
  done
  sync
" || warn "Couldn't set orientation overrides: Kindle may show black bars in wide windows."

# --- Done --------------------------------------------------------------------------------------

mkdir -p "$APP_DIR"
cmd_name="flatpak run ${FLATPAK_ID:-io.github.andrew_behery.KindleForLinux}"
state_set packaged flatpak
state_set command "$cmd_name"
say "Done"
note "Open Kindle from your app menu or with: $cmd_name"
if ((no_launch)); then
  if [[ -z ${KFL_KEEP_ANDROID_RUNNING:-} ]]; then
    stop_android
    kfl_adb kill-server >/dev/null 2>&1 || true
  fi
  exit 0
fi
if [[ -n ${fresh_kindle:-} ]]; then
  say "Last step: sign in to Amazon"
  note "Kindle opens in a moment at Amazon's sign-in page. Once you're signed in, it reopens"
  note "with your library."
  exec "$here/kindle" --sign-in
else
  exec "$here/kindle"
fi
