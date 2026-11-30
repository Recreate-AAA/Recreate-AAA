import { useState } from 'react'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import { builderFeaturesFromOptions, defaultFeatures, WorkflowFeatures, type WorkflowStage } from './WorkflowFeatures'

afterEach(cleanup)

function Harness({ stage }: { stage: WorkflowStage }) {
  const [value, setValue] = useState<string[]>(() => defaultFeatures(stage))
  return <><WorkflowFeatures stage={stage} value={value} onChange={setValue} /><output>{value.join(',')}</output></>
}

const selected = () => screen.getByRole('status').textContent

it('switches between the default and full configurations of a stage', () => {
  render(<Harness stage="video_agent" />)
  expect(selected()).toBe('')
  fireEvent.change(screen.getByLabelText('Workflow configuration'), { target: { value: 'full' } })
  expect(selected()).toBe('contract_audit,tripo_assets')
})

it('builds by default as recreate build does: replays, aligned, on the graphics card, with the render kit', () => {
  render(<Harness stage="builder" />)
  expect(selected()).toBe('replay_tools,align_videos,render_kit,search_gpu')
  expect((screen.getByLabelText('Workflow configuration') as HTMLSelectElement).value).toBe('default')
  expect((screen.getByLabelText(/Replay comparison tools/) as HTMLInputElement).disabled).toBe(true)
  fireEvent.click(screen.getByLabelText(/Render kit/))
  expect(selected()).toBe('replay_tools,align_videos,search_gpu')
  expect((screen.getByLabelText('Workflow configuration') as HTMLSelectElement).value).toBe('custom')
})

it('offers no option the recreate commands cannot do', () => {
  render(<Harness stage="builder" />)
  expect(screen.queryByLabelText(/No network access/)).toBeNull()
  fireEvent.change(screen.getByLabelText('Workflow configuration'), { target: { value: 'full' } })
  expect(selected()).toBe('tripo_assets,replay_tools,strict_completion,align_videos,render_kit,search_gpu')
})

it('turns strict completion on for a build, off by default', () => {
  render(<Harness stage="builder" />)
  const strict = screen.getByLabelText(/Strict completion/) as HTMLInputElement
  expect(strict.checked).toBe(false)
  fireEvent.click(strict)
  expect(selected()).toBe('replay_tools,strict_completion,align_videos,render_kit,search_gpu')
})

it('reads the builder features back from harness options', () => {
  expect(builderFeaturesFromOptions({ tripo_assets: 'off', render_kit: 'on' }))
    .toEqual(['replay_tools', 'align_videos', 'render_kit', 'search_gpu'])
  expect(builderFeaturesFromOptions({ reconstruction: 'on' })).toEqual(['replay_tools', 'align_videos', 'search_gpu', 'reconstruction'])
  expect(builderFeaturesFromOptions({ independent_review: 'on' })).toEqual(['replay_tools', 'strict_completion', 'align_videos', 'search_gpu'])
})
