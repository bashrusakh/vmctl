#!/usr/bin/env bash
set -euo pipefail

ENV_FILE="install.env"
DRY_RUN_ARG=""

while [ $# -gt 0 ]; do
  case "$1" in
    --env)
      ENV_FILE="$2"
      shift 2
      ;;
    --dry-run)
      DRY_RUN_ARG="1"
      shift
      ;;
    -h|--help)
      echo "Usage: sudo $0 --env ./install.env [--dry-run]"
      exit 0
      ;;
    *)
      echo "ERROR: unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/load-env.sh
source "$SCRIPT_DIR/lib/load-env.sh"

load_env_file "$ENV_FILE"
if [ -n "$DRY_RUN_ARG" ]; then
  DRY_RUN="1"
fi
validate_env_common
detect_vmctl_host_ip

die() { echo "ERROR: $*" >&2; exit 1; }
log() { echo "[install-full-stack] $*"; }

[ "$(id -u)" = "0" ] || die "Run as root on the vmctl host"

LOG_FILE="/var/log/vmctl-install.log"
if touch "$LOG_FILE" 2>/dev/null; then
  chmod 600 "$LOG_FILE" || true
  if [ -n "${BASH_VERSION:-}" ]; then
    exec > >(tee -a "$LOG_FILE") 2>&1
  else
    exec >>"$LOG_FILE" 2>&1
  fi
fi

run() {
  if [ "${DRY_RUN:-0}" = "1" ]; then
    echo "[DRY-RUN] $*"
  else
    "$@"
  fi
}

run_sh() {
  if [ "${DRY_RUN:-0}" = "1" ]; then
    echo "[DRY-RUN] $*"
  else
    bash -c "$*"
  fi
}

# The PATH the runtime resolves the helper through.
#
# It is the PATH of the calls the installer makes as the runtime user. The
# interpreter of the runtime is not resolved through it: it is asked from the
# runtime user itself, with the command the runtime uses.
RUNTIME_PATH="/usr/local/bin:/usr/bin:/bin"

# The minimum supported Python version.
#
# The authority is the MIN_PYTHON_VERSION constant of the vmctl program: the
# installer reads it from the program when the program is available, so that
# the installer and the program cannot disagree about the version they
# support. The value below is the fallback for an installation that does not
# ship the program; the test suite proves that the fallback and the program
# name the same version.
VMCTL_MIN_PYTHON_VERSION="3.15"

# --- private temporary files -------------------------------------------------
#
# Temporary files are created inside a private, randomly named directory
# instead of a fixed path under /tmp. A fixed path lets any local user
# pre-create a symlink and have a root write land on a file of their choice,
# and with the default umask the files stay readable by every local user for
# as long as they exist.
INSTALL_TMPDIR=""
REMOTE_TMPDIR=""

# Remote command that creates a private temporary directory on the ESXi host.
# mktemp is used when it is available; the fallback creates the directory
# with mkdir, which never follows a symlink, using a random name taken from
# /dev/urandom.
REMOTE_MKTEMP_CMD='umask 077; d=$(mktemp -d /tmp/vmctl-bootstrap.XXXXXXXXXX 2>/dev/null); if [ -z "$d" ]; then r=$(od -An -tx1 -N16 /dev/urandom 2>/dev/null | tr -d " \n"); d=/tmp/vmctl-bootstrap.$r; mkdir "$d" || exit 1; fi; chmod 700 "$d" || exit 1; printf "%s\n" "$d"'

random_hex() {
  local out=""
  if [ -r /dev/urandom ] && command -v od >/dev/null 2>&1; then
    out="$(od -An -tx1 -N16 /dev/urandom 2>/dev/null | tr -d ' \n')"
  fi
  if [ -z "$out" ]; then
    out="$(date +%s 2>/dev/null || echo 0)-$$"
  fi
  printf '%s\n' "$out"
}

# Create a private temporary directory. The name is unpredictable and the
# mode is 0700, so no other local user can pre-create the path, list it or
# redirect a root write through a symlink.
make_private_tmpdir() {
  local parent="${TMPDIR:-/tmp}"
  local dir=""
  local attempt=0
  local candidate=""

  if command -v mktemp >/dev/null 2>&1; then
    dir="$(mktemp -d "$parent/vmctl-install.XXXXXXXXXX" 2>/dev/null)" || dir=""
  fi

  if [ -z "$dir" ]; then
    # Fallback for a host without mktemp. mkdir never follows a symlink, so a
    # pre-created path can only make the attempt fail, never redirect a write.
    while [ "$attempt" -lt 10 ]; do
      candidate="$parent/vmctl-install.$(random_hex)"
      if [ -z "$candidate" ]; then
        break
      fi
      if (umask 077 && mkdir "$candidate" 2>/dev/null); then
        dir="$candidate"
        break
      fi
      attempt=$((attempt + 1))
    done
  fi

  [ -n "$dir" ] || return 1
  chmod 700 "$dir" 2>/dev/null || return 1
  printf '%s\n' "$dir"
}

# Create an empty file with mode 0600 for a command to write into. A later
# redirect truncates the file without changing its mode.
create_private_file() {
  local dest="$1"
  ( umask 077; : > "$dest" )
  chmod 600 "$dest"
}

# Write stdin into a new file with mode 0600.
write_private_file() {
  local dest="$1"
  create_private_file "$dest"
  cat > "$dest"
}

# Write stdin into a file of the secrets directory.
#
# The secrets directory belongs to the runtime user, so the runtime user can
# put a symbolic link at the name of any file the installer writes there. A
# `>` redirect follows that link, and the root write of the installer would
# land on a file of the runtime user's choice.
#
# The content is written into a private directory of the installer and moved
# into place instead: a move renames the file over the name, so a symbolic
# link at the destination is replaced by the file and is never followed. The
# mode and the owner of the file are set by the caller, after the move.
write_secret_file() {
  local dest="$1"
  local dir=""
  local tmp=""

  dir="$(make_private_tmpdir)" || return 1
  tmp="$dir/${dest##*/}"
  ( umask 077; : > "$tmp" )
  cat > "$tmp"
  if ! mv "$tmp" "$dest"; then
    rm -rf "$dir"
    return 1
  fi
  rm -rf "$dir"
}

