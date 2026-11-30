#!/usr/bin/env bash
# Offline unit and CLI tests for Kindle for Linux helpers.
# Runs with an isolated HOME/XDG state so it never touches the host user's setup.
set -euo pipefail

ROOT=$(dirname "$(dirname "$(readlink -f "$0")")")
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

export HOME=$TMP/home
export XDG_DATA_HOME=$TMP/data
export XDG_STATE_HOME=$TMP/state
export XDG_CACHE_HOME=$TMP/cache
mkdir -p "$HOME" "$XDG_DATA_HOME" "$XDG_STATE_HOME" "$XDG_CACHE_HOME"

PASS=0
FAIL=0

assert_eq() {
  local name=$1 want=$2 got=$3
  if [[ $got == "$want" ]]; then
    printf '  ok   %s\n' "$name"
    PASS=$((PASS + 1))
  else
    printf '  FAIL %s\n    want: %q\n    got:  %q\n' "$name" "$want" "$got" >&2
    FAIL=$((FAIL + 1))
  fi
}

assert_contains() {
  local name=$1 needle=$2 hay=$3
  if [[ $hay == *"$needle"* ]]; then
    printf '  ok   %s\n' "$name"
    PASS=$((PASS + 1))
  else
    printf '  FAIL %s (missing %q)\n' "$name" "$needle" >&2
    FAIL=$((FAIL + 1))
  fi
}

assert_not_contains() {
  local name=$1 needle=$2 hay=$3
  if [[ $hay != *"$needle"* ]]; then
    printf '  ok   %s\n' "$name"
    PASS=$((PASS + 1))
  else
    printf '  FAIL %s (unexpectedly contained %q)\n' "$name" "$needle" >&2
    FAIL=$((FAIL + 1))
  fi
}

# --- lib.sh tests ------------------------------------------------------------------------------

printf '==> lib.sh\n'
# shellcheck source=lib.sh
source "$ROOT/lib.sh"

# state_get / state_set
assert_eq "state_get missing file returns empty" "" "$(state_get foo)"
state_set alpha one
state_set beta "two=three four"
assert_eq "state_get reads simple key" "one" "$(state_get alpha)"
assert_eq "state_get preserves = and spaces" "two=three four" "$(state_get beta)"
state_set alpha updated
assert_eq "state_set updates key in place" "updated" "$(state_get alpha)"
assert_eq "state_set preserves sibling keys" "two=three four" "$(state_get beta)"
state_set alpha ""
assert_eq "state_set empty removes key" "" "$(state_get alpha)"
assert_eq "state_set removal preserves sibling keys" "two=three four" "$(state_get beta)"

# display_mode
assert_eq "display_mode wayland" "wayland" "$(env -u DISPLAY WAYLAND_DISPLAY=wayland-1 bash -c "source '$ROOT/lib.sh'; display_mode")"
assert_eq "display_mode x11" "x11" "$(env -u WAYLAND_DISPLAY DISPLAY=:0 bash -c "source '$ROOT/lib.sh'; display_mode")"
assert_eq "display_mode none" "none" "$(env -u WAYLAND_DISPLAY -u DISPLAY bash -c "source '$ROOT/lib.sh'; display_mode")"

# Emulator GPU mode: the emulator's own window needs an X display (xcb-only Qt + GLX), so without
# one it's SwiftShader; headless, the host renderer uses EGL (ANGLE on Vulkan) and needs no X.
assert_eq "emu_gpu for the emulator's own window without an X display is SwiftShader" "swiftshader_indirect" \
  "$(env -u DISPLAY -u KINDLE_EMULATOR_GPU EMU_WINDOW=1 WAYLAND_DISPLAY=wayland-1 bash -c "source '$ROOT/lib.sh'; emu_gpu")"
assert_eq "emu_gl_env: headless host GPU uses ANGLE on Vulkan, not GLX" \
  "ANDROID_EGL_ON_EGL=1 ANGLE_DEFAULT_PLATFORM=vulkan" \
  "$(bash -c "source '$ROOT/lib.sh'; emu_gl_env host -memory 1792 -no-window" | tr '\n' ' ' | sed 's/ $//')"
assert_eq "emu_gl_env: nothing for the emulator's own window" "" \
  "$(bash -c "source '$ROOT/lib.sh'; emu_gl_env host -memory 1792")"
