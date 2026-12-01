#!/bin/sh
# The shell of this script is the shell of the ESXi host: `/bin/sh`, which
# is busybox ash there.
#
# The script uses `local` in its functions, and `local` is not in POSIX. The
# deviation is deliberate and it is not new - the script has used `local`
# since it was written - because busybox ash, the shell that runs this
# script on the ESXi host, supports it. It is confined to this script: the
# forced-command helper it installs (`esxi-helper.sh`), which runs on every
# operation of the tool, is POSIX-clean, and the conformance tests of the
# suite run it under a POSIX-only shell to prove it.
set -eu
export PATH="/bin:/sbin:/usr/bin:/usr/sbin"

API_USER="${API_USER:-vmctl-api}"
API_PASS="${API_PASS:-}"

SSH_USER="${SSH_USER:-vmctl-ssh}"
SSH_PASS="${SSH_PASS:-}"
SSH_PUBKEY="${SSH_PUBKEY:-}"

VMCTL_HOST_IP="${VMCTL_HOST_IP:-}"
DATASTORES="${DATASTORES:-datastore1}"
DEFAULT_DATASTORE="${DEFAULT_DATASTORE:-datastore1}"

API_ROLE="${API_ROLE:-VMCTL_API}"
SSH_ROLE="${SSH_ROLE:-Admin}"
INSTALL_HELPER="${INSTALL_HELPER:-1}"

STORE_DIR="${STORE_DIR:-/store/vmctl}"
ACCESS_CONF="/etc/security/access.conf"

die() {
  echo "ERROR: $*" >&2
  exit 1
}

log() {
  echo "[bootstrap-esxi-side] $*"
}

is_root=0
root_detect_reason=""
if command -v id >/dev/null 2>&1; then
  if [ "$(id -u)" = "0" ]; then
    is_root=1
    root_detect_reason="id -u == 0"
  fi
fi
if [ "$is_root" -ne 1 ] && [ "${USER:-}" = "root" ]; then
  is_root=1
  root_detect_reason='USER=root'
fi

if [ "$is_root" -ne 1 ]; then
  echo "WARN: root was not detected via id/USER; probing effective privileges..." >&2
  _root_probe="/etc/.vmctl-root-probe-$$"
  if touch "$_root_probe" 2>/dev/null; then
    rm -f "$_root_probe" || true
    is_root=1
    root_detect_reason='write probe /etc succeeded'
  fi
fi

[ "$is_root" -eq 1 ] || die "Run on ESXi as root (or root-equivalent account)"
log "Privilege check passed: $root_detect_reason"

[ -n "$API_PASS" ] || die "API_PASS is required"
[ -n "$SSH_PASS" ] || die "SSH_PASS is required"
[ -n "$SSH_PUBKEY" ] || die "SSH_PUBKEY is required"
[ -n "$VMCTL_HOST_IP" ] || die "VMCTL_HOST_IP is required"
[ -n "$DATASTORES" ] || die "DATASTORES is required"
[ -n "$DEFAULT_DATASTORE" ] || die "DEFAULT_DATASTORE is required"

echo "$API_USER" | grep -Eq '^[A-Za-z][A-Za-z0-9._-]{0,31}$' || die "Invalid API_USER"
echo "$SSH_USER" | grep -Eq '^[A-Za-z][A-Za-z0-9._-]{0,31}$' || die "Invalid SSH_USER"
echo "$VMCTL_HOST_IP" | grep -Eq '^[0-9]{1,3}(\.[0-9]{1,3}){3}$' || die "Invalid VMCTL_HOST_IP"

case "$SSH_ROLE" in
  Admin|ReadOnly|NoAccess) ;;
  *) die "SSH_ROLE must be Admin, ReadOnly, or NoAccess" ;;
esac

validate_datastores() {
  OLDIFS="$IFS"
  IFS=','
  for ds in $DATASTORES; do
    ds="$(echo "$ds" | sed 's/^ *//;s/ *$//')"
    [ -n "$ds" ] || continue
    echo "$ds" | grep -Eq '^[A-Za-z0-9._-]+$' || die "Invalid datastore name: $ds"
    [ -d "/vmfs/volumes/$ds" ] || die "Datastore not found: /vmfs/volumes/$ds"
  done
  IFS="$OLDIFS"
}

account_exists() {
  id "$1" >/dev/null 2>&1 && return 0
  esxcli system account list 2>/dev/null | awk '{print $1}' | grep -Fxq "$1"
}

# Create a directory when it is absent and verify that it is a real
# directory afterwards.
#
# $1 = path of the directory
#
# A plain `mkdir` never follows a symbolic link: a path that is already
# there can only make the creation fail, never redirect it. `mkdir -p`
# would follow a link at the path and create the directory outside the
# datastore.
ensure_real_dir() {
  erd_path="$1"
  if [ -e "$erd_path" ] || [ -L "$erd_path" ]; then
    if [ -L "$erd_path" ]; then
      return 1
    fi
    if [ ! -d "$erd_path" ]; then
      return 1
    fi
    return 0
  fi
  mkdir "$erd_path" 2>/dev/null || return 1
  if [ -L "$erd_path" ]; then
    return 1
  fi
  if [ ! -d "$erd_path" ]; then
    return 1
  fi
  return 0
}

