---
status: accepted
---

# Separate Read-Only Peek from Explicit Material Accept

We separate read-only inspection (`peek_material`) from explicit baseline acceptance (`accept_material`), and discontinue automatic writes to the unused `索引/资料/*.json` files. Previously, internal material reads implicitly committed new revisions to disk, causing read-only diagnostics, dry-run compaction, and job overviews to mutate state without holding the workspace lock or crash whenever a `.pending` transaction existed.

## Considered Options

- **Acquire exclusive write locks on all read commands**: Prevents lockless writes but blocks concurrent reads and still leaves `doctor` and `dry-run` violating read-only semantics.
- **Keep implicit commits only when dirty**: Still mutates history during inspection and breaks fault diagnosis when uncommitted `.pending` transactions exist.

## Consequences

- Read-only commands (`workspace doctor`, `job overview`, `task open`, `compact-evidence --dry-run`) never acquire write locks or alter disk state, while still reporting dirty/unaccepted material edits accurately.
- New material revisions are persisted only through explicit write workflows (`material read/update`, `supplement apply`, `task save`, or explicit capture).
