import type { EvalRun, JudgeCase, JudgeState } from '../types'

export const RUN_STATUS: Record<EvalRun['status'], string> = {
  running: 'Running', completed: 'Completed', incomplete: 'Incomplete', interrupted: 'Interrupted', failed: 'Failed',
}

/** A run's start as local "MM-DD HH:mm"; empty when it has no readable time. */
export function startedAt(run: EvalRun): string {
  const date = new Date(run.createdAt)
  if (!run.createdAt || Number.isNaN(date.getTime())) return ''
  const two = (value: number) => String(value).padStart(2, '0')
  return `${two(date.getMonth() + 1)}-${two(date.getDate())} ${two(date.getHours())}:${two(date.getMinutes())}`
}

/** A judge's name as the build lists its judges, else its model name. */
export function judgeLabel(data: JudgeState | undefined, model: string): string {
  return data?.judges?.find(item => item.model === model)?.label ?? (model || 'Default judge')
}

/** The line that tells a run from the build's other runs: its start, its judge and settings, what it covers and
 *  its state. */
export function runLabel(data: JudgeState, run: EvalRun): string {
  const count = Math.max(run.plannedCaseIds.length, run.caseIds.length)
  const only = count === 1 ? (data.cases ?? []).find(known => known.id === (run.caseIds[0] ?? run.plannedCaseIds[0]))?.name
    ?? data.requests.find(request => request.requestId === run.requestIds[0])?.case?.name : undefined
  return [startedAt(run), run.replayOnly ? 'Replay only' : judgeLabel(data, run.model), !run.replayOnly && run.thinkingDepth,
    run.visualOnly && 'Visual questions only', only ?? `${count} ${count === 1 ? 'case' : 'cases'}`, RUN_STATUS[run.status].toLowerCase()]
    .filter(Boolean).join(' · ')
}

/** One run's part of a build's evaluations: the run's own evaluations, and its cases, which are the ones it judged,
 *  as it judged them, then the ones it still plans to judge, in the task's case order. Reading a run through this
 *  keeps another run's results out of it. */
export function runResults(data: JudgeState, run: EvalRun): JudgeState {
  const requests = data.requests.filter(item => run.requestIds.includes(item.requestId))
  const configured = data.cases ?? []
  const judged: JudgeCase[] = []
  for (const item of requests) {
    if (item.case && !judged.some(known => known.id === item.case!.id)) {
      judged.push({ ...item.case, group: item.case.group ?? configured.find(known => known.id === item.case!.id)?.group })
    }
  }
  const planned = run.plannedCaseIds.filter(id => !judged.some(known => known.id === id))
    .flatMap(id => configured.find(known => known.id === id) ?? [])
  const position = (item: JudgeCase) => { const index = configured.findIndex(known => known.id === item.id); return index < 0 ? configured.length : index }
  return { ...data, requests, cases: [...judged, ...planned].sort((a, b) => position(a) - position(b)) }
}