remove_install_tmpdir() {
  if [ -n "${INSTALL_TMPDIR:-}" ]; then
    rm -rf "$INSTALL_TMPDIR"
    INSTALL_TMPDIR=""
  fi
}

# Remove the private directory that was created on the ESXi host.
#
# The removal is confirmed: the directory is removed and then checked for
# absence. A removal that could not be carried out is retried, and a
# directory that is still there is reported as an error instead of being
# silently ignored - it holds the credentials of the bootstrap.
remove_remote_tmpdir() {
  local dir="${1:-}"
  [ -n "$dir" ] || return 0
  [ -n "${ESXI_ROOT_USER:-}" ] || return 0
  [ -n "${ESXI_HOST:-}" ] || return 0
  # The captured value becomes an operand of `rm -rf`, so it must be a
  # single plain absolute path. Anything else - a banner printed on the SSH
  # session's standard output, for example - is refused instead of being
  # passed on. The same rule is applied where the value is captured.
  case "$dir" in
    /*) ;;
    *)
      log "WARN: refusing to remove an unexpected remote path reported by $ESXI_HOST"
      return 1
      ;;
  esac
  case "$dir" in
    *[!A-Za-z0-9._/-]*|*//*|*/../*|*/..)
      log "WARN: refusing to remove an unexpected remote path reported by $ESXI_HOST"
      return 1
      ;;
  esac
  # The path is quoted for the shell that runs the command on the remote
  # host, so that it stays one operand of `rm -rf`. The value was checked
  # above, so it needs no escaping; the quoting is what keeps it one word
  # whatever the value looks like.
  local remote_cmd
  local remote_check
  local attempt
  local rc=0
  printf -v remote_cmd 'rm -rf %q' "$dir"
  # The check answers whether the directory is gone: the remote shell exits
  # 0 when the path is not there any more.
  printf -v remote_check 'test ! -e %q' "$dir"
  for attempt in 1 2 3; do
    if [ -n "${SSH_CMD_PREFIX:-}" ]; then
      run_sh "$SSH_CMD_PREFIX ssh ${ssh_opts[*]} '$ESXI_ROOT_USER@$ESXI_HOST' '$remote_cmd'" >/dev/null 2>&1 || rc=$?
    else
      ssh "${ssh_opts[@]}" "$ESXI_ROOT_USER@$ESXI_HOST" "$remote_cmd" >/dev/null 2>&1 || rc=$?
    fi
    if [ -n "${SSH_CMD_PREFIX:-}" ]; then
      run_sh "$SSH_CMD_PREFIX ssh ${ssh_opts[*]} '$ESXI_ROOT_USER@$ESXI_HOST' '$remote_check'" >/dev/null 2>&1 && return 0
    else
      ssh "${ssh_opts[@]}" "$ESXI_ROOT_USER@$ESXI_HOST" "$remote_check" >/dev/null 2>&1 && return 0
    fi
    log "WARN: could not remove the remote temporary directory $dir on $ESXI_HOST (attempt $attempt, status $rc)"
    if [ "$attempt" -lt 3 ]; then
      sleep 1
    fi
  done
  log "ERROR: the remote temporary directory $dir on $ESXI_HOST was not removed and still holds the bootstrap credentials; remove it by hand"
  return 1
}

# Remove the temporary files on success and on failure. The exit status of
# the failing command is preserved.
cleanup_temp_files() {
  local rc=$?
  trap - EXIT
  # The cleanup must never abort half-way: an unbound variable or a failing
  # ssh call would leave the credential file behind.
  set +e
  set +u
  unset ESXI_ROOT_PASS 2>/dev/null || true
  if [ -n "${REMOTE_TMPDIR:-}" ]; then
    remove_remote_tmpdir "$REMOTE_TMPDIR" || true
    REMOTE_TMPDIR=""
  fi
  remove_install_tmpdir || true
  exit "$rc"
}

rand_pass() {
  # ESXi account passwords must be reasonably short; target 16 chars from safe set.
  openssl rand -base64 18 | tr -dc 'A-Za-z0-9@#%+=:._-' | head -c 16
}

find_govc_bin() {
  if command -v govc >/dev/null 2>&1; then
    command -v govc
    return 0
  fi
  [ -x /usr/local/bin/govc ] && { echo /usr/local/bin/govc; return 0; }
  [ -x /usr/bin/govc ] && { echo /usr/bin/govc; return 0; }
  return 1
}

install_packages() {
  log "Installing local dependencies"

  if command -v dnf >/dev/null 2>&1; then
    run dnf install -y python3 python3-pip jq openssh-clients sshpass tar gzip curl rsync openssl
  elif command -v apt-get >/dev/null 2>&1; then
    run apt-get update
    run apt-get install -y python3 python3-pip jq openssh-client sshpass tar gzip curl rsync openssl
  else
    die "Unsupported distro: no dnf or apt-get"
  fi
}

# The minimum supported Python version, as `major.minor`.
#
# The version is read from the vmctl program when the program is available:
# the program defines the baseline its own syntax needs, and the installer
# follows it. The program is looked up in the installed location first and in
# the source tree of the installer second.
required_python_version() {
  local program=""
  local version=""

  for program in "$APP_DIR/bin/vmctl" "$SCRIPT_DIR/../bin/vmctl"; do
    [ -f "$program" ] || continue
    version="$(program_min_python_version "$program" || true)"
    if [ -n "$version" ]; then
      printf '%s\n' "$version"
      return 0
    fi
  done

  printf '%s\n' "$VMCTL_MIN_PYTHON_VERSION"
}

