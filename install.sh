#!/usr/bin/env bash
set -Eeuo pipefail

CURA_API_URL="https://api.github.com/repos/Ultimaker/Cura/releases/latest"
MINIMOVER_URL="https://github.com/reality-boy/miniMover.git"
MINIMOVER_COMMIT="e7da9d3a343c072f354a74688558b7bd68fba03d"
INSTALL_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

APP_DIR="/opt/anyprint"
CURA_DIR="/opt/ultimaker-cura"
MINIMOVER_DIR="/opt/miniMover"
MINIMOVER_BIN="$MINIMOVER_DIR/miniMoverConsole/minimover"
PLASMOID_DIR="/usr/share/plasma/plasmoids/org.anyprint.printstatus"

log() {
    printf 'AnyPrint installer: %s\n' "$*"
}

fail() {
    printf 'AnyPrint installer: error: %s\n' "$*" >&2
    exit 1
}

detect_package_family() {
    local distro_id=""
    local distro_like=""

    if [[ -r /etc/os-release ]]; then
        # shellcheck disable=SC1091
        . /etc/os-release
        distro_id="${ID,,}"
        distro_like="${ID_LIKE,,}"
    fi

    case "$distro_id" in
        arch|cachyos|endeavouros|manjaro)
            printf 'arch\n'
            return
            ;;
        debian|ubuntu|linuxmint|pop|elementary|kali)
            printf 'debian\n'
            return
            ;;
        fedora|rhel|centos|rocky|almalinux)
            printf 'dnf\n'
            return
            ;;
        opensuse*|sles)
            printf 'zypper\n'
            return
            ;;
    esac

    case " $distro_like " in
        *" arch "*)
            printf 'arch\n'
            return
            ;;
        *" debian "*|*" ubuntu "*)
            printf 'debian\n'
            return
            ;;
        *" fedora "*|*" rhel "*)
            printf 'dnf\n'
            return
            ;;
        *" opensuse "*|*" suse "*)
            printf 'zypper\n'
            return
            ;;
    esac

    if command -v pacman >/dev/null 2>&1; then
        log "unrecognized distribution; falling back to the Arch/CachyOS package workflow" >&2
        printf 'arch\n'
    elif command -v apt-get >/dev/null 2>&1; then
        log "unrecognized distribution; selecting the available apt package workflow" >&2
        printf 'debian\n'
    elif command -v dnf >/dev/null 2>&1; then
        log "unrecognized distribution; selecting the available dnf package workflow" >&2
        printf 'dnf\n'
    elif command -v zypper >/dev/null 2>&1; then
        log "unrecognized distribution; selecting the available zypper package workflow" >&2
        printf 'zypper\n'
    else
        fail "could not identify a supported package manager from /etc/os-release."
    fi
}

install_system_dependencies() {
    case "$PACKAGE_FAMILY" in
        arch)
            pacman -S --needed --noconfirm \
                base-devel curl fuse2 git python python-pip xdg-desktop-portal
            ;;
        debian)
            apt-get update
            local fuse_package="libfuse2"
            if apt-cache show libfuse2t64 >/dev/null 2>&1; then
                fuse_package="libfuse2t64"
            fi
            DEBIAN_FRONTEND=noninteractive apt-get install -y \
                build-essential ca-certificates curl "$fuse_package" git \
                python3 python3-pip python3-venv xdg-desktop-portal
            ;;
        dnf)
            dnf install -y ca-certificates curl fuse-libs gcc-c++ git make \
                python3 python3-pip xdg-desktop-portal
            ;;
        zypper)
            zypper --non-interactive install --no-recommends \
                ca-certificates curl gcc-c++ git libfuse2 make \
                python3 python3-pip xdg-desktop-portal
            ;;
        *)
            fail "internal error: unsupported package family '$PACKAGE_FAMILY'."
            ;;
    esac
}

install_cura() {
    if [[ -x "$CURA_DIR/AppRun" ]]; then
        log "Cura already exists at $CURA_DIR; leaving it unchanged"
        return
    fi
    [[ ! -e "$CURA_DIR" ]] || fail "$CURA_DIR exists but does not contain a runnable AppRun."

    local api_json="$TEMP_DIR/cura-release.json"
    local release_info="$TEMP_DIR/cura-release.tsv"
    local appimage="$TEMP_DIR/UltiMaker-Cura.AppImage"
    local version url digest actual_digest

    log "fetching the latest stable x86_64 Cura release metadata"
    curl --fail --location --silent --show-error --retry 3 \
        "$CURA_API_URL" --output "$api_json"
    python3 - "$api_json" >"$release_info" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as release_file:
    release = json.load(release_file)

asset = next(
    (
        item
        for item in release.get("assets", [])
        if item.get("name", "").endswith("-linux-X64.AppImage")
    ),
    None,
)
if asset is None:
    raise SystemExit("Latest Cura release has no x86_64 Linux AppImage.")

digest = asset.get("digest", "")
if not digest.startswith("sha256:"):
    raise SystemExit("Latest Cura release does not provide a SHA-256 digest.")

print(release.get("tag_name", ""))
print(asset["browser_download_url"])
print(digest.removeprefix("sha256:"))
PY

    mapfile -t release_fields <"$release_info"
    [[ "${#release_fields[@]}" -eq 3 ]] || fail "could not parse Cura release metadata."
    version="${release_fields[0]}"
    url="${release_fields[1]}"
    digest="${release_fields[2]}"
    [[ "$digest" =~ ^[[:xdigit:]]{64}$ ]] || fail "Cura release SHA-256 digest is malformed."

    log "downloading Cura $version"
    curl --fail --location --show-error --retry 3 "$url" --output "$appimage"
    actual_digest="$(sha256sum "$appimage" | cut -d ' ' -f 1)"
    [[ "$actual_digest" == "$digest" ]] || fail "Cura AppImage SHA-256 verification failed."
    chmod 755 "$appimage"

    log "extracting Cura to $CURA_DIR"
    (
        cd "$TEMP_DIR"
        "$appimage" --appimage-extract >/dev/null
    )
    [[ -x "$TEMP_DIR/squashfs-root/AppRun" ]] || fail "Cura AppImage extraction failed."
    chown -R root:root "$TEMP_DIR/squashfs-root"
    chmod -R a+rX "$TEMP_DIR/squashfs-root"
    mv "$TEMP_DIR/squashfs-root" "$CURA_DIR"
}

