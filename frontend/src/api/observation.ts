/** 行为观测时间迁移、日统计依据与数据分析统计的接口封装。 */
import { request } from './client'

export type DailySegment = {
  date: string
  start: string
  end: string
  minutes: number
}

export type IntervalRow = {
  id: number
  observation_id: number
  source_text: string
  start_at: string
  end_at: string
  total_minutes: number
  daily_segments: DailySegment[]
  natural_key: string
  interval_status: string
  source_run_id: number | null
  created_at: string
  superseded_run_id: number | null
}

export type DailyBasisRow = {
  date: string
  observation_id: number
  interval_id: number
  start_at: string
  end_at: string
  minutes: number
  source_text: string
  issue_status_of_stats: string[]
}

export type UnresolvedRow = {
  observation_id: number
  raw_text: string
  observation_date: string | null
  reason: string
}

export type MigrationOutcome = {
  observation_id: number
  result: string
  reason: string
  interval_id: number | null
  affected_dates: string[]
  need_recompute: boolean
  can_issue: boolean
  changed_during_run: boolean
  raw_text: string
  current_text: string
  retired_interval_ids: number[]
}

export type MigrationRun = {
  id: number
  run_status: string
  opened_at: string
  completed_at: string | null
  receipt: {
    run_id: number
    can_issue: boolean
    results: MigrationOutcome[]
    summary: Record<string, number>
  } | null
}

export type StatSnapshot = {
  observation_id: number
  interval_id: number
  source_text: string
  daily_segments: { date: string; start_at: string; end_at: string; minutes: number }[]
}

export type StatisticsRow = {
  id: number
  title: string
  start_date: string
  end_date: string
  analyst: string
  issue_status: string
  need_recompute: boolean
  interval_snapshots: StatSnapshot[]
  daily_totals: { date: string; minutes: number }[]
  basis_run_id: number
  created_at: string
  issued_at: string | null
}

export type CorrectReceipt = {
  observation_id: number
  accepted: boolean
  during_run_id: number | null
  parse_preview_ok: boolean
  parse_reason: string
  affected_dates: string[]
  can_issue: boolean
  need_recompute: boolean
}

async function getJson<T>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) throw new Error('接口请求失败')
  return (await response.json()) as T
}

async function postJson<T>(path: string, body: unknown = {}): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  const payload = await response.json()
  if (!response.ok) throw new Error(payload.detail ?? '操作失败')
  return payload as T
}

async function patchJson<T>(path: string, body: unknown): Promise<T> {
  const response = await request(path, { method: 'PATCH', body: JSON.stringify(body) })
  const payload = await response.json()
  if (!response.ok) throw new Error(payload.detail ?? '操作失败')
  return payload as T
}

export const observationApi = {
  intervals: (observationId?: number) =>
    getJson<{ items: IntervalRow[] }>(
      `/api/behavior_observe/intervals${observationId ? `?observation_id=${observationId}` : ''}`,
    ),
  dailyBasis: (params: { start_date?: string; end_date?: string; observation_id?: number } = {}) => {
    const query = new URLSearchParams()
    Object.entries(params).forEach(([key, value]) => {
      if (value) query.set(key, String(value))
    })
    const suffix = query.toString()
    return getJson<{ items: DailyBasisRow[] }>(
      `/api/behavior_observe/daily-basis${suffix ? `?${suffix}` : ''}`,
    )
  },
  unresolved: () => getJson<{ items: UnresolvedRow[] }>('/api/behavior_observe/unresolved'),
  openRun: () => postJson<{ ok: boolean; message: string; run: MigrationRun }>(
    '/api/behavior_observe/migration/runs',
  ),
  completeRun: (runId: number) =>
    postJson<{ ok: boolean; message: string; run: MigrationRun; receipt: MigrationRun['receipt'] }>(
      `/api/behavior_observe/migration/runs/${runId}/complete`,
    ),
  listRuns: () => getJson<{ items: MigrationRun[] }>('/api/behavior_observe/migration/runs'),
  correct: (observationId: number, text: string, observationDate?: string) =>
    patchJson<{ ok: boolean; message: string; receipt: CorrectReceipt }>(
      `/api/behavior_observe/${observationId}/correct`,
      { text, observation_date: observationDate ?? null },
    ),
  createWithInterval: (values: Record<string, string>) =>
    postJson<{
      ok: boolean
      message: string
      entry: Record<string, unknown>
      interval_meta: { interval_created: boolean; interval_id?: number; reason?: string }
    }>('/api/behavior_observe/with-interval', { values }),
  submitStatistics: (body: {
    title: string
    start_date: string
    end_date: string
    observation_ids?: number[]
    analyst?: string
  }) =>
    postJson<{ ok: boolean; message: string; stat: StatisticsRow }>(
      '/api/behavior_observe/statistics',
      body,
    ),
  issueStatistics: (statId: number) =>
    postJson<{ ok: boolean; message: string; stat: StatisticsRow }>(
      `/api/behavior_observe/statistics/${statId}/issue`,
    ),
  listStatistics: () =>
    getJson<{ items: StatisticsRow[] }>('/api/behavior_observe/statistics'),
  getStatistics: (statId: number) =>
    getJson<StatisticsRow>(`/api/behavior_observe/statistics/${statId}`),
}
