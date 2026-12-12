# Resume Workflow

The domain of managing a candidate's verified factual background, screening target job openings against eligibility criteria, authoring tailored single-page resumes under independent review, and preparing structured application materials.

## Language

### Workspace & Materials

**Data Root**:
The single authoritative directory holding all personal background records, jobs, screening cases, resume tasks, and formal deliveries, separate from the program source.
_Avoid_: Repo root, runtime folder, database directory

**Master Material**:
A candidate's canonical source document—such as factual background, interests, or job preferences—from which every resume claim and application snippet must trace its origin.
_Avoid_: Profile dump, raw notes, cache text

**Material Revision**:
An immutable historical snapshot created whenever a change to a Master Material is explicitly accepted as the new factual baseline.
_Avoid_: Auto-save, draft copy, dirty file

**Supplement**:
A proposed factual addition discovered during resume authoring that awaits explicit verification before being merged into a Master Material.
_Avoid_: Patch, hotfix, inline edit

**Shared Asset Pool**:
A deduplicated collection of reusable visual assets—such as custom fonts and optional portraits—referenced by resume works across tasks.
_Avoid_: Static folder, media dump

### Jobs & Screening

**Job Opening**:
A distinct employer position captured with its original job description, completeness status, availability, and optional candidate notes.
_Avoid_: Listing card, scrape row, vacancy stub

**Screening Case**:
A bounded evaluation session that assesses a set of Job Openings through qualification checks, comparative trade-offs, and selection decisions without collapsing judgments into a single arbitrary score.
_Avoid_: Ranking list, score sheet, filter query

**Qualification Gate**:
A three-valued eligibility outcome (`PASS`, `FAIL`, or `UNCERTAIN`) derived from evaluating job requirements against verified Master Materials while preserving `UNKNOWN` when evidence is absent.
_Avoid_: Match score, hard filter, keyword hit

### Authoring, Review & Delivery

**Resume Task**:
A dedicated authoring effort targeting a specific Job Opening or general direction, tracking successive revisions from initial draft to formal delivery.
_Avoid_: Resume file, document folder, application

**Work Revision**:
A versioned resume artifact inside a Resume Task, recording its structured content, evidence bindings to Master Material revisions, and layout inspection outcomes.
_Avoid_: Build output, export snapshot

**Independent Review**:
A formal verification conducted by a reviewer who did not author the Work Revision, checking factual accuracy, omitted strengths, and rendered single-page presentation against the target job description.
_Avoid_: Self-check, lint pass, auto-approval

**Formal Delivery**:
The final, content-bound PDF deliverable of a reviewed Work Revision, marking the boundary where this system's core responsibility concludes.
_Avoid_: Preview PDF, submission, sent application

### Application Preparation

**Webcopy Library**:
A curated, length-calibrated collection of form-ready text snippets derived from Master Materials for filling online job application portals, tracked against factual drift without overwriting manual edits.
_Avoid_: Auto-filler, resume copy, scraper payload

**Workspace Profile**:
An optional, candidate-specific configuration stored inside the Data Root that declares personal preferences such as custom font expectations, portrait requirements, and chapter mappings without coupling them to the shared program.
_Avoid_: Global config, hardcoded preset, env file
