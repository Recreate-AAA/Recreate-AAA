# Frontend replacement coverage

This document is the acceptance checklist for the React/Vite + FastAPI product
interface. A row is considered covered only when the operator-facing control,
its durable backend operation, and its retained evidence are all reachable
from the product server.

| Legacy capability | Product interface coverage | Verification |
| --- | --- | --- |
| Product shell and workflow navigation | Five persistent workspaces, searchable task index, eight-stage evidence track, task context, health counts, mobile drawer | `App.test.tsx`; browser smoke |
| Repository selection and immutable acquisition | Search/filter indexed repositories, readiness reasons, task ID, detached acquisition progress, cancel/retry, retained revision/fingerprint | `test_acquisition_cancel_failure_and_retry_are_persisted`; browser smoke |
| Trusted reference build | Global retained Harness profile, preflight, start/resume/retry/promotion, cancellation, round/job limits, durable terminal activity | `test_agentic_reference_build_promotes_digest_bound_offline_runtime`; browser smoke |
| Lite runtime assurance | Project Python, Node, Playwright, Chromium, static-Web and hosted judge diagnostics; explicit Chromium install | `test_environment_api_*`; browser smoke |
| Docker runtime assurance | Docker/browser/builder/evaluator/Agent/judge state, reference and full bootstrap, offline Agent/judge model selection | `test_environment_api_*`; browser smoke |
| Local model provisioning | Detect standard host Ollama inventory, atomic sync, custom local model-directory import, no host path retained in browser state | `test_environment_model_import_does_not_echo_host_path` |
| Sandbox resources | CPU, memory, PID and timeout limits with invalidation guidance | `test_environment_api_saves_resources_and_returns_frontend_safe_capabilities` |
| Reference play and recording | Lite/Docker player, start/stop preview, record/stop/abandon, durable take selection, media inspection | `test_reference_studio_state_is_safe_when_preview_is_blocked`; browser smoke |
| Recording editing and evidence | Non-destructive clip/original switch, replay, screenshot/video, trajectory and Playwright trace downloads | `test_reference_take_artifact_download_is_scoped_to_session`; frontend build |
| Dual recording approval | One curator action binds the take to hidden evaluator evidence and a licensed public frame sequence for the Agent | `test_reference_take_approval_binds_evaluator_and_public_sequence` |
| Public evidence pack | Search/paginate assets, include/exclude, destination editing, blocked-asset guidance, gameplay brief, draft and approval | `test_public_pack_review_accepts_selected_assets_without_rights_metadata`; frontend tests |
| Agent prompt and exact Harness prompt | Editable prompt plus exact formatted prompt preview containing public design, workspace contract, isolation and goal-mode rules | `test_full_harness_prompt_includes_system_design_and_runtime_contract`; frontend tests |
| Agent build lifecycle | Harness/agent/model capability probe, goal mode, start/continue/retry/cancel, retained sessions, rounds, live terminal and metrics | `test_failed_job_retries_and_running_job_cancels`; browser smoke |
| Hidden evaluator contract | JSON contract editor and review notes with approval gate | `test_evaluator_api_*`; frontend evaluator test |
| Browser assertions | Ordered click/key/wait actions, title/text/selectors, console-error rule, weight and timeout | `test_evaluator_api_*`; frontend evaluator test |
| Command tests | Explicit advanced command-array editor and supported placeholders | `test_evaluator_api_*`; frontend evaluator test |
| Trajectories | Guided recorder plus exact JSON/replay-command path, weighting, replay, removal confirmation | `test_evaluator_api_*`; reference studio tests |
| Calibration | Lite/Docker selection, readiness blockers, repeated reference/starter metrics, retry/recalibrate | `test_calibration_api_*`; frontend tests |
| Experiment index | Search and task/agent/model filters, run status and score index | frontend experiments test; browser smoke |
| Candidate playtesting | Immutable candidate launch/stop and loopback viewer without score mutation | `test_run_detail_*`; frontend tests |
| Evidence and fidelity review | Checkpoints, recordings, candidate/reference temporal comparisons, weighted scores, tests, trajectories and diagnostics | `test_run_detail_*`; browser smoke |
| Vision judge | Ground-truth/candidate selection, threshold/game-jam modes, thinking depth, governed comparison, run-and-attach, request bundle and output upload | `test_judge_api_queues_only_selected_governed_recordings`; frontend tests |
| Finalization and export | Actionable-run gate, calibration/isolation binding, stale-export diagnosis, public/curator/aggregate/checksum downloads | `test_review_projection_keeps_scores_but_omits_commands_and_paths`; frontend tests |
| Artifact browser | Governed file list, safe bounded text/image/video rendering and downloads | `test_run_detail_exposes_only_bounded_evidence_and_safe_play_state`; browser smoke |
| Prompt-folder batches | Local scan, game selection, multi-Harness matrix, concurrency/round controls, detached progress, cancel/resume/retry, logs and per-round conversations | `test_prompt_batch_api_projects_durable_targets_without_source_paths`; frontend batch test |
| Benchmark build matrix | Valid tasks × selected Harnesses, capability-on-start, goal mode, per-build progress and recovery | frontend batch test; browser smoke |
| Gameplay video intake | URL/provider or MP4 upload, plugin options, preview, bounded clip and fixed-source semantics | `test_gameplay_video_api_upload_clip_prepare_and_serve_frames`; frontend video test |
| Gameplay reference preparation | Sampling strategy/resolution/interval, timestamped frames, estimate, generated/editable gameplay brief | video API/UI tests; browser smoke |
| Persistent Video Agent | Start/cancel/recover durable analysis, live phase/round state, analysis document inspection, builder readiness gate | video-agent tests; frontend video test |
| Video build handoff | Fixed clip/frames/brief into the same Harness-neutral Agent build loop and continuation flow | video-agent/recreation tests; frontend video test |
| Legacy source import | Catalog/manual ID, engine, transcript/video/proxy/height/overwrite controls, metadata/artifact/error inspection | API tests; frontend legacy test |
| Legacy tutorial generation | Draft save, source preparation, Codex generation, validation outcome, retained event/tool feed and raw JSONL download | `test_legacy_codex_activity_filters_reasoning_and_serves_retained_log`; frontend legacy test |
| Legacy task viewer | Generated config, draft, validation checks and file inventory | API tests; frontend legacy test |
| Legacy packages and attempts | Preview caching, Godot readiness/version gate, ground-truth play, starter/GT editors, result, pass/fail/duration/cost/token metrics, trajectory and file tree | `test_legacy_package_projection_reports_godot_without_exposing_path`, `test_legacy_experiment_projection_includes_summary_metrics`; frontend legacy tests |
| Error, loading and motion behavior | Inline actionable errors, retry states, immediate pending labels, focused live motion and reduced-motion override | frontend tests; CSS audit; browser smoke |
| Browser-state safety | API projections omit private roots, evaluator payloads, credentials and host model paths; artifact IDs are bounded and path-checked | `test_browser_diagnostics_do_not_expose_workspace_paths`, API safety tests |

## Acceptance commands

```powershell
npm --prefix frontend run build
npm --prefix frontend test -- --run
uv run pytest -q
uv run ruff check bench_builder/web/api.py tests/test_web_api.py
git diff --check
```

The superseded frontend, its component tests, configuration, and runtime
dependency were removed after this matrix reached parity. The launch scripts
and product server use only the React build through FastAPI.
