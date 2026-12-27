#!/usr/bin/env bash
# Release gate (.github/workflows/release.yml, gate job): proves that one commit passed CI on main
# before anything is checked out or published, then prints that commit's SHA, the only line on
# stdout. Every message goes to stderr.
#
#   .github/ci/ci-green.sh --repo OWNER/NAME --ref REF --event EVENT [--wait SECONDS]
#       [--sha SHA --run-event EVENT --run-head-branch BRANCH --run-head-repo OWNER/NAME
#        --run-conclusion CONCLUSION]
#
# release.yml passes github.repository, github.ref and github.event_name and, for workflow_run,
# the CI run's head_sha, event, head_branch, head_repository.full_name and conclusion. The same
# flags reproduce any trigger locally with read-only gh credentials (AGENTS.md, Commands). Needs gh
# and a token that can read this repository's Actions runs (GH_TOKEN with actions: read in CI).
#
# 1. The commit. workflow_run: the CI run's head_sha, and only when that run was a successful push
#    run on main in this repository. schedule and workflow_dispatch: main's head, resolved once
#    here; they take no SHA, so no caller chooses the commit. Every trigger must run from main.
# 2. The commit is on main: compare/<sha>...main says identical or ahead.
# 3. Every status check the active rules on main require (required_status_checks, from every
#    ruleset) is a job in that commit's push runs on main in this repository, each such job ended
#    success or skipped (version-bump runs on pull requests only), and every such run, so every
#    workflow that holds a required check, completed with conclusion success. pull_request,
#    schedule and manual runs don't count, nor do runs from forks.
# Anything else fails closed: ::error:: lines and exit 1. --wait polls every 30 s while a run the
# answer depends on is still queued or in progress, and fails if it is still going after that.
# GitHub deletes workflow runs after the repository's Actions retention period (at most 90 days on
# a public repository, since 2026-10-01), so a commit older than that fails here too.
# Works with bash 3.2 (macOS) as well as the runner's bash.
set -euo pipefail

branch=main
poll=${CI_GREEN_POLL_SECONDS:-30}  # tests only

fail() { printf '::error::%s\n' "$*" >&2; exit 1; }
note() { printf '%s\n' "$*" >&2; }
# Values from the event payload, made safe to print: one line, no workflow-command tricks.
clean() { printf '%s' "$1" | LC_ALL=C tr -c 'A-Za-z0-9_.,:/@()+ -' '?' | cut -c1-120; }

# gh api, three tries (GitHub's API has the odd transient 5xx). stdout is the result.
api() {
  local i out
  for i in 1 2 3; do
    if out=$(gh api "$@"); then
      [ -z "$out" ] || printf '%s\n' "$out"
      return 0
    fi
    [ "$i" -eq 3 ] || sleep 5
  done
  return 1
}

repo='' ref='' event='' sha='' run_event='' run_branch='' run_repo='' run_conclusion='' wait=0
while [ $# -gt 0 ]; do
  case $1 in
    --repo | --ref | --event | --sha | --run-event | --run-head-branch | --run-head-repo | \
      --run-conclusion | --wait)
      [ $# -ge 2 ] || fail "$1 needs a value" ;;
    *) fail "unknown argument: $(clean "$1")" ;;
  esac
  case $1 in
    --repo) repo=$2 ;;
    --ref) ref=$2 ;;
    --event) event=$2 ;;
    --sha) sha=$2 ;;
    --run-event) run_event=$2 ;;
    --run-head-branch) run_branch=$2 ;;
    --run-head-repo) run_repo=$2 ;;
    --run-conclusion) run_conclusion=$2 ;;
    --wait) wait=$2 ;;
  esac
  shift 2
done

re_repo='^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$'
re_sha='^[0-9a-f]{40}$'
re_num='^[0-9]+$'
[[ $repo =~ $re_repo ]] || fail "--repo must be OWNER/NAME, got '$(clean "$repo")'"
[[ $wait =~ $re_num ]] || fail "--wait must be a number of seconds, got '$(clean "$wait")'"
if ! [[ $poll =~ $re_num ]] || [ "$poll" -eq 0 ]; then
  fail "CI_GREEN_POLL_SECONDS must be a positive number"
