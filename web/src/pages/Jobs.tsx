import { post, useFetch, useServerEvents, type Job } from '../api'

function duration(job: Job): string {
  if (!job.started_at) return ''
  const end = job.finished_at ?? Date.now() / 1000
  const s = Math.round(end - job.started_at)
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`
}

function describe(job: Job): string {
  const p = job.params as Record<string, unknown>
  if (job.kind === 'scan') return `Scan ${p.path ?? `folder #${p.root_id}`}`
  if (job.kind === 'eval') return `Evaluate build #${p.build_id}`
  if (job.kind === 'index_build') return `Index build #${p.build_id}`
  return job.kind
}

export default function Jobs() {
  const jobs = useFetch<Job[]>('/api/jobs?limit=50')

  useServerEvents((e) => {
    if (e.type !== 'job' || !jobs.data) return
    const rest = jobs.data.filter((j) => j.id !== e.job.id)
    jobs.setData([e.job, ...rest].sort((a, b) => b.id - a.id))
  })

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Jobs</h1>
          <div className="muted">Background work: scanning, splitting and embedding. Updates live.</div>
        </div>
      </div>
      {jobs.data?.length === 0 && <div className="empty">No jobs yet.</div>}
      {jobs.data?.map((j) => {
        const pct = j.total ? Math.round((100 * j.done) / j.total) : 0
        const live = j.status === 'running' || j.status === 'queued'
        return (
          <div className="panel" key={j.id}>
            <div className="row">
              <strong className="grow">
                #{j.id} {describe(j)}
              </strong>
              <span className={`badge ${j.status}`}>{j.status}</span>
              <span className="muted small">{duration(j)}</span>
              {live && <button onClick={() => post(`/api/jobs/${j.id}/cancel`)}>Cancel</button>}
            </div>
            {(live || j.total > 0) && (
              <div style={{ marginTop: 8 }}>
                <div className="bar">
                  <i style={{ width: `${live ? pct : 100}%` }} />
                </div>
                <div className="row small muted" style={{ marginTop: 4 }}>
                  <span>
                    {j.done.toLocaleString()} / {j.total.toLocaleString()} files
                  </span>
                  {live && j.current && <span className="mono path grow">{j.current}</span>}
                </div>
              </div>
            )}
            {j.summary && (
              <div className="row small" style={{ marginTop: 6 }}>
                {Object.entries(j.summary).map(([k, v]) => (
                  <span key={k} className="badge">
                    {k}: {typeof v === 'object' ? Object.entries(v as object).map(([a, b]) => `${a} ${b}`).join(', ') || '—' : String(v)}
                  </span>
                ))}
              </div>
            )}
            {j.errors && j.errors.length > 0 && (
              <details style={{ marginTop: 6 }}>
                <summary className="err small">{j.errors.length} errors</summary>
                <pre className="text">{j.errors.join('\n')}</pre>
              </details>
            )}
          </div>
        )
      })}
    </>
  )
}