create_account() {
  user="$1"
  pass="$2"
  desc="$3"

  if account_exists "$user"; then
    log "User exists: $user (syncing password)"
    if ! esxcli system account set \
      --id="$user" \
      --password="$pass" \
      --password-confirmation="$pass" >"$ACCOUNT_SET_OUT" 2>&1; then
      cat "$ACCOUNT_SET_OUT" >&2
      die "Failed to sync password for user: $user"
    fi
    return 0
  fi

  log "Creating user: $user"
  if ! esxcli system account add \
    --id="$user" \
    --password="$pass" \
    --password-confirmation="$pass" \
    --description="$desc" >"$ACCOUNT_ADD_OUT" 2>&1; then
    if grep -qi 'already exists' "$ACCOUNT_ADD_OUT"; then
      log "User already exists (race-safe), syncing password: $user"
      if ! esxcli system account set \
        --id="$user" \
        --password="$pass" \
        --password-confirmation="$pass" >"$ACCOUNT_SET_OUT" 2>&1; then
        cat "$ACCOUNT_SET_OUT" >&2
        die "Failed to sync password for existing user: $user"
      fi
      return 0
    fi
    cat "$ACCOUNT_ADD_OUT" >&2
    die "Failed to create user: $user"
  fi
}

role_exists() {
  vim-cmd vimsvc/auth/roles | grep -q "name = \"$1\""
}

api_role_privs() {
  cat <<'EOF'
System.Anonymous
System.Read
System.View
Datastore.Browse
Datastore.AllocateSpace
Datastore.FileManagement
Network.Assign
Resource.AssignVMToPool
VirtualMachine.Config.AddRemoveDevice
VirtualMachine.Config.AdvancedConfig
VirtualMachine.Config.Annotation
VirtualMachine.Config.CPUCount
VirtualMachine.Config.EditDevice
VirtualMachine.Config.Memory
VirtualMachine.Config.Settings
VirtualMachine.Config.ResetGuestInfo
VirtualMachine.Interact.AnswerQuestion
VirtualMachine.Interact.PowerOff
VirtualMachine.Interact.PowerOn
VirtualMachine.Inventory.Create
VirtualMachine.Inventory.CreateFromExisting
VirtualMachine.Inventory.Delete
VirtualMachine.Inventory.Register
VirtualMachine.Inventory.Unregister
EOF
}

create_role_if_missing() {
  local role_name="$1"
  local role_privs="$2"

  if role_exists "$role_name"; then
    return 0
  fi

  log "Creating role: $role_name"
  # shellcheck disable=SC2086
  vim-cmd vimsvc/auth/role_add "$role_name" $role_privs >"$ROLE_ADD_OUT" 2>&1 || {
    cat "$ROLE_ADD_OUT" >&2
    die "Failed to create role: $role_name"
  }
}

create_api_role() {
  API_PRIVS="$(api_role_privs)"

  if role_exists "$API_ROLE"; then
    log "Role exists: $API_ROLE (leave as-is; no role mutation on this ESXi)"
    return 0
  fi

  create_role_if_missing "$API_ROLE" "$API_PRIVS"
}

validate_entity() {
  local v_entity="$1"
  local v_label="$2"

  printf '%s\n' "$v_entity" | grep -Eq '^vim\.[A-Za-z][A-Za-z0-9]*:[0-9A-Za-z].*$' || \
    die "Invalid managed object reference for $v_label: $v_entity (expected vim.<type>:<id>)"
}

validate_datastore_entity() {
  local v_ds="$1"
  local v_entity="$2"

  printf '%s\n' "$v_entity" | grep -Eq '^vim\.Datastore:[0-9A-Za-z].*$' || \
    die "Invalid datastore entity for $v_ds: $v_entity (expected vim.Datastore:<id>)"
}

add_permission() {
  entity="$1"
  principal="$2"
  role="$3"

  validate_entity "$entity" "principal=$principal role=$role"

  log "Adding permission: entity=$entity principal=$principal role=$role"

  vim-cmd vimsvc/auth/entity_permission_add "$entity" "$principal" false "$role" true >"$PERM_OUT" 2>&1 || {
    if grep -qi 'already' "$PERM_OUT"; then
      log "Permission already exists"
    else
      cat "$PERM_OUT" >&2
      die "Failed to add permission"
    fi
  }
}

find_datastore_entity() {
  ds_name="$1"

  # vim-cmd renders the managed object reference in single quotes and appends a
  # trailing comma to the field, e.g.
  #   datastore = 'vim.Datastore:4c5cc8e0-80fe1968-98ec-000c29829b7f',
  # Take the text between the quotes. Stripping up to the last quote on the
  # line consumed the entity itself and left only the trailing comma.
  vim-cmd hostsvc/datastore/listsummary | awk -v target="$ds_name" -v sq="'" -v dq='"' '
    function unquote(s,   q, rest, end) {
      sub(/^[ \t]*/, "", s)
      q = substr(s, 1, 1)
      if (q != sq && q != dq) return ""
      rest = substr(s, 2)
      end = index(rest, q)
      if (end == 0) return ""
      return substr(rest, 1, end - 1)
    }

    # True when the text before position "upto" sits inside a quoted value.
    # Keeps a "name = " sequence that appears inside a value (a datastore
    # path, for example) from being mistaken for the field itself.
    function inside_quotes(s, upto,   i, c, q) {
      q = ""
      for (i = 1; i < upto; i++) {
        c = substr(s, i, 1)
        if (q != "") {
          if (c == q) q = ""
        } else if (c == sq || c == dq) {
          q = c
        }
      }
      return (q != "")
    }

    # Read the value of "field" out of one rendered line. The field may sit
    # anywhere on the line, but only outside a quoted value. fv_found tells
    # the caller whether the field was present at all, so an absent field is
    # never confused with a field whose value could not be read.
    function field_value(s, field,   re, rest, tail, abs, keypos) {
      fv_found = 0
      re = "(^|[^A-Za-z0-9_])" field "[ \t]*=[ \t]*"
      tail = s
      while (match(tail, re) > 0) {
        abs = length(s) - length(tail) + RSTART
        keypos = (substr(s, abs, length(field)) == field) ? abs : abs + 1
        if (!inside_quotes(s, keypos)) {
          fv_found = 1
          rest = substr(s, abs + RLENGTH)
          return unquote(rest)
        }
        tail = substr(tail, RSTART + RLENGTH)
      }
      return ""
    }

    {
      line = $0

      # Every descriptor block starts with a "{" line: drop the previous
      # block state so a block without a datastore field cannot inherit one.
      trimmed = line
      sub(/^[ \t]+/, "", trimmed)
      sub(/[ \t]+$/, "", trimmed)
      if (trimmed != "" && substr(trimmed, length(trimmed), 1) == "{") {
        entity = ""
        dsname = ""
      }

      value = field_value(line, "datastore")
      if (fv_found) {
        entity = value
        if (target != "" && dsname == target && entity != "") {
          print entity
          exit
        }
      }

      value = field_value(line, "name")
      if (fv_found) {
        dsname = value
        if (target != "" && dsname == target && entity != "") {
          print entity
          exit
        }
      }
    }
  '
}

