# Agent continuation rules

1. Read `PROJECT.md` and `DECISIONS.md` before working.
2. Never change risk, order, execution, or strategy logic without explaining the change and adding/updating tests.
3. Never enable or modify live-trading configuration.
4. Never print, commit, or expose secrets; refer only to environment-variable names.
5. Work on a git branch and keep commits small.
6. Preserve clock parity, non-blocking tick processing, unpriced-exit protection, and paper-only defaults.
