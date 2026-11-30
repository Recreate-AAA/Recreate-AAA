export type WorkspaceId = 'video' | 'build' | 'experiments'

export type TaskWorkflowOption = { id: string; label: string; description: string; group: string; stage: 'create' | 'build'; requires: string }
export type TaskWorkflowConfiguration = { id: string; label: string; options: string[] }
export type TaskWorkflows = { options: TaskWorkflowOption[]; configurations: TaskWorkflowConfiguration[] }

export type RunSummary = {
  displayName?: string
  notice?: string
  taskId: string
  runId: string
  status: string
  agent: string
  score: number
  startedAt: string
  finishedAt: string
}

export type BuildHistoryItem = {
  historyId: string
  taskId: string
  name: string
  repository: string
  sourceUrl: string
  status: 'artifacts_missing'
  message: string
  updatedAt: string
}

export type RunArtifact = {
  artifactId: string
  label: string
  kind: 'image' | 'video' | 'text' | 'download'
  sizeBytes: number
  url: string
}

export type RunDetail = {
  displayName?: string
  notice?: string
  taskId: string
  taskName: string
  runId: string
  status: string
  agent: string
  mode: string
  actionable: boolean
  finalized: boolean
  startedAt: string
  finishedAt: string
  scores: {
    overall: number
    tests: number
    trajectories: number
    components: Record<string, number>
  }
  tests: Array<{ name: string; passed: boolean; weight: number; durationSeconds: number }>
  trajectories: Array<{ name: string; score: number; weight: number; metrics: Record<string, number> }>
  diagnostics: string[]
  play: {
    status: string
    active: boolean
    viewerUrl: string
    error: string
  }
  artifacts: RunArtifact[]
}

export type TaskSummary = {
  sourceKind?: string
  sourceOrigin?: string
  footage?: string[]
  taskId: string
  name: string
  engine: string
  instruction: string
  isValid: boolean
  validationErrorCount: number
  currentStep: string
  progressPercent: number
  runCount: number
  latestRun: RunSummary | null
}

export type WorkflowStep = {
  key: string
  label: string
  status: 'passed' | 'ready' | 'blocked' | 'failed' | 'cancelled' | 'in_progress'
  action: string
  artifact: string | null
  detail: string | null
}

export type Workflow = {
  task_identity: string
  progress_fraction: number
  progressPercent: number
  current_step: string
  steps: WorkflowStep[]
  primary_action: string | null
  resume_action: string | null
  source_card: Record<string, string>
  reference_card: Record<string, string>
  safe_metrics: Record<string, string | number>
  safe_artifact_links: string[]
}

export type TaskDetail = TaskSummary & {
  validationErrors: string[]
  workflow: Workflow
  runs: RunSummary[]
  evidence: {
    testCount: number
    trajectoryCount: number
    hasInstruction: boolean
  }
}

export type Bootstrap = {
  product: { name: string; mode: string }
  counts: {
    tasks: number
    validTasks: number
    runs: number
    repositories: number
    videoProjects: number
  }
  tasks: TaskSummary[]
  recentRuns: RunSummary[]
}

export type Repository = {
  recordId: string
  repository: string
  url: string
  sourceEngine: string
  runtimeEngine: string
  category: string | null
  recommendation: string | null
  license: string
  revision: string
  adapterId: string | null
  ready: boolean | null
  blockedReason: string | null
  taskId: string | null
}

export type Acquisition = {
  jobId: string
  taskId: string
  status: string
  message: string
  progress: number
  attempt: number
  startedAt: string
  cancellationRequested: boolean
  temporarilyUnavailable: boolean
  errors: string[]
}

export type ReferenceBuildJob = {
  taskId: string
  attemptId: string
  status: string
  message: string
  round: number
  maxRounds: number
  builderConfiguration?: HarnessConfiguration | null
  provider: string
  model: string
  progress: number
  active: boolean
  validated: boolean
  cancellationRequested: boolean
  createdAt: string
  updatedAt: string
  completedAt: string | null
}

