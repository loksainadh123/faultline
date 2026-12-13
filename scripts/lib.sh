# Shared helpers for the smoke scripts; source it, don't run it.
# Compatible with macOS's bash 3.2.

failures=0
report() { # report <description> <exit status>
  if [ "$2" -eq 0 ]; then
    printf '  PASS  %s\n' "$1"
  else
    printf '  FAIL  %s\n' "$1"
    failures=$((failures + 1))
  fi
}
expect_ok() { # expect_ok <description> <command...>
  local desc=$1 status=0
  shift
  "$@" >/dev/null 2>&1 || status=$?
  report "$desc" "$status"
}
expect_fail() { # expect_fail <description> <command...>
  local desc=$1 status=0
  shift
  if "$@" >/dev/null 2>&1; then status=1; fi
  report "$desc" "$status"
}
expect_eq() { # expect_eq <description> <expected> <actual>
  local status=0
  [ "$2" = "$3" ] || status=1
  report "$1 (got: ${3:-<empty>})" "$status"
}

dc() { docker compose --profile core "$@"; }
psql_as() { # psql_as <role> <password> <database> <sql>
  dc exec -T -e PGPASSWORD="$2" postgres \
    psql -h 127.0.0.1 -v ON_ERROR_STOP=1 -U "$1" -d "$3" -tAc "$4"
}
redis() { dc exec -T redis redis-cli --no-auth-warning "$@"; }
rpk() { dc exec -T redpanda rpk "$@"; }

finish() { # prints the summary and exits non-zero if any check failed
  echo
  if [ "$failures" -gt 0 ]; then
    echo "$failures check(s) failed"
    exit 1
  fi
  echo "All checks passed"
}