assert_eq "emu_gl_env: nothing for SwiftShader" "" \
  "$(bash -c "source '$ROOT/lib.sh'; emu_gl_env swiftshader_indirect -no-window")"
assert_eq "emu_gl_env: KINDLE_EMULATOR_GLX=1 keeps GLX" "" \
  "$(KINDLE_EMULATOR_GLX=1 bash -c "source '$ROOT/lib.sh'; emu_gl_env host -no-window")"
assert_eq "emu_gpu KINDLE_EMULATOR_GPU overrides" "host" \
  "$(env -u DISPLAY KINDLE_EMULATOR_GPU=host bash -c "source '$ROOT/lib.sh'; emu_gpu")"
emu_log=$TMP/emulator.log
printf '%s\n' 'ERROR        | Could not initialize emulated framebuffer' 'ERROR        | Could not start renderer' >"$emu_log"
assert_eq "emu_renderer_failed spots a renderer that never started" "yes" \
  "$(bash -c "source '$ROOT/lib.sh'; emu_renderer_failed '$emu_log' && echo yes || echo no")"
printf '%s\n' 'INFO         | Graphics backend: gfxstream' 'INFO         | boot completed' >"$emu_log"
assert_eq "emu_renderer_failed passes a working renderer" "no" \
  "$(bash -c "source '$ROOT/lib.sh'; emu_renderer_failed '$emu_log' && echo yes || echo no")"
assert_eq "emu_renderer is empty before the renderer starts" "" \
  "$(bash -c "source '$ROOT/lib.sh'; emu_renderer '$emu_log'")"
printf '%s\n' 'INFO         | Graphics Adapter Vendor Google (Google Inc. (AMD))' \
  'INFO         | Graphics Adapter Android Emulator OpenGL ES Translator (ANGLE (AMD, Vulkan 1.4.354 (AMD Radeon Graphics (RADV RENOIR) (0x0000164C)), radv-26.2.7))' >"$emu_log"
assert_eq "emu_renderer reads the renderer in use" \
  "ANGLE (AMD, Vulkan 1.4.354 (AMD Radeon Graphics (RADV RENOIR) (0x0000164C)), radv-26.2.7)" \
  "$(bash -c "source '$ROOT/lib.sh'; emu_renderer '$emu_log'")"

# Stub commands (the desktop portal for the color scheme, adb and scrcpy)
STUB=$TMP/stubs
mkdir -p "$STUB"
cat >"$STUB/gdbus" <<'EOF'
#!/usr/bin/env bash
if [[ "$*" == *"org.freedesktop.appearance color-scheme"* ]]; then
  printf '%s\n' "${MOCK_PORTAL_OUT:-}"
  exit "${MOCK_PORTAL_RC:-0}"
fi
EOF
cat >"$STUB/adb" <<'EOF'
#!/usr/bin/env bash
if [[ $1 == -s && $3 == get-state ]]; then
  printf '%s\n' "${MOCK_ADB_STATE-device}"
elif [[ $1 == connect ]]; then
  printf 'connected\n'