add_datastore_permissions() {
  principal="$1"
  role="$2"

  OLDIFS="$IFS"
  IFS=','
  for ds in $DATASTORES; do
    ds="$(echo "$ds" | sed 's/^ *//;s/ *$//')"
    [ -n "$ds" ] || continue

    entity="$(find_datastore_entity "$ds")"
    if [ -z "$entity" ]; then
      die "Could not resolve datastore entity for: $ds"
    fi

    validate_datastore_entity "$ds" "$entity"

    add_permission "$entity" "$principal" "$role"
  done
  IFS="$OLDIFS"
}

# Create the rollback copy of a file.
#
# $1 = file to back up
#
# The copy is the way back for the change the run makes to the file, so it
# has to outlive the run: it is not in the temporary directory, which is
# removed when the run ends.
#
# It lives in a private directory next to the file it backs up. The name of
# that directory carries 128 bits of randomness, so another local user
# cannot predict it, and `mkdir` never follows a symbolic link, so a
# pre-created path can only make the attempt fail, never redirect the copy.
# The directory is 0700 and the copy inside it is 0600, so neither of them
# is readable by the other local users.
create_private_backup() {
  cpb_src="$1"
  cpb_name="${cpb_src##*/}"
  case "$cpb_src" in
    */*) cpb_dir="${cpb_src%/*}" ;;
    *) cpb_dir="." ;;
  esac
  [ -n "$cpb_dir" ] || cpb_dir="/"
  cpb_rand="$(random_hex)" || cpb_rand=""
  [ -n "$cpb_rand" ] || cpb_rand="$$"
  cpb_path="$cpb_dir/.vmctl-backup.$cpb_rand"
  ( umask 077; mkdir "$cpb_path" ) || return 1
  chmod 700 "$cpb_path" || return 1
  ( umask 077; cat "$cpb_src" > "$cpb_path/$cpb_name" ) || return 1
  chmod 600 "$cpb_path/$cpb_name" || return 1
  printf '%s\n' "$cpb_path/$cpb_name"
  return 0
}

allow_ssh_access_conf() {
  user="$1"

  log "Allowing SSH in access.conf for $user"

  if [ -f "$ACCESS_CONF" ]; then
    # The rollback copy of access.conf outlives the run: it is the way back
    # for the change this function makes below. It is private and its name
    # is unpredictable, so it is neither readable by the other local users
    # nor reachable through a pre-created symbolic link.
    ACCESS_CONF_BACKUP="$(create_private_backup "$ACCESS_CONF")" \
      || die "Could not back up $ACCESS_CONF"
    log "Rollback copy of $ACCESS_CONF: $ACCESS_CONF_BACKUP"
  fi

  if grep -Eq "^[+-]:$user:ALL" "$ACCESS_CONF"; then
    sed -i "s|^[+-]:$user:ALL|+:$user:ALL|" "$ACCESS_CONF"
  else
    if grep -q '^-:ALL:ALL' "$ACCESS_CONF"; then
      sed -i "/^-:ALL:ALL/i +:$user:ALL" "$ACCESS_CONF"
    else
      echo "+:$user:ALL" >> "$ACCESS_CONF"
    fi
  fi
}

install_helper() {
  [ "$INSTALL_HELPER" = "1" ] || return 0

  log "Installing forced-command helper"

  mkdir -p "$STORE_DIR"

  helper_path="$STORE_DIR/esxi-helper.sh"

  # A symbolic link at the install path would redirect the write to a file
  # of somebody else's choosing, so the path must not be a link.
  if [ -L "$helper_path" ]; then
    die "helper install path is a symbolic link: $helper_path"
  fi

  # The helper is written into a private directory and moved into place.
  # `mkdir` never follows a symbolic link, so a pre-created path can only
  # make the installation fail, never redirect the write, and the move is a
  # rename inside the same directory that replaces whatever is at the
  # install path instead of writing through it.
  stage_rand="$(random_hex)" || stage_rand=""
  [ -n "$stage_rand" ] || stage_rand="$$"
  HELPER_STAGE="$STORE_DIR/.vmctl-helper.$stage_rand"
  if ! ( umask 077 && mkdir "$HELPER_STAGE" ); then
    die "Could not create a staging directory for the helper: $HELPER_STAGE"
  fi
  helper_stage_file="$HELPER_STAGE/esxi-helper.sh"

  cat > "$helper_stage_file" <<'HELPER_EOF'
#!/bin/sh
set -eu
export PATH="/bin:/sbin:/usr/bin:/usr/sbin"

ALLOWED_DATASTORES="__ALLOWED_DATASTORES__"
DEFAULT_DATASTORE="__DEFAULT_DATASTORE__"

die() {
  echo "ERROR: $*" >&2
  exit 1
}

trim() {
  echo "$1" | sed 's/^ *//;s/ *$//'
}

