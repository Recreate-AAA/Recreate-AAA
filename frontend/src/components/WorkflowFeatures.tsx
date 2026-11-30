export type WorkflowStage = 'video_agent' | 'builder'

/** `restriction`: limits the agent instead of adding to the workflow, so the Full workflow preset leaves it off.
 *  `optIn`: not yet compared with builds without it on the same task, so the Full workflow preset leaves it off too. */
type Feature = { id: string; label: string; stages: WorkflowStage[]; description: Partial<Record<WorkflowStage, string>>; restriction?: boolean; optIn?: boolean }

/** What Align videos does, in every place that offers it. */
export const ALIGN_VIDEOS_HELP = 'On: wait until the build has loaded, then replay frame by frame on the reference’s clock from input time 0, so both videos show the same input moment in every frame (slower). Off: replay on a fixed-step clock from two frames after the page is ready, which gives the same game on any machine and runs faster.'

// Mirrors bench_builder/workflow_features.py. With none selected, Video Agent and Agent Build behave as before.
export const WORKFLOW_FEATURES: Feature[] = [
  { id: 'contract_audit', label: 'Contract audit', stages: ['video_agent'], description: {
    video_agent: 'After the analysis, label each requirement clear, weak or not visible from its frames and measure how much of the camera the recorded inputs explain.',
  } },
  { id: 'tripo_assets', label: 'Tripo 3D assets', stages: ['video_agent', 'builder'], description: {
    video_agent: 'Video Agent also writes an asset manifest: the 3D models to pre-generate for Builder.',
    builder: 'Pre-generate the asset manifest with Tripo and give the builder the Tripo tools. Needs a Tripo key on this machine.',
  } },
  { id: 'replay_tools', label: 'Replay comparison tools', stages: ['builder'], description: {
    builder: 'replay_compare, beat_timeline and grade_match: replay against the reference, check story beats and fit a colour grade.',
  } },
  { id: 'strict_completion', label: 'Strict completion', stages: ['builder'], description: {
    builder: 'Fresh reviewers confirm completion from the evaluator replay, and passes count only when their prerequisites happened, weighted by importance. Includes the replay tools.',
  } },
  { id: 'align_videos', label: 'Align videos', stages: ['builder'], description: {
    builder: `${ALIGN_VIDEOS_HELP} Applies to the build’s own replays (replay_compare and the strict completion review); only when off does replay_compare also report how fast the build renders. Use the same setting as the evaluation, so the builder checks what the evaluation will see. No effect without the replay tools or strict completion.`,
  } },
  { id: 'no_network', label: 'No network access', stages: ['builder'], restriction: true, description: {
    builder: 'The agent builds from the supplied inputs only. Web search is removed, commands stay in the Codex sandbox, which has no network, and every request to run one outside it is refused. The tools this build provides still work. Codex only.',
  } },
  { id: 'render_kit', label: 'Render kit', stages: ['builder'], description: {
    builder: 'Install a physically based rendering module (environment lighting, tone mapping, ambient occlusion, bloom, anti-aliasing, a colour-grade LUT) and a CC0 PBR texture library with world-scale UVs, and tell the builder to use them. Compare changes with a saved baseline before keeping them.',
  } },
  { id: 'search_gpu', label: 'Search GPU', stages: ['builder'], description: {
    builder: 'Before each round, check whether headless Chromium can draw WebGL on a real graphics card: the high-performance one on a dual-GPU machine, through Metal on macOS and Direct3D 11 on Windows. If one answers, the round’s replays and screenshots draw on it; otherwise they stay on the software renderer. Faster for heavy scenes; pixels can differ slightly from a software-rendered evaluation. The build’s events name the card found.',
  } },
  { id: 'reconstruction', label: 'Reconstruction', stages: ['builder'], optIn: true, description: {
    builder: 'Before the first turn, reconstruct the place from the recording (cameras solved from the footage, Gaussian splats, the controller measured against the inputs, figures and their motion, what is drawn on the screen) and start the build from it instead of an empty page; the builder gets the tools that go with it. Continuing a build that already is a game leaves the game as it is and puts the place beside it (place/) for the builder to compare and take over. Only where the contract’s camera is first or third person (a contract that does not say: the build option reconstruction_view): any other recording, or one whose camera cannot be solved, builds as without it. Needs a graphics card (this machine’s, or the one GBB_SPLAT_ENV names) and about half an hour the first time; a later build of the same task with the same recording uses the place again.',
  } },
]

