import { useEffect, useRef, useState } from 'react'

export type Build = {
  id: number
  name: string
  embed_backend: string
  embed_model: string
  dims: number
  model_dims: number
  active: number
  created_at: number
  metrics: string | null
}

export type Status = {
  sources: number
  sections: number
  roots: number
  bytes: number
  active_build: Build | null
  vectors: number
  jobs_running: number
  ollama: string
  data_dir: string
  /** project mode: the one folder this index covers (null = global index) */
  project: string | null
  /** 'indexer' runs jobs and the watcher; 'reader' = another process (e.g. an agent session) does */
  role: 'indexer' | 'reader'
  watch: WatchStats | null
  data_version: number
}

export type WatchStats = {
  backend: string
  watched_dirs: number
  roots_watched: number
  roots_polling: number[]
  pending: number[]
}

export type Root = { id: number; path: string; added_at: number; last_scan_at: number | null; sources: number; bytes: number }

export type SourceRow = {
  id: number
  root_id: number | null
  path: string
  kind: string
  size: number
  n_sections: number
  status: string
  error: string | null
  updated_at: number
}

export type SectionRow = { id: number; ordinal: number; heading: string; start_line: number; end_line: number; preview: string; chars: number }
export type SourceDetail = SourceRow & { sha256: string; added_at: number; sections: SectionRow[] }
export type Section = { section_id: number; source_id: number; heading: string; start_line: number; end_line: number; text: string; path: string }

export type Job = {
  id: number
  kind: string
  params: Record<string, unknown>
  status: 'queued' | 'running' | 'done' | 'failed' | 'cancelled'
  total: number
  done: number
  current: string | null
  summary: Record<string, unknown> | null
  errors: string[] | null
  created_at: number
  started_at: number | null
  finished_at: number | null
}

export type Hit = {
  section_id: number
  heading: string
  lines: string
  snippet: string
  score: number
  similarity: number | null
  channels: string[]
}
export type FileHit = { source_id: number; path: string; name: string; kind: string; score: number; sections: Hit[] }
export type FindResult = {
  query: string
  mode: string
  results: FileHit[]
  top_similarity: number | null
  /** from the best similarity: 'none' = probably nothing relevant; null = model not calibrated */
  confidence: 'high' | 'low' | 'none' | null
}

export type Browse = { path: string; parent: string | null; dirs: string[]; files: number; is_root: boolean; home: string }

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(path, {
    ...init,
    headers: init?.body ? { 'Content-Type': 'application/json', ...init?.headers } : init?.headers,
  })
  if (!r.ok) {
    const text = await r.text().catch(() => '')
    let msg = text || r.statusText
    try {
      const body = JSON.parse(text)
      msg = body.detail ?? text
    } catch {
      // plain-text error body
    }
    throw new ApiError(r.status, msg)
  }
  return r.json() as Promise<T>
}

export const post = <T,>(path: string, body?: unknown) =>
  api<T>(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) })
export const del = <T,>(path: string) => api<T>(path, { method: 'DELETE' })

export type ServerEvent = { type: 'job'; job: Job } | { type: 'sources_changed' } | { type: 'links_changed' }

/** Subscribe to the service's Server-Sent Events stream (one shared connection). */
let source: EventSource | null = null
const listeners = new Set<(e: ServerEvent) => void>()

const emit = (event: ServerEvent) => listeners.forEach((l) => l(event))

/**
 * Events are published by the process that runs jobs (the indexer). When this service is a
 * reader - an agent's MCP session holds the project's indexer lock - nothing arrives over SSE,
 * so poll status and jobs and synthesise the same events.
 */
let polling = false
function pollWhenReader() {
  if (polling) return
  polling = true
  let version: number | null = null
  let seen: Map<number, string> | null = null
  const tick = async () => {
    try {
      const s = await api<Status>('/api/status')
      if (s.role === 'reader') {
        if (version != null && s.data_version !== version) emit({ type: 'sources_changed' })
        version = s.data_version
        if (s.jobs_running > 0 || seen == null || [...seen.values()].some((v) => v.startsWith('running') || v.startsWith('queued'))) {
          const jobs = await api<Job[]>('/api/jobs?limit=10')
          const next = new Map(jobs.map((j) => [j.id, `${j.status}:${j.done}`]))
          if (seen) jobs.filter((j) => seen!.get(j.id) !== next.get(j.id)).forEach((job) => emit({ type: 'job', job }))
          seen = next
        }
      } else {
        version = null
      }
    } catch {
      // service unreachable: try again next tick
    }
    setTimeout(tick, 3000)
  }
  tick()
}

export function useServerEvents(handler: (e: ServerEvent) => void) {
  const ref = useRef(handler)
  ref.current = handler
  useEffect(() => {
    const fn = (e: ServerEvent) => ref.current(e)
    listeners.add(fn)
    if (!source) {
      source = new EventSource('/api/events')
      source.onmessage = (m) => emit(JSON.parse(m.data) as ServerEvent)
      pollWhenReader()
    }
    return () => {
      listeners.delete(fn)
    }
  }, [])
}

/** Fetch on mount and whenever `deps` change; `reload()` refetches. */
export function useFetch<T>(path: string | null, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [tick, setTick] = useState(0)
  useEffect(() => {
    if (!path) return
    let alive = true
    setLoading(true)
    api<T>(path)
      .then((d) => {
        if (alive) {
          setData(d)
          setError(null)
        }
      })
      .catch((e: Error) => alive && setError(e.message))
      .finally(() => alive && setLoading(false))
    return () => {
      alive = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, tick, ...deps])
  return { data, error, loading, reload: () => setTick((t) => t + 1), setData }
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let v = n / 1024
  let i = 0
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024
    i++
  }
  return `${v.toFixed(v < 10 ? 1 : 0)} ${units[i]}`
}

export function formatTime(t: number | null): string {
  if (!t) return '—'
  const d = new Date(t * 1000)
  const diff = (Date.now() - d.getTime()) / 1000
  if (diff < 60) return 'just now'
  if (diff < 3600) return `${Math.floor(diff / 60)} min ago`
  if (diff < 86400) return `${Math.floor(diff / 3600)} h ago`
  return d.toLocaleDateString()
}
