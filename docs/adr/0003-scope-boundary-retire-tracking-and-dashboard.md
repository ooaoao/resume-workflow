---
status: accepted
---

# Scope Boundary: Retire Built-in Dashboard and Application Tracking

We terminate the core system's responsibility at Formal Delivery (verified, content-bound PDF) and structured form-filling preparation (`webcopy` payload export), retiring the built-in static HTML dashboard and active application/submission tracking writes. Existing historical records under `业务记录/` remain strictly read-only compatible, and site-specific browser automation scripts are distributed separately.

## Considered Options

- **Maintain an all-in-one job tracker and dashboard inside the CLI**: Couples core authoring and screening logic to volatile third-party portal layouts, inflates CLI surface area, and slows every workspace overview by scanning thousands of legacy tracking rows.
- **Hard-delete legacy tracking readers**: Breaks read access to historical application logs and audit trails already stored in existing user data roots.

## Consequences

- External dashboards or trackers can query the read-only tables in `索引/workspace.db` without bloating the core package.
- Historical `业务记录/` entries remain inspectable via read-only compatibility APIs, while new write commands for application progress and report ingestion are removed.
