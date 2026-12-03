#!/usr/bin/env bash
# wsl_bootstrap.sh - toolchain bootstrap for the P2P Control Tower dev distro
# (WSL2, Ubuntu 24.04, see ADR-0).
#
# Usage:
#   bash infra/scripts/wsl_bootstrap.sh            install / repair everything
#   bash infra/scripts/wsl_bootstrap.sh --check    report only; exit 1 if anything
#                                                  is missing or the wrong version
#
# Run as your normal user (not root). sudo is used only for apt, /usr/local and
# /etc/apt. Idempotent: every step checks first and skips when already right.
# Never configures git identity, gh auth, AWS credentials or any other secret.
# Docker Engine is NOT installed here: Docker comes from Docker Desktop's WSL
# integration; this script only checks that it works.

set -euo pipefail

# ----------------------------------------------------------------------------
# Pins
# ----------------------------------------------------------------------------
readonly PY_MINOR="3.12"
readonly NODE_MAJOR="24"
readonly GO_MINOR="1.26"
readonly PG_MAJOR="17"
readonly MIN_DISK_GB=60
readonly MIN_MEM_GB=11
readonly UBUNTU_VERSION="24.04"
readonly LOCAL_BIN="${HOME}/.local/bin"
readonly FNM_DIR="${HOME}/.local/share/fnm"
readonly KEYRING_DIR="/etc/apt/keyrings"

readonly APT_PKGS=(
  build-essential make git curl ca-certificates gnupg unzip jq pkg-config libpq-dev
)

# ----------------------------------------------------------------------------
# State and helpers
# ----------------------------------------------------------------------------
CHECK=0
WORK=""
SUDO="sudo"
FAIL_COUNT=0
WARN_COUNT=0
R_NAME=()
R_EXPECT=()
R_FOUND=()
R_STATUS=()

if [[ -t 1 ]]; then
  C_RED=$'\033[31m'; C_YEL=$'\033[33m'; C_GRN=$'\033[32m'; C_BLU=$'\033[34m'; C_OFF=$'\033[0m'
else
  C_RED=""; C_YEL=""; C_GRN=""; C_BLU=""; C_OFF=""
fi

log()  { printf '%s[INFO]%s %s\n' "$C_BLU" "$C_OFF" "$*"; }
ok()   { printf '%s[ OK ]%s %s\n' "$C_GRN" "$C_OFF" "$*"; }
warn() { printf '%s[WARN]%s %s\n' "$C_YEL" "$C_OFF" "$*" >&2; WARN_COUNT=$((WARN_COUNT + 1)); }
fail() { printf '%s[FAIL]%s %s\n' "$C_RED" "$C_OFF" "$*" >&2; }
die()  { fail "$*"; exit 2; }

cleanup() {
  if [[ -n "$WORK" && -d "$WORK" ]]; then
    rm -rf -- "$WORK"
  fi
}

usage() {
  cat <<EOF
Usage: ${0##*/} [--check] [-h|--help]

  (no flag)   install or repair the P2P Control Tower toolchain
  --check     report only: install nothing, write nothing, exit 1 if anything
              is missing or the wrong version
EOF
}

add_result() { # name expected found status
  R_NAME+=("$1"); R_EXPECT+=("$2"); R_FOUND+=("$3"); R_STATUS+=("$4")
  case "$4" in
    MISSING|WRONG|FAILED) FAIL_COUNT=$((FAIL_COUNT + 1)) ;;
    *) ;;
  esac
}

path_prepend() {
  case ":${PATH}:" in
    *":$1:"*) ;;
    *) PATH="$1:${PATH}" ;;
  esac
  export PATH
}