export type ReferenceBuildState = {
  builderConfiguration: HarnessConfiguration | null
  preflight: {
    ready: boolean
    blockers: string[]
    cli: { provider: string; version: string } | null
  }
  job: ReferenceBuildJob | null
}

export type HarnessInfo = {
  modelDiscoveryError?: string
  pluginId: string
  displayName: string
  description: string
  agents: string[]
  defaultAgent: string
  supportsSessions: boolean
  supportsCancel: boolean
  supportsGoalMode: boolean
  defaultModel: string | null
  assurance: string
  formal: boolean
  ready: boolean | null
  version: string | null
  reason: string
  diagnostics: string[]
  models: Array<{
    modelId: string
    displayName: string
    options: Record<string, string>
  }>
}

export type BuilderHarnessSettings = {
  plugin_id: string
  model: string | null
  options: Record<string, string>
  goal_mode: boolean
}

export type HarnessConfiguration = BuilderHarnessSettings & {
  id: string
  name: string
  timeout_seconds: number
}

export type HarnessSettings = {
  version: 2
  configurations: HarnessConfiguration[]
  defaults: { builder: string | null; video_agent: string | null; batch: string[] }
}

export type HarnessSettingsState = {
  settings: HarnessSettings
  configurationUsage: Record<string, { builder: boolean; video_agent: boolean; batch: boolean; builderReason: string; videoAgentReason: string }>
}

export type BuildRequirementProgress = {
  freshPassed?: number
  carriedPassed?: number
  needsRecheck?: number
  buildVersion?: string | null
  unreportedVersion?: boolean
  unreportedRequirements?: boolean
  state: 'waiting' | 'available' | 'unavailable'
  total: number | null
  passed: number | null
  partial: number | null
  failed: number | null
  pending: number | null
  percentage: number | null
  targetPercent: number
  requiredPassed: number | null
  targetSatisfied: boolean
  updatedAt: string | null
  runtimeChecks: { id: string; status: 'passed' | 'partial' | 'failed' | 'pending' | 'unavailable' | 'needs_recheck' }[]
  runtimeSatisfied: boolean
  warnings: string[]
  reportedPassed?: number | null
  blockedByDependencies?: number
  blockedRequirementIds?: string[]
  blockedBy?: Record<string, RequirementBlocker[]>
  weightedPercentage?: number | null
  informational?: number
  // independent_review: fresh reviewers' verdicts are the score and the builder keeps no ledger.
  scoredBy?: 'independent_review' | 'self_checks'
  independentReview?: IndependentReviewSummary | null
  contractAudit?: ContractAuditSummary | null
}

export type ContractAuditSummary = {
  state: string
  message: string
  createdAt?: string | null
  reviewed: boolean
  counts?: { clear: number; weak: number; not_visible: number; unreviewed: number } | null
  notVisible: string[]
  weak: number
  citesNoFrames: number
  fragile: { id: string; kind: string }[]
  excludedFromGate: number
  attainability?: string | null
  fidelity?: { target: number; explainedR2?: number | null; reason: string } | null
}

// The prerequisite instance (reference time; null = the whole row) that kept a pass from counting.
export type RequirementBlocker = {
  id: string
  time: number | null
  verdict: 'fail' | 'ungraded' | 'blocked'
  because?: RequirementBlocker[]
}

export type IndependentReviewSummary = {
  round: number
  created_at: string
  confirmed: boolean
  confirmed_percent: number
  weighted_confirmed_percent?: number | null
  fidelity_mean: number
  target_percent: number
  min_fidelity: number
  counts: { pass: number; partial: number; fail: number; missing: number; blocked?: number }
  total: number
}

export type BuildProgressEvidence = {
  capture_id?: string
  artifact_id?: string
  media_id?: string
  bbox?: [number, number, number, number]
  path?: string
}

export type BuildProgressCheck = {
  requirement_id: string
  status: 'passed' | 'partial' | 'failed' | 'pending' | 'unavailable' | 'needs_recheck'
  reason: string
  evidence: BuildProgressEvidence[]
  verified_version: string | null
  assessment: 'rechecked' | 'carried_forward' | 'legacy'
  updated_at: string
}

