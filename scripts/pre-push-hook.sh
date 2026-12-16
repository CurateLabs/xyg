#!/usr/bin/env bash
# The git pre-push hook; `make hooks` copies it into the clone. It is not a
# pre-commit hook because pre-commit checks only the first ref of a push.
set -euo pipefail

# Git exports these to hooks; tests that create their own repositories must not
# inherit them.
root="$(git rev-parse --show-toplevel)"
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_PREFIX

# A branch from before the gate has nothing to run.
[[ -x "$root/scripts/pre-push.sh" ]] || exit 0

failed=""
while read -r local_ref local_sha _remote_ref _remote_sha; do
  # Deleting a ref pushes no code.
  if [[ "$local_sha" =~ ^0+$ ]]; then continue; fi
  # A commit on main went through a pull request, so its tag needs no new run.
  if [[ "$local_ref" == refs/tags/* ]] && git merge-base --is-ancestor "$local_sha" origin/main; then continue; fi
  # The same commit may be pushed under two names; a failure needs no second run.
  if [[ "$failed" == *"$local_sha"* ]]; then continue; fi
  "$root/scripts/pre-push.sh" "$local_sha" </dev/null || failed+=" $local_sha"
done
[[ -z "$failed" ]]
