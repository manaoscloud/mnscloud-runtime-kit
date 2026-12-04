#!/usr/bin/env bash
set -euo pipefail
# Split space-separated inputs without expanding exclusion globs against the checkout.
set -f

fail() { echo "$*" >&2; exit 1; }
rule_dirs=''
excludes=''
baseline=''
cache_dir="${XDG_CACHE_HOME:-$HOME/.cache}/mnscloud-opengrep"
report_only=false
while (($#)); do
  case "$1" in
    --rules|--exclude|--baseline|--cache-dir)
      if (($# < 2)) || [[ "$2" == --* ]]; then fail "missing value for $1"; fi
      case "$1" in
        --rules) rule_dirs=$2 ;;
        --exclude) excludes=$2 ;;
        --baseline)
          [[ "$2" =~ ^[0-9a-f]{40}$ ]] || fail "baseline must be a full commit SHA"
          baseline=$2 ;;
        --cache-dir) [[ -n "$2" ]] || fail 'cache directory must not be empty'; cache_dir=$2 ;;
      esac
      shift 2 ;;
    --report-only) report_only=true; shift ;;
    *) fail "unknown argument: $1" ;;
  esac
done
[[ -n "${rule_dirs//[[:space:]]/}" ]] || fail '--rules requires at least one rule directory'
for dir in $rule_dirs; do
  [[ "$dir" =~ ^[a-z_]+$ ]] || fail "unknown rule directory: $dir"
done

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=/dev/null
source "$script_dir/opengrep.env"
mkdir -p -- "$cache_dir"
cache_dir=$(cd -- "$cache_dir" && pwd)
bin="$cache_dir/opengrep-$OPENGREP_VERSION"
rules="$cache_dir/rules-$OPENGREP_RULES_SHA"
staging=$(mktemp -d "$cache_dir/.opengrep.XXXXXX")
trap 'rm -rf -- "$staging"' EXIT
verify_binary() {
  printf '%s  %s\n' "$OPENGREP_SHA256" "$1" | sha256sum -c - || fail 'Opengrep SHA256 mismatch; refusing to execute'
}
if [[ ! -f "$bin" ]]; then
  curl --proto '=https' --tlsv1.2 -fsSL -o "$staging/opengrep" \
    "https://github.com/opengrep/opengrep/releases/download/${OPENGREP_VERSION}/opengrep_manylinux_x86"
  verify_binary "$staging/opengrep"
  chmod +x "$staging/opengrep"
  mv -- "$staging/opengrep" "$bin"
fi
verify_binary "$bin"
if [[ ! -d "$rules" ]]; then
  git init -q "$staging/rules"
  git -C "$staging/rules" fetch -q --depth 1 https://github.com/opengrep/opengrep-rules "$OPENGREP_RULES_SHA"
  git -C "$staging/rules" checkout -q FETCH_HEAD
  mv -- "$staging/rules" "$rules"
fi
args=(scan)
for dir in $rule_dirs; do
  [[ -d "$rules/$dir" ]] || fail "unknown rule directory: $dir"
  args+=(--config "$rules/$dir")
done
for path in $excludes; do args+=(--exclude "$path"); done
if [[ -n "$baseline" ]]; then
  args+=(--baseline-commit "$baseline")
  if [[ "$report_only" == false ]]; then args+=(--error); fi
fi
if [[ "$report_only" == true ]]; then
  "$bin" "${args[@]}" . || echo "::warning::Opengrep reported findings on ${GITHUB_REF_NAME:-local checkout}"
else
  "$bin" "${args[@]}" .
fi
