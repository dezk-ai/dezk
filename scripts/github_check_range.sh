#!/usr/bin/env bash
# Adapt GitHub pull request metadata for the shared commit-range checks.
set -euo pipefail

[[ ${PR_BASE:-} =~ ^[0-9a-f]{40}$ && ${PR_HEAD:-} =~ ^[0-9a-f]{40}$ ]]
test "$(git rev-parse --is-shallow-repository)" = false
test "$(git rev-parse HEAD^1)" = "$PR_BASE"
test "$(git rev-parse HEAD^2)" = "$PR_HEAD"
base=$(git merge-base "$PR_BASE" "$PR_HEAD")
printf 'CI_PIPELINE_SOURCE=merge_request_event\n'
printf 'CI_MERGE_REQUEST_EVENT_TYPE=merged_result\n'
printf 'CI_MERGE_REQUEST_DIFF_BASE_SHA=%s\n' "$base"
printf 'CI_MERGE_REQUEST_SOURCE_BRANCH_SHA=%s\n' "$PR_HEAD"
printf 'CI_PROJECT_DIR=%s\n' "$PWD"
