#!/usr/bin/env bash
# Offline tests of the release gate (.github/ci/ci-green.sh): a fake gh serves fixture JSON
# through jq, so no network, token or GitHub state is involved. CI's lint job runs it; run it
# after any change to the gate:   .github/ci/ci-green-test.sh
# Covers what no real commit can show on demand: API errors, CI still running (with and without
# --wait), a required job failed inside a green run, a fork's run, no required checks, a value
# that tries to start a new log line, and the gate called exactly as release.yml's gate step
# calls it on each trigger (step_args, below). The live, read-only cases are in AGENTS.md
# (Commands). Needs bash and jq.
set -eo pipefail

gate=$(cd "$(dirname "$0")" && pwd)/ci-green.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin"

cat > "$tmp/bin/gh" << 'EOF'
#!/usr/bin/env bash
# Fake `gh api PATH [--paginate] [--jq FILTER]`: FILTER runs on $FAKE_GH_DIR's fixture for PATH.
# runs-N.json and jobs-ID-N.json, when present, answer the Nth listing of the runs.
[ "$1" = api ] || { echo "fake gh: only api" >&2; exit 2; }
shift
path='' filter='.'
while [ $# -gt 0 ]; do
  case $1 in
    --paginate) shift ;;
    --jq) filter=$2; shift 2 ;;
    -*) echo "fake gh: unexpected flag $1" >&2; exit 2 ;;
    *) path=$1; shift ;;
  esac
done
echo "$path" >> "$FAKE_GH_DIR/calls.log"
if [ "${FAKE_GH_FAIL:-0}" = 1 ]; then echo "HTTP 502: Bad Gateway (fake: $path)" >&2; exit 1; fi
n=$(cat "$FAKE_GH_DIR/runs-count" 2> /dev/null || echo 0)
case $path in
  repos/*/git/ref/heads/main) f=head.json ;;
  repos/*/compare/*) f=compare.json ;;
  repos/*/rules/branches/main*) f=rules.json ;;
  repos/*/actions/runs/*/jobs*)
    id=${path#repos/*/actions/runs/}
    id=${id%%/*}
    f=jobs-$id.json
    if [ -f "$FAKE_GH_DIR/jobs-$id-$n.json" ]; then f=jobs-$id-$n.json; fi
    ;;
  repos/*/actions/runs\?*)
    n=$((n + 1))
    echo "$n" > "$FAKE_GH_DIR/runs-count"
    f=runs.json
    if [ -f "$FAKE_GH_DIR/runs-$n.json" ]; then f=runs-$n.json; fi
    ;;
  *) echo "fake gh: no fixture for $path" >&2; exit 1 ;;
esac
[ -f "$FAKE_GH_DIR/$f" ] || { echo "HTTP 404: Not Found (fake: $path)" >&2; exit 1; }
jq -r "$filter" "$FAKE_GH_DIR/$f"
EOF
chmod 755 "$tmp/bin/gh"

sha=1111111111111111111111111111111111111111
repo=o/r

# run ID WORKFLOW_ID NAME STATUS CONCLUSION|null [HEAD_REPO]: one workflow run, as the API lists it
run() {
  local c=$5
  [ "$c" = null ] || c="\"$c\""
  printf '{"id":%s,"workflow_id":%s,"name":"%s","status":"%s","conclusion":%s,"head_sha":"%s",' \
    "$1" "$2" "$3" "$4" "$c" "$sha"
  printf '"event":"push","head_branch":"main","head_repository":{"full_name":"%s"},' "${6:-$repo}"
  printf '"repository":{"full_name":"%s"}}' "$repo"
}
# job NAME STATUS CONCLUSION|null
job() {
  local c=$3
  [ "$c" = null ] || c="\"$c\""
  printf '{"name":"%s","status":"%s","conclusion":%s}' "$1" "$2" "$c"
}

