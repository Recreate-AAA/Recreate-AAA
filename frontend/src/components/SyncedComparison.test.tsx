import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import { SyncedComparison } from './SyncedComparison'

afterEach(cleanup)

// jsdom has no media pipeline; give each video a controllable clock and play state.
function fakeMedia(video: HTMLVideoElement, duration: number) {
  let time = 0, paused = true
  Object.defineProperties(video, {
    duration: { get: () => duration },
    paused: { get: () => paused },
    currentTime: { get: () => time, set: (value: number) => { time = value; video.dispatchEvent(new Event('seeked')) } },
  })
  video.play = async () => { if (paused) { paused = false; video.dispatchEvent(new Event('play')) } }
  video.pause = () => { if (!paused) { paused = true; video.dispatchEvent(new Event('pause')) } }
  return video
}

function setup() {
  render(<SyncedComparison referenceUrl="/ref.webm" candidateUrl="/cand.webm" empty={null} />)
  return {
    reference: fakeMedia(screen.getByLabelText('Ground truth recording') as HTMLVideoElement, 10),
    candidate: fakeMedia(screen.getByLabelText('Recording of the candidate replay') as HTMLVideoElement, 11),
  }
}

it('plays, pauses and steps both recordings together, applying the candidate offset', () => {
  const { reference, candidate } = setup()
  fireEvent.change(screen.getByLabelText('Candidate offset (s)'), { target: { value: '0.6' } })
  fireEvent.click(screen.getByRole('button', { name: /Play both/ }))
  expect(reference.paused).toBe(false)
  expect(candidate.paused).toBe(false)
  expect(candidate.currentTime).toBeCloseTo(0.6)

  fireEvent.click(screen.getByRole('button', { name: /Pause/ }))
  expect(reference.paused && candidate.paused).toBe(true)

  fireEvent.click(screen.getByRole('button', { name: 'Next frame' }))
  expect(reference.currentTime).toBeCloseTo(1 / 30)
  expect(candidate.currentTime).toBeCloseTo(0.6 + 1 / 30)
})

it('mirrors native controls while linked and stops mirroring when unlinked', () => {
  const { reference, candidate } = setup()
  reference.currentTime = 4
  expect(candidate.currentTime).toBeCloseTo(4)
  void candidate.play()
  expect(reference.paused).toBe(false)

  fireEvent.click(screen.getByLabelText('Link playback'))
  reference.pause()
  reference.currentTime = 7
  expect(candidate.paused).toBe(false)
  expect(candidate.currentTime).toBeCloseTo(4)
})

it('shows only the reference and the empty state without a candidate', () => {
  render(<SyncedComparison referenceUrl="/ref.webm" empty={<p>No candidate</p>} />)
  expect(screen.getByText('No candidate')).toBeVisible()
  expect(screen.queryByRole('group', { name: 'Synchronized playback' })).not.toBeInTheDocument()
})