safe_ds() {
  ds="$(trim "$1")"
  echo "$ds" | grep -Eq '^[A-Za-z0-9._-]+$' || return 1
  OLDIFS="$IFS"
  IFS=','
  ok=0
  for allowed in $ALLOWED_DATASTORES; do
    allowed="$(trim "$allowed")"
    [ "$ds" = "$allowed" ] && ok=1
  done
  IFS="$OLDIFS"
  [ "$ok" = "1" ] || return 1
  [ -d "/vmfs/volumes/$ds" ] || return 1
  return 0
}

safe_name() {
  n="$1"
  echo "$n" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$' || return 1
  # Reject any parent-directory reference. The previous check used an
  # over-escaped regular expression which, in a POSIX basic regular
  # expression, matches "backslash, any character, backslash, any character"
  # and therefore never matched a literal "..".
  case "$n" in
    *..*) return 1 ;;
  esac
  return 0
}

safe_deleted_name() {
  n="$1"
  echo "$n" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9._-]{0,90}$' || return 1
  case "$n" in
    *..*) return 1 ;;
  esac
  return 0
}

safe_template_rel_dir() {
  p="$1"

  # An absolute path is never a valid template-relative path.
  case "$p" in
    /*) return 1 ;;
  esac

  # The path must live under the template directory of the datastore.
  case "$p" in
    _templates/*) ;;
    *) return 1 ;;
  esac

  # A trailing separator would produce an empty final component.
  case "$p" in
    */) return 1 ;;
  esac

  rest="${p#_templates/}"

  # Only the safe character set is allowed and the length stays within the
  # documented limit. The whole path is checked before it is split below, so
  # the split can never expand a shell glob.
  echo "$p" | grep -Eq '^_templates/[A-Za-z0-9._/-]{1,160}$' || return 1

  # Validate every path component explicitly: an empty component (also
  # produced by a duplicate separator) and a ".." parent reference are
  # rejected in every position.
  OLDIFS="$IFS"
  IFS='/'
  set -f
  ok=1
  for comp in $rest; do
    case "$comp" in
      ''|..) ok=0; break ;;
      *[!A-Za-z0-9._-]*) ok=0; break ;;
    esac
  done
  set +f
  IFS="$OLDIFS"
  [ "$ok" = "1" ] || return 1
  return 0
}

safe_file() {
  f="$1"
  echo "$f" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$' || return 1
  case "$f" in
    *..*) return 1 ;;
  esac
  return 0
}

