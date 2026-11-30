import type { HarnessSettingsState } from '../types'

export const harnessSettingsFixture: HarnessSettingsState = {
  settings: {
    version: 2,
    configurations: [
      { id: 'builder-codex', name: 'Codex builder', plugin_id: 'acpx', model: null, options: { agent: 'codex' }, goal_mode: true, timeout_seconds: 3600 },
      { id: 'video-codex', name: 'Codex video analysis', plugin_id: 'codex_goals', model: 'gpt-5.6-sol', options: {}, goal_mode: true, timeout_seconds: 3600 },
    ],
    defaults: { builder: 'builder-codex', video_agent: 'video-codex', batch: ['builder-codex'] },
  },
  configurationUsage: {
    'builder-codex': { builder: true, video_agent: true, batch: true, builderReason: '', videoAgentReason: '' },
    'video-codex': { builder: false, video_agent: true, batch: false, builderReason: 'Video analysis only', videoAgentReason: '' },
  },
}
