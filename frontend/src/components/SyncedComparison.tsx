import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Pause, Play, RotateCcw, StepBack, StepForward } from 'lucide-react'

const FRAME = 1 / 30
const TOLERANCE = 0.01 // below one frame, so frame steps always seek
const DRIFT = 0.2
const RATES = [0.25, 0.5, 1]

// Reference and candidate recordings share the input time origin, so equal timestamps show the
// same moment of the trace. The offset shifts the candidate when its capture started late.
export function SyncedComparison({ referenceUrl, candidateUrl, empty }: {
  referenceUrl: string
  candidateUrl?: string
  empty: ReactNode
}) {
  const reference = useRef<HTMLVideoElement>(null)
  const candidate = useRef<HTMLVideoElement>(null)
  const [linked, setLinked] = useState(true)
  const [offset, setOffset] = useState(0)
  const [rate, setRate] = useState(1)

  const end = (video: HTMLVideoElement) => (Number.isFinite(video.duration) ? video.duration : Infinity)
  // A seek that is already within tolerance is skipped, so mirrored seeks settle after one hop.
  const seek = (video: HTMLVideoElement, time: number) => {
    const target = Math.max(0, Math.min(time, end(video)))
    if (Math.abs(video.currentTime - target) > TOLERANCE) video.currentTime = target
  }
  const align = () => {
    if (reference.current && candidate.current) seek(candidate.current, reference.current.currentTime + offset)
  }
  const both = (action: (video: HTMLVideoElement) => void) => {
    for (const video of [reference.current, candidate.current]) if (video) action(video)
  }

  useEffect(() => {
    const r = reference.current, c = candidate.current
    if (!linked || !r || !c) return
    const mirror = (from: HTMLVideoElement, to: HTMLVideoElement, shift: number) => ({
      play: () => { if (to.paused && from.currentTime + shift < end(to)) void to.play()?.catch(() => undefined) },
      pause: () => { if (!to.paused && !from.ended) to.pause() },
      seeked: () => {
        // A follower clamped to its own start or end must not drag the other recording back.
        if (from.currentTime <= 0 || from.currentTime >= end(from)) return
        seek(to, from.currentTime + shift)
      },
    })
    const handlers: [HTMLVideoElement, Record<string, () => void>][] = [[r, mirror(r, c, offset)], [c, mirror(c, r, -offset)]]
    for (const [video, events] of handlers) for (const [name, fn] of Object.entries(events)) video.addEventListener(name, fn)
    // Correct playback drift; decoders do not advance at exactly the same rate. Never interrupt a seek.
    const drift = window.setInterval(() => {
      if (r.paused || c.paused || r.seeking || c.seeking) return
      if (Math.abs(c.currentTime - (r.currentTime + offset)) > DRIFT) align()
    }, 500)
    return () => {
      window.clearInterval(drift)
      for (const [video, events] of handlers) for (const [name, fn] of Object.entries(events)) video.removeEventListener(name, fn)
    }
  }, [linked, offset, candidateUrl])

  useEffect(() => { both(video => { video.playbackRate = rate }) }, [rate, candidateUrl])
  useEffect(() => { if (linked) align() }, [offset, linked])

  const playBoth = () => { align(); both(video => { void video.play()?.catch(() => undefined) }) }
  const pauseBoth = () => both(video => video.pause())
  const restart = () => { pauseBoth(); if (reference.current) seek(reference.current, Math.max(0, -offset)); align() }
  const step = (frames: number) => {
    pauseBoth()
    if (reference.current) seek(reference.current, reference.current.currentTime + frames * FRAME)
    align()
  }

  return <>
    <figure><video ref={reference} aria-label="Ground truth recording" controls preload="metadata" src={referenceUrl} /><figcaption>Ground truth</figcaption></figure>
    <figure>{candidateUrl
      ? <video ref={candidate} aria-label="Recording of the candidate replay" controls preload="metadata" src={candidateUrl} />
      : empty}
      <figcaption>Candidate replay</figcaption></figure>
    {candidateUrl && <div className="synced-controls" role="group" aria-label="Synchronized playback">
      <button type="button" className="button secondary compact" onClick={playBoth}><Play size={14} />Play both</button>
      <button type="button" className="button secondary compact" onClick={pauseBoth}><Pause size={14} />Pause</button>
      <button type="button" className="button secondary compact" onClick={restart}><RotateCcw size={14} />Restart</button>
      <button type="button" className="button secondary compact" aria-label="Previous frame" onClick={() => step(-1)}><StepBack size={14} /></button>
      <button type="button" className="button secondary compact" aria-label="Next frame" onClick={() => step(1)}><StepForward size={14} /></button>
      <label><input type="checkbox" checked={linked} onChange={event => setLinked(event.target.checked)} />Link playback</label>
      <label title="Positive values skip ahead in the candidate to compensate for a late start">Candidate offset (s)
        <input aria-label="Candidate offset (s)" type="number" step={0.05} value={offset} onChange={event => setOffset(Number(event.target.value) || 0)} /></label>
      <label>Speed<select aria-label="Playback speed" value={rate} onChange={event => setRate(Number(event.target.value))}>
        {RATES.map(value => <option key={value} value={value}>{value}×</option>)}
      </select></label>
    </div>}
  </>
}
