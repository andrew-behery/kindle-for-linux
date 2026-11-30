#!/usr/bin/env bash
# Remove Kindle for Linux's Android: the emulator, its Android (with Kindle and downloaded books),
# and this app's state. Everything lives in the Flatpak's own folders, so nothing on the host
# changes. Run by `flatpak run io.github.andrew_behery.KindleForLinux --uninstall [--yes]`.
set -euo pipefail

here=$(dirname "$(readlink -f "$0")")
# shellcheck source=lib.sh
source "$here/lib.sh"

yes=0
[[ ${1:-} == --yes || ${1:-} == -y ]] && yes=1

echo "This removes Kindle for Linux's Android emulator, downloaded books, and state."
if ((!yes)); then
  read -rp "Continue? [y/N] " ans
  [[ $ans == [yY]* ]] || exit 0
fi
if [[ -d $EMU_SDK ]]; then
  say "Stopping the Android emulator"
  stop_android
fi
kfl_adb kill-server >/dev/null 2>&1 || true
say "Removing Kindle data"
rm -rf "$APP_DIR" "$STATE_DIR" "${XDG_CACHE_HOME:-$HOME/.cache}/kindle-for-linux"
note "To remove the app itself, run: flatpak uninstall --delete-data $APP_ID"
echo "Done."