# Drop Windows drive entries (/mnt/c, /mnt/d/..., ...) from PATH. Keeps /mnt/wsl/...
# (Docker Desktop WSL integration). Split on ':' so entries with spaces survive.
strip_windows_path() {
  local -a parts=()
  local -a kept=()
  local p
  IFS=: read -r -a parts <<<"${PATH:-}" || true
  for p in "${parts[@]+"${parts[@]}"}"; do
    case "$p" in
      /mnt/[a-z]|/mnt/[a-z]/*) ;;
      *) kept+=("$p") ;;
    esac
  done
  PATH=$(IFS=:; printf '%s' "${kept[*]-}")
  export PATH
}

# (Re)build PATH for tools installed in this run or an earlier one.
setup_env() {
  strip_windows_path
  path_prepend "$LOCAL_BIN"
  path_prepend "/usr/local/go/bin"
  if [[ -x "${FNM_DIR}/fnm" ]]; then
    path_prepend "$FNM_DIR"
    set +u
    eval "$(fnm env --shell bash 2>/dev/null)" || true
    set -u
  fi
}

# Print the first dotted version number read from stdin, or nothing.
first_ver() { grep -oE '[0-9]+\.[0-9]+(\.[0-9]+)*' | head -n1 || true; }

# ver_cmd <cmd> [args...]: print first version number of its output, or "-".
ver_cmd() {
  local c=$1 v=""
  shift
  if ! command -v "$c" >/dev/null 2>&1; then
    echo "-"
    return 0
  fi
  v=$("$c" "$@" 2>/dev/null | first_ver) || v=""
  echo "${v:--}"
}

dpkg_installed() { dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q 'install ok installed'; }
dpkg_version()   { dpkg-query -W -f='${Version}' "$1" 2>/dev/null || true; }

BASHRC="${HOME}/.bashrc"
bashrc_has() { [[ -f "$BASHRC" ]] && grep -qxF "# p2p-ct: $1" "$BASHRC"; }
# add_bashrc_block <marker> <line...>: append once, guarded by a marker comment.
add_bashrc_block() {
  local marker=$1
  shift
  if bashrc_has "$marker"; then
    return 0
  fi
  touch "$BASHRC"
  {
    printf '\n# p2p-ct: %s\n' "$marker"
    printf '%s\n' "$@"
  } >>"$BASHRC"
  : >"$WORK/bashrc_changed"
  log "Added '${marker}' block to ~/.bashrc"
}

apt_update() {
  if [[ -f "$WORK/apt_updated" ]]; then
    return 0
  fi
  $SUDO env DEBIAN_FRONTEND=noninteractive apt-get update -qq
  : >"$WORK/apt_updated"
}
apt_install() {
  apt_update
  $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y "$@"
}
os_codename() { ( . /etc/os-release; printf '%s' "${VERSION_CODENAME:-}" ); }

# install_key <url> <dest> <raw|dearmor>: download a signing key into /etc/apt/keyrings.
install_key() {
  local url=$1 dest=$2 mode=$3 tmp
  tmp=$(mktemp -p "$WORK" key.XXXXXX)
  curl -fsSL --retry 3 -o "$tmp" "$url"
  $SUDO install -d -m 0755 "$KEYRING_DIR"
  if [[ "$mode" == dearmor ]]; then
    gpg --batch --yes --dearmor -o "${tmp}.gpg" "$tmp"
    $SUDO install -m 0644 "${tmp}.gpg" "$dest"
  else
    $SUDO install -m 0644 "$tmp" "$dest"
  fi
}
# write_apt_list <file-name> <deb line>
write_apt_list() {
  printf '%s\n' "$2" | $SUDO tee "/etc/apt/sources.list.d/$1" >/dev/null
  rm -f "$WORK/apt_updated"
}
require_x86_64() {
  if [[ "$(uname -m)" != "x86_64" ]]; then
    fail "This step supports x86_64 only (found $(uname -m))."
    exit 1
  fi
}

# ----------------------------------------------------------------------------
# One trio per tool: ok_<t> (0 if right version present), ver_<t> (prints found
# version or "-"), install_<t> (runs in a subshell with set -e).
# ----------------------------------------------------------------------------

# --- apt basics -------------------------------------------------------------
ok_apt() { local p; for p in "${APT_PKGS[@]}"; do dpkg_installed "$p" || return 1; done; }
ver_apt() {
  local p n=0
  for p in "${APT_PKGS[@]}"; do
    if dpkg_installed "$p"; then n=$((n + 1)); fi
  done
  echo "${n}/${#APT_PKGS[@]} packages"
}
install_apt() { apt_install "${APT_PKGS[@]}"; }

# --- Python 3.12 (Ubuntu 24.04 system python3; no deadsnakes) ---------------
ver_python() { ver_cmd python3 --version; }
ok_python()  { local v; v=$(ver_python); [[ "$v" == "${PY_MINOR}" || "$v" == "${PY_MINOR}."* ]]; }
install_python() {
  apt_install python3
  if ! ok_python; then
    fail "python3 is $(ver_python), expected ${PY_MINOR} (Ubuntu ${UBUNTU_VERSION} ships it). Not adding deadsnakes."
    exit 1
  fi
}

# --- uv ---------------------------------------------------------------------
ver_uv() { ver_cmd uv --version; }
ok_uv()  { [[ "$(ver_uv)" != "-" ]] && bashrc_has uv-path; }
install_uv() {
  if [[ "$(ver_uv)" == "-" ]]; then
    local script="$WORK/uv-install.sh"
    curl -fsSL --retry 3 -o "$script" https://astral.sh/uv/install.sh
    UV_INSTALL_DIR="$LOCAL_BIN" UV_NO_MODIFY_PATH=1 sh "$script"
  fi
  add_bashrc_block uv-path 'export PATH="$HOME/.local/bin:$PATH"'
}

# --- fnm --------------------------------------------------------------------
ver_fnm() { ver_cmd fnm --version; }
ok_fnm()  { [[ "$(ver_fnm)" != "-" ]] && bashrc_has fnm-env; }
install_fnm() {
  if [[ "$(ver_fnm)" == "-" ]]; then
    local script="$WORK/fnm-install.sh"
    curl -fsSL --retry 3 -o "$script" https://fnm.vercel.app/install
    bash "$script" --skip-shell --install-dir "$FNM_DIR"
  fi
  add_bashrc_block fnm-env \
    'FNM_PATH="$HOME/.local/share/fnm"' \
    'if [ -d "$FNM_PATH" ]; then' \
    '  export PATH="$FNM_PATH:$PATH"' \
    '  eval "$(fnm env --use-on-cd --shell bash)"' \
    'fi'
}

# --- Node 24 via fnm ---------------------------------------------------------
ver_node() { ver_cmd node --version; }
ok_node()  { [[ "$(ver_node)" == "${NODE_MAJOR}."* ]]; }
install_node() {
  command -v fnm >/dev/null 2>&1 || { fail "fnm not available; cannot install Node."; exit 1; }
  fnm install "$NODE_MAJOR"
  fnm default "$NODE_MAJOR"
}

# --- pnpm via corepack (pinned per repo by packageManager) --------------------
# Not executed for the version: outside a repo corepack would download a default pnpm.
ver_pnpm() {
  if command -v pnpm >/dev/null 2>&1 && command -v corepack >/dev/null 2>&1; then
    echo "corepack $(ver_cmd corepack --version)"
  else
    echo "-"
  fi
}
ok_pnpm() { [[ "$(ver_pnpm)" != "-" ]]; }
install_pnpm() {
  command -v corepack >/dev/null 2>&1 || { fail "corepack not found in Node ${NODE_MAJOR}; cannot enable pnpm."; exit 1; }
  corepack enable
}

# --- Go 1.26.x ---------------------------------------------------------------
ver_go() { ver_cmd go version; }
ok_go()  { local v; v=$(ver_go); [[ "$v" == "${GO_MINOR}" || "$v" == "${GO_MINOR}."* ]] && bashrc_has go-path; }

# Print "<version> <filename> <sha256>" for the newest stable go${GO_MINOR}.x linux-amd64 archive.
resolve_go() {
  local json="$WORK/godl.json"
  curl -fsSL --retry 3 -o "$json" 'https://go.dev/dl/?mode=json&include=all'
  jq -r --arg p "go${GO_MINOR}" '
    [ .[]
      | select(.stable == true)
      | select(.version == $p or (.version | startswith($p + ".")))
      | .version as $v
      | ( ($v | ltrimstr($p + ".")) | if . == $v then 0 else (tonumber? // -1) end ) as $patch
      | { v: $v, patch: $patch,
          f: (.files[] | select(.os == "linux" and .arch == "amd64" and .kind == "archive")) } ]
    | sort_by(.patch) | last // empty
    | "\(.v) \(.f.filename) \(.f.sha256)"' "$json"
}
install_go() {
  require_x86_64
  local line version file sha
  line=$(resolve_go) || { fail "Could not query https://go.dev/dl/?mode=json"; exit 1; }
  [[ -n "$line" ]] || { fail "No stable go${GO_MINOR}.x linux-amd64 archive found in go.dev JSON."; exit 1; }
  read -r version file sha <<<"$line"
  [[ "$file" =~ ^go[0-9.]+\.linux-amd64\.tar\.gz$ ]] || { fail "Unexpected Go archive name from JSON."; exit 1; }
  [[ "$sha" =~ ^[0-9a-f]{64}$ ]] || { fail "Unexpected sha256 from go.dev JSON."; exit 1; }
  log "Resolved ${version} -> ${file}"
  curl -fsSL --retry 3 -o "$WORK/$file" "https://go.dev/dl/${file}"
  if ! printf '%s  %s\n' "$sha" "$WORK/$file" | sha256sum -c --status -; then
    fail "sha256 mismatch for ${file}; refusing to extract."
    exit 1
  fi
  log "sha256 verified for ${file}"
  $SUDO rm -rf /usr/local/go
  $SUDO tar -C /usr/local -xzf "$WORK/$file"
  add_bashrc_block go-path 'export PATH="/usr/local/go/bin:$PATH"'
}

# --- GitHub CLI --------------------------------------------------------------
ver_gh() { ver_cmd gh --version; }
ok_gh()  { [[ "$(ver_gh)" != "-" ]]; }
install_gh() {
  install_key https://cli.github.com/packages/githubcli-archive-keyring.gpg \
    "${KEYRING_DIR}/githubcli-archive-keyring.gpg" raw
  write_apt_list github-cli.list \
    "deb [arch=$(dpkg --print-architecture) signed-by=${KEYRING_DIR}/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main"
  apt_install gh
}

# --- AWS CLI v2 --------------------------------------------------------------
ver_aws() { ver_cmd aws --version; }
ok_aws()  { [[ "$(ver_aws)" == 2.* ]]; }
install_aws() {
  require_x86_64
  local d="$WORK/aws"
  mkdir -p "$d"
  curl -fsSL --retry 3 -o "$d/awscliv2.zip" https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip
  ( cd "$d" && unzip -q awscliv2.zip && $SUDO ./aws/install --update )
}

# --- PostgreSQL client 17 (PGDG) ----------------------------------------------
PG_PKG="postgresql-client-${PG_MAJOR}"
ver_postgres() { if dpkg_installed "$PG_PKG"; then dpkg_version "$PG_PKG"; else echo "-"; fi; }
ok_postgres()  { dpkg_installed "$PG_PKG"; }
install_postgres() {
  install_key https://www.postgresql.org/media/keys/ACCC4CF8.asc "${KEYRING_DIR}/postgresql.asc" raw
  write_apt_list pgdg.list \
    "deb [signed-by=${KEYRING_DIR}/postgresql.asc] https://apt.postgresql.org/pub/repos/apt $(os_codename)-pgdg main"
  apt_install "$PG_PKG"
}

# --- MariaDB client (Ubuntu repo) ---------------------------------------------
ver_mariadb() { if dpkg_installed mariadb-client; then dpkg_version mariadb-client; else echo "-"; fi; }
ok_mariadb()  { dpkg_installed mariadb-client; }
install_mariadb() { apt_install mariadb-client; }

# --- Terraform (HashiCorp apt repo) --------------------------------------------
ver_terraform() { ver_cmd terraform version; }
ok_terraform()  { [[ "$(ver_terraform)" != "-" ]]; }
install_terraform() {
  install_key https://apt.releases.hashicorp.com/gpg "${KEYRING_DIR}/hashicorp-archive-keyring.gpg" dearmor
  write_apt_list hashicorp.list \
    "deb [arch=$(dpkg --print-architecture) signed-by=${KEYRING_DIR}/hashicorp-archive-keyring.gpg] https://apt.releases.hashicorp.com $(os_codename) main"
  apt_install terraform
}

# --- pre-commit via uv tool ----------------------------------------------------
ver_precommit() { ver_cmd pre-commit --version; }
ok_precommit()  { [[ "$(ver_precommit)" != "-" ]]; }
install_precommit() {
  command -v uv >/dev/null 2>&1 || { fail "uv not available; cannot install pre-commit."; exit 1; }
  uv tool install pre-commit
}

# ----------------------------------------------------------------------------
# Runner
# ----------------------------------------------------------------------------
run_tool() { # <suffix> <label> <expected>
  local t=$1 label=$2 expected=$3 found st rc
  if "ok_${t}"; then
    ok "${label}: $("ver_${t}")"
    add_result "$label" "$expected" "$("ver_${t}")" OK
    return 0
  fi
  found=$("ver_${t}")
  if (( CHECK )); then
    if [[ "$found" == "-" ]]; then st=MISSING; else st=WRONG; fi
    fail "${label}: found '${found}', expected ${expected} (or its PATH/rc line is absent)"
    add_result "$label" "$expected" "$found" "$st"
    return 0
  fi
  log "${label}: found '${found}', expected ${expected}; installing"
  set +e
  ( set -e; "install_${t}" )
  rc=$?
  set -e
  setup_env
  if (( rc == 0 )) && "ok_${t}"; then
    add_result "$label" "$expected" "$("ver_${t}")" INSTALLED
  else
    fail "${label}: install step failed (exit ${rc}); continuing with the other steps"
    add_result "$label" "$expected" "$("ver_${t}")" FAILED
  fi
}

# ----------------------------------------------------------------------------
# Environment checks (never install anything)
# ----------------------------------------------------------------------------
check_docker() {
  local dv="" dc="" st=OK
  if ! command -v docker >/dev/null 2>&1; then
    st=FAILED
  else
    timeout 30 docker version >/dev/null 2>&1 || st=FAILED
    timeout 30 docker compose version >/dev/null 2>&1 || st=FAILED
  fi
  if [[ "$st" == OK ]]; then
    dv=$(timeout 30 docker version --format '{{.Server.Version}}' 2>/dev/null || true)
    dc=$(timeout 30 docker compose version --short 2>/dev/null || true)
    ok "docker: engine ${dv:-?}, compose ${dc:-?}"
    add_result "docker + compose" "working" "engine ${dv:-?} / compose ${dc:-?}" OK
  else
    fail "docker: 'docker version' and/or 'docker compose version' do not work in this distro."
    cat >&2 <<'EOF'
       Fix: Docker comes from Docker Desktop, not from Ubuntu. On Windows:
         Docker Desktop -> Settings -> Resources -> WSL integration -> enable Ubuntu-24.04
       then Apply & restart, and make sure Docker Desktop is running. Re-run this script
       with --check to confirm. Do NOT apt install docker.io / docker-ce inside Ubuntu.
EOF
    add_result "docker + compose" "working" "not working" FAILED
  fi
}

check_system() {
  local free_gb mem_kb mem_gb
  free_gb=$(df -BG --output=avail / 2>/dev/null | awk 'NR==2 {gsub(/[^0-9]/, "", $1); print $1}')
  free_gb=${free_gb:-0}
  if (( free_gb < MIN_DISK_GB )); then
    warn "Free disk on / is ${free_gb} GB (< ${MIN_DISK_GB} GB). Images, node_modules and Postgres data need room."
    add_result "free disk on /" ">= ${MIN_DISK_GB} GB" "${free_gb} GB" WARN
  else
    ok "free disk on /: ${free_gb} GB"
    add_result "free disk on /" ">= ${MIN_DISK_GB} GB" "${free_gb} GB" OK
  fi

  mem_kb=$(awk '/^MemTotal:/ {print $2}' /proc/meminfo)
  mem_gb=$(awk -v k="${mem_kb:-0}" 'BEGIN {printf "%.1f", k / 1048576}')
  if (( ${mem_kb:-0} < MIN_MEM_GB * 1048576 )); then
    warn "WSL sees ${mem_gb} GB RAM (< ${MIN_MEM_GB} GB). Copy infra/scripts/wslconfig.example to %UserProfile%\\.wslconfig, then run 'wsl --shutdown' from Windows."
    add_result "memory visible to WSL" ">= ${MIN_MEM_GB} GB" "${mem_gb} GB" WARN
  else
    ok "memory visible to WSL: ${mem_gb} GB"
    add_result "memory visible to WSL" ">= ${MIN_MEM_GB} GB" "${mem_gb} GB" OK
  fi

  case "$PWD" in
    /mnt/*)
      warn "Current directory is under /mnt/ (Windows drive). Keep the repo in the Linux filesystem, e.g. ~/src, for speed and correct file watching."
      add_result "repo location" "Linux fs (e.g. ~/src)" "under /mnt/" WARN ;;
    *)
      ok "current directory is in the Linux filesystem"
      add_result "repo location" "Linux fs (e.g. ~/src)" "Linux fs" OK ;;
  esac
}

preflight() {
  # Record Windows drive entries before setup_env strips them.
  local p win_path=0
  local -a orig_parts=()
  IFS=: read -r -a orig_parts <<<"${PATH:-}" || true
  for p in "${orig_parts[@]+"${orig_parts[@]}"}"; do
    case "$p" in
      /mnt/[a-z]|/mnt/[a-z]/*) win_path=1 ;;
      *) ;;
    esac
  done

  if (( EUID == 0 )); then
    die "Run as your normal user, not root (the script uses sudo where needed)."
  fi
  if ! grep -qi microsoft /proc/version 2>/dev/null; then
    warn "This does not look like WSL2; the script targets WSL2 Ubuntu ${UBUNTU_VERSION}."
  fi
  local vid=""
  vid=$( ( . /etc/os-release 2>/dev/null; printf '%s' "${VERSION_ID:-}" ) ) || vid=""
  if [[ "$vid" != "$UBUNTU_VERSION" ]]; then
    warn "Ubuntu ${vid:-unknown} detected; ${UBUNTU_VERSION} is the supported release."
  fi
  if [[ "$(uname -m)" != "x86_64" ]]; then
    warn "Architecture is $(uname -m); the Go and AWS CLI steps need x86_64."
  fi
  if (( win_path )); then
    warn "Windows PATH is appended inside WSL (appendWindowsPath). The script ignores it, but your shells and Claude Code will still see Windows node/npm/corepack. Recommended: add '[interop]' and 'appendWindowsPath=false' to /etc/wsl.conf, then run 'wsl --shutdown' from Windows."
    add_result "windows PATH interop" "off (appendWindowsPath=false)" "on" WARN
  else
    add_result "windows PATH interop" "off (appendWindowsPath=false)" "off" OK
  fi
}

print_summary() {
  local i
  echo
  echo "================ P2P Control Tower toolchain summary ================"
  printf '%-22s %-26s %-30s %s\n' "TOOL" "EXPECTED" "FOUND" "STATUS"
  printf '%-22s %-26s %-30s %s\n' "----" "--------" "-----" "------"
  for i in "${!R_NAME[@]}"; do
    printf '%-22s %-26s %-30s %s\n' "${R_NAME[$i]}" "${R_EXPECT[$i]}" "${R_FOUND[$i]}" "${R_STATUS[$i]}"
  done
  echo "====================================================================="
  if [[ -f "$WORK/bashrc_changed" ]]; then
    log "~/.bashrc was updated. Open a new shell or run: source ~/.bashrc"
  fi
  log "Not configured by this script (do these yourself): git user.name/email, 'gh auth login', AWS profile/credentials."
  if (( FAIL_COUNT > 0 )); then
    fail "${FAIL_COUNT} item(s) missing, wrong or failed; ${WARN_COUNT} warning(s)."
    if (( CHECK )); then
      fail "Run without --check to install what is missing."
    fi
  else
    ok "All checks passed; ${WARN_COUNT} warning(s)."
  fi
}

# ----------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------
main() {
  local arg
  for arg in "$@"; do
    case "$arg" in
      --check) CHECK=1 ;;
      -h|--help) usage; exit 0 ;;
      *) usage >&2; exit 2 ;;
    esac
  done

  WORK=$(mktemp -d)
  trap cleanup EXIT
  trap 'exit 130' INT TERM

  preflight
  setup_env

  if (( CHECK )); then
    log "Check mode: nothing will be installed or modified."
  else
    command -v sudo >/dev/null 2>&1 || die "sudo is required."
    log "Requesting sudo once up front (needed for apt and /usr/local)."
    sudo -v || die "sudo authentication failed."
  fi

  run_tool apt        "apt basics"      "${#APT_PKGS[@]} packages"
  run_tool python     "python3"         "${PY_MINOR}.x"
  run_tool uv         "uv"              "any (official installer)"
  run_tool fnm        "fnm"             "any (official script)"
  run_tool node       "node"            "${NODE_MAJOR}.x"
  run_tool pnpm       "pnpm (corepack)" "corepack shim"
  run_tool go         "go"              "${GO_MINOR}.x"
  run_tool gh         "gh"              "any (cli.github.com)"
  run_tool aws        "aws cli"         "2.x"
  run_tool postgres   "psql client ${PG_MAJOR}" "postgresql-client-${PG_MAJOR}"
  run_tool mariadb    "mariadb-client"  "Ubuntu repo"
  run_tool terraform  "terraform"       "any (HashiCorp apt)"
  run_tool precommit  "pre-commit"      "any (uv tool)"
  check_docker
  check_system
  print_summary

  if (( FAIL_COUNT > 0 )); then
    exit 1
  fi
}

main "$@"