# The MIN_PYTHON_VERSION constant of a vmctl program, as `major.minor`.
#
# The constant is read with the parser of the standard library, so that the
# reading does not depend on the formatting of the file, and so that the
# program is not imported: importing it needs PyYAML, which may not be
# installed yet.
program_min_python_version() {
  local program="$1"
  local interpreter=""
  local version=""

  for interpreter in python3 "${PYTHON_BIN:-}"; do
    [ -n "$interpreter" ] || continue
    command -v "$interpreter" >/dev/null 2>&1 || continue
    version="$("$interpreter" - "$program" 2>/dev/null <<'PY'
import ast
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    tree = ast.parse(handle.read(), filename=sys.argv[1])

for node in tree.body:
    if not isinstance(node, ast.Assign):
        continue
    for target in node.targets:
        if isinstance(target, ast.Name) and target.id == "MIN_PYTHON_VERSION":
            value = ast.literal_eval(node.value)
            print("%d.%d" % (value[0], value[1]))
            sys.exit(0)

sys.exit(1)
PY
)" || true
    if [ -n "$version" ]; then
      printf '%s\n' "$version"
      return 0
    fi
  done

  return 1
}

# The python3 the runtime user resolves.
#
# It is asked from the runtime user, with the command the runtime itself
# uses: the runtime starts the program through `python3`, so the interpreter
# that matters is the one the runtime user resolves, and not the one the
# installer happens to run under. The path of the interpreter is asked from
# the interpreter itself, so that the installer and the runtime always use
# the same one.
runtime_python() {
  local interpreter=""

  interpreter="$(sudo -u "$VMCTL_USER" python3 -c 'import sys; print(sys.executable)' 2>/dev/null || true)"
  [ -n "$interpreter" ] || return 1

  printf '%s\n' "$interpreter"
}

# The version of an interpreter, as `major.minor`.
python_version() {
  local interpreter="$1"

  "$interpreter" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || return 1
}

# Whether a version is at least another one.
version_at_least() {
  local version="$1"
  local required="$2"
  local version_major="${version%%.*}"
  local version_minor="${version##*.}"
  local required_major="${required%%.*}"
  local required_minor="${required##*.}"

  if [ "$version_major" -gt "$required_major" ]; then
    return 0
  fi
  if [ "$version_major" -eq "$required_major" ] && [ "$version_minor" -ge "$required_minor" ]; then
    return 0
  fi

  return 1
}

# Select the Python interpreter the installer and the runtime use.
#
# The interpreter has to satisfy the baseline of the tool: an interpreter that
# is older than it cannot run the tool at all, and the installer must not go
# on and report a successful installation of a tool that cannot start.
#
# The interpreter that is selected is the one the runtime user resolves,
# because the runtime starts the tool through `python3`. When that
# interpreter does not satisfy the baseline, the installer stops and names
# what has to be installed. It cannot select another interpreter instead:
# the runtime starts the program through `python3`, so an interpreter that
# is not the one the runtime user resolves could not be used by the runtime
# at all.
select_python_interpreter() {
  local required=""
  local interpreter=""
  local version=""

  required="$(required_python_version)"
  interpreter="$(runtime_python || true)"

  if [ -z "$interpreter" ]; then
    if [ "${DRY_RUN:-0}" = "1" ]; then
      # A dry run does not create the runtime user, so the interpreter of the
      # runtime cannot be asked for. The dry run goes on with the plan and
      # says that it could not ask.
      PYTHON_BIN="python3"
      export PYTHON_BIN
      log "WARN: the runtime user does not exist yet, so the interpreter of the runtime could not be asked for; the tool needs Python $required or newer"
      return 0
    fi
    die "The python3 of the runtime user $VMCTL_USER could not be found. The runtime starts the program through 'python3', so the runtime user has to resolve one: check that python3 is installed and that 'sudo -u $VMCTL_USER python3' works, then re-run the installer."
  fi

  version="$(python_version "$interpreter" || true)"
  if [ -z "$version" ]; then
    die "The interpreter $interpreter could not be run. The tool needs Python $required or newer; install a supported interpreter and re-run the installer."
  fi

  if ! version_at_least "$version" "$required"; then
    die "The python3 of the runtime user is $version ($interpreter), but the tool needs Python $required or newer. Install a supported interpreter (for example 'dnf module install -y python:3.15' on Enterprise Linux, or 'apt-get install -y python3.15' on Debian) and make it the python3 that the runtime user resolves, then re-run the installer."
  fi

  PYTHON_BIN="$interpreter"
  export PYTHON_BIN
  log "Using the Python interpreter $PYTHON_BIN ($version); the tool needs Python $required or newer"
}

# Whether the runtime user can import the dependency of the tool.
#
# The check runs as the runtime user, with the interpreter of the runtime: a
# dependency that only root can import is of no use to the runtime.
runtime_can_import_yaml() {
  [ "${DRY_RUN:-0}" = "1" ] && return 0

  sudo -u "$VMCTL_USER" python3 -c 'import yaml' >/dev/null 2>&1
}

# Install the dependency of the tool from the package of the distribution.
#
# The package installs into the site-packages of the system interpreter, which
# every user shares, so the runtime user can import the dependency without
# pip and without the user site of root. It is also the strategy that works
# on a system whose Python is externally managed (PEP 668), because it is not
# a pip install at all.
install_distro_dependency() {
  if command -v dnf >/dev/null 2>&1; then
    if run dnf install -y python3-pyyaml; then
      return 0
    fi
    return 1
  fi

  if command -v apt-get >/dev/null 2>&1; then
    if run apt-get install -y python3-yaml; then
      return 0
    fi
    return 1
  fi

  return 1
}

# Install the dependency of the tool with pip.
#
# The strategies are tried in this order:
#
#   1. `--break-system-packages`, as root. It installs into the site-packages
#      of the system interpreter, and the flag is what a system whose Python
#      is externally managed (PEP 668) needs. A pip that does not know the
#      flag refuses the command, and the next strategy is tried.
#   2. `--user`, as the runtime user. It installs into the user site of the
#      runtime user, which is on the import path of the runtime user and
#      needs no change of the system. A system whose Python is externally
#      managed refuses it.
#   3. without a flag, as root. It is the last resort for a pip that knows
#      neither the flag nor PEP 668.
install_dependency_with_pip() {
  local interpreter="$1"

  if run "$interpreter" -m pip install --break-system-packages pyyaml; then
    return 0
  fi

  if run sudo -u "$VMCTL_USER" "$interpreter" -m pip install --user pyyaml; then
    return 0
  fi

  if run "$interpreter" -m pip install pyyaml; then
    return 0
  fi

  return 1
}