export type BuildProgressCapture = {
  capture_id: string
  label: string
  media_id: string
  build_version: string | null
  origin: 'tool' | 'agent_reported' | 'legacy'
  captured_at: string
  width: number
  height: number
  path?: string
}

export type RequirementTaxonomy = {
  primary_domain: string
  // experience is retained for reading frozen v1 snapshots only.
  level: 'structure' | 'transition' | 'sequence' | 'experience'
  requirement_group_id: string
  secondary_domains: string[]
}

export type TaxonomyDiagnostics = {
  denominator: string
  requirement_count: number
  annotated_requirement_count: number
  taxonomy_versions: string[]
  invalid_requirement_ids: string[]
  unclassified: { total: number; counts: Record<string, number> }
  domains: Record<string, { total: number; counts: Record<string, number> }>
  subdomains: Record<string, { total: number; counts: Record<string, number> }>
  levels: Record<string, { total: number; counts: Record<string, number> }>
  groups: Record<string, { total: number; counts: Record<string, number> }>
  note: string
}

export type BuildProgressRequirement = {
  id: string
  category: string
  attribute: string
  acceptance: string
  evidence_refs: string[]
  target_instance_ids: string[]
  taxonomy?: RequirementTaxonomy | null
  taxonomy_version?: string
  taxonomy_issues?: string[]
}

export type BuildProgressReference = {
  kind?: "video"
  id: string
  label: string
  media_id: string
  width?: number
  height?: number
  timestamp_seconds?: number
}

export type BuildProgressSnapshotSummary = {
  taxonomy_diagnostics?: TaxonomyDiagnostics
  snapshot_id: string
  build_version: string | null
  created_at: string
  summary: string
  progress: BuildRequirementProgress
  preview: BuildProgressCapture | null
  report_capture_ids?: string[] | null
  capture_error: string | null
  change: { passed: number; regressed: number }
}

export type BuildProgressSnapshot = BuildProgressSnapshotSummary & {
  requirements?: BuildProgressRequirement[]
  references?: BuildProgressReference[]
  checks: BuildProgressCheck[]
  instance_checks: BuildProgressCheck[]
  runtime_checks: BuildProgressCheck[]
  captures: BuildProgressCapture[]
}

export type BuildProgressHistoryResponse = {
  reporting?: "legacy" | "versioned"
  notice?: string
  snapshots: BuildProgressSnapshotSummary[]
  current_version: string | null
  latest_snapshot_id: string | null
  requirements: BuildProgressRequirement[]
  references: BuildProgressReference[]
  error?: string
}

export type HarnessReviewOutcome = {
  round: number | null
  goalTurn: number | null
  state: 'confirmed' | 'unconfirmed' | 'error'
  summary: { confirmed_percent?: number; weighted_confirmed_percent?: number; fidelity_mean?: number; round?: number }
  stopReason?: string | null
  error?: string | null
}

export type HarnessLoopState = {
  phase: 'starting' | 'agent_turn' | 'independent_review' | 'finishing' | 'finished' | 'unknown' | string
  status?: string | null
  goalMode?: boolean | null
  goalTurn: number | null
  completedGoalTurns: number
  minGoalTurns?: number | null
  mandatoryReviewRounds: number
  reviewRound: number | null
  reviewRounds?: number | null
  lastIndependentReview: HarnessReviewOutcome | null
  reviewProgress: { round: number; state: string | null; message: string; updatedAt?: string | null } | null
  retries: number
  snapshots?: number | null
  lastSnapshot?: { label: string; goal_turn: number; commit: string; seconds: number } | null
  snapshotError?: string | null
  turnStartedAt?: string | null
  updatedAt?: string | null
}

export type AgentBuild = {
  requirementProgress?: BuildRequirementProgress | null
  harnessState?: HarnessLoopState | null
  workerActive?: boolean | null
  completionThresholdPercent?: number
  timeoutSeconds?: number
  harnessConfiguration?: HarnessConfiguration | null
  /** Options the worker runs the next round with (job.json harness_options). */
  harnessOptions?: Record<string, string>
  autoContinuedRounds?: number
  jobId: string
  sessionId: string
  taskId: string
  status: string
  currentStage: string
  progress: number
  message: string
  attempt: number
  buildId: string
  displayName?: string
  buildRound: number
  goalMode: boolean
  autoplayDemo: boolean
  parentRunId: string
  mode: string
  model: string
  agentBackend: string
  runId: string
  needsReview: { kind: string; message: string; stage: string } | null
  cancellationRequested: boolean
  startedAt: string | null
  updatedAt: string | null
  completedAt: string | null
  errors: string[]
}