fi
[ "$ref" = "refs/heads/$branch" ] ||
  fail "releases run from $branch only, and this run is on '$(clean "$ref")'"

# 1. The commit to publish, fixed once: everything below uses $sha.
case $event in
  workflow_run)
    [[ $sha =~ $re_sha ]] ||
      fail "workflow_run: --sha must be the CI run's 40-character head_sha, got '$(clean "$sha")'"
    [ "$run_event" = push ] ||
      fail "workflow_run: the CI run's event is '$(clean "$run_event")', not push: only a merge to $branch publishes"
    [ "$run_branch" = "$branch" ] ||
      fail "workflow_run: the CI run's head_branch is '$(clean "$run_branch")', not $branch"
    [ "$run_repo" = "$repo" ] ||
      fail "workflow_run: the CI run's head repository is '$(clean "$run_repo")', not $repo"
    [ "$run_conclusion" = success ] ||
      fail "workflow_run: the CI run concluded '$(clean "$run_conclusion")', not success"
    ;;
  schedule | workflow_dispatch)
    [ -z "$sha$run_event$run_branch$run_repo$run_conclusion" ] ||
      fail "$event publishes $branch's head: it takes no --sha or --run-* values"
    head=$(api "repos/$repo/git/ref/heads/$branch" --jq '.object.type + " " + .object.sha') ||
      fail "could not read $branch's head in $repo"
    if [ "${head%% *}" != commit ] || ! [[ ${head#commit } =~ $re_sha ]]; then
      fail "$branch's head in $repo is not a commit: '$(clean "$head")'"
    fi
    sha=${head#commit }
    ;;
  *) fail "unexpected event '$(clean "$event")': release.yml runs on workflow_run, schedule and workflow_dispatch" ;;
esac
note "commit to publish: $sha ($event)"

# 2. On main.
status=$(api "repos/$repo/compare/$sha...$branch?per_page=1" --jq .status) ||
  fail "could not compare $sha with $branch in $repo (not a commit of this repository?)"
case $status in
  identical | ahead) note "on $branch: compare says $status" ;;
  *) fail "$sha is not on $repo's $branch (compare $sha...$branch says '$(clean "$status")'); nothing published" ;;
esac

# 3. What the rules on main require.
required=$(api --paginate "repos/$repo/rules/branches/$branch?per_page=100" \
  --jq '.[] | select(.type == "required_status_checks") | .parameters.required_status_checks[].context' |
  LC_ALL=C sort -u) || fail "could not read the rules that apply to $branch in $repo"
[ -n "$required" ] ||
  fail "no active ruleset requires a status check on $branch in $repo, and zero checks is never green"

# This commit's push runs on main in this repository, one line each: id, workflow id, name,
# status, conclusion. $sha and $repo are validated above, so they are safe inside the filter.
list_runs() {
  api --paginate "repos/$repo/actions/runs?head_sha=$sha&event=push&branch=$branch&exclude_pull_requests=true&per_page=100" \
    --jq ".workflow_runs[] | select(.head_sha == \"$sha\" and .event == \"push\" and .head_branch == \"$branch\"
      and .head_repository.full_name == \"$repo\" and .repository.full_name == \"$repo\")
      | [.id, .workflow_id, .name, .status, (.conclusion // \"none\")] | @tsv"
}

# A run's jobs (its latest attempt), one line each: run id, job name (= check name), status,
# conclusion.
list_jobs() {
  api --paginate "repos/$repo/actions/runs/$1/jobs?filter=latest&per_page=100" \
    --jq ".jobs[] | [\"$1\", .name, .status, (.conclusion // \"none\")] | @tsv"
}

# One look at the runs. Sets verdict (pass, pending or fail), with reasons in failures and
# pending, and a line per counted run in passed.
check() {
  local runs jobs='' id wf name status conclusion ctx matches rid jname jstatus jconc
  local incomplete holding='' workflows=''
  failures='' pending='' passed=''
  runs=$(list_runs) || fail "could not list the push runs on $branch for $sha"
  [ -n "$runs" ] ||
    fail "no push run on $branch in $repo for $sha: only a commit whose CI ran on $branch can be published (pull_request, schedule and manual runs don't count, and GitHub deletes runs after the repository's Actions retention period, at most 90 days on a public repository); nothing published"
  while IFS=$'\t' read -r id wf name status conclusion; do
    [[ $id =~ $re_num ]] || fail "unexpected run id '$(clean "$id")'"
    jobs+=$(list_jobs "$id") || fail "could not list the jobs of run $id"
    jobs+=$'\n'
  done <<< "$runs"
  incomplete=$(awk -F'\t' '$4 != "completed"' <<< "$runs")

  # Each required check: at least one job by that name, and every such job success or skipped.
  while IFS= read -r ctx; do
    matches=$(ctx=$ctx awk -F'\t' '$2 == ENVIRON["ctx"]' <<< "$jobs")
    if [ -z "$matches" ]; then
      if [ -n "$incomplete" ]; then
        pending+="no job named '$ctx' yet"$'\n'
      else
        failures+="required check '$ctx' is not a job in any push run on $branch for $sha"$'\n'
      fi
      continue
    fi
    while IFS=$'\t' read -r rid jname jstatus jconc; do
      holding+="$rid"$'\n'
      if [ "$jstatus" != completed ]; then
        pending+="'$jname' is $jstatus (run $rid)"$'\n'
      elif [ "$jconc" != success ] && [ "$jconc" != skipped ]; then
        failures+="required check '$jname' concluded $jconc (run $rid)"$'\n'
      fi
    done <<< "$matches"
  done <<< "$required"

  # Every run of a workflow that holds a required check: completed, conclusion success.
  while IFS=$'\t' read -r id wf name status conclusion; do
    if grep -qx "$id" <<< "$holding"; then workflows+="$wf"$'\n'; fi
  done <<< "$runs"
  while IFS=$'\t' read -r id wf name status conclusion; do
    grep -qx "$wf" <<< "$workflows" || continue
    if [ "$status" != completed ]; then
      pending+="workflow '$name' is $status (run $id)"$'\n'
    elif [ "$conclusion" != success ]; then
      failures+="workflow '$name' concluded $conclusion (run $id)"$'\n'
    else
      passed+="$name (run $id): success"$'\n'
    fi
  done <<< "$runs"

  if [ -n "$failures" ]; then
    verdict=fail
  elif [ -n "$pending" ]; then
    verdict=pending
  else
    verdict=pass
  fi
}

deadline=$(($(date +%s) + wait))
while :; do
  check
  case $verdict in
    pass) break ;;
    fail)
      while IFS= read -r m; do [ -z "$m" ] || printf '::error::%s\n' "$m" >&2; done <<< "$failures"
      fail "$sha did not pass CI on $branch; nothing published"
      ;;
    pending)
      if [ "$(date +%s)" -ge "$deadline" ]; then
        while IFS= read -r m; do [ -z "$m" ] || printf '::error::still waiting: %s\n' "$m" >&2; done <<< "$pending"
        fail "CI on $branch for $sha was still running after ${wait}s; nothing published (the next release run publishes it once CI is green)"
      fi
      note "waiting ${poll}s for: $(tr '\n' ';' <<< "$pending")"
      sleep "$poll"
      ;;
  esac
done

count=$(grep -c . <<< "$required")
note "$sha passed CI on $branch: all $count required checks, in"
note "$passed"
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  {
    echo "Release gate: \`$sha\` passed CI on $branch ($count required checks):"
    echo
    while IFS= read -r m; do [ -z "$m" ] || echo "- $m"; done <<< "$passed"
  } >> "$GITHUB_STEP_SUMMARY"
fi
printf '%s\n' "$sha"