# Resolve a relative path against a base directory and verify that the result
# stays inside a root directory.
#
# $1 = base directory the relative path is resolved against
# $2 = relative path
# $3 = root directory the resolved path must stay inside
#
# The path is resolved lexically: "." components are dropped and ".."
# components pop the preceding component. Symbolic links are not resolved.
# The resolved path is printed on success; the function returns 1 when the
# path is absolute, walks above the base directory or leaves the root
# directory.
resolve_under_root() {
  base="$1"
  rel="$2"
  root="$3"

  case "$rel" in
    /*) return 1 ;;
  esac

  resolved="$base"
  OLDIFS="$IFS"
  IFS='/'
  set -f
  ok=1
  for comp in $rel; do
    case "$comp" in
      ''|'.') continue ;;
      '..')
        # Walking above the base directory is never allowed.
        case "$resolved" in
          "$base") ok=0; break ;;
        esac
        resolved="${resolved%/*}"
        [ -n "$resolved" ] || { ok=0; break; }
        continue
        ;;
    esac
    resolved="$resolved/$comp"
  done
  set +f
  IFS="$OLDIFS"
  [ "$ok" = "1" ] || return 1

  # The resolved path must stay inside the root directory.
  case "$resolved" in
    "$root"|"$root"/*) ;;
    *) return 1 ;;
  esac
  printf '%s\n' "$resolved"
  return 0
}

# Verify that a path is a real directory and not a symbolic link.
#
# $1 = path to check
#
# `test -d` follows symbolic links, so a link to a directory passes it. The
# explicit `test -L` check is what makes the type of the path itself
# observable.
is_real_dir() {
  if [ -L "$1" ]; then
    return 1
  fi
  if [ -d "$1" ]; then
    return 0
  fi
  return 1
}

# Create a directory when it is absent and verify that it is a real
# directory afterwards.
#
# $1 = path of the directory
#
# A plain `mkdir` never follows a symbolic link: a path that is already
# there can only make the creation fail, never redirect it.
ensure_real_dir() {
  erd_path="$1"
  if [ -e "$erd_path" ] || [ -L "$erd_path" ]; then
    is_real_dir "$erd_path" || return 1
    return 0
  fi
  mkdir "$erd_path" 2>/dev/null || return 1
  is_real_dir "$erd_path" || return 1
  return 0
}

# Verify that no component of a path below a root directory is a symbolic
# link.
#
# $1 = root directory the path starts at
# $2 = relative path below the root
#
# `test -f` and `vmkfstools` follow symbolic links, so a link in the chain
# moves the access outside the root while every textual check still passes.
# The root itself is not checked: the datastore root is a link to the
# datastore on ESXi.
no_symlink_below() {
  nsb_path="$1"
  nsb_rel="$2"
  nsb_oldifs="$IFS"
  IFS='/'
  set -f
  nsb_ok=0
  for nsb_comp in $nsb_rel; do
    if [ -z "$nsb_comp" ]; then
      continue
    fi
    nsb_path="$nsb_path/$nsb_comp"
    if [ -L "$nsb_path" ]; then
      nsb_ok=1
      break
    fi
  done
  set +f
  IFS="$nsb_oldifs"
  [ "$nsb_ok" = "0" ] || return 1
  return 0
}

need_vmid() {
  echo "$1" | grep -Eq '^[0-9]+$' || die "invalid vmid"
}

ds_path() {
  ds="$1"
  echo "/vmfs/volumes/$ds"
}

# The inventory of the VMs registered on the host. The `getallvms` command
# and the `probe-vm` command read the same source of truth.
getallvms_raw() {
  vim-cmd vmsvc/getallvms
}

# The power state of a registered VM, as `on`, `off` or `unknown`.
#
# The state is read the way the `power-state` command reads it, from the
# vmid of the inventory: `vim-cmd vmsvc/power.getstate`. A VM that is not
# registered has no vmid, and its state is unknown.
power_state_key() {
  psk_vmid="${1:-}"
  psk_out=""
  psk_lower=""
  if [ -n "$psk_vmid" ]; then
    psk_out="$(vim-cmd vmsvc/power.getstate "$psk_vmid" 2>/dev/null)" || psk_out=""
  fi
  # The state is read the way the client reads the output of the
  # `power-state` command: the wording of the tool is matched without
  # regard to its case. A host without `tr` still matches the wording the
  # tool prints.
  psk_lower="$(printf '%s' "$psk_out" | tr 'A-Z' 'a-z' 2>/dev/null)" || psk_lower="$psk_out"
  case "$psk_lower" in
    *"powered on"*) printf 'on\n' ;;
    *"powered off"*) printf 'off\n' ;;
    *) printf 'unknown\n' ;;
  esac
}

cmdline="${SSH_ORIGINAL_COMMAND:-}"
[ -n "$cmdline" ] || die "no command"

# vmctl must not pass args containing whitespace to helper.
# The split does not expand the pathname patterns of the caller: `set -f`
# keeps a `*` in an argument from being expanded against the working
# directory of the forced command, like every other path-splitting loop of
# this script does.
set -f
set -- $cmdline
set +f
cmd="${1:-}"
shift || true

case "$cmd" in
  preflight)
    OLDIFS="$IFS"
    IFS=','
    for ds in $ALLOWED_DATASTORES; do
      ds="$(trim "$ds")"
      safe_ds "$ds" || die "invalid datastore in allowlist: $ds"
      # The tombstone area must be a real directory when it is there at
      # all: a symbolic link at `_deleted` would carry a moved VM
      # directory outside the datastore.
      #
      # The preflight is a health check and changes nothing on the host.
      # It used to create the tombstone area, which made a health check -
      # and every command that runs one before it does its own work -
      # write to the datastore. The tombstone area is created by the
      # `soft-delete` command that needs it, with a plain `mkdir` that
      # never follows a symbolic link.
      if [ -e "/vmfs/volumes/$ds/_deleted" ] || [ -L "/vmfs/volumes/$ds/_deleted" ]; then
        is_real_dir "/vmfs/volumes/$ds/_deleted" \
          || die "deleted dir is not a real directory: /vmfs/volumes/$ds/_deleted"
      fi
    done
    IFS="$OLDIFS"
    which vmkfstools >/dev/null 2>&1 || die "vmkfstools not found"
    which vim-cmd >/dev/null 2>&1 || die "vim-cmd not found"
    which awk >/dev/null 2>&1 || die "awk not found"
    echo "OK"
    ;;

  mkdir-vm)
    ds="${1:-}"
    vm="${2:-}"
    safe_ds "$ds" || die "unsafe datastore"
    safe_name "$vm" || die "unsafe vm name"
    vm_dir="/vmfs/volumes/$ds/$vm"
    exists_msg="vm dir already exists: $vm_dir (not created by this run; remove or reconcile it before retrying)"
    # The VM directory must be created by this helper. `mkdir -p` would
    # silently adopt a directory that an earlier (possibly failed) create
    # left behind, and vmctl cannot prove ownership of such a directory.
    if [ -e "$vm_dir" ]; then
      die "$exists_msg"
    fi
    # `mkdir` without `-p` keeps the creation atomic: a directory that
    # appears between the check above and this call makes the creation fail
    # instead of adopting the existing directory.
    if ! mkdir "$vm_dir"; then
      if [ -e "$vm_dir" ]; then
        die "$exists_msg"
      fi
      die "could not create vm dir: $vm_dir"
    fi
    ;;

  clone-disk)
    src_ds="${1:-}"
    tpl_rel="${2:-}"
    tpl_disk="${3:-}"
    dst_ds="${4:-}"
    vm="${5:-}"
    disk_format="${6:-thin}"
    safe_ds "$src_ds" || die "unsafe source datastore"
    safe_ds "$dst_ds" || die "unsafe target datastore"
    safe_template_rel_dir "$tpl_rel" || die "unsafe template rel path"
    safe_file "$tpl_disk" || die "unsafe template disk"
    safe_name "$vm" || die "unsafe vm name"
    case "$disk_format" in
      thin|zeroedthick|eagerzeroedthick) ;;
      *) die "invalid disk format" ;;
    esac
    # Resolve the template path inside the datastore and verify that it stays
    # under the template root before the template disk is accessed.
    tpl_root="/vmfs/volumes/$src_ds/_templates"
    src_dir="$(resolve_under_root "/vmfs/volumes/$src_ds" "$tpl_rel" "$tpl_root")" \
      || die "template path escapes the template root"
    src="$src_dir/$tpl_disk"
    dst="/vmfs/volumes/$dst_ds/$vm/$vm.vmdk"
    # The template root must be a real directory and no component below it
    # may be a symbolic link. `test -f` and `vmkfstools` follow links, so a
    # link in the chain would read the disk from outside the template root
    # while every textual check still passes. The check runs before
    # `vmkfstools` is invoked.
    is_real_dir "$tpl_root" || die "template root is not a real directory: $tpl_root"
    no_symlink_below "$tpl_root" "${tpl_rel#_templates/}/$tpl_disk" \
      || die "template path contains a symbolic link: $src"
    [ -f "$src" ] || die "template disk not found: $src"
    [ -d "/vmfs/volumes/$dst_ds/$vm" ] || die "vm dir not found"
    vmkfstools -i "$src" "$dst" -d "$disk_format"
    ;;

  expand-disk)
    ds="${1:-}"
    vm="${2:-}"
    size_gb="${3:-}"
    safe_ds "$ds" || die "unsafe datastore"
    safe_name "$vm" || die "unsafe vm name"
    echo "$size_gb" | grep -Eq '^[0-9]{1,4}$' || die "unsafe disk size"
    # normalise leading zeros so the size stays a plain decimal for awk
    size_gb=$(echo "$size_gb" | sed 's/^0*//')
    [ -n "$size_gb" ] || size_gb=0
    vmdk="/vmfs/volumes/$ds/$vm/$vm.vmdk"
    [ -f "$vmdk" ] || die "vm disk not found"
    # vmkfstools -X only grows a disk, so ESXi refuses an equal-size request:
    # skip the expand when the clone is already the requested size. Sizes are
    # compared in bytes; "G" is GiB (1024^3), the same convention as vmkfstools -X.
    compare=$(awk -v req="$size_gb" '
      $1 == "RW" { s += $2 }
      END {
        if (s <= 0) { print "unknown"; exit }
        cur = s * 512
        want = req * 1024 * 1024 * 1024
        if (cur == want) { print "equal"; exit }
        if (cur < want) { print "grow"; exit }
        printf "shrink %.0f %.0f %s\n", cur, want, (cur % 1073741824 == 0 ? sprintf("%.0fG", cur / 1073741824) : "")
      }' "$vmdk" || true)
    set -- $compare
    verdict="${1:-}"
    cur_bytes="${2:-}"
    req_bytes="${3:-}"
    cur_gib="${4:-}"
    # a GiB figure is emitted only for a whole-GiB capacity, so the rendered
    # current and requested sizes cannot look equal when the byte values differ
    capacity_unknown=0
    case "$verdict" in
      equal) echo "OK: disk is already ${size_gb}G; no expand needed"; exit 0 ;;
      shrink)
        if [ -n "$cur_gib" ]; then
          cur_desc="${cur_gib} (${cur_bytes} bytes)"
        else
          cur_desc="${cur_bytes} bytes"
        fi
        die "cannot shrink disk: current capacity ${cur_desc} is larger than requested ${size_gb}G (${req_bytes} bytes)"
        ;;
      grow) ;;
      *)
        # "unknown" (no parseable RW extent) or no verdict at all (the size
        # probe itself failed): say why the capacity is unknown, then still
        # attempt the expand so vmkfstools decides the real outcome.
        capacity_unknown=1
        ;;
    esac
    if [ "$capacity_unknown" = "1" ]; then
      echo "WARN: could not determine current capacity of ${vmdk}; attempting expand to ${size_gb}G" >&2
    fi
    vmkfstools -X "${size_gb}G" "$vmdk"
    ;;

  # The commands from here on relay the output of `vim-cmd` unchanged:
  # their stdout is the output of the tool, not a `key=value` line of the
  # helper. The client parses the output of the `register` command (the
  # VMID) and of the `power-state` command (the power state), so the shape
  # of the `vim-cmd` output is part of the contract between the helper and
  # the client. That is a deliberate decision: the output cannot be
  # verified without a live ESXi host, and rewriting it into a fixed format
  # now would trade a known coupling for an unverified one.
  register)
    ds="${1:-}"
    vm="${2:-}"
    safe_ds "$ds" || die "unsafe datastore"
    safe_name "$vm" || die "unsafe vm name"
    [ -f "/vmfs/volumes/$ds/$vm/$vm.vmx" ] || die "vmx not found"
    vim-cmd solo/registervm "/vmfs/volumes/$ds/$vm/$vm.vmx"
    ;;

  unregister)
    vmid="${1:-}"
    need_vmid "$vmid"
    vim-cmd vmsvc/unregister "$vmid"
    ;;

  power-on)
    vmid="${1:-}"
    need_vmid "$vmid"
    vim-cmd vmsvc/power.on "$vmid"
    ;;

  power-off)
    vmid="${1:-}"
    need_vmid "$vmid"
    vim-cmd vmsvc/power.off "$vmid"
    ;;

  power-state)
    vmid="${1:-}"
    need_vmid "$vmid"
    vim-cmd vmsvc/power.getstate "$vmid"
    ;;

  getallvms)
    getallvms_raw
    ;;

  probe-vm)
    ds="${1:-}"
    vm="${2:-}"
    safe_ds "$ds" || die "unsafe datastore"
    safe_name "$vm" || die "unsafe vm name"
    vm_dir="/vmfs/volumes/$ds/$vm"
    vmx_path="$vm_dir/$vm.vmx"
    vmdk_path="$vm_dir/$vm.vmdk"
    flat_path="$vm_dir/$vm-flat.vmdk"
    dir_present=0
    vmx_present=0
    vmdk_present=0
    flat_present=0
    if [ -d "$vm_dir" ]; then dir_present=1; fi
    if [ -f "$vmx_path" ]; then vmx_present=1; fi
    if [ -f "$vmdk_path" ]; then vmdk_present=1; fi
    if [ -f "$flat_path" ]; then flat_present=1; fi
    # Registration state and the vmid of the VM come from the same inventory
    # source as the `getallvms` command. The inventory is matched on the
    # datastore name and the VMX path, so a VM of the same name on another
    # datastore is not counted as registered here.
    registered=unknown
    vmid=""
    if inventory="$(getallvms_raw)"; then
      inventory_match="$(printf '%s\n' "$inventory" | awk -v ds_want="$ds" -v rel="$vm/$vm.vmx" -v abs="$vmx_path" '
        {
          n = split($0, f)
          for (i = 1; i <= n; i++) {
            if (f[i] == abs) { found = 1; vm_vmid = $1 }
            if (substr(f[i], 1, 1) == "[" && substr(f[i], length(f[i]), 1) == "]") {
              ds_seen = substr(f[i], 2, length(f[i]) - 2)
              if (ds_seen == ds_want) {
                for (j = i + 1; j <= n; j++) {
                  if (f[j] == rel) { found = 1; vm_vmid = $1 }
                }
              }
            }
          }
        }
        END { print found + 0, (found && vm_vmid ~ /^[0-9]+$/ ? vm_vmid : "") }
      ' || echo '0 ')"
      registered="${inventory_match%% *}"
      case "$inventory_match" in
        *" "*) vmid="${inventory_match#* }" ;;
        *) vmid="" ;;
      esac
    fi
    # The power state is read the way the `power-state` command reads it,
    # from the vmid of the inventory, so that the client can tell a failed
    # delete apart from the structured output of the probe alone.
    powered="$(power_state_key "$vmid")"
    echo "ds=$ds vm=$vm dir=$dir_present vmx=$vmx_present vmdk=$vmdk_present flat=$flat_present registered=$registered powered=$powered"
    ;;

  soft-delete)
    ds="${1:-}"
    vm="${2:-}"
    deleted_name="${3:-}"
    safe_ds "$ds" || die "unsafe datastore"
    safe_name "$vm" || die "unsafe vm name"
    safe_deleted_name "$deleted_name" || die "unsafe deleted name"
    src_dir="/vmfs/volumes/$ds/$vm"
    deleted_root="/vmfs/volumes/$ds/_deleted"
    dst_dir="$deleted_root/$deleted_name"
    # The tombstone area must be a real directory. `mkdir -p` would follow
    # a symbolic link at `_deleted`, and the `mv` below would then move the
    # VM directory outside the datastore.
    if [ -e "$deleted_root" ] || [ -L "$deleted_root" ]; then
      is_real_dir "$deleted_root" || die "deleted dir is not a real directory: $deleted_root"
    fi
    if [ -e "$src_dir" ] && [ -e "$dst_dir" ]; then
      # Both sides exist: the outcome of an interrupted delete is ambiguous,
      # and moving the source now would hide one of the two copies.
      die "ambiguous delete state: both $src_dir and $dst_dir exist; reconcile them manually"
    fi
    if [ -e "$dst_dir" ]; then
      # The source is gone and the tombstone is there, so the move already
      # happened. A retry after a dropped connection reaches this state.
      echo "status=already-moved"
    else
      if [ ! -d "$src_dir" ]; then
        die "vm dir not found"
      fi
      # The tombstone area is created with a plain `mkdir`, which never
      # follows a symbolic link.
      ensure_real_dir "$deleted_root" || die "could not create deleted dir: $deleted_root"
      # The type of the tombstone area is re-checked immediately before the
      # move: it must not have been replaced by a link in the meantime.
      is_real_dir "$deleted_root" || die "deleted dir is not a real directory: $deleted_root"
      if ! mv "$src_dir" "$dst_dir"; then
        die "could not move $src_dir to $dst_dir"
      fi
      echo "status=moved"
    fi
    ;;

  purge)
    ds="${1:-}"
    deleted_name="${2:-}"
    safe_ds "$ds" || die "unsafe datastore"
    safe_deleted_name "$deleted_name" || die "unsafe deleted name"
    deleted_root="/vmfs/volumes/$ds/_deleted"
    dst_dir="$deleted_root/$deleted_name"
    # The tombstone area must be a real directory. `rm -rf` below it would
    # otherwise remove a directory outside the datastore. A symlinked
    # tombstone itself is harmless: `rm -rf` removes the link, not its
    # target.
    if [ -e "$deleted_root" ] || [ -L "$deleted_root" ]; then
      is_real_dir "$deleted_root" || die "deleted dir is not a real directory: $deleted_root"
    fi
    if [ ! -e "$dst_dir" ]; then
      # The tombstone is already gone, so the purge already happened. A retry
      # after a dropped connection reaches this state.
      echo "status=already-purged"
    else
      # The type of the tombstone area is re-checked immediately before the
      # removal: it must not have been replaced by a link in the meantime.
      is_real_dir "$deleted_root" || die "deleted dir is not a real directory: $deleted_root"
      if ! rm -rf "$dst_dir"; then
        die "could not remove $dst_dir"
      fi
      echo "status=purged"
    fi
    ;;

  *)
    die "command not allowed: $cmd"
    ;;
