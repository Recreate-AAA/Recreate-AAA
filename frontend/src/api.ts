import { requestJson as request, requestText as textRequest } from './http'
import type {
  Acquisition,
  AgentBuild,
  Bootstrap,
  CalibrationState,
  EvaluatorState,
  HarnessInfo,
  HarnessSettings,
  HarnessSettingsState,
  JudgeState,
  ReferenceBuildJob,
  ReferenceBuildState,
  ReferenceStudioState,
  Repository,
  RunDetail,
  RunSummary,
  BuildHistoryItem,
  BuildProgressHistoryResponse,
  BuildProgressSnapshot,
  ReviewState,
  PublicAsset,
  PublicPackState,
  PromptBatch,
  PromptBatchScan,
  TaskDetail,
  TaskEnvironment,
  VideoCatalog,
  VideoAgentState,
  VideoProject,
  WikiResearchConfig,
} from './types'

export const api = {
  createRecordingTask: (input: { task_id: string; name: string; instruction: string }) => request<import('./types').TaskSummary>('/api/recording-tasks', { method: 'POST', body: JSON.stringify(input) }),
  checkpoints: (task: string) => request<import('./types').Checkpoints>(`/api/tasks/${encodeURIComponent(task)}/checkpoints`),
  saveCheckpoints: (task: string, value: import('./types').Checkpoints) => request<import('./types').Checkpoints>(`/api/tasks/${encodeURIComponent(task)}/checkpoints`, { method: 'PUT', body: JSON.stringify(value) }),
  recordingLibrary: (taskId: string) => request<{ folder: string; warnings: string[]; recordings: Array<{ sessionId: string; label: string; videoUrl: string }> }>(`/api/tasks/${encodeURIComponent(taskId)}/recording-library`),
  openRecordingFolder: (taskId: string) => request(`/api/tasks/${encodeURIComponent(taskId)}/recording-library/open-folder`, { method: 'POST' }),
  taskPackage: (taskId: string) => request<import('./types').TaskPackage>(`/api/tasks/${encodeURIComponent(taskId)}/package`),
  taskPackageFileUrl: (taskId: string, path: string, playback = false) => `/api/tasks/${encodeURIComponent(taskId)}/package/file?path=${encodeURIComponent(path)}${playback ? '&playback=true' : ''}`,

  importDevelopmentAssets: (task: string, draft: string) => request<import('./types').DevelopmentInputs>(`/api/tasks/${encodeURIComponent(task)}/development-inputs/${encodeURIComponent(draft)}/assets`, {method:'POST'}),

  developmentInputs: (task: string, draft = 'default') => request<import('./types').DevelopmentInputs>(`/api/tasks/${encodeURIComponent(task)}/development-inputs/${encodeURIComponent(draft)}`),
  developmentDrafts: (task: string) => request<Array<{ draftId: string; name: string }>>(`/api/tasks/${encodeURIComponent(task)}/development-drafts`),
  newDevelopmentDraft: (task: string, source = 'default', runId?: string) => request<import('./types').DevelopmentInputs>(`/api/tasks/${encodeURIComponent(task)}/development-inputs`, { method: 'POST', body: JSON.stringify({ source, run_id: runId }) }),
  saveDevelopmentInputs: (task: string, draft: string, instruction: string, recordingIds: string[], recordingMode: "video" | "session" = "video") => request<import('./types').DevelopmentInputs>(`/api/tasks/${encodeURIComponent(task)}/development-inputs/${encodeURIComponent(draft)}`, { method: 'PUT', body: JSON.stringify({ instruction, recording_ids: recordingIds, recording_mode: recordingMode }) }),
  writeDevelopmentFile: (task: string, draft: string, path: string, file: Blob | null) => request<import('./types').DevelopmentInputs>(`/api/tasks/${encodeURIComponent(task)}/development-inputs/${encodeURIComponent(draft)}/file?path=${encodeURIComponent(path)}`, { method: file ? 'PUT' : 'DELETE', ...(file ? {body: file, headers: {'Content-Type': 'application/octet-stream'}} : {}) }),
  extractDevelopmentScreenshots: (task: string, draft: string, recordingId: string, count: number) => request<import('./types').DevelopmentInputs>(`/api/tasks/${encodeURIComponent(task)}/development-inputs/${encodeURIComponent(draft)}/screenshots`, { method: 'POST', body: JSON.stringify({ recording_id: recordingId, count }) }),

  bootstrap: () => request<Bootstrap>('/api/bootstrap'),
  promptBatches: () => request<PromptBatch[]>('/api/prompt-batches'),
  promptBatch: (batchId: string) => request<PromptBatch>(`/api/prompt-batches/${encodeURIComponent(batchId)}`),
  scanPromptBatch: (rootPath: string) => request<PromptBatchScan>('/api/prompt-batches/scan', { method: 'POST', body: JSON.stringify({ root_path: rootPath }) }),
  startPromptBatch: (input: { root_path: string; game_keys: string[]; harnesses: Array<{ configuration_id: string; key?: string; label?: string }>; concurrency: number; through_round: number }) => request<PromptBatch>('/api/prompt-batches', { method: 'POST', body: JSON.stringify(input) }),
  cancelPromptBatch: (batchId: string) => request<PromptBatch>(`/api/prompt-batches/${encodeURIComponent(batchId)}`, { method: 'DELETE' }),
  resumePromptBatch: (batchId: string, retryFailed: boolean) => request<PromptBatch>(`/api/prompt-batches/${encodeURIComponent(batchId)}/resume`, { method: 'POST', body: JSON.stringify({ retry_failed: retryFailed }) }),
  promptBatchConversation: (batchId: string, targetId: string, signal?: AbortSignal) => request<{ targetId: string; turns: Array<{ round: number; attempt: number; status: string; prompt: string; events: string }> }>(`/api/prompt-batches/${encodeURIComponent(batchId)}/targets/${encodeURIComponent(targetId)}/conversation`, { signal }),
  runs: () => request<RunSummary[]>('/api/runs'),
  buildHistory: () => request<BuildHistoryItem[]>('/api/build-history'),
  deleteExperiment: (taskId: string, runId: string) =>
    request<{ deleted: boolean }>(`/api/runs/${encodeURIComponent(taskId)}/${encodeURIComponent(runId)}`, { method: 'DELETE' }),
  deleteBuildHistory: (historyId: string) =>
    request<{ deleted: boolean }>(`/api/build-history/${encodeURIComponent(historyId)}`, { method: 'DELETE' }),
  run: (taskId: string, runId: string) =>
    request<RunDetail>(`/api/runs/${encodeURIComponent(taskId)}/${encodeURIComponent(runId)}`),
  startRunPlay: (taskId: string, runId: string) =>
    request<RunDetail>(`/api/runs/${encodeURIComponent(taskId)}/${encodeURIComponent(runId)}/play`, { method: 'POST' }),
  stopRunPlay: (taskId: string, runId: string) =>
    request<RunDetail>(`/api/runs/${encodeURIComponent(taskId)}/${encodeURIComponent(runId)}/play`, { method: 'DELETE' }),
  artifactText: textRequest,
  task: (taskId: string) => request<TaskDetail>(`/api/tasks/${encodeURIComponent(taskId)}`),
  taskEnvironment: (taskId: string) => request<TaskEnvironment>(`/api/tasks/${encodeURIComponent(taskId)}/environment`),
  saveTaskResources: (taskId: string, input: { cpus: number; memory_mb: number; pids_limit: number; timeout_seconds: number }) => request<TaskEnvironment>(`/api/tasks/${encodeURIComponent(taskId)}/environment/resources`, { method: 'PUT', body: JSON.stringify(input) }),
  installChromium: (taskId: string) => request<{ install: { status: string; ready: boolean; message: string; missingTools: string[] }; environment: TaskEnvironment }>(`/api/tasks/${encodeURIComponent(taskId)}/environment/chromium`, { method: 'POST' }),
  bootstrapReferenceRuntime: (taskId: string) => request<{ report: { status: string; saved: boolean; message: string }; environment: TaskEnvironment }>(`/api/tasks/${encodeURIComponent(taskId)}/environment/reference-bootstrap`, { method: 'POST' }),
  bootstrapRuntime: (taskId: string, input: { model: string; judge_model: string | null; require_judge: boolean }) => request<{ report: { status: string; saved: boolean; message: string }; environment: TaskEnvironment }>(`/api/tasks/${encodeURIComponent(taskId)}/environment/runtime-bootstrap`, { method: 'POST', body: JSON.stringify(input) }),
  importOfflineModels: (taskId: string, sourcePath = '') => request<{ message: string; environment: TaskEnvironment }>(`/api/tasks/${encodeURIComponent(taskId)}/environment/models/import`, { method: 'POST', body: JSON.stringify({ source_path: sourcePath }) }),
  repositories: (query = '', signal?: AbortSignal) =>
    request<Repository[]>(`/api/repositories?query=${encodeURIComponent(query)}`, { signal }),
  startAcquisition: (recordId: string, taskId: string) =>
    request<Acquisition>('/api/acquisitions', {
      method: 'POST',
      body: JSON.stringify({ record_id: recordId, task_id: taskId }),
    }),
  acquisition: (jobId: string) =>
    request<Acquisition>(`/api/acquisitions/${encodeURIComponent(jobId)}`),
  referenceBuildState: (taskId: string, configurationId?: string) =>
    request<ReferenceBuildState>(`/api/tasks/${encodeURIComponent(taskId)}/reference-build${configurationId ? `?configuration_id=${encodeURIComponent(configurationId)}` : ''}`),
  startReferenceBuild: (taskId: string, input: { configuration_id?: string; retry?: boolean } = {}) =>
    request<ReferenceBuildJob>(`/api/tasks/${encodeURIComponent(taskId)}/reference-build`, {
      method: 'POST',
      body: JSON.stringify(input),
    }),
  referenceBuildJob: (taskId: string, attemptId: string) =>
    request<ReferenceBuildJob>(`/api/tasks/${encodeURIComponent(taskId)}/reference-build/${encodeURIComponent(attemptId)}`),
  referenceBuildLog: (taskId: string, attemptId: string, signal?: AbortSignal) =>
    textRequest(`/api/tasks/${encodeURIComponent(taskId)}/reference-build/${encodeURIComponent(attemptId)}/log`, signal),
  cancelReferenceBuild: (taskId: string, attemptId: string) =>
    request<ReferenceBuildJob>(`/api/tasks/${encodeURIComponent(taskId)}/reference-build/${encodeURIComponent(attemptId)}`, { method: 'DELETE' }),
  harnesses: () => request<HarnessInfo[]>('/api/harnesses'),
  harnessSettings: () => request<HarnessSettingsState>('/api/harness-settings'),
  saveHarnessSettings: (settings: HarnessSettings) => request<HarnessSettingsState>('/api/harness-settings', { method: 'PUT', body: JSON.stringify(settings) }),
  probeHarness: (input: { plugin_id: string; options: Record<string, string> }) => request<HarnessInfo>('/api/harness-configurations/probe', { method: 'POST', body: JSON.stringify(input) }),
  agentPrompt: (taskId: string) =>
    request<{ prompt: string }>(`/api/tasks/${encodeURIComponent(taskId)}/agent-prompt`),
  harnessPrompt: (taskId: string, goalMode: boolean, autoplayDemo: boolean, buildRound = 1, completionThresholdPercent = 100) =>
    request<{ prompt: string }>(`/api/tasks/${encodeURIComponent(taskId)}/harness-prompt?mode=lite&build_round=${buildRound}&goal_mode=${goalMode}&autoplay_demo=${autoplayDemo}&completion_threshold_percent=${completionThresholdPercent}`),
  saveAgentPrompt: (taskId: string, prompt: string) =>
    request<{ prompt: string }>(`/api/tasks/${encodeURIComponent(taskId)}/agent-prompt`, {
      method: 'PUT',
      body: JSON.stringify({ prompt }),
    }),
  agentBuilds: (taskId: string) =>
    request<AgentBuild[]>(`/api/tasks/${encodeURIComponent(taskId)}/agent-builds`),
  startAgentBuild: (taskId: string, input: { development_draft?: string; configuration_id?: string; plugin_id?: string; model?: string | null; options?: Record<string, string>; goal_mode?: boolean; autoplay_demo?: boolean; completion_threshold_percent?: number; timeout_seconds?: number; features?: string[] }) =>
    request<AgentBuild>(`/api/tasks/${encodeURIComponent(taskId)}/agent-builds`, {
      method: 'POST',
      body: JSON.stringify(input),
    }),
  agentBuild: (taskId: string, jobId: string) =>
    request<AgentBuild>(`/api/tasks/${encodeURIComponent(taskId)}/agent-builds/${encodeURIComponent(jobId)}`),
  agentBuildActivity: (taskId: string, jobId: string) =>
    request<{ log: string; metrics: string; conversation?: string }>(`/api/tasks/${encodeURIComponent(taskId)}/agent-builds/${encodeURIComponent(jobId)}/activity`),
  agentBuildProgress: (taskId: string, jobId: string) =>
    request<BuildProgressHistoryResponse>(`/api/tasks/${encodeURIComponent(taskId)}/agent-builds/${encodeURIComponent(jobId)}/progress`),
  agentBuildProgressSnapshot: (taskId: string, jobId: string, snapshotId: string) =>
    request<BuildProgressSnapshot>(`/api/tasks/${encodeURIComponent(taskId)}/agent-builds/${encodeURIComponent(jobId)}/progress/${encodeURIComponent(snapshotId)}`),
  agentBuildProgressMediaUrl: (taskId: string, jobId: string, artifactId: string) =>
    `/api/tasks/${encodeURIComponent(taskId)}/agent-builds/${encodeURIComponent(jobId)}/progress/media/${encodeURIComponent(artifactId)}`,
  continueAgentBuild: (taskId: string, jobId: string, goalMode: boolean, limits: { completion_threshold_percent?: number; timeout_seconds?: number } = {}, harnessOptions?: Record<string, string>) =>
    request<AgentBuild>(`/api/tasks/${encodeURIComponent(taskId)}/agent-builds/${encodeURIComponent(jobId)}/continue`, {
      method: 'POST',
      // harness_options overrides apply from the next round on; "" restores an option's default.
      body: JSON.stringify({ goal_mode: goalMode, ...limits, ...(harnessOptions && Object.keys(harnessOptions).length ? { harness_options: harnessOptions } : {}) }),
    }),
  retryAgentBuild: (taskId: string, jobId: string) =>
    request<AgentBuild>(`/api/tasks/${encodeURIComponent(taskId)}/agent-builds/${encodeURIComponent(jobId)}/retry`, { method: 'POST' }),
  cancelAgentBuild: (taskId: string, jobId: string) =>
    request<AgentBuild>(`/api/tasks/${encodeURIComponent(taskId)}/agent-builds/${encodeURIComponent(jobId)}`, { method: 'DELETE' }),
  publicPack: (taskId: string) =>
    request<PublicPackState>(`/api/tasks/${encodeURIComponent(taskId)}/public-pack`),
  savePublicPack: (taskId: string, brief: string, assets: PublicAsset[]) =>
    request<PublicPackState>(`/api/tasks/${encodeURIComponent(taskId)}/public-pack`, {
      method: 'PUT',
      body: JSON.stringify({
        brief,
        assets: assets.map((item) => ({ item_id: item.itemId, destination_path: item.destinationPath, included: item.included })),
      }),
    }),
  approvePublicPack: (taskId: string, brief: string, assets: PublicAsset[]) =>
    request<PublicPackState>(`/api/tasks/${encodeURIComponent(taskId)}/public-pack/approve`, {
      method: 'POST',
      body: JSON.stringify({
        brief,
        assets: assets.map((item) => ({ item_id: item.itemId, destination_path: item.destinationPath, included: item.included })),
      }),
    }),
  evaluator: (taskId: string) =>
    request<EvaluatorState>(`/api/tasks/${encodeURIComponent(taskId)}/evaluator`),
  saveJudgeCase: (taskId: string, caseId: string, input: { name: string; recording_id: string; instructions: string; example: Record<string, unknown>; preset?: import('./types').JudgeTaxonomySelection }) =>
    request<EvaluatorState>(`/api/tasks/${encodeURIComponent(taskId)}/judge-cases/${encodeURIComponent(caseId)}`, { method: 'PUT', body: JSON.stringify(input) }),
  deleteJudgeCase: (taskId: string, caseId: string) =>
    request<EvaluatorState>(`/api/tasks/${encodeURIComponent(taskId)}/judge-cases/${encodeURIComponent(caseId)}`, { method: 'DELETE' }),
  previewJudgeSchema: (taskId: string, example: Record<string, unknown>) =>
    request<{ output_schema: Record<string, unknown> }>(`/api/tasks/${encodeURIComponent(taskId)}/judge-cases/schema-preview`, { method: 'POST', body: JSON.stringify({ example }) }),
  judgeTaxonomyCatalog: (taskId: string) =>
    request<import('./types').JudgeTaxonomyCatalog>(`/api/tasks/${encodeURIComponent(taskId)}/judge-taxonomy/catalog`),
  previewJudgeTaxonomy: (taskId: string, preset: import('./types').JudgeTaxonomySelection) =>
    request<import('./types').JudgeTaxonomyPreview>(`/api/tasks/${encodeURIComponent(taskId)}/judge-taxonomy/preview`, { method: 'POST', body: JSON.stringify({ preset }) }),
  approveEvaluator: (taskId: string, reviewNotes: string) =>
    request<EvaluatorState>(`/api/tasks/${encodeURIComponent(taskId)}/evaluator/approve`, {
      method: 'POST',
      body: JSON.stringify({ review_notes: reviewNotes }),
    }),
  calibration: (taskId: string, mode: 'lite' | 'docker') =>
    request<CalibrationState>(`/api/tasks/${encodeURIComponent(taskId)}/calibration?mode=${mode}`),
  runCalibration: (taskId: string, mode: 'lite' | 'docker', force: boolean) =>
    request<CalibrationState>(`/api/tasks/${encodeURIComponent(taskId)}/calibration`, {
      method: 'POST',
      body: JSON.stringify({ mode, force }),
    }),
  review: (taskId: string) => request<ReviewState>(`/api/tasks/${encodeURIComponent(taskId)}/review`),
  finalize: (taskId: string, runId: string) =>
    request<ReviewState>(`/api/tasks/${encodeURIComponent(taskId)}/review/finalize`, {
      method: 'POST',
      body: JSON.stringify({ run_id: runId }),
    }),
  cancelJudge: (taskId: string, runId: string, requestId: string) =>
    request<JudgeState>(`/api/runs/${encodeURIComponent(taskId)}/${encodeURIComponent(runId)}/judge/requests/${encodeURIComponent(requestId)}/cancel`, { method: 'POST' }),
  startJudge: (taskId: string, runId: string, requestId: string) =>
    request<JudgeState>(`/api/runs/${encodeURIComponent(taskId)}/${encodeURIComponent(runId)}/judge/requests/${encodeURIComponent(requestId)}/start`, { method: 'POST' }),
  judge: (taskId: string, runId: string) =>
    request<JudgeState>(`/api/runs/${encodeURIComponent(taskId)}/${encodeURIComponent(runId)}/judge`),
  // One evaluation of one case. With `eval_run_id` it joins that evaluation run; without, it is a run of its own.
  queueJudge: (taskId: string, runId: string, input: { case_id: string; model?: string; candidate_session_id: string | null; replay_only?: boolean; thinking_depth: string; run_now: boolean; align_videos?: boolean; eval_run_id?: string }) =>
    request<JudgeState>(`/api/runs/${encodeURIComponent(taskId)}/${encodeURIComponent(runId)}/judge/requests`, { method: 'POST', body: JSON.stringify(input) }),
  // One evaluation run over several cases: every case of the task unless `case_ids` names some.
  startEvalRun: (taskId: string, runId: string, input: { model?: string; thinking_depth: string; align_videos?: boolean; replay_only?: boolean; case_ids?: string[] | null; parallel?: number }) =>
    request<JudgeState>(`/api/runs/${encodeURIComponent(taskId)}/${encodeURIComponent(runId)}/judge/eval-runs`, { method: 'POST', body: JSON.stringify(input) }),
  cancelEvalRun: (taskId: string, runId: string, evalRunId: string) =>
    request<JudgeState>(`/api/runs/${encodeURIComponent(taskId)}/${encodeURIComponent(runId)}/judge/eval-runs/${encodeURIComponent(evalRunId)}/cancel`, { method: 'POST' }),
  referenceStudio: (taskId: string, mode: 'lite' | 'docker') =>
    request<ReferenceStudioState>(`/api/tasks/${encodeURIComponent(taskId)}/reference-studio?mode=${mode}`),
  startReferencePlay: (taskId: string, mode: 'lite' | 'docker') =>
    request<ReferenceStudioState>(`/api/tasks/${encodeURIComponent(taskId)}/reference-studio/play`, { method: 'POST', body: JSON.stringify({ mode }) }),
  stopReferencePlay: (taskId: string, mode: 'lite' | 'docker') =>
    request<ReferenceStudioState>(`/api/tasks/${encodeURIComponent(taskId)}/reference-studio/play?mode=${mode}`, { method: 'DELETE' }),
  startReferenceRecording: (taskId: string, mode: 'lite' | 'docker', trackId: string) =>
    request<ReferenceStudioState>(`/api/tasks/${encodeURIComponent(taskId)}/reference-studio/record`, { method: 'POST', body: JSON.stringify({ mode, track_id: trackId }) }),
  stopReferenceRecording: (taskId: string, mode: 'lite' | 'docker', trackId: string) =>
    request<ReferenceStudioState>(`/api/tasks/${encodeURIComponent(taskId)}/reference-studio/record/stop`, { method: 'POST', body: JSON.stringify({ mode, track_id: trackId, events: [] }) }),
  abandonReferenceRecording: (taskId: string, mode: 'lite' | 'docker') =>
    request<ReferenceStudioState>(`/api/tasks/${encodeURIComponent(taskId)}/reference-studio/record/abandon`, { method: 'POST', body: JSON.stringify({ mode }) }),
  deleteReferenceRecording: (taskId: string, sessionId: string, mode: 'lite' | 'docker') =>
    request<ReferenceStudioState>(`/api/tasks/${encodeURIComponent(taskId)}/reference-studio/recordings/${encodeURIComponent(sessionId)}?mode=${mode}`, { method: 'DELETE' }),
  approveReferenceRecording: (taskId: string, sessionId: string, mode: 'lite' | 'docker') =>
    request<ReferenceStudioState>(`/api/tasks/${encodeURIComponent(taskId)}/reference-studio/recordings/${encodeURIComponent(sessionId)}/approve`, { method: 'POST', body: JSON.stringify({ mode }) }),
  replayReferenceRecording: (taskId: string, sessionId: string, mode: 'lite' | 'docker') =>
    request<ReferenceStudioState>(`/api/tasks/${encodeURIComponent(taskId)}/reference-studio/recordings/${encodeURIComponent(sessionId)}/replay`, { method: 'POST', body: JSON.stringify({ mode }) }),
  clipReferenceRecording: (taskId: string, sessionId: string, mode: 'lite' | 'docker', startSeconds: number, endSeconds: number) =>
    request<ReferenceStudioState>(`/api/tasks/${encodeURIComponent(taskId)}/reference-studio/recordings/${encodeURIComponent(sessionId)}/clip`, { method: 'POST', body: JSON.stringify({ mode, start_seconds: startSeconds, end_seconds: endSeconds }) }),
  clearReferenceRecordingClip: (taskId: string, sessionId: string, mode: 'lite' | 'docker') =>
    request<ReferenceStudioState>(`/api/tasks/${encodeURIComponent(taskId)}/reference-studio/recordings/${encodeURIComponent(sessionId)}/clip?mode=${mode}`, { method: 'DELETE' }),
  videoCatalog: () => request<VideoCatalog>('/api/video-projects/catalog'),
  videoProjects: () => request<VideoProject[]>('/api/video-projects'),
  deleteVideoProject: (taskId: string) =>
    request<{ taskId: string; deleted: boolean; archiveId: string }>(`/api/video-projects/${encodeURIComponent(taskId)}`, { method: 'DELETE' }),
  taskWorkflows: () => request<import('./types').TaskWorkflows>('/api/task-workflows'),
  openVideoUrl: (input: { name: string; engine: 'webgame'; source_url: string; plugin_id: string; options: Record<string, unknown>; recording_footage?: boolean }) =>
    request<VideoProject>('/api/video-projects', { method: 'POST', body: JSON.stringify(input) }),
  uploadVideo: (name: string, engine: 'webgame', file: File, recordingFootage = false) => {
    const query = new URLSearchParams({ name, engine, filename: file.name, ...(recordingFootage ? { recording_footage: 'true' } : {}) })
    return request<VideoProject>(`/api/video-projects/upload?${query}`, {
      method: 'POST',
      headers: { 'Content-Type': file.type || 'application/octet-stream' },
      body: file,
    })
  },
  selectVideoClip: (taskId: string, startSeconds: number, endSeconds: number) =>
    request<VideoProject>(`/api/video-projects/${encodeURIComponent(taskId)}/clip`, {
      method: 'POST',
      body: JSON.stringify({ start_seconds: startSeconds, end_seconds: endSeconds }),
    }),
  prepareVideoReference: (taskId: string, processorId: string, settings: Record<string, unknown>) =>
    request<VideoProject>(`/api/video-projects/${encodeURIComponent(taskId)}/prepare`, {
      method: 'POST',
      body: JSON.stringify({ processor_id: processorId, settings }),
    }),
  saveVideoBrief: (taskId: string, brief: string) =>
    request<VideoProject>(`/api/video-projects/${encodeURIComponent(taskId)}/brief`, {
      method: 'PUT',
      body: JSON.stringify({ brief }),
    }),
  videoAgent: (taskId: string) =>
    request<VideoAgentState>(`/api/video-projects/${encodeURIComponent(taskId)}/video-agent`),
  startVideoAgent: (taskId: string, configurationId?: string, wiki?: WikiResearchConfig, features: string[] = []) =>
    request<VideoAgentState>(`/api/video-projects/${encodeURIComponent(taskId)}/video-agent`, {
      method: 'POST',
      ...(configurationId || wiki?.enabled || features.length ? { body: JSON.stringify({
        ...(configurationId ? { configuration_id: configurationId } : {}),
        ...(wiki?.enabled ? { wiki } : {}),
        ...(features.length ? { features } : {}),
      }) } : {}),
    }),
  cancelVideoAgent: (taskId: string) =>
    request<VideoAgentState>(`/api/video-projects/${encodeURIComponent(taskId)}/video-agent`, { method: 'DELETE' }),
}
