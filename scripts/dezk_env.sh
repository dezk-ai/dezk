# Read the DEZK_* settings names in a shell script, with the former AGENT_PLATFORM_* names as a fallback.
# Source this file; it defines functions only and changes no variable when it is sourced.
#
#   . scripts/dezk_env.sh
#   . /etc/agent-platform/install.env && dezk_env_migrate || exit 1
#   echo "$DEZK_INSTALL_NAME"
#
# dezk_env_migrate moves each shell variable AGENT_PLATFORM_X to DEZK_X and keeps its export flag.
# It writes one deprecation line to standard error for each former name, once in a shell process.
# When DEZK_X and AGENT_PLATFORM_X are both set with different values, it refuses with status 1 (fail closed).
# dezk_env_file_value FILE X prints the value of DEZK_X, else of AGENT_PLATFORM_X, from one KEY=VALUE file.
# It refuses with status 1 when the file gives the two names different values.
#
# A script that cannot source this file, such as a script that another script writes, reads one setting with the
# documented expansion "${DEZK_X-${AGENT_PLATFORM_X-}}", or "${DEZK_X:-${AGENT_PLATFORM_X:-DEFAULT}}" for a default.
# That expansion has no deprecation line and no conflict check; the Python reader (dezk_env.py) of the child process
# makes the check. systemd expands no fallback: a unit keeps the former names until the install migration rewrites it.
# These functions are an application guard for settings names, not a security boundary.

_DEZK_ENV_WARNED=${_DEZK_ENV_WARNED:-}

dezk_env_migrate() {
  local old new flags
  for old in $(compgen -v AGENT_PLATFORM_); do
    [[ $old =~ ^AGENT_PLATFORM_[A-Z0-9_]+$ ]] || continue
    new=DEZK_${old#AGENT_PLATFORM_}
    if [ -n "${!new+set}" ]; then
      if [ "${!new}" != "${!old}" ]; then
        echo "Settings $new and $old are both set with different values; remove $old." >&2
        return 1
      fi
    else
      printf -v "$new" '%s' "${!old}"
    fi
    flags=$(declare -p "$old" 2> /dev/null); flags=${flags#declare -}; flags=${flags%% *}
    [[ $flags == *x* ]] && export "${new?}"
    case " $_DEZK_ENV_WARNED " in
      *" $old "*) ;;
      *) _DEZK_ENV_WARNED="$_DEZK_ENV_WARNED $old"
         echo "Setting $old is deprecated; use $new." >&2 ;;
    esac
    unset "$old"
  done
}

dezk_env_file_value() {
  local file=$1 name=${2#DEZK_} new old
  new=$(sed -n "s/^DEZK_${name}=//p" "$file" | tail -n 1 | tr -d '"')
  old=$(sed -n "s/^AGENT_PLATFORM_${name}=//p" "$file" | tail -n 1 | tr -d '"')
  if grep -q "^DEZK_${name}=" "$file"; then
    if grep -q "^AGENT_PLATFORM_${name}=" "$file" && [ "$new" != "$old" ]; then
      echo "$file sets DEZK_${name} and AGENT_PLATFORM_${name} with different values." >&2
      return 1
    fi
    printf '%s\n' "$new"
  elif grep -q "^AGENT_PLATFORM_${name}=" "$file"; then
    echo "Setting AGENT_PLATFORM_${name} in $file is deprecated; use DEZK_${name}." >&2
    printf '%s\n' "$old"
  fi
}