export type BuildLimits = { completion_threshold_percent: number; timeout_seconds: number }

export type PublicAsset = {
  itemId: string
  destinationPath: string
  assetType: string
  sizeBytes: number
  suggested: boolean
  included: boolean
  blockedReason: string | null
}

export type PublicPackState = {
  approvalStatus: string
  brief: string
  assets: PublicAsset[]
  recordingReferences: {
    frames: number
    sequences: number
    screenshots: number
  }
}

export type JudgeTaxonomySelection = {
  preset_version: string
  source_sha256: string
  requirement_ids: string[]
  coverage_confirmed: boolean
  coverage_note: string
}

export type JudgeTaxonomyCatalog = {
  preset_version: string
  source_path: string
  source_sha256: string
  taxonomy_version: string
  active_taxonomy_version?: string
  requirements: Array<{ id: string; acceptance: string; selectable: boolean; category?: string;
    evidence_status?: string; taxonomy: RequirementTaxonomy }>
}

export type JudgeTaxonomyPreview = {
  instructions: string
  example: Record<string, unknown>
  output_schema: Record<string, unknown>
  binding_sha256: string
  binding: Record<string, unknown>
}

export type JudgeCase = {
  id: string
  name: string
  recording_id: string
  instructions: string
  example: Record<string, unknown>
  output_schema: Record<string, unknown>
  revision: string
  videoUrl: string
  /** Reference files (for example wiki images) given to every judge of this case. */
  context?: Array<{ name: string; url: string }>
  /** Optional label, such as "easy" or "hard"; the evaluation summary scores each group apart. */
  group?: string
  preset?: JudgeTaxonomySelection & { binding_sha256: string; taxonomy_version: string; selection_taxonomy_version?: string }
}

export type EvaluatorState = {
  approvalStatus: string
  cases: JudgeCase[]
  defaultCase: Pick<JudgeCase, 'instructions' | 'example' | 'output_schema'>
  recordings: Array<{ sessionId: string; label: string; videoUrl: string }>
}

export type CalibrationState = {
  diagnosticOnly?: boolean
  mode: 'lite' | 'docker'
  ready: boolean
  blockers: string[]
  status: string
  calibrationId: string
  retainedMode: string
  settings: {
    repetitions: number
    seed: number
    minimumReferenceScore: number
    minimumScoreGap: number
    maximumComponentVariance: number
  }
  referenceScores: number[]
  starterScore: number | null
}

export type ReviewRun = {
  runId: string
  status: string
  agent: string
  mode: string
  actionable: boolean
  startedAt: string
  finishedAt: string
  scores: {
    overall: number
    tests: number
    trajectories: number
    components: Record<string, number>
  }
  tests: Array<{ name: string; passed: boolean; weight: number; durationSeconds: number }>
  trajectories: Array<{ name: string; score: number; weight: number; metrics: Record<string, number> }>
  diagnostics: string[]
}

export type ReviewState = {
  runs: ReviewRun[]
  export: {
    runId: string
    digest: string
    downloads: Record<'public' | 'curator' | 'aggregate' | 'checksums', string>
  } | null
  exportError: string
}

export type GameGymResult = {
  success: boolean
  result: unknown
  auto_visual_metrics: unknown
  errors: Array<{ path?: string; message: string }>
  taxonomy_evaluation?: {
    preset_version: string; diagnostics_version: string; diagnostic_only: boolean;
    binding_sha256: string; validation_status: string; taxonomy_diagnostics?: TaxonomyDiagnostics
  }
}

/** One evaluation experiment on a build. The task, the build, the judge and the replay settings are its
 *  configuration; it holds one result per case it covers, whether that is one case or every case of the task. */