esac
HELPER_EOF

  # Install-time substitution of placeholders (keep heredoc quoted above)
  esc_ds=$(printf '%s' "$DATASTORES" | sed 's/[\/&]/\\&/g')
  esc_default_ds=$(printf '%s' "$DEFAULT_DATASTORE" | sed 's/[\/&]/\\&/g')
  sed -i "s/__ALLOWED_DATASTORES__/$esc_ds/g" "$helper_stage_file"
  sed -i "s/__DEFAULT_DATASTORE__/$esc_default_ds/g" "$helper_stage_file"

  chmod 700 "$helper_stage_file"
  if ! mv "$helper_stage_file" "$helper_path"; then
    rm -rf "$HELPER_STAGE" 2>/dev/null || true
    HELPER_STAGE=""
    die "Could not install the helper: $helper_path"
  fi
  rmdir "$HELPER_STAGE" 2>/dev/null || true
  HELPER_STAGE=""
  chmod 700 "$helper_path"
}

install_authorized_key() {
  log "Installing SSH key for $SSH_USER"

  key_dir="/etc/ssh/keys-$SSH_USER"
  auth_file="$key_dir/authorized_keys"

  mkdir -p "$key_dir"
  touch "$auth_file"

  if [ "$INSTALL_HELPER" = "1" ]; then
    opts="from=\"$VMCTL_HOST_IP\",no-agent-forwarding,no-X11-forwarding,no-port-forwarding,no-pty,command=\"/bin/sh $STORE_DIR/esxi-helper.sh\""
  else
    opts="from=\"$VMCTL_HOST_IP\",no-agent-forwarding,no-X11-forwarding,no-port-forwarding,no-pty"
  fi

  if ! grep -qF "$SSH_PUBKEY" "$auth_file"; then
    echo "$opts $SSH_PUBKEY" >> "$auth_file"
  fi

  chmod 700 "$key_dir"
  chmod 600 "$auth_file"
  chown -R "$SSH_USER:users" "$key_dir" 2>/dev/null || true
}