const PRESETS = { default: 'Default (as before)', full: 'Full workflow' } as const
type Preset = keyof typeof PRESETS | 'custom'

export const stageFeatures = (stage: WorkflowStage) => WORKFLOW_FEATURES.filter(feature => feature.stages.includes(stage)).map(feature => feature.id)
/** What the Full workflow preset selects: every feature of the stage except the restrictions. */
const fullFeatures = (stage: WorkflowStage) => WORKFLOW_FEATURES.filter(feature => feature.stages.includes(stage) && !feature.restriction && !feature.optIn).map(feature => feature.id)

/** The stage's features in canonical order; strict completion brings the replay tools it judges with. */
export function normalizeWorkflowFeatures(stage: WorkflowStage, selected: string[]): string[] {
  const chosen = new Set(selected)
  if (chosen.has('strict_completion')) chosen.add('replay_tools')
  return stageFeatures(stage).filter(id => chosen.has(id))
}

function presetOf(stage: WorkflowStage, value: string[]): Preset {
  if (!value.length) return 'default'
  const full = fullFeatures(stage)
  return value.length === full.length && full.every(id => value.includes(id)) ? 'full' : 'custom'
}

export function WorkflowFeatures({ stage, value, onChange, disabled = false, unavailable }: {
  stage: WorkflowStage
  value: string[]
  onChange: (value: string[]) => void
  disabled?: boolean
  unavailable?: string
}) {
  const preset = presetOf(stage, value)
  const strict = value.includes('strict_completion')
  return <fieldset className="workflow-features" disabled={disabled || Boolean(unavailable)}>
    <legend>Workflow</legend>
    <label className="workflow-preset"><span>Workflow configuration</span><select aria-label="Workflow configuration" value={preset} onChange={event => {
      const next = event.target.value as Preset
      if (next !== 'custom') onChange(next === 'full' ? fullFeatures(stage) : [])
    }}>
      {Object.entries(PRESETS).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
      <option value="custom" disabled>Custom</option>
    </select></label>
    {unavailable && <p className="inline-error">{unavailable}</p>}
    {WORKFLOW_FEATURES.filter(feature => feature.stages.includes(stage)).map(feature => {
      const included = feature.id === 'replay_tools' && strict
      return <label className="goal-toggle compact" key={feature.id}>
        <input type="checkbox" checked={value.includes(feature.id)} disabled={included} onChange={event => onChange(normalizeWorkflowFeatures(stage,
          event.target.checked ? [...value, feature.id] : value.filter(id => id !== feature.id)))} />
        <span><strong>{feature.label}</strong><small>{included ? 'Included in strict completion.' : feature.description[stage]}</small></span>
      </label>
    })}
    {preset === 'default' && <p>Nothing optional runs: the analysis and build behave as they did before these features.</p>}
  </fieldset>
}

/** The builder features a build's acpx harness options turn on; the inverse of bench_builder.workflow_features.builder_options. */
export function builderFeaturesFromOptions(options: Record<string, string> = {}): string[] {
  const on = (key: string) => (options[key] ?? '').trim().toLowerCase() === 'on'
  return normalizeWorkflowFeatures('builder', [
    ...(on('tripo_assets') ? ['tripo_assets'] : []), ...(on('replay_tools') ? ['replay_tools'] : []),
    ...(on('independent_review') ? ['strict_completion'] : []), ...(on('align_videos') ? ['align_videos'] : []),
    ...(on('no_network') ? ['no_network'] : []), ...(on('render_kit') ? ['render_kit'] : []),
    ...(on('search_gpu') ? ['search_gpu'] : []), ...(on('reconstruction') ? ['reconstruction'] : []),
  ])
}

/** Read-only list of the features a session started with. */
export function WorkflowFeatureSummary({ stage, features }: { stage: WorkflowStage; features: string[] }) {
  const names = WORKFLOW_FEATURES.filter(feature => feature.stages.includes(stage) && features.includes(feature.id)).map(feature => feature.label)
  return <span><small>Workflow</small>{names.length ? names.join(' · ') : PRESETS.default}</span>
}