export type EvalRun = {
  id: string
  createdAt: string
  status: 'running' | 'completed' | 'incomplete' | 'interrupted' | 'failed'
  error?: string
  taskId: string
  buildRunId: string
  model: string
  thinkingDepth: string
  replayOnly: boolean
  visualOnly: boolean
  alignVideos: boolean
  /** Newest first. */
  requestIds: string[]
  caseIds: string[]
  /** The cases a run over several cases set out to evaluate; empty for a run of one evaluation. */
  plannedCaseIds: string[]
  /** How many cases stand at each status, counting each case's latest evaluation in the run. */
  statuses: Record<string, number>
  totals?: Record<string, number | null> | null
}

export type JudgeState = {
  cases: JudgeCase[]
  /** The build's evaluation runs, newest first. Every evaluation in `requests` belongs to one of them. */
  evalRuns: EvalRun[]
  /** Set on the answer to starting a run over several cases. */
  startedEvalRunId?: string
  runId: string
  runtimeMode: 'lite' | 'docker'
  capability: { ready: boolean; model: string; reason: string }
  judges?: Array<{ model: string; label: string; ready: boolean; reason: string }>
  ready: boolean
  blockers: string[]
  groundTruth: Array<{ sessionId: string; label: string; videoUrl: string }>
  candidates: Array<{ sessionId: string; label: string; videoUrl: string; referenceSession?: string }>
  requests: Array<{
    requestId: string
    /** The evaluation run this evaluation belongs to. */
    evalRunId: string
    createdAt?: string
    status: string
    mode: string
    model: string
    thinkingDepth: string
    /** The replay waited for the build to load, then ran frame by frame on the reference's clock. */
    alignVideos?: boolean
    /** Judged only the Visual questions again, keeping the other verdicts of `baseRequestId`. */
    visualOnly?: boolean
    baseRequestId?: string | null
    /** Where the images its Visual questions were judged on are served: `${visualUrl}/${file name}`. */
    visualUrl?: string
    bundleUrl: string
    recordings?: { reference?: string; candidate?: string }
    checkpoint?: { id: string; description: string } | null
    case?: JudgeCase | null
    error?: string
    queueMessage?: string
    result?: GameGymResult | null
    backend?: { name: string; revision: string }
  }>
  attached: {
    requestId: string
    score: number | null
    outputMode: string
    model: string
    thinkingDepth: string
  } | null
}

export type ReferenceRecording = {
  sessionId: string
  trackId: string
  status: string
  startedAt: string
  stoppedAt: string
  playable: boolean
  hasScreenshot: boolean
  approvedForEvaluator: boolean
  approvedForPublic: boolean
  clipError: string
  clip: {
    clipId: string
    startSeconds: number
    endSeconds: number
    durationSeconds: number
  } | null
  videoUrl: string
  sourceVideoUrl: string
  screenshotUrl: string
  trajectoryUrl: string
  traceUrl: string
}

export type ReferenceStudioState = {
  mode: 'lite' | 'docker'
  ready: boolean
  blockers: string[]
  play: {
    sessionId: string
    status: string
    viewerKind: string
    viewerUrl: string
    active: boolean
    error: string
  } | null
  recording: {
    status: string
    sessionId: string
    trackId: string
    startedAt: string
    stoppedAt: string
    error: string
  }
  recordings: ReferenceRecording[]
}

export type PluginOption = {
  key: string
  label: string
  widget: 'text' | 'number' | 'select' | 'checkbox'
  default: string | number | boolean | null
  choices: Array<string | number | boolean>
  minimum: number | null
  maximum: number | null
  step: number | null
  help: string
}

export type VideoCatalog = {
  sources: Array<{
    pluginId: string
    displayName: string
    inputKinds: string[]
    options: PluginOption[]
  }>
  processors: Array<{
    pluginId: string
    displayName: string
    samplingStrategies: string[]
    options: PluginOption[]
  }>
}