# A green commit: workflow ci holds the three required checks (version-bump skipped, as on a
# push), and workflow lab, which holds none, failed. Prints the fixture directory.
green() {
  local d=$tmp/$1
  mkdir -p "$d"
  echo "{\"object\":{\"type\":\"commit\",\"sha\":\"$sha\"}}" > "$d/head.json"
  echo '{"status":"identical"}' > "$d/compare.json"
  echo '[{"type":"deletion"},{"type":"required_status_checks","parameters":{"required_status_checks":[
    {"context":"lint","integration_id":15368},{"context":"version-bump","integration_id":15368},
    {"context":"test (a)","integration_id":15368}]}}]' > "$d/rules.json"
  echo "{\"workflow_runs\":[$(run 11 1 ci completed success),$(run 12 2 lab completed failure)]}" > "$d/runs.json"
  echo "{\"jobs\":[$(job lint completed success),$(job version-bump completed skipped),$(job 'test (a)' completed success)]}" > "$d/jobs-11.json"
  echo "{\"jobs\":[$(job lab completed failure)]}" > "$d/jobs-12.json"
  echo "$d"
}

failed=0
# expect NAME EXIT TEXT DIR FAKE_GH_FAIL ARGS...: the gate exits EXIT, says TEXT on stderr, and
# prints the SHA on stdout exactly when it passes. Each case gets its own step summary: on the
# runner, the lint step's GITHUB_STEP_SUMMARY would otherwise show every passing case's report.
expect() {
  local name=$1 want=$2 text=$3 dir=$4 apifail=$5 out rc=0
  shift 5
  out=$(FAKE_GH_DIR=$dir FAKE_GH_FAIL=$apifail PATH="$tmp/bin:$PATH" CI_GREEN_POLL_SECONDS=1 \
    GITHUB_STEP_SUMMARY=$dir/summary "$gate" "$@" 2> "$dir/stderr") || rc=$?
  if [ "$rc" = "$want" ] && grep -qF -- "$text" "$dir/stderr" &&
    { { [ "$want" = 0 ] && [ "$out" = "$sha" ]; } || { [ "$want" != 0 ] && [ -z "$out" ]; }; }; then
    echo "ok - $name"
  else
    echo "not ok - $name: exit $rc (want $want), stdout '$out', stderr:"
    sed 's/^/    /' "$dir/stderr"
    failed=1
  fi
}

after_ci=(--repo "$repo" --ref refs/heads/main --event workflow_run --sha "$sha" --run-event push
  --run-head-branch main --run-head-repo "$repo" --run-conclusion success)
weekly=(--repo "$repo" --ref refs/heads/main --event schedule)

d=$(green pass)
expect "green; a failed workflow holding no required check doesn't count" 0 \
  "passed CI on main: all 3 required checks" "$d" 0 "${after_ci[@]}"

d=$(green weekly)
expect "schedule publishes main's head" 0 "commit to publish: $sha (schedule)" "$d" 0 "${weekly[@]}"

d=$(green api-down)
expect "API down: three tries, then fail" 1 "could not read main's head" "$d" 1 "${weekly[@]}"
tries=$(grep -c . "$d/calls.log" 2> /dev/null || true)
[ "$tries" = 3 ] || { echo "not ok - API down: ${tries:-0} tries, not 3"; failed=1; }

d=$(green running)
echo "{\"workflow_runs\":[$(run 11 1 ci in_progress null)]}" > "$d/runs.json"
echo "{\"jobs\":[$(job lint completed success),$(job 'test (a)' in_progress null)]}" > "$d/jobs-11.json"
expect "CI still running, --wait 0" 1 "still running after 0s" "$d" 0 "${after_ci[@]}" --wait 0

d=$(green running-then-green)
echo "{\"workflow_runs\":[$(run 11 1 ci in_progress null)]}" > "$d/runs-1.json"
echo "{\"jobs\":[$(job lint completed success),$(job 'test (a)' in_progress null)]}" > "$d/jobs-11-1.json"
expect "CI still running, then green within --wait" 0 "passed CI on main" "$d" 0 "${after_ci[@]}" --wait 10

