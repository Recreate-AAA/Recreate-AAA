---
name: builder-progress
description: Record Builder self-reported progress and optional screenshots.
---

Use get_progress on resume for compact progress, versions and requirement ids grouped by status (ids not listed are pending).
Read complete requirements and evidence only for the next work batch with
get_progress(requirement_ids=[...]); detail="full" retrieves the full catalog when
needed. Summary mode does not change stored checks or scoring.
Build and play the game using normal harness tools. Report meaningful batches with update_progress.

This tool records the Builder's assessment. It does not judge the game or require
source audits, hash audits, carry-forward reports, safety gates, approval packages
or extra verification harnesses. Version changes preserve previous statuses;
update affected items yourself when their behavior changes. Do not produce audit
files merely to report progress.

Requirements with a scored rule probe are measured, not reported: their status comes
from `rule_probes` on the build as it stands, so do not report them. After any change to
the game they wait for the probes again. Run `rule_probes` (and `controls_check` from
load) after your last change, before you declare the goal complete: the Harness checks both.

Checks use requirement_id and status (passed, partial, failed, pending, unavailable).
Reason and evidence are optional. Keep assessments honest and unknowns explicit.
Report runtime_checks and instance_checks when useful. Preserve the requested scope.

Each update has request_id, optional base_snapshot_id, summary, checks,
runtime_checks, instance_checks, captures and preview. Older snapshot IDs are
merged into the latest state. Reuse a request_id only for an identical retry.
The tool maintains builder_checks.json and the snapshot timeline for the UI.

Optional screenshots: captures [{id, path, label, build_version, captured_at}].
Prefer verification/ for attachments. Unreadable attachments are skipped with a
warning; they never reject the checklist batch. Bboxes are optional metadata. Consider beginning, middle and outcome frames when
useful; zero, one or many are fine. Do not replay the whole game just for screenshots.
Evidence may reference capture_id or a verification JSON/text path. Version labels
are metadata, not reporting gates. preview.mode accepts auto, capture or none.

Use the bound builder_progress MCP tools or the runtime prompt's CLI:
python <absolute-builder_progress_tools.py> --run-dir <run-root> get
python <absolute-builder_progress_tools.py> --run-dir <run-root> update --request <json-path-or->

Finish the requested game and report remaining gaps. Do not add an independent Judge.

Reports prefer warnings over rejection: malformed individual checks are skipped,
valid checks still save, duplicate IDs use the last valid entry, and non-text
reasons are converted to text. Read progress.warnings for the affected IDs.
Attachment reading does not require checksum revalidation.
