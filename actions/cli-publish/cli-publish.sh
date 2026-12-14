#!/usr/bin/env bash
#
# cli-publish: the State and Mongo steps of a CLI release, run from the CLI workflows
# (docs/specs/08-cli-release-through-state.md). Each action input arrives as
# CLI_PUBLISH_<NAME>, the upper-snake form of its name: `expected-stable` is
# CLI_PUBLISH_EXPECTED_STABLE.
set -euo pipefail
shopt -s inherit_errexit

DEFAULT_STATE_URL="https://state.sdkman.io"
LOCAL_STATE_URL='^http://(localhost|127\.0\.0\.1)(:[0-9]+)?$'
BARE_VERSION='^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$'

die() { printf 'cli-publish: %s\n' "$*" >&2; exit 1; }

# require <input>...: fail unless each named input is set and not empty
require() {
  local name var
  for name in "$@"; do
    var="CLI_PUBLISH_${name^^}"
    var="${var//-/_}"
    [ -n "${!var:-}" ] || die "missing input $name"
  done
}

# use_candidate <candidate>: load the spec 08 section 3.2 table row for it
use_candidate() {
  case "$1" in
    sdkcli)
      LOGIN_EMAIL="sdkcli@sdkman.io"
      MONGO_BETA_FIELD="betaCliVersion"
      MONGO_STABLE_FIELD="stableCliVersion"
      PLATFORMS=(UNIVERSAL)
      REFERENCE_PLATFORM="UNIVERSAL"
      ;;
    sdkrs)
      LOGIN_EMAIL="sdkrs@sdkman.io"
      MONGO_BETA_FIELD="betaNativeCliVersion"
      MONGO_STABLE_FIELD="stableNativeCliVersion"
      PLATFORMS=(LINUX_X32 LINUX_ARM64 MAC_X64 MAC_ARM64 WINDOWS_X64 LINUX_X64)
      REFERENCE_PLATFORM="LINUX_X64"
      ;;
    *) die "unsupported candidate '$1' (sdkcli or sdkrs)" ;;
  esac
}

# bare_version <what> <value>: fail unless the value is a bare X.Y.Z
bare_version() { [[ "$2" =~ $BARE_VERSION ]] || die "$1 '$2' is not a bare X.Y.Z version"; }

# state_url: the State to talk to, which is only ever Live or a local address
state_url() {
  local url="${CLI_PUBLISH_STATE_URL:-}"
  [ -n "$url" ] || { printf '%s' "$DEFAULT_STATE_URL"; return 0; }
  url="${url%/}"
  [[ "$url" =~ $LOCAL_STATE_URL ]] || die "state-url must be empty or an http://localhost or http://127.0.0.1 address"
  printf '%s' "$url"
}

cache_buster() { printf '%s-%s' "$(date +%s%N)" "$RANDOM"; }

# read_state <path> <platform>: echo the status code, leave the body in $BODY
read_state() {
  : >"$BODY"
  curl -sS --max-time 60 -o "$BODY" -w '%{http_code}' "$STATE_URL$1?platform=$2&_cb=$(cache_buster)" || :
}

# expect <code> <what> <allowed code>...: fail with the status and State's answer
expect() {
  local code="$1" what="$2" allowed
  shift 2
  for allowed in "$@"; do [ "$code" = "$allowed" ] && return 0; done
  printf 'cli-publish: %s -> HTTP %s\n' "$what" "$code" >&2
  sed 's/^/  /' "$BODY" >&2
  echo >&2
  exit 1
}

# tag_version <tag>: echo the version the tag holds at the reference platform; echo nothing when it is absent
tag_version() {
  local tag="$1" code version
  code=$(read_state "/versions/$CANDIDATE/tags/$tag" "$REFERENCE_PLATFORM")
  [ "$code" = 404 ] && return 0
  expect "$code" "read $CANDIDATE tag $tag at $REFERENCE_PLATFORM" 200
  version=$(jq -r '.version // empty' "$BODY")
  bare_version "$tag at $REFERENCE_PLATFORM" "$version"
  printf '%s' "$version"
}

# version_order <a> <b>: echo newer, same or older for a against b, comparing each part as a number
version_order() {
  local -a a b
  local i
  IFS=. read -ra a <<<"$1"
  IFS=. read -ra b <<<"$2"
  for i in 0 1 2; do
    (( a[i] > b[i] )) && { echo newer; return 0; }
    (( a[i] < b[i] )) && { echo older; return 0; }
  done
  echo same
}

# prepare: everything that needs no request, so a bad input fails before the first one
prepare() {
  require candidate
  CANDIDATE="$CLI_PUBLISH_CANDIDATE"
  use_candidate "$CANDIDATE"
  [ -z "${CLI_PUBLISH_VERSION:-}" ] || bare_version version "$CLI_PUBLISH_VERSION"
  STATE_URL=$(state_url)
  command -v jq >/dev/null || die "jq is required"
  [ -n "${GITHUB_OUTPUT:-}" ] || die "GITHUB_OUTPUT is not set"
  BODY=$(mktemp)
  trap 'rm -f "$BODY"' EXIT
}

plan_promote() {
  local latest stable target kind platform code
  latest=$(tag_version latest)
  stable=$(tag_version stable)
  target="${CLI_PUBLISH_VERSION:-$latest}"
  [ -n "$target" ] || die "no version given and $CANDIDATE has no latest at $REFERENCE_PLATFORM"
  for platform in "${PLATFORMS[@]}"; do
    code=$(read_state "/versions/$CANDIDATE/$target" "$platform")
    expect "$code" "read $CANDIDATE $target row at $platform" 200
  done
  if [ -z "$stable" ]; then
    kind=forward
  else
    case "$(version_order "$target" "$stable")" in
      newer) kind=forward ;;
      same) kind=no-op ;;
      older) kind=rollback ;;
    esac
  fi
  stable="${stable:-none}"
  printf 'target=%s\nstable=%s\nkind=%s\n' "$target" "$stable" "$kind" >>"$GITHUB_OUTPUT"
  printf 'cli-publish: %s target %s, stable %s, kind %s\n' "$CANDIDATE" "$target" "$stable" "$kind"
}

require command
case "$CLI_PUBLISH_COMMAND" in
  plan-promote)
    prepare
    plan_promote
    ;;
  *) die "unknown command '$CLI_PUBLISH_COMMAND' (plan-promote)" ;;
esac