d=$(green running-then-red)
echo "{\"workflow_runs\":[$(run 11 1 ci in_progress null)]}" > "$d/runs-1.json"
echo "{\"jobs\":[$(job lint completed success),$(job 'test (a)' in_progress null)]}" > "$d/jobs-11-1.json"
echo "{\"workflow_runs\":[$(run 11 1 ci completed failure)]}" > "$d/runs.json"
echo "{\"jobs\":[$(job lint completed success),$(job version-bump completed skipped),$(job 'test (a)' completed failure)]}" > "$d/jobs-11.json"
expect "CI still running, then red within --wait" 1 "required check 'test (a)' concluded failure" "$d" 0 \
  "${after_ci[@]}" --wait 10

d=$(green queued)
echo "{\"workflow_runs\":[$(run 11 1 ci queued null)]}" > "$d/runs.json"
echo '{"jobs":[]}' > "$d/jobs-11.json"
expect "CI queued and never starts, --wait 2" 1 "still running after 2s" "$d" 0 "${after_ci[@]}" --wait 2

d=$(green job-failed)
echo "{\"jobs\":[$(job lint completed failure),$(job version-bump completed skipped),$(job 'test (a)' completed success)]}" > "$d/jobs-11.json"
expect "green run, but a required job failed (continue-on-error)" 1 "required check 'lint' concluded failure" \
  "$d" 0 "${after_ci[@]}"

d=$(green two-workflows)
echo "{\"jobs\":[$(job lint completed success),$(job lab completed failure)]}" > "$d/jobs-12.json"
expect "a required check in two workflows, one red" 1 "workflow 'lab' concluded failure" "$d" 0 "${after_ci[@]}"

d=$(green missing-check)
echo "{\"jobs\":[$(job lint completed success),$(job version-bump completed skipped)]}" > "$d/jobs-11.json"
expect "a required check no push run has" 1 "required check 'test (a)' is not a job" "$d" 0 "${after_ci[@]}"

d=$(green no-rules)
echo '[{"type":"deletion"},{"type":"pull_request"}]' > "$d/rules.json"
expect "no required checks on main" 1 "zero checks is never green" "$d" 0 "${after_ci[@]}"

d=$(green fork-run)
echo "{\"workflow_runs\":[$(run 11 1 ci completed success someone/r)]}" > "$d/runs.json"
expect "only a fork's push run" 1 "no push run on main" "$d" 0 "${after_ci[@]}"

d=$(green not-on-main)
echo '{"status":"diverged"}' > "$d/compare.json"
expect "not on main" 1 "is not on o/r's main" "$d" 0 "${after_ci[@]}"

d=$(green head-not-commit)
echo "{\"object\":{\"type\":\"tag\",\"sha\":\"$sha\"}}" > "$d/head.json"
expect "main's ref is not a commit" 1 "is not a commit" "$d" 0 "${weekly[@]}"

d=$(green jobs-unlisted)
rm "$d/jobs-12.json"
expect "a run's jobs can't be listed" 1 "could not list the jobs of run 12" "$d" 0 "${after_ci[@]}"

d=$(green pr-run)
expect "workflow_run from a pull request on a branch named main" 1 "event is 'pull_request', not push" "$d" 0 \
  --repo "$repo" --ref refs/heads/main --event workflow_run --sha "$sha" --run-event pull_request \
  --run-head-branch main --run-head-repo "$repo" --run-conclusion success

d=$(green fork-event)
expect "workflow_run from a fork" 1 "head repository is 'someone/r', not o/r" "$d" 0 \
  --repo "$repo" --ref refs/heads/main --event workflow_run --sha "$sha" --run-event push \
  --run-head-branch main --run-head-repo someone/r --run-conclusion success

d=$(green dispatch-sha)
expect "workflow_dispatch with a chosen SHA" 1 "takes no --sha" "$d" 0 \
  --repo "$repo" --ref refs/heads/main --event workflow_dispatch --sha "$sha"

d=$(green dispatch-branch)
expect "workflow_dispatch from another branch" 1 "releases run from main only" "$d" 0 \
  --repo "$repo" --ref refs/heads/feature --event workflow_dispatch

