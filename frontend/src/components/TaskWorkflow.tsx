import { useQuery } from '@tanstack/react-query'
import { api } from '../api'
import type { TaskWorkflowOption } from '../types'
import { ErrorState, LoadingState } from './feedback'

type Stage = TaskWorkflowOption['stage']

const FOOTAGE = 'footage'

/** The original workflow of a task's footage: a video builds from the task inputs, recordings from the development package. */
export const defaultTaskWorkflow = (footage: string[]) => footage.includes('video_footage') ? [...footage, 'task_inputs'] : footage

/** Known options in catalog order, without options whose requirement is unmet. */
export function normalizeTaskWorkflow(options: TaskWorkflowOption[], value: string[]): string[] {
  const chosen = new Set(value.filter(id => options.some(option => option.id === id)))
  for (const option of options) if (option.requires && !chosen.has(option.requires)) chosen.delete(option.id)
  return options.filter(option => chosen.has(option.id)).map(option => option.id)
}

/** Choosing a configuration checks its options. Footage is chosen at creation and fixed afterwards; build options apply to new builds. */
export function TaskWorkflow({ stage, value, onChange, disabled = false }: {
  stage: Stage
  value: string[]
  onChange: (value: string[]) => void
  disabled?: boolean
}) {
  const workflows = useQuery({ queryKey: ['task-workflows'], queryFn: api.taskWorkflows, staleTime: Infinity })
  if (workflows.isPending) return <LoadingState compact />
  if (workflows.isError) return <ErrorState compact error={workflows.error} onRetry={() => workflows.refetch()} />
  const { options, configurations } = workflows.data
  const isFootage = (id: string) => options.find(option => option.id === id)?.group === FOOTAGE
  const footage = value.filter(isFootage).sort().join(' ')
  // Footage always distinguishes configurations; other options only on the stage that reads them.
  const relevant = (ids: string[]) => ids.filter(id => options.some(option => option.id === id && (option.group === FOOTAGE || option.stage === stage))).sort().join(' ')
  const matching = configurations.find(configuration => relevant(configuration.options) === relevant(value))
  const choose = (next: string[]) => onChange(normalizeTaskWorkflow(options, next))
  const labelOf = (id: string) => options.find(option => option.id === id)?.label ?? id
  return <fieldset className="workflow-features task-workflow" disabled={disabled}>
    <legend>Task workflow</legend>
    <label className="workflow-preset"><span>Task workflow configuration</span><select aria-label="Task workflow configuration" value={matching?.id ?? 'custom'} onChange={event => {
      const configuration = configurations.find(item => item.id === event.target.value)
      if (configuration) onChange(configuration.options)
    }}>
      {configurations.map(configuration => <option key={configuration.id} value={configuration.id}
        disabled={stage === 'build' && configuration.options.filter(isFootage).sort().join(' ') !== footage}>{configuration.label}</option>)}
      <option value="custom" disabled>Custom</option>
    </select></label>
    {options.filter(option => option.stage === stage).map(option => {
      const unmet = Boolean(option.requires) && !value.includes(option.requires)
      // A task needs at least one footage.
      const last = option.group === FOOTAGE && value.includes(option.id) && value.filter(isFootage).length === 1
      return <label className="goal-toggle compact" key={option.id}>
        <input type="checkbox" checked={value.includes(option.id)} disabled={unmet || last} onChange={event => choose(
          event.target.checked ? [...value, option.id] : value.filter(id => id !== option.id))} />
        <span><strong>{option.label}</strong><small>{unmet ? `Needs ${labelOf(option.requires).toLowerCase()}.` : option.description}</small></span>
      </label>
    })}
  </fieldset>
}
