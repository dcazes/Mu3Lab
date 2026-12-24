# Mu3Lab :: tools/toolchain.sh
# WHAT:  Installs the pinned uv release into .tools/ and syncs the Python
#        environment (.venv) from uv.lock. Sourced by install.sh; the
#        control plane calls the same commands through ctl/host/toolchain.py.
# WHY:   One exact Python build and one exact set of packages on every
#        computer, independent of the host's own Python.
# DEBUG: .tools/bin/uv --version; .tools/bin/uv sync --frozen --dry-run

MU3LAB_UV_VERSION="0.12.5"
declare -A MU3LAB_UV_SHA256=(
  [x86_64]="68a509da24b06b4223a1c0175fb5eb5bc79342b76cbeff0cfe51ac3f5b17b6b2"
  [aarch64]="9bf43b4d1a07665bf64d4c4e710930b382321a785e0eb10aac07f46471f86a31"
)

export UV_PYTHON_INSTALL_DIR="$ROOT/.tools/python"
export UV_CACHE_DIR="$ROOT/.tools/cache"
export UV_PROJECT_ENVIRONMENT="$ROOT/.venv"
MU3LAB_UV="$ROOT/.tools/bin/uv"

mu3lab_ensure_uv() {
  if [[ -x "$MU3LAB_UV" ]] && [[ "$("$MU3LAB_UV" --version 2>/dev/null)" == "uv $MU3LAB_UV_VERSION"* ]]; then
    return 0
  fi
  local arch expected archive work
  arch="$(uname -m)"
  expected="${MU3LAB_UV_SHA256[$arch]:-}"
  if [[ -z "$expected" ]]; then
    echo "This processor ($arch) is not supported." >&2
    return 1
  fi
  archive="uv-$arch-unknown-linux-gnu.tar.gz"
  work="$(mktemp -d)"
  echo "Downloading uv $MU3LAB_UV_VERSION..."
  if ! curl --proto '=https' -fsSL "https://github.com/astral-sh/uv/releases/download/$MU3LAB_UV_VERSION/$archive" -o "$work/$archive"; then
    rm -rf "$work"
    return 1
  fi
  if [[ "$(sha256sum "$work/$archive" | cut -d' ' -f1)" != "$expected" ]]; then
    echo "The uv download did not match its published checksum; nothing was installed." >&2
    rm -rf "$work"
    return 1
  fi
  tar -xzf "$work/$archive" -C "$work"
  mkdir -p "$ROOT/.tools/bin"
  install -m 0755 "$work/uv-$arch-unknown-linux-gnu/uv" "$MU3LAB_UV"
  rm -rf "$work"
}

mu3lab_sync_python() {
  (cd "$ROOT" && "$MU3LAB_UV" sync --frozen --no-dev --quiet)
}

MU3LAB_BW_VERSION="2026.11.2"
declare -A MU3LAB_BW_SHA256=(
  [x86_64]="977bd4e52e0164285cd0567fc1767d5ce768eb325ca3cf6fde07ae0782f480c1"
  [aarch64]="194bb99a8c676440568a432d7411268e4cab5f8eed5a72facf21645f6f2e8730"
)
mu3lab_ensure_bw() {
  local arch expected archive work binary
  arch="$(uname -m)"
  binary="$ROOT/.tools/bin/bw"
  if [[ -x "$binary" ]] && [[ "$("$binary" --version 2>/dev/null)" == "$MU3LAB_BW_VERSION" ]]; then
    return 0
  fi
  expected="${MU3LAB_BW_SHA256[$arch]:-}"
  [[ -n "$expected" ]] || { echo "Bitwarden does not support this processor." >&2; return 1; }
  archive="bw-bit-linux-$MU3LAB_BW_VERSION.zip"
  [[ "$arch" != aarch64 ]] || archive="bw-bit-linux-arm64-$MU3LAB_BW_VERSION.zip"
  work="$(mktemp -d)"
  if ! curl --proto '=https' -fsSL "https://github.com/bitwarden/clients/releases/download/cli-v$MU3LAB_BW_VERSION/$archive" -o "$work/bw.zip"; then
    rm -rf "$work"; return 1
  fi
  if [[ "$(sha256sum "$work/bw.zip" | cut -d' ' -f1)" != "$expected" ]]; then
    echo "Bitwarden's checksum did not match; nothing was installed." >&2
    rm -rf "$work"; return 1
  fi
  if ! "$ROOT/.venv/bin/python" -m zipfile -e "$work/bw.zip" "$work"; then
    rm -rf "$work"; return 1
  fi
  mkdir -p "$ROOT/.tools/bin"
  if ! install -m 0755 "$work/bw" "$binary"; then
    rm -rf "$work"; return 1
  fi
  rm -rf "$work"
}
