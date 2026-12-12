---
status: accepted
---

# File Source of Truth with SQLite Derived Index

We keep human-readable Markdown and JSON files inside the Data Root as the sole source of truth, and add an optional, rebuildable SQLite database (`索引/workspace.db` with FTS5) strictly as a derived read index.

## Considered Options

- **Replace file storage with SQLite**: Breaks direct file inspection by humans and AI agents, invalidates historical backups/checkpoints, and raises migration risk for existing data roots.
- **Full-directory scans or JSON summary caches**: Full scans degrade beyond 60 seconds at 10,000+ jobs on Windows NTFS, while flat JSON caches lack multi-field filtering and full-text search.
- **Vector embeddings / semantic database**: Adds heavy external dependencies and non-deterministic retrieval that conflicts with this system's offline, evidence-verifiable design.

## Consequences

- Deleting `索引/workspace.db` never loses business data; the index rebuilds deterministically from source files.
- Backup, checkpoint, restore, and workspace merge operations must explicitly exclude `索引/workspace.db*` (including WAL/SHM sidecars) to avoid lock conflicts and meaningless binary diffs.