install_minimover() {
    if [[ -x "$MINIMOVER_BIN" ]]; then
        log "MiniMover already exists at $MINIMOVER_BIN; leaving it unchanged"
        return
    fi

    local source_dir="$TEMP_DIR/miniMover"
    log "fetching MiniMover source at pinned revision $MINIMOVER_COMMIT"
    git init --quiet "$source_dir"
    git -C "$source_dir" remote add origin "$MINIMOVER_URL"
    git -C "$source_dir" fetch --quiet --depth 1 origin "$MINIMOVER_COMMIT"
    git -C "$source_dir" checkout --quiet --detach FETCH_HEAD
    make -C "$source_dir/miniMoverConsole" \
        CPPFLAGS="-O2 -Wall -I../miniMoverLib/" \
        LDFLAGS=""

    install -d -m 755 "$MINIMOVER_DIR/miniMoverConsole" "$MINIMOVER_DIR/docs"
    install -m 755 "$source_dir/miniMoverConsole/minimover" "$MINIMOVER_BIN"
    install -m 644 "$source_dir/docs/LICENSE" "$MINIMOVER_DIR/docs/LICENSE"
    install -m 644 "$source_dir/docs/README.md" "$MINIMOVER_DIR/docs/README.md"
}

install_anyprint() {
    local venv="$APP_DIR/venv"
    install -d -m 755 "$APP_DIR"
    if [[ ! -x "$venv/bin/python" ]]; then
        python3 -m venv "$venv"
    fi
    "$venv/bin/python" -m pip install --no-cache-dir --upgrade "$INSTALL_DIR"

    install -d -m 755 /usr/local/bin
    local launcher="/usr/local/bin/anyprint"
    if [[ -e "$launcher" && "$(readlink -f "$launcher")" != "$venv/bin/anyprint" ]]; then
        fail "$launcher already exists and is not the AnyPrint launcher."
    fi
    ln -sfn "$venv/bin/anyprint" "$launcher"
    install -Dm644 "$INSTALL_DIR/packaging/arch/anyprint.desktop" \
        /usr/share/applications/anyprint.desktop
    install -Dm644 "$INSTALL_DIR/packaging/plasma/org.anyprint.printstatus/metadata.json" \
        "$PLASMOID_DIR/metadata.json"
    install -Dm644 "$INSTALL_DIR/packaging/plasma/org.anyprint.printstatus/contents/ui/main.qml" \
        "$PLASMOID_DIR/contents/ui/main.qml"
}

if [[ "${1:-}" == "--help" ]]; then
    printf 'Usage: sudo %s [--check|--help]\n' "$0"
    printf 'Installs AnyPrint, Cura, MiniMover, and its optional Plasma widget.\n'
    exit 0
fi

PACKAGE_FAMILY="$(detect_package_family)"
if [[ "${1:-}" == "--check" ]]; then
    printf 'Detected package workflow: %s\n' "$PACKAGE_FAMILY"
    printf 'Installer paths: Cura=%s; MiniMover=%s; AnyPrint=%s (converter bundled); Plasma widget=%s\n' \
        "$CURA_DIR" "$MINIMOVER_BIN" "$APP_DIR" "$PLASMOID_DIR"
    exit 0
fi

[[ "$#" -eq 0 ]] || fail "unknown option: $1"
[[ "$(uname -m)" == "x86_64" ]] || fail "the Cura Linux AppImage requires x86_64."
[[ "$EUID" -eq 0 ]] || fail "run this installer with sudo."

TEMP_DIR="$(mktemp -d /opt/.anyprint-installer.XXXXXX)"
trap 'rm -rf -- "$TEMP_DIR"' EXIT

install_system_dependencies
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
    || fail "Python 3.10 or newer is required."
install_cura
install_minimover
install_anyprint

log "installation complete; start the application with 'anyprint'."
log "on Plasma 6, add the AnyPrint Print Status widget from the Add Widgets menu."
log "if the printer port is inaccessible, grant your user the distribution's serial-device group and sign in again."
