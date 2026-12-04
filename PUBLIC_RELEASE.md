# Public release and repository synchronization

Public repository: `vishaldkale01/tradestack-algo-engine`
Private development repository: `vishaldkale01/algo-execution-service`

## History model

`vishaldkale01/tradestack-algo-engine` uses a sanitized Git history produced with `git filter-repo`.
Commit SHAs in `tradestack-algo-engine` intentionally differ from `algo-execution-service` because
restricted historical materials (third-party PDFs, historical Upstox token fixtures, runtime logs,
instrument master dumps, private session reports, scratch artifacts, and LFS-backed market recordings)
were excluded across all commits.

Keep `vishaldkale01/algo-execution-service` private with its full original history intact.

## Release requirements

Before publishing any new release to `tradestack-algo-engine`:

- Review changes on `algo-execution-service` and verify that no strategy, execution, or risk regressions were introduced unintentionally.
- Confirm gateway and engine security boundaries, environment secrets, and allowed Upstox account lists remain external to Git.
- Run the full Python test suite (`python -m pytest tests/ -v`) and verify all tests pass against synthetic fixtures.
- Scan all commits and diffs being published for credentials, tokens, private account IDs, local machine paths, logs, recordings, or restricted third-party materials.
- Rotate any credential ever exposed before or during development; deleting a file does not revoke an active secret.
- Preserve Apache License 2.0 notices (`LICENSE`) and third-party research citations without redistributing copyrighted PDFs or exchange data dumps.

## One-way synchronization workflow (no direct mirroring)

Use `algo-execution-service` as the sole primary development repository and publish reviewed releases **one way** to `tradestack-algo-engine`:

1. **Never run `git push --mirror` or automatically mirror private branches/tags** from `algo-execution-service` to `tradestack-algo-engine`. Doing so would reintroduce filtered historical SHAs, experimental branches, or Git LFS market data objects.
2. **Never edit `tradestack-algo-engine` independently** without porting reviewed changes back from or through `algo-execution-service`.
3. **Publish only explicitly reviewed commits or release patches** onto a clean checkout of `tradestack-algo-engine` (`git cherry-pick`, `git format-patch` / `git am`, or reviewed PRs containing only sanitized paths), maintaining tree parity for shared source/docs files without merging unrelated private history.
4. Keep runtime `.env` files, `NSE.json.gz`, `data/`, `logs/`, `reports/` JSON payloads, `scratch/`, `ref/`, and database exports outside both repositories.
5. Any automated or semi-automated sync helper must use least-privilege credentials, target only an explicit reviewed commit/diff, and enforce a pre-push path and secret check.
