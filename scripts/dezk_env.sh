# Read the DEZK_* settings names in a shell script; the former AGENT_PLATFORM_* names are no longer read.
# Source this file; it defines functions only and changes no variable when it is sourced.
#
#   . scripts/dezk_env.sh
#   . /etc/agent-platform/install.env && dezk_env_migrate
#   echo "$DEZK_INSTALL_NAME"
#
# dezk_env_migrate moves nothing now. For each shell variable AGENT_PLATFORM_X that is set without DEZK_X, it writes
# one line to standard error, once in a shell process, that names DEZK_X. It always returns 0.
# dezk_env_file_value FILE X prints the value of DEZK_X from one KEY=VALUE file. A line AGENT_PLATFORM_X is not read;
# when it is the only line of the setting, the function writes one line to standard error that names DEZK_X.
#
# A script that cannot source this file, such as a script that another script writes, reads "${DEZK_X-}".
# These functions are an application guard for settings names, not a security boundary.

_DEZK_ENV_WARNED=${_DEZK_ENV_WARNED:-}

dezk_env_migrate() {
  local old new
  for old in $(compgen -v AGENT_PLATFORM_); do
    [[ $old =~ ^AGENT_PLATFORM_[A-Z0-9_]+$ ]] || continue
    new=DEZK_${old#AGENT_PLATFORM_}
    [ -z "${!new+set}" ] || continue
    case " $_DEZK_ENV_WARNED " in
      *" $old "*) ;;
      *) _DEZK_ENV_WARNED="$_DEZK_ENV_WARNED $old"
         echo "Setting $old is no longer read; use $new." >&2 ;;
    esac
  done
  return 0
}

dezk_env_file_value() {
  local file=$1 name=${2#DEZK_}
  if grep -q "^DEZK_${name}=" "$file"; then
    sed -n "s/^DEZK_${name}=//p" "$file" | tail -n 1 | tr -d '"'
  elif grep -q "^AGENT_PLATFORM_${name}=" "$file"; then
    echo "Setting AGENT_PLATFORM_${name} in $file is no longer read; use DEZK_${name}." >&2
  fi
}
