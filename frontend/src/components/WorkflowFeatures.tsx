export type WorkflowStage = 'video_agent' | 'builder'

/** `fixed`: always on here (it costs nothing and only helps), so it is shown checked and cannot be turned off.
 *  `optIn`: not yet compared with builds without it on the same task, so the Full workflow preset leaves it off. */
type Feature = { id: string; label: string; stages: WorkflowStage[]; description: Partial<Record<WorkflowStage, string>>; fixed?: boolean; optIn?: boolean }

/** What Align videos does, in every place that offers it. */
export const ALIGN_VIDEOS_HELP = 'On: wait until the build has loaded, then replay frame by frame on the reference’s clock from input time 0, so both videos show the same input moment in every frame (slower). Off: replay on a fixed-step clock from two frames after the page is ready, which gives the same game on any machine and runs faster.'

// Mirrors bench_builder/workflow_features.py, as `recreate analyze` and `recreate build` offer them: the pipeline's
// no-network option needs a particular harness, so it is not here. Strict completion's reviewers are the subagents
// of the agent that runs the build (`recreate review`).
export const WORKFLOW_FEATURES: Feature[] = [
  { id: 'contract_audit', label: 'Contract audit', stages: ['video_agent'], description: {
    video_agent: 'After the analysis, label each requirement clear, weak or not visible from its frames and measure how much of the camera the recorded inputs explain.',
  } },
  { id: 'tripo_assets', label: 'Tripo 3D assets', stages: ['video_agent', 'builder'], description: {
    video_agent: 'Video Agent also writes an asset manifest: the 3D models to pre-generate for Builder.',
    builder: 'Pre-generate the asset manifest with Tripo and give the builder the Tripo tools. Needs a Tripo key on this machine.',
  } },
  { id: 'replay_tools', label: 'Replay comparison tools', stages: ['builder'], fixed: true, description: {
    builder: 'replay_compare, beat_timeline and grade_match: replay against the reference, check story beats and fit a colour grade.',
  } },
  { id: 'strict_completion', label: 'Strict completion', stages: ['builder'], description: {
    builder: 'Fresh reviewers decide when the build is complete, not the builder’s own record: subagents of your agent that never saw its notes replay the build beside the footage, read every comparison sheet and grade every requirement (recreate review). Best with Contract audit ticked for the analysis, which leaves out what the footage cannot show. Costs your agent’s tokens for each review.',
  } },
  { id: 'align_videos', label: 'Align videos', stages: ['builder'], fixed: true, description: {
    builder: `${ALIGN_VIDEOS_HELP} Applies to the build’s own replays (replay_compare).`,
  } },
  { id: 'render_kit', label: 'Render kit', stages: ['builder'], description: {
    builder: 'Install a physically based rendering module (environment lighting, tone mapping, ambient occlusion, bloom, anti-aliasing, a colour-grade LUT) and a CC0 PBR texture library with world-scale UVs, and tell the builder to use them. Compare changes with a saved baseline before keeping them.',
  } },
  { id: 'search_gpu', label: 'Search GPU', stages: ['builder'], fixed: true, description: {
    builder: 'Before each round, check whether headless Chromium can draw WebGL on a real graphics card: the high-performance one on a dual-GPU machine, through Metal on macOS and Direct3D 11 on Windows. If one answers, the round’s replays and screenshots draw on it; otherwise they stay on the software renderer. Faster for heavy scenes; pixels can differ slightly from a software-rendered evaluation. The build’s events name the card found.',
  } },
  { id: 'reconstruction', label: 'Gaussian splat reconstruction', stages: ['builder'], optIn: true, description: {
    builder: 'Before the first turn, reconstruct the place from the recording (cameras solved from the footage, Gaussian splats, the controller measured against the inputs, figures and their motion, what is drawn on the screen) and start the build from it instead of an empty page; the builder gets the tools that go with it. Continuing a build that already is a game leaves the game as it is and puts the place beside it (place/) for the builder to compare and take over. Only where the contract’s camera is first or third person (a contract that does not say: the build option reconstruction_view): any other recording, or one whose camera cannot be solved, builds as without it. Needs a graphics card (this machine’s, or the one GBB_SPLAT_ENV names) and about half an hour the first time; a later build of the same task with the same recording uses the place again.',
  } },
]

const PRESETS = { default: 'Default', full: 'Full workflow' } as const
type Preset = keyof typeof PRESETS | 'custom'

