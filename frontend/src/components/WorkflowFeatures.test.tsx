import { useState } from 'react'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import { builderFeaturesFromOptions, WorkflowFeatures, type WorkflowStage } from './WorkflowFeatures'

afterEach(cleanup)

function Harness({ stage }: { stage: WorkflowStage }) {
  const [value, setValue] = useState<string[]>([])
  return <><WorkflowFeatures stage={stage} value={value} onChange={setValue} /><output>{value.join(',')}</output></>
}

const selected = () => screen.getByRole('status').textContent

it('switches between the default and full configurations of a stage', () => {
  render(<Harness stage="video_agent" />)
  expect(selected()).toBe('')
  fireEvent.change(screen.getByLabelText('Workflow configuration'), { target: { value: 'full' } })
  expect(selected()).toBe('contract_audit,tripo_assets')
})

it('includes the replay tools with strict completion', () => {
  render(<Harness stage="builder" />)
  fireEvent.click(screen.getByLabelText(/Strict completion/))
  expect(selected()).toBe('replay_tools,strict_completion')
  expect((screen.getByLabelText('Workflow configuration') as HTMLSelectElement).value).toBe('custom')
})

it('reads the builder features back from harness options', () => {
  expect(builderFeaturesFromOptions({ independent_review: 'on', tripo_assets: 'off' }))
    .toEqual(['replay_tools', 'strict_completion'])
  expect(builderFeaturesFromOptions({ no_network: 'on' })).toEqual(['no_network'])
  expect(builderFeaturesFromOptions({ reconstruction: 'on' })).toEqual(['reconstruction'])
})

it('keeps No network access out of the full configuration', () => {
  render(<Harness stage="builder" />)
  const preset = screen.getByLabelText('Workflow configuration') as HTMLSelectElement
  fireEvent.change(preset, { target: { value: 'full' } })
  expect(selected()).toBe('tripo_assets,replay_tools,strict_completion,align_videos,render_kit,search_gpu')
  fireEvent.click(screen.getByLabelText(/No network access/))
  expect(selected()).toBe('tripo_assets,replay_tools,strict_completion,align_videos,no_network,render_kit,search_gpu')
  expect(preset.value).toBe('custom')
})