# Install the dependency of the tool for the runtime user.
#
# The dependency has to be importable by the interpreter of the runtime user,
# because the runtime user is the one that runs the tool. The user site of
# root is not on the import path of the runtime user, so the dependency is
# never installed there.
#
# Every strategy is idempotent: a dependency that is already importable is
# not installed at all, and a package that is already installed is installed
# again by the package manager without a change.
install_runtime_dependency() {
  local interpreter="${PYTHON_BIN:-}"

  [ -n "$interpreter" ] || die "The Python interpreter was not selected"

  log "Installing the dependency of the tool for $interpreter"

  if runtime_can_import_yaml "$interpreter"; then
    log "The dependency is already importable by the runtime user"
    return 0
  fi

  if install_distro_dependency && runtime_can_import_yaml "$interpreter"; then
    log "The dependency was installed from the package of the distribution"
    return 0
  fi

  if install_dependency_with_pip "$interpreter" && runtime_can_import_yaml "$interpreter"; then
    log "The dependency was installed with pip"
    return 0
  fi

  die "The dependency of the tool (PyYAML) is not importable by the runtime user with $interpreter. Install it for that interpreter (for example 'dnf install python3-pyyaml', 'apt-get install python3-yaml', or '$interpreter -m pip install pyyaml') and re-run the installer."
}

# Select the interpreter of the runtime and install the dependency of the
# tool for it.
#
# The step runs after the runtime user exists, because the interpreter and
# the dependency are the ones of the runtime user: the runtime user is the
# one that runs the tool.
setup_python_runtime() {
  select_python_interpreter
  install_runtime_dependency
}

install_govc() {
  log "Checking govc"

  if command -v govc >/dev/null 2>&1; then
    govc version || true
    return 0
  fi

  arch="$(uname -m)"
  case "$arch" in
    x86_64|amd64) govc_arch="x86_64" ;;
    aarch64|arm64) govc_arch="arm64" ;;
    *) die "Unsupported arch for govc auto-install: $arch" ;;
  esac

  os="$(uname -s)"
  [ "$os" = "Linux" ] || die "Only Linux is supported by this installer"

  tmp="$INSTALL_TMPDIR/govc.tar.gz"
  url="https://github.com/vmware/govmomi/releases/latest/download/govc_Linux_${govc_arch}.tar.gz"

  log "Downloading govc from $url"
  create_private_file "$tmp"
  run curl -fsSL -o "$tmp" "$url"
  run tar -C /usr/local/bin -xzf "$tmp" govc
  run chmod +x /usr/local/bin/govc
  # sudo secure_path often excludes /usr/local/bin; install compatibility wrapper in /usr/bin.
  wrapper="$INSTALL_TMPDIR/govc-wrapper.sh"
  create_private_file "$wrapper"
  cat > "$wrapper" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
if [ "${1:-}" = "about" ]; then
  shift
  exec /usr/local/bin/govc version "$@"
fi
exec /usr/local/bin/govc "$@"
EOF
  run cp "$wrapper" /usr/bin/govc
  run chmod 755 /usr/bin/govc
  if command -v govc >/dev/null 2>&1; then
    govc version || true
  fi
}

create_local_users() {
  log "Creating local group/user"

  getent group "$VMCTL_GROUP" >/dev/null || run groupadd --system "$VMCTL_GROUP"

  if ! id "$VMCTL_USER" >/dev/null 2>&1; then
    run useradd --system --create-home --home-dir "$APP_DIR" --shell /sbin/nologin --gid "$VMCTL_GROUP" "$VMCTL_USER"
  fi

  id "$AGENT_USER" >/dev/null 2>&1 || die "The agent user does not exist: $AGENT_USER"

  run mkdir -p "$APP_DIR"/{bin,config,state/{pending,active,deleted,failed},locks/vm,templates,logs,secrets,tmp}
  run chown -R "$VMCTL_USER:$VMCTL_GROUP" "$APP_DIR"
  run chmod 750 "$APP_DIR"
  run chmod 750 "$APP_DIR/bin" "$APP_DIR/state" "$APP_DIR/logs"
  run chmod 700 "$APP_DIR/secrets"
}

generate_keys_and_passwords() {
  log "Generating SSH key and ESXi passwords"

  ensure_helper_keypair "$APP_DIR/secrets/vmctl_ssh_key"

  # The guest-login keypair of the VMs that are created: the PUBLIC half is
  # installed in the guest, the PRIVATE half is used for the readiness check.
  # It is a keypair of its own: the vmctl -> ESXi helper keypair above must
  # never reach a guest.
  #
  # When the installer environment names a guest keypair, that one is used
  # and nothing is generated here.
  if [ -z "${GUEST_SSH_KEY_FILE:-}" ]; then
    ensure_guest_keypair "$APP_DIR/secrets/guest_ssh_key"
  fi

  if [ -z "${API_PASS:-}" ]; then
    API_PASS="$(rand_pass)"
  fi

  if [ -z "${SSH_PASS:-}" ]; then
    SSH_PASS="$(rand_pass)"
  fi

  write_secret_file "$APP_DIR/secrets/generated-passwords.txt" <<EOF
API_USER=$API_USER
API_PASS=$API_PASS
SSH_USER=$SSH_USER
SSH_PASS=$SSH_PASS
EOF

  run chmod 600 "$APP_DIR/secrets/generated-passwords.txt"
  run chown "$VMCTL_USER:$VMCTL_GROUP" "$APP_DIR/secrets/generated-passwords.txt"
}