main() {
  validate_datastores

  create_account "$API_USER" "$API_PASS" "vmctl API user"
  create_account "$SSH_USER" "$SSH_PASS" "vmctl SSH user"

  create_api_role

  add_permission "vim.Folder:ha-folder-root" "$API_USER" "$API_ROLE"
  add_permission "vim.ComputeResource:ha-compute-res" "$API_USER" "$API_ROLE"
  add_datastore_permissions "$API_USER" "$API_ROLE"

  add_permission "vim.Folder:ha-folder-root" "$SSH_USER" "$SSH_ROLE"
  add_permission "vim.ComputeResource:ha-compute-res" "$SSH_USER" "$SSH_ROLE"
  add_datastore_permissions "$SSH_USER" "$SSH_ROLE"

  allow_ssh_access_conf "$SSH_USER"
  install_helper
  install_authorized_key

  /etc/init.d/SSH restart || true

  OLDIFS="$IFS"
  IFS=','
  for ds in $DATASTORES; do
    ds="$(echo "$ds" | sed 's/^ *//;s/ *$//')"
    [ -n "$ds" ] || continue
    # The tombstone area must be a real directory: `mkdir -p` would follow
    # a symbolic link at `_deleted` and create the directory outside the
    # datastore.
    ensure_real_dir "/vmfs/volumes/$ds/_deleted" \
      || die "deleted dir is not a real directory: /vmfs/volumes/$ds/_deleted"
  done
  IFS="$OLDIFS"

  cat <<EOF

DONE ESXi bootstrap.

API_USER=$API_USER
SSH_USER=$SSH_USER
DATASTORES=$DATASTORES
DEFAULT_DATASTORE=$DEFAULT_DATASTORE
HELPER=$STORE_DIR/esxi-helper.sh

Verify from the vmctl host:
  ssh -i <APP_DIR>/secrets/vmctl_ssh_key $SSH_USER@<ESXI_HOST> preflight

EOF
}

