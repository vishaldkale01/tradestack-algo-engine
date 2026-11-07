# Public release and repository synchronization

Planned public name: `tradestack-algo-engine`. Private development name: `algo-execution-service`.

## Release requirements

- Review and merge the coordinated gateway and engine security changes.
- Configure matching engine secrets, Redis-backed sessions, and the allowed Upstox account list.
- Run the full Python suite, Node security tests, browser smoke test, and a local paper-session walkthrough.
- Scan all history and branches for credentials; inspect binary recordings and reference PDFs separately.
- Remove private account data and any material without redistribution permission.
- Rotate any exposed credentials; deleting files or renaming a repository does not revoke them.
- Choose a license for the Python project before inviting public reuse.

Do not mark a release as fully audited while history/binary review or live OAuth verification remains outstanding.

## Keep the two copies aligned

Use the private repository as the development source. Publish reviewed release commits one way to the public repository.
Do not edit both independently. The public copy can lag while private changes are being tested; at each published
release, both should point to the same reviewed commit and tree.

If the original repository is renamed to the public name and its old name is reused for a new private repository,
verify every clone's remotes before pushing. The old URL will address the new repository.

Do not blindly mirror every branch or tag: that can expose experiments and old history.
Keep runtime credentials, recordings, logs, and database exports outside both repositories.
A sync job must be restricted to the private source repository, use least-privilege credentials,
and publish only the explicitly selected reviewed commit. No automatic publishing is configured by this patch.