# The vmctl -> ESXi helper keypair.
#
# The keypair is the identity of the vmctl runner on the ESXi host: the
# PUBLIC half is installed in the authorized_keys of the ESXi user, the
# PRIVATE half is used for the helper calls. It is a keypair of its own: the
# guest-login keypair of the VMs that are created must never reach the ESXi
# host.
#
# An existing keypair is kept: a valid private key is never replaced, because
# the public half of it is already installed on the ESXi host, and a new
# identity would have to be installed there again. The public half is rebuilt
# from the private key when it is missing, and when it does not match the
# private key.
ensure_helper_keypair() {
  local key="$1"
  local derived=""
  local derived_type=""
  local derived_blob=""
  local current_type=""
  local current_blob=""

  if [ ! -f "$key" ]; then
    log "No helper key at $key; a new keypair is generated"
    generate_helper_keypair "$key"
    return 0
  fi

  derived="$(derive_public_key "$key" || true)"
  if [ -z "$derived" ]; then
    # The private key cannot be read: it is not an identity that can
    # authenticate anywhere. It is replaced, because an unusable key would
    # leave the helper access broken while the installer reported a
    # successful installation.
    log "The helper key $key is not a usable private key; a new keypair is generated"
    generate_helper_keypair "$key"
    return 0
  fi

  derived_type="$(printf '%s\n' "$derived" | awk '{print $1}')"
  derived_blob="$(printf '%s\n' "$derived" | awk '{print $2}')"

  if [ "$derived_type" = "ssh-ed25519" ]; then
    # ESXi host is in FIPS mode and rejects ed25519 keys.
    log "The helper key $key is an ed25519 key and the ESXi host may be in FIPS mode; a new RSA keypair is generated"
    generate_helper_keypair "$key"
    return 0
  fi

  # The private key is usable, so it is kept. The public half is the part
  # that can be out of step with it: it is missing on a host where it was
  # deleted, and it is stale when it belongs to another key.
  current_type="$(awk 'NR == 1 {print $1}' "$key.pub" 2>/dev/null || true)"
  current_blob="$(awk 'NR == 1 {print $2}' "$key.pub" 2>/dev/null || true)"

  if [ -n "$current_blob" ] && [ "$current_type" = "$derived_type" ] && [ "$current_blob" = "$derived_blob" ]; then
    log "The helper keypair $key is valid and is kept"
  else
    if [ -f "$key.pub" ]; then
      log "The public half $key.pub does not match the private key; it is rebuilt from the private key"
    else
      log "The public half $key.pub is missing; it is rebuilt from the private key"
    fi
    write_helper_public_key "$key.pub" "$derived_type" "$derived_blob"
  fi

  run chmod 600 "$key"
  run chmod 644 "$key.pub"
}

# Generate the vmctl -> ESXi helper keypair.
#
# The keypair is created by the runtime user, because the runtime user is the
# one that uses the private half, and it is created without a passphrase,
# because the helper calls are not interactive.
generate_helper_keypair() {
  local key="$1"

  run rm -f "$key" "$key.pub"
  run sudo -u "$VMCTL_USER" ssh-keygen -t rsa -b 3072 -f "$key" -N "" -C "vmctl@$(hostname)"
}

# The public key of a private key.
#
# `ssh-keygen -y` derives the public key from the private key. The private
# key is probed through a private copy with mode 0600, because `ssh-keygen`
# refuses to read a private key whose permissions are too open, and the
# installer sets the mode of the key only later. The passphrase is passed as
# the empty string, so a passphrase protected key fails at once instead of
# blocking the installer on a prompt.
derive_public_key() {
  local key_path="$1"
  local probe_dir=""
  local probe_key=""
  local derived=""

  probe_dir="$(make_private_tmpdir)" || return 1
  probe_key="$probe_dir/probe_key"

  if ! cp "$key_path" "$probe_key" 2>/dev/null; then
    rm -rf "$probe_dir"
    return 1
  fi
  chmod 600 "$probe_key" 2>/dev/null || true

  derived="$(ssh-keygen -y -P "" -f "$probe_key" 2>/dev/null || true)"
  rm -rf "$probe_dir"

  [ -n "$derived" ] || return 1
  printf '%s\n' "$derived"
}

# Write the public half of a keypair.
#
# The file is written from the public key that was derived from the private
# key, so that the two halves always belong together. The comment and the
# mode are the ones of a generated keypair.
#
# The comment names the owner of the keypair, so that the two keypairs of the
# installation stay apart in the files: the vmctl -> ESXi helper keypair and
# the guest-login keypair are written by the same function, with their own
# comment.
write_helper_public_key() {
  local path="$1"
  local key_type="$2"
  local blob="$3"
  local comment="${4:-vmctl@$(hostname)}"

  if [ "${DRY_RUN:-0}" = "1" ]; then
    echo "[DRY-RUN] rebuild the public half $path from the private key"
    return 0
  fi

  printf '%s %s %s\n' "$key_type" "$blob" "$comment" | write_secret_file "$path"
  chmod 644 "$path"
  chown "$VMCTL_USER:$VMCTL_GROUP" "$path"
}

# The guest-login keypair of the VMs that are created.
#
# The keypair is the login of the operator in the guest: the PUBLIC half is
# installed in the authorized_keys of the guest user, the PRIVATE half is
# used for the SSH access to the guest and for the readiness check of a
# create. It is a keypair of its own: the vmctl -> ESXi helper keypair above
# must never reach a guest, and the guest-login keypair must never reach the
# ESXi host.
#
# The rule is the rule of the helper keypair: a valid keypair is never
# rotated, the public half is rebuilt from the private key when it is missing
# or stale, and a private key that cannot be read is replaced.
ensure_guest_keypair() {
  local key="$1"
  local derived=""
  local derived_type=""
  local derived_blob=""
  local current_type=""
  local current_blob=""

  if [ ! -f "$key" ]; then
    log "No guest key at $key; a new keypair is generated"
    generate_guest_keypair "$key"
    return 0
  fi

  derived="$(derive_public_key "$key" || true)"
  if [ -z "$derived" ]; then
    # The private key cannot be read: it is not an identity that can
    # authenticate anywhere, and the readiness check of a create needs it.
    log "The guest key $key is not a usable private key; a new keypair is generated"
    generate_guest_keypair "$key"
    return 0
  fi

  derived_type="$(printf '%s\n' "$derived" | awk '{print $1}')"
  derived_blob="$(printf '%s\n' "$derived" | awk '{print $2}')"

  # The private key is usable, so it is kept. The public half is the part
  # that can be out of step with it: it is missing on a host where it was
  # deleted, and it is stale when it belongs to another key.
  current_type="$(awk 'NR == 1 {print $1}' "$key.pub" 2>/dev/null || true)"
  current_blob="$(awk 'NR == 1 {print $2}' "$key.pub" 2>/dev/null || true)"

  if [ -n "$current_blob" ] && [ "$current_type" = "$derived_type" ] && [ "$current_blob" = "$derived_blob" ]; then
    log "The guest keypair $key is valid and is kept"
  else
    if [ -f "$key.pub" ]; then
      log "The public half $key.pub does not match the private key; it is rebuilt from the private key"
    else
      log "The public half $key.pub is missing; it is rebuilt from the private key"
    fi
    write_helper_public_key "$key.pub" "$derived_type" "$derived_blob" "vmctl-guest@$(hostname)"
  fi

  run chmod 600 "$key"
  run chmod 644 "$key.pub"
}