fi
EOF
cat >"$STUB/scrcpy" <<'EOF'
#!/usr/bin/env bash
printf 'scrcpy 5.0.1\n'
EOF
chmod +x "$STUB"/*

# display_scale: the Flatpak app passes it; otherwise GDK, then GDK_SCALE
assert_eq "display_scale respects KINDLE_DISPLAY_SCALE" "1.75" \
  "$(KINDLE_DISPLAY_SCALE=1.75 bash -c "source '$ROOT/lib.sh'; display_scale")"
assert_eq "display_scale GDK_SCALE fallback" "2" \
  "$(env -u DISPLAY -u WAYLAND_DISPLAY GDK_SCALE=2 bash -c "source '$ROOT/lib.sh'; display_scale")"

# Kindle's density: 160 × scale for a window in real pixels, 160 when the scale is unknown
assert_eq "density_for_scale 1.6" "256" "$(density_for_scale 1.6)"
assert_eq "density_for_scale 1.25" "200" "$(density_for_scale 1.25)"
assert_eq "density_for_scale 2" "320" "$(density_for_scale 2)"
assert_eq "density_for_scale unknown" "160" "$(density_for_scale '')"
assert_eq "density_for_scale junk" "160" "$(density_for_scale 'abc')"

# The sign-in screen's size: Kindle's last window, else the setup window's (in desktop pixels, times
# the scale), else a 900x1100 dp page; never smaller than Amazon's page needs; even height
sis() { bash -c "source '$ROOT/lib.sh'; state_set window_px '$1'; sign_in_size $2" 2>/dev/null; }
assert_eq "sign_in_size uses Kindle's last window" "930x1000" "$(sis 930x1000 256)"
assert_eq "sign_in_size rounds the height up to even" "930x1000" "$(sis 930x999 256)"
assert_eq "sign_in_size uses the setup window's size times the scale" "930x1000" \
  "$(KINDLE_WINDOW_HINT=581x625 KINDLE_DISPLAY_SCALE=1.6 sis '' 256)"
assert_eq "sign_in_size ignores a window too small for the page" "900x1100" "$(sis 300x300 160)"
assert_eq "sign_in_size falls back to a 900x1100 dp page" "1440x1760" "$(sis '' 256)"
state_set window_px ""

# The checked-in server was rebuilt from the patch: it keeps flex displays at an even height
# (Android 15's VP8 encoder shifts the colors of odd heights)
assert_eq "secure-display.patch has the even-height fix" "1" \
  "$(grep -c 'private static Size constrainFlex' "$ROOT/scrcpy-server/secure-display.patch")"
assert_eq "scrcpy-server-secure is built with the even-height fix" "True" \
  "$(python3 -I -c 'import sys, zipfile; print(b"constrainFlex" in zipfile.ZipFile(sys.argv[1]).read("classes.dex"))' "$ROOT/scrcpy-server/scrcpy-server-secure")"

# desktop_color_scheme
assert_eq "desktop_color_scheme portal dark" "dark" \
  "$(PATH="$STUB:$PATH" MOCK_PORTAL_OUT='(<uint32 1>,)' bash -c "source '$ROOT/lib.sh'; desktop_color_scheme")"
assert_eq "desktop_color_scheme portal light" "light" \
  "$(PATH="$STUB:$PATH" MOCK_PORTAL_OUT='(<uint32 2>,)' bash -c "source '$ROOT/lib.sh'; desktop_color_scheme")"
assert_eq "desktop_color_scheme portal no preference is light" "light" \
  "$(PATH="$STUB:$PATH" MOCK_PORTAL_OUT='(<uint32 0>,)' bash -c "source '$ROOT/lib.sh'; desktop_color_scheme")"
assert_eq "desktop_color_scheme unknown without the portal" "" \
  "$(PATH="$STUB:$PATH" MOCK_PORTAL_RC=1 bash -c "source '$ROOT/lib.sh'; desktop_color_scheme")"

# _drm_node_info on synthetic sysfs nodes (direct driver + virtio-pci -> virtio_gpu child)
mkdir -p "$TMP/sys/card0/device" "$TMP/sys/renderD128/device/virtio0"
printf 'DRIVER=amdgpu\n' >"$TMP/sys/card0/device/uevent"
printf 'DRIVER=virtio-pci\n' >"$TMP/sys/renderD128/device/uevent"
printf 'DRIVER=virtio_gpu\n' >"$TMP/sys/renderD128/device/virtio0/uevent"
printf '10001000\n' >"$TMP/sys/renderD128/device/virtio0/features"
read -r drv feat <<<"$(_drm_node_info "$TMP/sys/card0")"
assert_eq "_drm_node_info direct driver" "amdgpu" "$drv"
assert_eq "_drm_node_info direct features empty" "" "$feat"
read -r drv feat <<<"$(_drm_node_info "$TMP/sys/renderD128")"
assert_eq "_drm_node_info virtio-pci child driver" "virtio_gpu" "$drv"
assert_eq "_drm_node_info virtio-pci child features path" "$TMP/sys/renderD128/device/virtio0/features" "$feat"

# avd_ram_mb
assert_eq "avd_ram_mb respects valid override" "2048" "$(KINDLE_EMULATOR_RAM=2048 avd_ram_mb)"
ram_default=$(KINDLE_EMULATOR_RAM=512 avd_ram_mb)
if [[ $ram_default =~ ^(1536|1792|1920)$ ]]; then
  printf '  ok   avd_ram_mb ignores too-small override (%s MB)\n' "$ram_default"
  PASS=$((PASS + 1))
else
  printf '  FAIL avd_ram_mb unexpected value: %s\n' "$ram_default" >&2
  FAIL=$((FAIL + 1))
fi

# --- Python helpers (apkcert.py & getkindle.py) ------------------------------------------------

printf '==> apkcert.py & getkindle.py\n'
python3 - "$ROOT" "$TMP" <<'PYTEST'
import hashlib, io, os, struct, subprocess, sys, zipfile

root, tmp = sys.argv[1], sys.argv[2]
sys.path.insert(0, root)
import apkcert, getkindle


def lp(data: bytes) -> bytes:
    return struct.pack("<I", len(data)) + data


def make_apk(path: str, cert: bytes, files: dict[str, bytes]) -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as z:
        for name, content in files.items():
            z.writestr(name, content)
    raw = buf.getvalue()
    eocd = raw.rfind(b"PK\x05\x06")
    cd_off = struct.unpack_from("<I", raw, eocd + 16)[0]

    # Build minimal v2 APK Signing Block with one signer holding `cert`
    signed_data = lp(b"") + lp(lp(cert)) + lp(b"")
    signer = lp(signed_data) + lp(b"") + lp(b"")
    v2_val = lp(lp(signer))
    pair_body = struct.pack("<I", 0x7109871A) + v2_val
    pairs = struct.pack("<Q", len(pair_body)) + pair_body
    block_size = len(pairs) + 24
    sig_block = struct.pack("<Q", block_size) + pairs + struct.pack("<Q", block_size) + b"APK Sig Block 42"

    new_cd_off = cd_off + len(sig_block)
    out = bytearray(raw[:cd_off] + sig_block + raw[cd_off:])
    new_eocd = out.rfind(b"PK\x05\x06")
    struct.pack_into("<I", out, new_eocd + 16, new_cd_off)
    with open(path, "wb") as f:
        f.write(out)
    return hashlib.sha256(cert).hexdigest()


cert_bytes = b"fake-amazon-der-certificate-bytes"
other_sha = hashlib.sha256(b"someone-else").hexdigest()

play_apk = os.path.join(tmp, "play.apk")
sha = make_apk(play_apk, cert_bytes, {
    "AndroidManifest.xml": b"com.amazon.kindle.MainActivity",
    "lib/arm64-v8a/libdummy.so": b"ELF",
})
assert apkcert.signer_certs(play_apk) == [(sha, "v2")]
assert subprocess.run([sys.executable, f"{root}/apkcert.py", play_apk, "--expect", sha]).returncode == 0
assert subprocess.run([sys.executable, f"{root}/apkcert.py", play_apk, "--expect", other_sha]).returncode == 1
assert subprocess.run([sys.executable, f"{root}/apkcert.py", play_apk, "--kindle", sha]).returncode == 0

fire_utf8 = os.path.join(tmp, "fire8.apk")
make_apk(fire_utf8, cert_bytes, {
    "AndroidManifest.xml": b"android.permission.ACCESS_ALL_DOWNLOADS",
    "lib/arm64-v8a/libdummy.so": b"ELF",
})
assert subprocess.run([sys.executable, f"{root}/apkcert.py", fire_utf8, "--kindle", sha], stderr=subprocess.DEVNULL).returncode == 3

fire_utf16 = os.path.join(tmp, "fire16.apk")
make_apk(fire_utf16, cert_bytes, {
    "AndroidManifest.xml": "com.amazon.kindle.TabletStartActivity".encode("utf-16-le"),
    "lib/arm64-v8a/libdummy.so": b"ELF",
})
assert subprocess.run([sys.executable, f"{root}/apkcert.py", fire_utf16, "--kindle", sha], stderr=subprocess.DEVNULL).returncode == 3

no_arm64 = os.path.join(tmp, "arm32.apk")
make_apk(no_arm64, cert_bytes, {
    "AndroidManifest.xml": b"com.amazon.kindle.MainActivity",
    "lib/armeabi-v7a/libdummy.so": b"ELF",
})
assert subprocess.run([sys.executable, f"{root}/apkcert.py", no_arm64, "--kindle", sha], stderr=subprocess.DEVNULL).returncode == 4

corrupt = os.path.join(tmp, "corrupt.apk")
with open(corrupt, "wb") as f:
    f.write(b"not a zip at all")
assert subprocess.run([sys.executable, f"{root}/apkcert.py", corrupt], stderr=subprocess.DEVNULL).returncode == 2

# getkindle.py HTML parsing tests (offline)
listing_html = """
<a href="/apk/amazon-mobile-llc/amazon-kindle/amazon-kindle-14-120-0-100-release/">Fire</a>
<a href="/apk/amazon-mobile-llc/amazon-kindle/amazon-kindle-8-159-0-100-release/">Old</a>
<a href="/apk/amazon-mobile-llc/amazon-kindle/amazon-kindle-8-160-1-0-release/">New</a>
"""
release_html = """
<h1>Amazon Kindle 8.160.1.0 (1.3.42)</h1>
<a href="/apk/amazon-mobile-llc/amazon-kindle/amazon-kindle-8-160-1-0-release/kindle-bundle-android-apk-download/">dl</a>
<div>arm64-v8a BUNDLE APKM</div>
<a href="/apk/amazon-mobile-llc/amazon-kindle/amazon-kindle-8-160-1-0-release/kindle-v7a-android-apk-download/">dl</a>
<div>armeabi-v7a APK</div>
<a href="/apk/amazon-mobile-llc/amazon-kindle/amazon-kindle-8-160-1-0-release/kindle-v8a-android-apk-download/">dl</a>
<div>arm64-v8a APK</div>
"""
orig_page = getkindle.page
try:
    getkindle.page = lambda url, referer=None: listing_html if "uploads" in url else release_html
    rels = getkindle.releases()
    assert rels == [
        "/apk/amazon-mobile-llc/amazon-kindle/amazon-kindle-8-160-1-0-release/",
        "/apk/amazon-mobile-llc/amazon-kindle/amazon-kindle-8-159-0-100-release/",
    ], rels
    ver, var = getkindle.arm64_variant(rels[0])
    assert ver == "8.160.1.0", ver
    assert var.endswith("kindle-v8a-android-apk-download/"), var
finally:
    getkindle.page = orig_page

print("  ok   apkcert.py & getkindle.py assertions passed")
PYTEST
PASS=$((PASS + 1))

# --- kindle CLI & --diagnostics tests ----------------------------------------------------------

printf '==> kindle CLI & --diagnostics\n'
ver_file=$(<"$ROOT/VERSION")
assert_eq "kindle --version" "kindle-for-linux $ver_file" "$("$ROOT/kindle" --version)"
help_out=$("$ROOT/kindle" --help)
assert_contains "kindle --help mentions --diagnostics" "--diagnostics" "$help_out"
status_out=$("$ROOT/kindle" --status)
assert_contains "kindle --status before setup" "Not set up yet" "$status_out"
# Interrupted setup (emulator and virtual device there, but setup never finished) must still need
# setup; once setup has finished, --status shows Android's state. (The emulator is a stub.)
mkdir -p "$XDG_DATA_HOME/kindle-for-linux/sdk/emulator" "$XDG_DATA_HOME/kindle-for-linux/avd/Kindle.avd"
printf '#!/bin/sh\n' >"$XDG_DATA_HOME/kindle-for-linux/sdk/emulator/emulator"
chmod +x "$XDG_DATA_HOME/kindle-for-linux/sdk/emulator/emulator"
: >"$XDG_DATA_HOME/kindle-for-linux/avd/Kindle.avd/config.ini"
assert_contains "kindle --status after interrupted setup still needs setup" "Not set up yet" \
  "$(KFL_SCRCPY_DIR="$STUB" "$ROOT/kindle" --status)"
state_set command "flatpak run io.github.andrew_behery.KindleForLinux"
assert_contains "kindle --status after completed setup shows Android state" "Android: STOPPED" \
  "$(KFL_SCRCPY_DIR="$STUB" "$ROOT/kindle" --status)"
fp_needs=$(KFL_SHARE_DIR="$ROOT" python3 -c 'import importlib.util, sys
spec = importlib.util.spec_from_file_location("kfl_fp", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
print(mod.needs_setup())' "$ROOT/packaging/flatpak/kfl-flatpak-app.py")
assert_eq "Flatpak app agrees setup is finished (no endless setup)" "False" "$fp_needs"
state_set command ""
rm -rf "$XDG_DATA_HOME/kindle-for-linux"
"$ROOT/kindle" --stop
printf '  ok   kindle --stop exits 0 before setup\n'
PASS=$((PASS + 1))

"$ROOT/kindle" --density 120 >/dev/null
assert_eq "kindle --density 120 saved" "120" "$(state_get density)"
"$ROOT/kindle" --density reset >/dev/null
assert_eq "kindle --density reset clears state" "" "$(state_get density)"
if "$ROOT/kindle" --density 999 >/dev/null 2>&1; then
  printf '  FAIL kindle --density 999 should fail\n' >&2
  FAIL=$((FAIL + 1))
else
  printf '  ok   kindle --density 999 rejected\n'
  PASS=$((PASS + 1))
fi

# Seed a fake log with $HOME and ANSI codes to verify redaction + stripping
mkdir -p "$XDG_STATE_HOME/kindle-for-linux"
printf '\033[1;34m==> Starting in %s/secret-path\033[0m\n' "$HOME" >"$XDG_STATE_HOME/kindle-for-linux/install.log"
diag_out=$("$ROOT/kindle" --diagnostics)
assert_contains "diagnostics has [System]" "[System]" "$diag_out"
assert_contains "diagnostics has [Graphics & Virtualization]" "[Graphics & Virtualization]" "$diag_out"
assert_contains "diagnostics has [Desktop]" "[Desktop]" "$diag_out"
assert_contains "diagnostics has [Install & State]" "[Install & State]" "$diag_out"
assert_contains "diagnostics has [Recent logs]" "[Recent logs]" "$diag_out"
# shellcheck disable=SC2088
assert_contains "diagnostics redacts HOME to ~ in logs" "~/secret-path" "$diag_out"
assert_not_contains "diagnostics hides raw HOME path" "$HOME" "$diag_out"
assert_not_contains "diagnostics strips ANSI escapes" $'\033[' "$diag_out"

# install.sh --check preflight guards
if err=$(env -u WAYLAND_DISPLAY -u DISPLAY "$ROOT/install.sh" --check 2>&1); then
  printf '  FAIL install.sh --check should fail without display\n' >&2
  FAIL=$((FAIL + 1))
else
  assert_contains "install.sh --check explains missing desktop session" "desktop session" "$err"
fi

# install.sh lockfile prevents concurrent setups while --check still runs
if command -v flock >/dev/null; then
  mkdir -p "$XDG_STATE_HOME/kindle-for-linux"
  (
    exec 9>"$XDG_STATE_HOME/kindle-for-linux/install.lock"
    flock -x 9
    if err=$(WAYLAND_DISPLAY=wayland-1 "$ROOT/install.sh" 2>&1 9>&-); then
      echo "UNLOCKED"
    else
      printf '%s\n' "$err"
    fi
    # --check succeeds or fails on this machine's own merits (e.g. no /dev/kvm), never on the lock.
    check_err=$(WAYLAND_DISPLAY=wayland-1 "$ROOT/install.sh" --check 2>&1 9>&-) || true
    printf 'CHECK:%s\n' "$check_err"
  ) >"$TMP/lock_test.out"
  assert_contains "install.sh refuses concurrent setup when locked" "already running" "$(<"$TMP/lock_test.out")"
  assert_contains "install.sh --check bypasses setup lock" "CHECK:" "$(<"$TMP/lock_test.out")"
  assert_not_contains "install.sh --check not blocked by lock" "CHECK:Error: Setup is already running" "$(<"$TMP/lock_test.out")"
fi

# --- Flatpak mode tests ------------------------------------------------------------------------

printf '==> Flatpak mode & helpers\n'
fp_env=(
  FLATPAK_ID=io.github.andrew_behery.KindleForLinux
  XDG_DATA_HOME="$TMP/fp-data"
  XDG_CACHE_HOME="$TMP/fp-cache"
)
mkdir -p "$TMP/fp-data" "$TMP/fp-cache"

assert_eq "Flatpak lib.sh detects in_flatpak" "yes" \
  "$(env -u XDG_STATE_HOME "${fp_env[@]}" bash -c "source '$ROOT/lib.sh'; in_flatpak && echo yes")"
assert_eq "Flatpak lib.sh falls back STATE_DIR under XDG_DATA_HOME when XDG_STATE_HOME unset" \
  "$TMP/fp-data/state/kindle-for-linux" \
  "$(env -u XDG_STATE_HOME "${fp_env[@]}" bash -c "source '$ROOT/lib.sh'; echo \"\$STATE_DIR\"")"
assert_eq "Flatpak lib.sh uses isolated ADB and emulator ports" "5041 5594 io.github.andrew_behery.KindleForLinux" \
  "$(env "${fp_env[@]}" bash -c "source '$ROOT/lib.sh'; echo \"\$ANDROID_ADB_SERVER_PORT \$EMU_CONSOLE_PORT \$WINDOW_ID\"")"


fp_diag=$(env -u XDG_STATE_HOME "${fp_env[@]}" "$ROOT/kindle" --diagnostics)
assert_contains "Flatpak diagnostics reports flatpak=yes" "flatpak=yes (io.github.andrew_behery.KindleForLinux)" "$fp_diag"
assert_contains "Flatpak diagnostics reports the emulator" "emulator:       not installed" "$fp_diag"

# Stateless / headless Flatpak wrapper invocations work without D-Bus
fp_ver=$(env -u DBUS_SESSION_BUS_ADDRESS "${fp_env[@]}" KFL_SHARE_DIR="$ROOT" \
  python3 "$ROOT/packaging/flatpak/kfl-flatpak-app.py" --version)
assert_eq "Flatpak wrapper --version works headless" "kindle-for-linux $ver_file" "$fp_ver"

fp_status=$(env -u DBUS_SESSION_BUS_ADDRESS -u XDG_STATE_HOME "${fp_env[@]}" KFL_SHARE_DIR="$ROOT" \
  python3 "$ROOT/packaging/flatpak/kfl-flatpak-app.py" --status)
assert_contains "Flatpak wrapper --status works headless" "Not set up yet" "$fp_status"

if command -v desktop-file-validate >/dev/null; then
  desktop-file-validate "$ROOT/packaging/flatpak/io.github.andrew_behery.KindleForLinux.desktop"
  printf '  ok   Flatpak .desktop validates cleanly\n'
  PASS=$((PASS + 1))
fi

KFL_TEST_TMP="$TMP" python3 - "$ROOT" <<'PYFP'
import importlib.util, os, xml.etree.ElementTree as ET

root = __import__("sys").argv[1]
spec = importlib.util.spec_from_file_location("kfl_fp", os.path.join(root, "packaging/flatpak/kfl-flatpak-app.py"))
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
assert mod.strip_ansi("\x1b[1;34m==> Hello\x1b[0m") == "==> Hello"

tree = ET.parse(os.path.join(root, "packaging/flatpak/io.github.andrew_behery.KindleForLinux.metainfo.xml"))
assert tree.getroot().findtext("id") == "io.github.andrew_behery.KindleForLinux"

# fallback-x11 hides X11 on Wayland desktops, where the emulator's GLX renderer and xcb-only Qt need it.
with open(os.path.join(root, "packaging/flatpak/io.github.andrew_behery.KindleForLinux.yml")) as f:
    args = [line.strip() for line in f]
assert "- --socket=x11" in args and "- --socket=fallback-x11" not in args, "Flatpak must grant x11, not fallback-x11"

# The Flatpak builds scrcpy's client with scrcpy's own (unreleased) physical-pixel commits.
manifest = "\n".join(args)
assert "- name: scrcpy-client" in manifest and "path: scrcpy-physical-pixels.patch" in manifest
with open(os.path.join(root, "packaging/flatpak/scrcpy-physical-pixels.patch")) as f:
    patch = f.read()
for commit in ("20cecf15c7047768adf38df99700657aa34fa0ea", "ddbffff0d712e8eeaf5b2dceda189dae13b1f481",
               "8b585e5f51ca6878d30f870045e119f143bcbdcb", "154fa466c8c200faec3ebd0f5fed817d6eecdc72"):
    assert f"(cherry picked from commit {commit})" in patch, commit

# A measured scale is kept for its monitor layout only.
state = os.path.join(os.environ["KFL_TEST_TMP"], "fp-scale-state")
os.environ["XDG_STATE_HOME"] = state
layout = "eDP-1:960x540@2"
assert mod._measured_scale(layout) is None
mod._save_measured_scale(layout, 1.6)
assert mod._measured_scale(layout) == 1.6
assert mod._measured_scale("eDP-1:960x540@2;DP-1:1920x1080@1") is None
print("  ok   Flatpak Python helper, metainfo XML, X11 socket, scrcpy client patch & scale cache valid")
PYFP
PASS=$((PASS + 1))

printf '\n%d passed, %d failed.\n' "$PASS" "$FAIL"
((FAIL == 0))