export type VideoProject = {
  taskId: string
  name: string
  footage?: string[]
  engine: 'webgame' | 'godot'
  pluginId: string
  sourceKind: 'url' | 'upload'
  sourceUrl: string
  title: string
  durationSeconds: number
  previewUrl: string
  clip: {
    startSeconds: number
    endSeconds: number
    durationSeconds: number
    url: string
  } | null
  prepared: boolean
  processorId: string
  referenceSettings: Record<string, unknown>
  frameCount: number
  frames: Array<{ name: string; url: string }>
  brief: string
  buildsExist: boolean
  latestBuild: AgentBuild | null
}

export type WikiResearchConfig = {
  enabled: boolean
  game_name: string
  game_version: string
  seed_urls: string[]
  max_pages: number
}

export type WikiResearchStatus = {
  status?: string
  error?: string
  sourceCount: number
  readCompleteCount: number
  sources: Array<{ id: string; url: string; final_url?: string; title?: string; kind?: string; path?: string; sha256?: string; read_complete?: boolean; artifactUrl?: string }>
  failures: Array<{ url: string; error: string }>
  limitReached?: boolean
  manifestUrl?: string | null
}

export type VideoAgentState = {
  wiki?: WikiResearchConfig
  features?: string[]
  wikiStatus?: WikiResearchStatus | null
  harnessConfiguration?: HarnessConfiguration | null
  jobId: string
  status: string
  goalStatus: string
  message: string
  errors: string[]
  attempt: number
  model: string
  startedAt: string
  updatedAt: string
  builderReady: boolean
  documents: Array<{ name: string; sizeBytes: number; url: string }>
  contractAudit?: ContractAuditSummary | null
  events: Array<Record<string, unknown>>
  terminal: string
}

export type PromptBatchScan = {
  collectionKey: string
  gameCount: number
  roundCount: number
  games: Array<{
    gameKey: string
    roundCount: number
    promptFiles: string[]
    contextFiles: string[]
    payloadFileCount: number
    payloadBytes: number
  }>
}

export type PromptBatch = {
  batchId: string
  collectionKey: string
  status: string
  concurrency: number
  createdAt: string
  updatedAt: string
  completedAt: string
  targets: Array<{
    targetId: string
    gameKey: string
    harness: string
    model: string
    status: string
    stage: string
    currentRound: number
    totalRounds: number
    failure: { stage: string; code: string; message: string } | null
  }>
}

export type TaskEnvironment = {
  taskId: string
  lite: {
    ready: boolean
    nodeWebReady: boolean
    projectVenvReady: boolean
    nodeReady: boolean
    playwrightReady: boolean
    chromiumReady: boolean
    pythonVersion: string
    nodeVersion: string
    playwrightVersion: string
    nodeSource: string
    diagnostics: string[]
    judge: { ready: boolean; model: string; reason: string }
  }
  docker: {
    configured: boolean
    dockerReady: boolean
    browserReady: boolean
    builderRequired: boolean
    builder: { profileId: string; displayName: string; image: string; enabled: boolean } | null
    evaluatorImage: string
    agent: { profileId: string; displayName: string; image: string; enabled: boolean } | null
    blockers: string[]
    judge: { ready: boolean; model: string; reason: string }
  }
  resources: { cpus: number; memoryMb: number; pidsLimit: number; timeoutSeconds: number }
  offlineModels: Array<{ name: string; storedBytes: number; blobCount: number; visionCapable: boolean; recommendedMemoryMb: number }>
  hostModels: { available: boolean; different: boolean; count: number; storedBytes: number; models: string[]; error: string }
}

export type Checkpoints = { checkpoints: Array<{ id: string; description: string }>; recordings: Record<string, string> }

export type PackageFile = { path: string; bytes: number }

export type TaskPackage = { root: string; files: PackageFile[]; truncated: boolean }

export type DevelopmentInputs = {
  recordingMode?: "video" | "session"
  draftId: string
  name?: string
  buildOptions?: {
    configuration_id?: string
    features?: string[]
    autoplay_demo?: boolean
    completion_threshold_percent?: number
    timeout_seconds?: number
  }
  instruction: string
  recordingIds: string[]
  files: Array<{ path: string; bytes: number }>
  recordings: Array<{ sessionId: string; label: string; videoUrl: string }>
}