# Generate the guest-login keypair.
#
# The keypair is created by the runtime user, because the runtime user is the
# one that reads the private half for the readiness check of a create, and it
# is created without a passphrase, because the readiness check is not
# interactive.
generate_guest_keypair() {
  local key="$1"

  run rm -f "$key" "$key.pub"
  run sudo -u "$VMCTL_USER" ssh-keygen -t rsa -b 3072 -f "$key" -N "" -C "vmctl-guest@$(hostname)"
}

write_local_config() {
  log "Writing vmctl config and env"

  # The guest user and the guest-login key of the VMs that are created.
  # They are the fallback of `--user` and of `--ssh-key-file`, so that a
  # create needs only the name and the template.
  GUEST_USER="${GUEST_USER:-vmctl}"
  GUEST_SSH_KEY_FILE="${GUEST_SSH_KEY_FILE:-$APP_DIR/secrets/guest_ssh_key.pub}"
  echo "$GUEST_USER" | grep -Eq '^[a-z_][a-z0-9_-]{0,31}$' \
    || die "Invalid GUEST_USER: $GUEST_USER (expected a Linux account name)"

  write_secret_file "$APP_DIR/secrets/esxi.env" <<EOF
export ESXI_HOST='$ESXI_HOST'
export ESXI_USER='$SSH_USER'
export ESXI_SSH_PORT='22'
export ESXI_SSH_KEY='$APP_DIR/secrets/vmctl_ssh_key'

export GOVC_URL='https://$ESXI_HOST/sdk'
export GOVC_USERNAME='$API_USER'
export GOVC_PASSWORD='$API_PASS'
export GOVC_INSECURE=$GOVC_INSECURE
export GOVC_DATASTORE='$DEFAULT_DATASTORE'
export GOVC_NETWORK='$DEFAULT_NETWORK'
EOF

  chmod 600 "$APP_DIR/secrets/esxi.env"
  chown "$VMCTL_USER:$VMCTL_GROUP" "$APP_DIR/secrets/esxi.env"

  export APP_DIR DEFAULT_DATASTORE DATASTORES DEFAULT_NETWORK ALLOWED_NETWORKS VMCTL_TEMPLATES_JSON
  export MAX_CPU MAX_RAM_MB MAX_DISK_GB MAX_VMS_TOTAL MAX_VMS_PER_REQUEST
  export PROTECTED_VMS SSH_USER ESXI_HOST VM_DISK_FORMAT
  export GUEST_USER GUEST_SSH_KEY_FILE

  # The configuration is rendered by the one renderer of the tool:
  # `render_cfg_from_install_env()` of `bin/vmctl`. The tool
  # `tools/render_vmctl_config.py` delegates to it, so the installer, the
  # tool and the drift check of the tool cannot disagree about the
  # configuration: a change of the schema reaches every one of them at
  # once. The installer does not render the configuration itself.
  renderer="$SCRIPT_DIR/../tools/render_vmctl_config.py"
  [ -f "$renderer" ] || die "The configuration renderer $renderer is missing: the installer renders the configuration with the renderer of the tool and cannot run without it."

  yaml_tmp="$INSTALL_TMPDIR/vmctl.yaml"
  create_private_file "$yaml_tmp"
  "$PYTHON_BIN" "$renderer" > "$yaml_tmp"

  mv "$yaml_tmp" "$APP_DIR/config/vmctl.yaml"
  chmod 640 "$APP_DIR/config/vmctl.yaml"
  chown "$VMCTL_USER:$VMCTL_GROUP" "$APP_DIR/config/vmctl.yaml"
}

install_sudoers() {
  log "Installing sudoers rule"

  # The name of the file and the user of the rule are the ones of the
  # full-stack installation: the rule lets the agent user run the tool as the
  # runtime user and nothing else.
  sudoers="/etc/sudoers.d/vmctl"

  cat > "$sudoers" <<EOF
# Allow the agent user to run only vmctl as vmctl-runner.
$AGENT_USER ALL=($VMCTL_USER) NOPASSWD: $APP_DIR/bin/vmctl *
EOF

  chmod 440 "$sudoers"
  visudo -cf "$sudoers"
}

verify_vmctl_source_tree() {
  [ -x "$APP_DIR/bin/vmctl" ] || die "vmctl executable not found at $APP_DIR/bin/vmctl; deploy the complete release tree to /opt/vmctl before running the installer"
  [ -f "$APP_DIR/bin/legacy_direct_esxi.py" ] || die "vmctl companion module not found at $APP_DIR/bin/legacy_direct_esxi.py; deploy the complete release tree to /opt/vmctl"
  [ -f "$SCRIPT_DIR/../tools/render_vmctl_config.py" ] || die "Configuration renderer not found in the release tree"
}

