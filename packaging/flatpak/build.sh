#!/usr/bin/env bash
# Build the x86_64 Flatpak bundle into dist/kindle-for-linux-<VERSION>-x86_64.flatpak.
# Requires: flatpak, flatpak-builder, and org.gnome.Platform + org.gnome.Sdk (version 50).
#
# Usage:
#   ./packaging/flatpak/build.sh            build bundle in dist/
#   ./packaging/flatpak/build.sh --install  also install (or update) for the current user
#
# Publishing (the release workflow): build into the Flatpak repository that GitHub Pages serves,
# sign it, and make the bundle remember where updates come from:
#   ./packaging/flatpak/build.sh --repo SITE/repo --gpg-sign KEYID [--gpg-homedir DIR] --repo-url URL
set -euo pipefail

APP_ID=io.github.andrew_behery.KindleForLinux
BRANCH=master
RUNTIME_VER=50
FLATHUB_REPO=https://dl.flathub.org/repo/flathub.flatpakrepo

script_dir=$(dirname "$(readlink -f "$0")")
root=$(dirname "$(dirname "$script_dir")")
cd "$root"

do_install=0 repo_arg="" gpg_key="" gpg_home="" repo_url=""
while (($#)); do
  case $1 in
    --install) do_install=1 ;;
    --repo) repo_arg=$(readlink -m "${2:?--repo needs a directory}") && shift ;;
    --gpg-sign) gpg_key=${2:?--gpg-sign needs a key ID} && shift ;;
    --gpg-homedir) gpg_home=$(readlink -m "${2:?--gpg-homedir needs a directory}") && shift ;;
    --repo-url) repo_url=${2:?--repo-url needs a URL} && shift ;;
    --help | -h)
      sed -n '2,12s/^# \{0,1\}//p' "$0"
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
repo_dir=${repo_arg:-$build_root/repo}
build_dir=$build_root/build
state_dir=$build_root/state
bundle="$dist/kindle-for-linux-${VERSION}-${arch}.flatpak"
sign=()
if [[ -n $gpg_key ]]; then
  sign=(--gpg-sign="$gpg_key")
  [[ -z $gpg_home ]] || sign+=(--gpg-homedir="$gpg_home")
fi

mkdir -p "$dist" "$build_root"
# A repository restored from git (the release workflow keeps the published one on the gh-pages
# branch) lacks OSTree's empty directories, which git doesn't keep.
if [[ -f $repo_dir/config ]]; then
  mkdir -p "$repo_dir"/refs/{heads,remotes,mirrors} "$repo_dir"/{objects,state,extensions,tmp/cache}
fi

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
  --default-branch="$BRANCH"
  --state-dir="$state_dir"
  --repo="$repo_dir"
  --subject="Kindle for Linux $VERSION"
  "${sign[@]}"
)
if [[ ! -w /dev/fuse || ${CI:-} == true ]]; then
  builder_args+=(--disable-rofiles-fuse)
fi
flatpak-builder \
  "${builder_args[@]}" \
  "$build_dir" \
  "$script_dir/$APP_ID.yml"

if [[ -n $repo_arg ]]; then
  # The repository's summary (what `flatpak update` reads), static deltas so updates download only
  # what changed, and only the last few versions kept.
  echo "==> Updating the repository's summary and deltas"
  flatpak build-update-repo "${sign[@]}" --title="Kindle for Linux" --default-branch="$BRANCH" \
    --generate-static-deltas --prune --prune-depth=3 "$repo_dir"
fi

echo "==> Exporting single-file bundle: $(basename "$bundle")"
bundle_args=(--runtime-repo="$FLATHUB_REPO")
if [[ -n $repo_url ]]; then
  # Installing the bundle then adds the repository (with its key) as the app's update source.
  bundle_args+=(--repo-url="$repo_url" --gpg-keys="$script_dir/kindle-for-linux-repo.gpg")
fi
flatpak build-bundle "${bundle_args[@]}" "$repo_dir" "$bundle" "$APP_ID" "$BRANCH"

sha256sum "$bundle"
ls -lh "$bundle"

if ((do_install)); then
  echo "==> Installing $APP_ID for current user"
  flatpak install --user -y --reinstall "$bundle"
fi