d=$(green newline)
expect "a value can't start a new log line" 1 "head repository is 'o/r?::warning::x'" "$d" 0 \
  --repo "$repo" --ref refs/heads/main --event workflow_run --sha "$sha" --run-event push \
  --run-head-branch main --run-head-repo "o/r
::warning::x" --run-conclusion success

# release.yml's gate step calls the gate the same way on every trigger: --wait, then --sha and
# the four --run-* flags from github.event.workflow_run, which is empty outside workflow_run, so
# the weekly and manual runs pass all five with empty values. Any --wait longer than the polls
# below does here. If the step's flags change, change step_args with them.
# step_args EVENT [SHA RUN_EVENT RUN_BRANCH RUN_REPO RUN_CONCLUSION]: sets args to that call.
step_args() {
  args=(--repo "$repo" --ref refs/heads/main --event "$1" --wait 1200 --sha "${2:-}"
    --run-event "${3:-}" --run-head-branch "${4:-}" --run-head-repo "${5:-}" --run-conclusion "${6:-}")
}

step_args schedule
d=$(green step-schedule)
expect "gate step, schedule: publishes main's head" 0 "commit to publish: $sha (schedule)" "$d" 0 "${args[@]}"

step_args workflow_dispatch
d=$(green step-dispatch)
expect "gate step, workflow_dispatch: publishes main's head" 0 "commit to publish: $sha (workflow_dispatch)" \
  "$d" 0 "${args[@]}"

step_args workflow_run "$sha" push main "$repo" success
d=$(green step-after-ci)
expect "gate step, workflow_run: publishes the CI run's commit" 0 "passed CI on main: all 3 required checks" \
  "$d" 0 "${args[@]}"

# schedule and workflow_dispatch take the same path through the gate; schedule stands for both.
step_args schedule
d=$(green step-schedule-red)
echo "{\"workflow_runs\":[$(run 11 1 ci completed failure)]}" > "$d/runs.json"
echo "{\"jobs\":[$(job lint completed success),$(job version-bump completed skipped),$(job 'test (a)' completed failure)]}" > "$d/jobs-11.json"
expect "gate step, schedule: main's CI is red" 1 "required check 'test (a)' concluded failure" "$d" 0 \
  "${args[@]}"

# Main's CI is still running for two looks, then green: the gate keeps waiting, then passes,
# and reads main's head only once.
step_args schedule
d=$(green step-schedule-running)
for n in 1 2; do
  echo "{\"workflow_runs\":[$(run 11 1 ci in_progress null)]}" > "$d/runs-$n.json"
  echo "{\"jobs\":[$(job lint completed success),$(job 'test (a)' in_progress null)]}" > "$d/jobs-11-$n.json"
done
expect "gate step, schedule: waits while main's CI runs, then publishes" 0 "waiting 1s for:" "$d" 0 \
  "${args[@]}"
# Neither file exists if the gate stopped before its first API call.
looks=$(cat "$d/runs-count" 2> /dev/null || echo 0)
heads=$(grep -c 'git/ref/heads/main' "$d/calls.log" 2> /dev/null || true)
if [ "$looks" != 3 ] || [ "${heads:-0}" != 1 ]; then
  echo "not ok - gate step, waiting: $looks looks at the runs (want 3), main's head read ${heads:-0} times (want 1)"
  failed=1
fi

# After CI, the run that triggered the release is green, but another workflow holding a required
# check (lab here) is red, as one can be in a repository whose required checks span workflows.
step_args workflow_run "$sha" push main "$repo" success
d=$(green step-after-ci-red)
echo '[{"type":"required_status_checks","parameters":{"required_status_checks":[{"context":"lint"},
  {"context":"version-bump"},{"context":"test (a)"},{"context":"lab"}]}}]' > "$d/rules.json"
expect "gate step, workflow_run: another workflow holding a required check is red" 1 \
  "required check 'lab' concluded failure" "$d" 0 "${args[@]}"

exit "$failed"