# --- private temporary files -------------------------------------------------
#
# The esxcli/vim-cmd output files are written into a private directory with an
# unpredictable name instead of fixed paths under /tmp. A fixed path lets any
# local user on the ESXi host pre-create a symlink and have a root write land
# on a file of their choice.
TMP_DIR=""
ACCOUNT_SET_OUT=""
ACCOUNT_ADD_OUT=""
ROLE_ADD_OUT=""
PERM_OUT=""
# The rollback copy of access.conf. It outlives the run on purpose: it is
# the way back for the change the run makes to the file.
ACCESS_CONF_BACKUP=""
HELPER_STAGE=""

random_hex() {
  if [ -r /dev/urandom ] && command -v od >/dev/null 2>&1; then
    od -An -tx1 -N16 /dev/urandom 2>/dev/null | tr -d ' \n'
    return 0
  fi
  return 1
}

# Create a private temporary directory. The name is unpredictable and the mode
# is 0700, so no other local user can pre-create the path, list it or redirect
# a root write through a symlink.
make_tmp_dir() {
  local tmp_parent="${TMPDIR:-/tmp}"
  local tmp_dir=""
  local tmp_rand=""

  if command -v mktemp >/dev/null 2>&1; then
    tmp_dir="$(mktemp -d "$tmp_parent/vmctl-bootstrap.XXXXXXXXXX" 2>/dev/null)" || tmp_dir=""
  fi

  if [ -z "$tmp_dir" ]; then
    # Fallback for a host without mktemp. mkdir never follows a symlink, so a
    # pre-created path can only make the attempt fail, never redirect a write.
    tmp_rand="$(random_hex)" || tmp_rand=""
    if [ -z "$tmp_rand" ]; then
      return 1
    fi
    tmp_dir="$tmp_parent/vmctl-bootstrap.$tmp_rand"
    (umask 077 && mkdir "$tmp_dir" 2>/dev/null) || return 1
  fi

  chmod 700 "$tmp_dir" 2>/dev/null || return 1
  printf '%s\n' "$tmp_dir"
}

# Remove the private temporary directory. The exit status of the failing
# command is preserved.
#
# The rollback copy of access.conf is not removed: it outlives the run on
# purpose, so that the operator can undo the change the run made to the
# file.
cleanup_tmp_dir() {
  rc=$?
  trap - EXIT
  if [ -n "${HELPER_STAGE:-}" ]; then
    rm -rf "$HELPER_STAGE" 2>/dev/null || true
    HELPER_STAGE=""
  fi
  if [ -n "$TMP_DIR" ]; then
    rm -rf "$TMP_DIR" 2>/dev/null || true
    TMP_DIR=""
  fi
  exit "$rc"
}

# Create an empty file with mode 0600 for a command to write into. A later
# redirect truncates the file without changing its mode.
create_private_file() {
  ( umask 077; : > "$1" )
  chmod 600 "$1"
}

TMP_DIR="$(make_tmp_dir)" || die "Could not create a private temporary directory"
trap cleanup_tmp_dir EXIT

ACCOUNT_SET_OUT="$TMP_DIR/account-set.out"
ACCOUNT_ADD_OUT="$TMP_DIR/account-add.out"
ROLE_ADD_OUT="$TMP_DIR/role-add.out"
PERM_OUT="$TMP_DIR/perm.out"
create_private_file "$ACCOUNT_SET_OUT"
create_private_file "$ACCOUNT_ADD_OUT"
create_private_file "$ROLE_ADD_OUT"
create_private_file "$PERM_OUT"

main "$@"
