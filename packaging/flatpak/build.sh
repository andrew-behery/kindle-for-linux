#!/usr/bin/env bash
# Build the x86_64 Flatpak bundle into dist/kindle-for-linux-<VERSION>-x86_64.flatpak.
# Requires: flatpak, flatpak-builder, and org.gnome.Platform + org.gnome.Sdk (version 50).
#
# Usage:
#   ./packaging/flatpak/build.sh            build bundle in dist/
#   ./packaging/flatpak/build.sh --install  also install (or update) for the current user
set -euo pipefail

APP_ID=io.github.andrew_behery.KindleForLinux
RUNTIME_VER=50
FLATHUB_REPO=https://flathub.org/repo/flathub.flatpakrepo

script_dir=$(dirname "$(readlink -f "$0")")
root=$(dirname "$(dirname "$script_dir")")
cd "$root"

do_install=0
while (($#)); do
  case $1 in
    --install) do_install=1 ;;
    --help | -h)
      printf 'Usage: %s [--install]\n' "${0##*/}"
      exit 0
      ;;
    *)
      printf 'Unknown option: %s\n' "$1" >&2
      exit 1
      ;;
  esac
  shift
done

command -v flatpak >/dev/null || {
  echo "Error: flatpak is not installed." >&2
  exit 1
}
command -v flatpak-builder >/dev/null || {
  echo "Error: flatpak-builder is not installed." >&2
  exit 1
}

VERSION=$(<VERSION)
arch=$(flatpak --default-arch)
dist=$root/dist
build_root=${FLATPAK_BUILD_ROOT:-${XDG_CACHE_HOME:-$HOME/.cache}/kindle-for-linux-flatpak-build}
repo_dir=$build_root/repo
build_dir=$build_root/build
state_dir=$build_root/state
bundle="$dist/kindle-for-linux-${VERSION}-${arch}.flatpak"

mkdir -p "$dist" "$build_root"

# Ensure Flathub remote and required GNOME runtime/SDK are available for --user builds.
if ! flatpak remotes --columns=name 2>/dev/null | grep -qx flathub; then
  flatpak remote-add --user --if-not-exists flathub "$FLATHUB_REPO"
fi

if ! flatpak info "org.gnome.Platform/$arch/$RUNTIME_VER" >/dev/null 2>&1 ||
  ! flatpak info "org.gnome.Sdk/$arch/$RUNTIME_VER" >/dev/null 2>&1; then
  echo "==> Installing org.gnome.Platform//$RUNTIME_VER and org.gnome.Sdk//$RUNTIME_VER (user)"
  flatpak install --user -y --noninteractive flathub \
    "org.gnome.Platform//$RUNTIME_VER" \
    "org.gnome.Sdk//$RUNTIME_VER"
fi

echo "==> Building Flatpak ($APP_ID $VERSION, $arch)"
builder_args=(
  --force-clean
  --user
  --state-dir="$state_dir"
  --repo="$repo_dir"
)
if [[ ! -w /dev/fuse || ${CI:-} == true ]]; then
  builder_args+=(--disable-rofiles-fuse)
fi
flatpak-builder \
  "${builder_args[@]}" \
  "$build_dir" \
  "$script_dir/$APP_ID.yml"

echo "==> Exporting single-file bundle: $(basename "$bundle")"
flatpak build-bundle \
  "$repo_dir" \
  "$bundle" \
  "$APP_ID" \
  --runtime-repo="$FLATHUB_REPO"

sha256sum "$bundle"
ls -lh "$bundle"

if ((do_install)); then
  echo "==> Installing $APP_ID for current user"
  flatpak install --user -y --reinstall "$bundle"
fi
