---
status: accepted
---

# Portable Font Subsetting and Data-Root Workspace Profile

We declare `fonttools[woff]>=4.50` as a first-class dependency to subset embedded custom fonts by default, and move all candidate-specific rules—custom font names, portrait requirements, webcopy chapter mappings, checklist numbering chapters, and legacy exclude prefixes—out of core source code into an optional Data Root configuration file (`配置/profile.json`).

## Considered Options

- **Keep `fonttools` optional with silent fallback**: Caused every generated `resume.html` to embed ~50 MB of full CJK font binaries silently, consuming gigabytes across revisions and deliveries.
- **Keep personal defaults hardcoded in Python modules**: Coupled the shared engine to one candidate's chapter numbers, personal experiences, and licensed font filenames, blocking open-source reuse and breaking whenever a user reorganizes their background document.

## Consequences

- Without `配置/profile.json`, the engine runs in a clean, portable open-source mode: optional portraits are supported and custom font checks verify that embedded fonts render without silent system fallback rather than asserting a specific font name.
- Candidates with personal conventions opt in via `配置/profile.json`, keeping the repository free of private data while preserving 100% compatibility with the classic A4 layout.
