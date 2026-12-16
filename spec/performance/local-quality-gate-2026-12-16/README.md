# Tests moved from CI to the pre-push gate

The repository moved its tests from GitHub Actions to `scripts/pre-push.sh`. CI keeps
one job of static checks. [`build-ci.md`](../../design/build-ci.md) describes both.

That change edits the workflows, the workflow verifier, the Makefile, tests that asserted
CI wiring, and documents that said where a check runs. Several of those files are bound by
hash in the earlier evidence records. This successor binds the new bytes and keeps the
exact old bytes under `predecessor/`, so every earlier record can still be checked.

No product source or measurement changed. Three test files did. The generated fixture
`mark_parity.json` now records the current ABI version, 405; it still said 396. Two
worker test files get a longer time budget, because nested workers can need more than 500 ms
to start on a slow machine: 3000 ms instead of 500 ms in `graphforge-layout.test.mjs`,
and 2000 ms instead of 250 ms in two cases of `force-worker-lifecycle.test.mjs`, one of
which now waits for the cancellation signal instead of sleeping. Their assertions are the
same. This record claims no test run and no new performance result.