build_esxi_ssh_cmd_prefix() {
  SSH_CMD_PREFIX=""
  SCP_CMD_PREFIX=""
  if [ -n "${ESXI_ROOT_SSH_KEY:-}" ]; then
    return 0
  fi
  if [ -n "${ESXI_ROOT_PASS:-}" ]; then
    command -v sshpass >/dev/null 2>&1 || die "sshpass is required when ESXI_ROOT_PASS is set"
    SSH_CMD_PREFIX="sshpass -p '$ESXI_ROOT_PASS'"
    SCP_CMD_PREFIX="sshpass -p '$ESXI_ROOT_PASS'"
  fi
}

prompt_esxi_root_pass_if_needed() {
  [ "${DRY_RUN:-0}" = "1" ] && return 0
  [ -n "${ESXI_ROOT_SSH_KEY:-}" ] && return 0
  [ -n "${ESXI_ROOT_PASS:-}" ] && return 0

  if [ -t 0 ]; then
    printf "Enter ESXi root password for one-time bootstrap: " >&2
    stty -echo
    IFS= read -r ESXI_ROOT_PASS
    stty echo
    printf "\n" >&2
    [ -n "$ESXI_ROOT_PASS" ] || die "Empty ESXI root password"
    export ESXI_ROOT_PASS
    # The EXIT trap that unsets ESXI_ROOT_PASS is installed once, together
    # with the temporary-file cleanup, so it cannot replace that trap.
  else
    die "ESXI_ROOT_SSH_KEY is empty and no TTY for interactive password prompt. Set ESXI_ROOT_PASS in environment for this run only."
  fi
}

copy_and_run_esxi_bootstrap() {
  log "Running ESXi-side bootstrap"

  local pubkey
  if [ "${DRY_RUN:-0}" = "1" ]; then
    pubkey="DRY_RUN_PUBKEY_PLACEHOLDER"
  else
    pubkey="$(cat "$APP_DIR/secrets/vmctl_ssh_key.pub")"
  fi
  esxi_script="$SCRIPT_DIR/bootstrap-esxi-side.sh"
  [ -f "$esxi_script" ] || die "Missing $esxi_script"

  prompt_esxi_root_pass_if_needed
  build_esxi_ssh_cmd_prefix

  scp_opts=(-P "$ESXI_ROOT_PORT" -o StrictHostKeyChecking=accept-new)
  ssh_opts=(-p "$ESXI_ROOT_PORT" -o StrictHostKeyChecking=accept-new)
  if [ -n "${ESXI_ROOT_SSH_KEY:-}" ]; then
    scp_opts+=(-i "$ESXI_ROOT_SSH_KEY")
    ssh_opts+=(-i "$ESXI_ROOT_SSH_KEY")
  fi

  # The bootstrap script and the credential file are copied into a private,
  # randomly named directory on the ESXi host instead of two fixed names in
  # /tmp. A fixed name lets any local user on the ESXi host pre-create a
  # symlink and redirect the root write, and it exposes the credentials to
  # every local user for as long as they exist.
  if [ "${DRY_RUN:-0}" = "1" ]; then
    remote_tmpdir="/tmp/vmctl-bootstrap.XXXXXXXXXX"
  elif [ -n "$SSH_CMD_PREFIX" ]; then
    remote_tmpdir="$(run_sh "$SSH_CMD_PREFIX ssh ${ssh_opts[*]} '$ESXI_ROOT_USER@$ESXI_HOST' '$REMOTE_MKTEMP_CMD'")" \
      || die "Could not create a private temporary directory on $ESXI_HOST"
  else
    remote_tmpdir="$(ssh "${ssh_opts[@]}" "$ESXI_ROOT_USER@$ESXI_HOST" "$REMOTE_MKTEMP_CMD")" \
      || die "Could not create a private temporary directory on $ESXI_HOST"
  fi
  # The captured value is used as a path and inside the command strings
  # below, so it must be a single plain absolute path. Anything else - a
  # banner printed on the SSH session's standard output, for example -
  # would turn into extra words. The same rule is applied where the value
  # is removed again.
  case "$remote_tmpdir" in
    /*) ;;
    *) die "Unexpected temporary directory path reported by $ESXI_HOST" ;;
  esac
  case "$remote_tmpdir" in
    *[!A-Za-z0-9._/-]*|*//*|*/../*|*/..)
      die "Unexpected temporary directory path reported by $ESXI_HOST"
      ;;
  esac
  # The remote directory is registered right away so that the EXIT trap
  # removes it again when a later step of the copy fails.
  if [ "${DRY_RUN:-0}" != "1" ]; then
    REMOTE_TMPDIR="$remote_tmpdir"
  fi

  if [ -n "$SCP_CMD_PREFIX" ]; then
    run_sh "$SCP_CMD_PREFIX scp ${scp_opts[*]} '$esxi_script' '$ESXI_ROOT_USER@$ESXI_HOST:$remote_tmpdir/bootstrap-esxi-side.sh'"
  else
    run scp "${scp_opts[@]}" "$esxi_script" "$ESXI_ROOT_USER@$ESXI_HOST:$remote_tmpdir/bootstrap-esxi-side.sh"
  fi

  tmp_env_local="$INSTALL_TMPDIR/vmctl-bootstrap.env"
  write_private_file "$tmp_env_local" <<EOF
