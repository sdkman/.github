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
HTTPS_URL='^https://[^[:space:]]+$'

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

# write_state <path> <token|-> <json>: POST the JSON, echo the status code, leave the body in $BODY
write_state() {
  local path="$1" token="$2" json="$3"
  local -a args=(-sS --max-time 60 -o "$BODY" -w '%{http_code}' -X POST -H 'Content-Type: application/json' --data-binary @-)
  [ "$token" = - ] || args+=(-H "Authorization: Bearer $token")
  : >"$BODY"
  printf '%s' "$json" | curl "${args[@]}" "$STATE_URL$path" || :
}

# tag_version <tag> [platform]: echo the version the tag holds at the platform (default: the reference platform); echo nothing when it is absent
tag_version() {
  local tag="$1" platform="${2:-$REFERENCE_PLATFORM}" code version
  code=$(read_state "/versions/$CANDIDATE/tags/$tag" "$platform")
  [ "$code" = 404 ] && return 0
  expect "$code" "read $CANDIDATE tag $tag at $platform" 200
  version=$(jq -r '.version // empty' "$BODY")
  bare_version "$tag at $platform" "$version"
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

# guard_target <version>: fail unless the version's row exists on every platform of the candidate
guard_target() {
  local platform code
  for platform in "${PLATFORMS[@]}"; do
    code=$(read_state "/versions/$CANDIDATE/$1" "$platform")
    expect "$code" "read $CANDIDATE $1 row at $platform" 200
  done
}

plan_promote() {
  local latest stable target kind
  latest=$(tag_version latest)
  stable=$(tag_version stable)
  target="${CLI_PUBLISH_VERSION:-$latest}"
  [ -n "$target" ] || die "no version given and $CANDIDATE has no latest at $REFERENCE_PLATFORM"
  guard_target "$target"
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

# is_platform <name>: succeed when the name is one of the candidate's platforms
is_platform() {
  local platform
  for platform in "${PLATFORMS[@]}"; do
    [ "$platform" = "$1" ] && return 0
  done
  return 1
}

# parse_rows: fill ROW_URLS from CLI_PUBLISH_ROWS, failing unless it names each of the candidate's platforms once with an https URL
parse_rows() {
  local line platform url
  declare -gA ROW_URLS=()
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    [[ "$line" == *=* ]] || die "row '$line' is not PLATFORM=URL"
    platform="${line%%=*}"
    url="${line#*=}"
    is_platform "$platform" || die "row platform '$platform' is not one of $CANDIDATE's: ${PLATFORMS[*]}"
    [ -z "${ROW_URLS[$platform]:-}" ] || die "more than one row for $platform"
    [[ "$url" =~ $HTTPS_URL ]] || die "row $platform has no https:// URL"
    ROW_URLS[$platform]="$url"
  done <<<"$CLI_PUBLISH_ROWS"
  for platform in "${PLATFORMS[@]}"; do
    [ -n "${ROW_URLS[$platform]:-}" ] || die "no row for $platform"
  done
}

# guard_latest: fail when latest points at a newer version than the one being published, on any platform
guard_latest() {
  local platform latest
  for platform in "${PLATFORMS[@]}"; do
    latest=$(tag_version latest "$platform")
    if [ -n "$latest" ] && [ "$(version_order "$latest" "$VERSION")" = newer ]; then
      die "latest at $platform is $latest, newer than $VERSION"
    fi
  done
}

# login: echo a State token for the candidate's login, once per run; a 429 waits out the minute and tries once more
login() {
  local code token body
  body=$(jq -nc --arg email "$LOGIN_EMAIL" '{email: $email, password: $ENV.CLI_PUBLISH_PASSWORD}')
  code=$(write_state /login - "$body")
  if [ "$code" = 429 ]; then
    printf 'cli-publish: login %s rate limited, waiting %ss\n' "$LOGIN_EMAIL" "${CLI_PUBLISH_LOGIN_WAIT:-61}" >&2
    sleep "${CLI_PUBLISH_LOGIN_WAIT:-61}"
    code=$(write_state /login - "$body")
  fi
  expect "$code" "login $LOGIN_EMAIL" 200
  token=$(jq -r '.token // empty' "$BODY")
  [ -n "$token" ] || die "login $LOGIN_EMAIL returned no token"
  printf '%s' "$token"
}

# post_rows <token>: post each row as visible and tagged latest, the reference platform last
post_rows() {
  local token="$1" platform json code
  for platform in "${PLATFORMS[@]}"; do
    json=$(jq -nc --arg candidate "$CANDIDATE" --arg version "$VERSION" --arg platform "$platform" --arg url "${ROW_URLS[$platform]}" \
      '{candidate: $candidate, version: $version, platform: $platform, url: $url, visible: true, tags: ["latest"]}')
    code=$(write_state /versions "$token" "$json")
    expect "$code" "post $CANDIDATE $VERSION $platform" 204
    printf 'cli-publish: posted %s %s %s\n' "$CANDIDATE" "$VERSION" "$platform"
  done
}

# mongo_set <field> <version>: set the field on the application document; fail unless the update matches exactly one document
mongo_set() {
  local field="$1" version="$2" output matched status=0
  local script="var result = db.application.updateMany({}, {\$set: {'$field': '$version'}}); print('matched=' + result.matchedCount);"
  output=$(docker run --rm --network host mongo:3.2 mongo "$CLI_PUBLISH_MONGO_URL" \
    --username="$CLI_PUBLISH_MONGO_USERNAME" \
    --password="$CLI_PUBLISH_MONGO_PASSWORD" \
    --quiet \
    --eval "$script" 2>&1) || status=$?
  [ "$status" = 0 ] || die "mongo write of $field failed: the shell exited $status"
  matched=$(sed -n 's/^matched=\([0-9][0-9]*\)$/\1/p' <<<"$output" | tail -n 1)
  [ "$matched" = 1 ] || die "mongo write of $field matched ${matched:-no} documents, expected exactly 1"
  printf 'cli-publish: set %s to %s in mongo\n' "$field" "$version"
}

beta() {
  local token
  require version rows password mongo-url mongo-username mongo-password
  VERSION="$CLI_PUBLISH_VERSION"
  parse_rows
  guard_latest
  token=$(login)
  mongo_set "$MONGO_BETA_FIELD" "$VERSION"
  post_rows "$token"
}

# guard_stable: fail unless stable at the reference platform is still the expected stable, still absent when that is none, or already the version being promoted (a re-run after a lost answer)
guard_stable() {
  local current
  current=$(tag_version stable)
  [ "$current" != "$VERSION" ] || return 0
  if [ "$EXPECTED_STABLE" = none ]; then
    [ -z "$current" ] || die "stable at $REFERENCE_PLATFORM is $current, expected none"
  else
    [ "$current" = "$EXPECTED_STABLE" ] || die "stable at $REFERENCE_PLATFORM is ${current:-absent}, expected $EXPECTED_STABLE"
  fi
}

# tag_stable <token>: assign stable to the version on each platform, the reference platform last
tag_stable() {
  local token="$1" platform json code
  for platform in "${PLATFORMS[@]}"; do
    json=$(jq -nc --arg candidate "$CANDIDATE" --arg version "$VERSION" --arg platform "$platform" \
      '{candidate: $candidate, version: $version, platform: $platform, tag: "stable"}')
    code=$(write_state /versions/tags "$token" "$json")
    expect "$code" "tag $CANDIDATE $VERSION $platform stable" 204
    printf 'cli-publish: tagged %s %s %s stable\n' "$CANDIDATE" "$VERSION" "$platform"
  done
}

promote() {
  local token
  require version password mongo-url mongo-username mongo-password expected-stable
  VERSION="$CLI_PUBLISH_VERSION"
  EXPECTED_STABLE="$CLI_PUBLISH_EXPECTED_STABLE"
  [ "$EXPECTED_STABLE" = none ] || bare_version expected-stable "$EXPECTED_STABLE"
  guard_stable
  guard_target "$VERSION"
  token=$(login)
  mongo_set "$MONGO_STABLE_FIELD" "$VERSION"
  tag_stable "$token"
}

require command
case "$CLI_PUBLISH_COMMAND" in
  plan-promote)
    prepare
    plan_promote
    ;;
  beta)
    prepare
    beta
    ;;
  promote)
    prepare
    promote
    ;;
  *) die "unknown command '$CLI_PUBLISH_COMMAND' (plan-promote, beta or promote)" ;;
esac
