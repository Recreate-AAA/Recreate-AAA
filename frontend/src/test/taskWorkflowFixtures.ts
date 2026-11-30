import type { TaskWorkflows } from '../types'

// Mirrors bench_builder/task_workflow.py and its shipped configurations.
export const taskWorkflowsFixture: TaskWorkflows = {
  options: [
    { id: 'video_footage', label: 'Video footage', description: 'One clip from a video URL or upload.', group: 'footage', stage: 'create', requires: '' },
    { id: 'recording_footage', label: 'Recording footage', description: 'GameGym sessions with input traces.', group: 'footage', stage: 'create', requires: '' },
    { id: 'task_inputs', label: 'Build from task inputs', description: 'Builder receives the task inputs.', group: '', stage: 'build', requires: 'video_footage' },
  ],
  configurations: [
    { id: 'video-to-game', label: 'Video to Game', options: ['video_footage', 'task_inputs'] },
    { id: 'recording-to-game', label: 'Recording to Game', options: ['recording_footage'] },
  ],
}