API_USER='$API_USER'
API_PASS='$API_PASS'
SSH_USER='$SSH_USER'
SSH_PASS='$SSH_PASS'
SSH_PUBKEY='$pubkey'
VMCTL_HOST_IP='$VMCTL_HOST_IP'
DATASTORES='$DATASTORES'
DEFAULT_DATASTORE='$DEFAULT_DATASTORE'
SSH_ROLE='$SSH_ROLE'
INSTALL_HELPER='$INSTALL_HELPER'
VM_DISK_FORMAT='$VM_DISK_FORMAT'
EOF

  if [ "${DRY_RUN:-0}" = "1" ]; then
    echo "[DRY-RUN] scp ${scp_opts[*]} $tmp_env_local $ESXI_ROOT_USER@$ESXI_HOST:$remote_tmpdir/vmctl-bootstrap.env"
    echo "[DRY-RUN] ssh ${ssh_opts[*]} $ESXI_ROOT_USER@$ESXI_HOST \"chmod 700 $remote_tmpdir/bootstrap-esxi-side.sh; chmod 600 $remote_tmpdir/vmctl-bootstrap.env; set -a; . $remote_tmpdir/vmctl-bootstrap.env; set +a; sh $remote_tmpdir/bootstrap-esxi-side.sh\""
  else
    if [ -n "$SCP_CMD_PREFIX" ]; then
      run_sh "$SCP_CMD_PREFIX scp ${scp_opts[*]} '$tmp_env_local' '$ESXI_ROOT_USER@$ESXI_HOST:$remote_tmpdir/vmctl-bootstrap.env'"
      run_sh "$SSH_CMD_PREFIX ssh ${ssh_opts[*]} '$ESXI_ROOT_USER@$ESXI_HOST' \"chmod 700 $remote_tmpdir/bootstrap-esxi-side.sh; chmod 600 $remote_tmpdir/vmctl-bootstrap.env; set -a; . $remote_tmpdir/vmctl-bootstrap.env; set +a; sh $remote_tmpdir/bootstrap-esxi-side.sh\""
    else
      scp "${scp_opts[@]}" "$tmp_env_local" "$ESXI_ROOT_USER@$ESXI_HOST:$remote_tmpdir/vmctl-bootstrap.env"
      ssh "${ssh_opts[@]}" "$ESXI_ROOT_USER@$ESXI_HOST" "chmod 700 $remote_tmpdir/bootstrap-esxi-side.sh; chmod 600 $remote_tmpdir/vmctl-bootstrap.env; set -a; . $remote_tmpdir/vmctl-bootstrap.env; set +a; sh $remote_tmpdir/bootstrap-esxi-side.sh"
    fi
    if ! remove_remote_tmpdir "$remote_tmpdir"; then
      # The directory still holds the credentials of the bootstrap. The
      # variable is kept, so that the EXIT trap tries again, and the run
      # fails: it must not report success while it left the credentials
      # behind on the ESXi host.
      die "Could not remove the remote temporary directory $remote_tmpdir on $ESXI_HOST; it still holds the bootstrap credentials"
    fi
    REMOTE_TMPDIR=""
  fi
  rm -f "$tmp_env_local"
}

enforce_permissions() {
  log "Enforcing file permissions"
  run chown -R "$VMCTL_USER:$VMCTL_GROUP" "$APP_DIR"
  run chmod 750 "$APP_DIR"
  run chmod 750 "$APP_DIR/bin" "$APP_DIR/state" "$APP_DIR/logs"
  run chmod 700 "$APP_DIR/secrets"
  run chmod 600 "$APP_DIR/secrets/esxi.env"
  run chmod 600 "$APP_DIR/secrets/generated-passwords.txt"
  run chmod 600 "$APP_DIR/secrets/vmctl_ssh_key"
}

verify_access() {
  log "Verifying govc and SSH helper"

  if [ "${DRY_RUN:-0}" = "1" ]; then
    echo "[DRY-RUN] verify govc/ssh"
    return 0
  fi

  GOVC_BIN="$(find_govc_bin || true)"
  [ -n "$GOVC_BIN" ] || die "govc binary not found"

  GOVC_URL="https://$ESXI_HOST/sdk"
  version_out="$INSTALL_TMPDIR/govc-version.out"
  create_private_file "$version_out"
  sudo -u "$VMCTL_USER" env -i \
    HOME="$APP_DIR" \
    PATH="$RUNTIME_PATH" \
    GOVC_URL="$GOVC_URL" \
    GOVC_USERNAME="$API_USER" \
    GOVC_PASSWORD="$API_PASS" \
    GOVC_INSECURE=1 \
    "$GOVC_BIN" version >"$version_out" 2>&1 || {
    cat "$version_out" >&2
    log "WARN: govc version failed (continuing to helper preflight check)"
  }

  if ! sudo -u "$VMCTL_USER" ssh \
    -i "$APP_DIR/secrets/vmctl_ssh_key" \
    -o BatchMode=yes \
    -o StrictHostKeyChecking=accept-new \
    "$SSH_USER@$ESXI_HOST" preflight; then
    # The helper access is the identity of the vmctl runner on the ESXi host.
    # When it fails, the installation did not reach the ESXi host, and the
    # installer must not report a successful installation.
    die "The helper access of $SSH_USER@$ESXI_HOST with the key $APP_DIR/secrets/vmctl_ssh_key failed. The ESXi host did not accept the vmctl -> ESXi identity, so the installation is not complete. Check that the public half $APP_DIR/secrets/vmctl_ssh_key.pub is the one that is installed in the authorized_keys of $SSH_USER on $ESXI_HOST, and that the SSH authentication policy of the host accepts it."
  fi
}

main() {
  INSTALL_TMPDIR="$(make_private_tmpdir)" || die "Could not create a private temporary directory"
  verify_vmctl_source_tree
  install_packages
  install_govc
  create_local_users
  setup_python_runtime
  generate_keys_and_passwords
  write_local_config
  install_sudoers
  # The release tree must already be deployed at APP_DIR; never create a fake CLI.
  copy_and_run_esxi_bootstrap
  enforce_permissions
  verify_access

  cat <<EOF

DONE.

vmctl host:
  app dir:       $APP_DIR
  runner user:   $VMCTL_USER
  agent user:    $AGENT_USER
  sudoers:       /etc/sudoers.d/vmctl

ESXi-side:
  API user:      $API_USER
  SSH user:      $SSH_USER
  datastores:    $DATASTORES
  default ds:    $DEFAULT_DATASTORE
  network:       $DEFAULT_NETWORK

Secrets:
  $APP_DIR/secrets/esxi.env
  $APP_DIR/secrets/vmctl_ssh_key
  $APP_DIR/secrets/guest_ssh_key
  $APP_DIR/secrets/generated-passwords.txt

Config:
  $APP_DIR/config/vmctl.yaml

EOF
}

# The temporary files are removed on success and on failure. The trap is
# installed once so that no other trap can replace it.
trap cleanup_temp_files EXIT

main "$@"