export const stageFeatures = (stage: WorkflowStage) => WORKFLOW_FEATURES.filter(feature => feature.stages.includes(stage)).map(feature => feature.id)
const fixedFeatures = (stage: WorkflowStage) => WORKFLOW_FEATURES.filter(feature => feature.stages.includes(stage) && feature.fixed).map(feature => feature.id)
/** What a stage does with no options, as the README's table of defaults says: the build adds the render kit. */
export const defaultFeatures = (stage: WorkflowStage) => normalizeWorkflowFeatures(stage, stage === 'builder' ? ['render_kit'] : [])
/** What the Full workflow preset selects: every feature of the stage except the opt-in ones. */
const fullFeatures = (stage: WorkflowStage) => WORKFLOW_FEATURES.filter(feature => feature.stages.includes(stage) && !feature.optIn).map(feature => feature.id)

/** The stage's features in canonical order, with the ones that are always on. */
export function normalizeWorkflowFeatures(stage: WorkflowStage, selected: string[]): string[] {
  const chosen = new Set([...selected, ...fixedFeatures(stage)])
  return stageFeatures(stage).filter(id => chosen.has(id))
}

const same = (a: string[], b: string[]) => a.length === b.length && b.every(id => a.includes(id))

function presetOf(stage: WorkflowStage, value: string[]): Preset {
  const chosen = normalizeWorkflowFeatures(stage, value)
  return same(chosen, defaultFeatures(stage)) ? 'default' : same(chosen, fullFeatures(stage)) ? 'full' : 'custom'
}

export function WorkflowFeatures({ stage, value, onChange, disabled = false, unavailable }: {
  stage: WorkflowStage
  value: string[]
  onChange: (value: string[]) => void
  disabled?: boolean
  unavailable?: string
}) {
  const preset = presetOf(stage, value)
  return <fieldset className="workflow-features" disabled={disabled || Boolean(unavailable)}>
    <legend>Workflow</legend>
    <label className="workflow-preset"><span>Workflow configuration</span><select aria-label="Workflow configuration" value={preset} onChange={event => {
      const next = event.target.value as Preset
      if (next !== 'custom') onChange(next === 'full' ? fullFeatures(stage) : defaultFeatures(stage))
    }}>
      {Object.entries(PRESETS).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
      <option value="custom" disabled>Custom</option>
    </select></label>
    {unavailable && <p className="inline-error">{unavailable}</p>}
    {WORKFLOW_FEATURES.filter(feature => feature.stages.includes(stage)).map(feature => {
      return <label className="goal-toggle compact" key={feature.id}>
        <input type="checkbox" checked={Boolean(feature.fixed) || value.includes(feature.id)} disabled={feature.fixed} onChange={event => onChange(normalizeWorkflowFeatures(stage,
          event.target.checked ? [...value, feature.id] : value.filter(id => id !== feature.id)))} />
        <span><strong>{feature.label}</strong><small>{feature.fixed ? `Always on. ${feature.description[stage]}` : feature.description[stage]}</small></span>
      </label>
    })}
    {preset === 'default' && <p>{stage === 'builder' ? 'The pipeline’s default build, with the render kit.' : 'Nothing optional runs: the analysis reads the footage only.'}</p>}
  </fieldset>
}

/** The builder features a build's acpx harness options turn on; the inverse of bench_builder.workflow_features.builder_options. */
export function builderFeaturesFromOptions(options: Record<string, string> = {}): string[] {
  const on = (key: string) => (options[key] ?? '').trim().toLowerCase() === 'on'
  return normalizeWorkflowFeatures('builder', [
    ...(on('tripo_assets') ? ['tripo_assets'] : []), ...(on('replay_tools') ? ['replay_tools'] : []),
    ...(on('independent_review') ? ['strict_completion'] : []),
    ...(on('align_videos') ? ['align_videos'] : []), ...(on('render_kit') ? ['render_kit'] : []),
    ...(on('search_gpu') ? ['search_gpu'] : []), ...(on('reconstruction') ? ['reconstruction'] : []),
  ])
}

/** Read-only list of the features a session started with. */
export function WorkflowFeatureSummary({ stage, features }: { stage: WorkflowStage; features: string[] }) {
  const names = WORKFLOW_FEATURES.filter(feature => feature.stages.includes(stage) && features.includes(feature.id)).map(feature => feature.label)
  return <span><small>Workflow</small>{names.length ? names.join(' · ') : PRESETS.default}</span>
}
