import { useState } from 'react'
import { del, formatBytes, post, useFetch, useServerEvents } from '../api'
import { href } from '../router'
import { ConfirmButton } from './Sources'

type ModeMetrics = { 'file@1': number; 'file@5': number; 'file@10': number; 'mrr@10': number; 'section@5': number | null; ms_per_query: number }
type BuildRow = {
  id: number
  name: string
  embed_backend: string
  embed_model: string
  context?: string
  dims: number
  model_dims: number
  active: number
  created_at: number
  metrics: {
    index_seconds?: number
    index_sections?: number
    index_chars?: number
    eval?: { questions: number; modes: Partial<Record<'keyword' | 'semantic' | 'hybrid' | 'rare' | 'auto', ModeMetrics>>; at: number }
  }
  coverage: { sources: number; indexed: number; vectors: number; disk_bytes: number }
}
type BuildsResponse = { builds: BuildRow[]; questions: { path: string; count: number } }
type Model = { name: string; parameters?: string; quantization?: string }

const pct = (v: number | null | undefined) => (v == null ? '—' : `${Math.round(v * 100)}%`)

function best(builds: BuildRow[], get: (b: BuildRow) => number | undefined | null, higher = true) {
  const vals = builds.map(get).filter((v): v is number => v != null)
  if (!vals.length) return null
  return higher ? Math.max(...vals) : Math.min(...vals)
}

export default function Builds() {
  const data = useFetch<BuildsResponse>('/api/builds')
  const models = useFetch<{ models: Model[]; error?: string }>('/api/models')
  const [model, setModel] = useState('')
  const [dims, setDims] = useState('0')
  const [context, setContext] = useState('file')
  const [message, setMessage] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useServerEvents((e) => {
    if (e.type === 'job' && (e.job.kind === 'index_build' || e.job.kind === 'eval')) {
      if (e.job.status === 'done' || e.job.status === 'failed') data.reload()
    } else if (e.type === 'sources_changed') data.reload()
  })

  const create = async () => {
    setBusy(true)
    try {
      const r = await post<{ build: { name: string }; job_id: number }>('/api/builds', { model, dims: Number(dims), context })
      setMessage(`Created build ${r.build.name} - indexing all sources (job ${r.job_id}).`)
      data.reload()
    } catch (e) {
      setMessage((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const act = async (path: string, label: string) => {
    try {
      const r = await post<{ job_id?: number }>(path)
      setMessage(r.job_id ? `${label} started (job ${r.job_id}).` : `${label} done.`)
      data.reload()
    } catch (e) {
      setMessage((e as Error).message)
    }
  }

  const builds = data.data?.builds ?? []
  const q = data.data?.questions
  // the default mode: `rare` (evals before 2026-10-06 stored `auto`, the old default)
  const dflt = (b: BuildRow) => b.metrics.eval?.modes.rare ?? b.metrics.eval?.modes.auto
  const bestDefault = best(builds, (b) => dflt(b)?.['section@5'])
  const bestSemantic = best(builds, (b) => b.metrics.eval?.modes.semantic?.['section@5'])
  const bestTime = best(builds, (b) => b.metrics.index_seconds, false)
  const mark = (v: number | null | undefined, target: number | null) => (v != null && v === target ? 'best' : '')

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Builds</h1>
          <div className="muted">
            A build is one embedding configuration over the same sources. Compare them on your own questions, then make
            one active - that's what search and agents use.
          </div>
        </div>
      </div>
      {message && (
        <div className="panel row">
          <span className="grow">{message}</span>
          <a href={href('jobs')}>View jobs</a>
          <button className="link" onClick={() => setMessage(null)}>
            dismiss
          </button>
        </div>
      )}
      <div className="panel">
        <h2>Comparison</h2>
        <div className="small muted" style={{ marginBottom: 8 }}>
          {q && q.count > 0 ? (
            <>
              Retrieval measured on <strong>{q.count}</strong> questions from <code>{q.path}</code>: the share of questions
              whose answering passage is among the top 5 sections (section@5) and whose file is in the top 5
              files (file@5). "Default" is the mode agents get (rare). Keyword-only search (same for every build) scores{' '}
              {pct(builds.find((b) => b.metrics.eval)?.metrics.eval?.modes.keyword?.['section@5'])} section@5.
            </>
          ) : (
            <>
              No eval questions yet - put JSON lines <code>{'{"question", "path", "start", "end"}'}</code> in{' '}
              <code>{q?.path}</code> to enable retrieval scores.
            </>
          )}
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Build</th>
                <th>Model</th>
                <th className="num">Dims</th>
                <th className="num">Indexed</th>
                <th className="num">Index time</th>
                <th className="num">Size</th>
                <th className="num" title="default search mode (rare)">Default section@5</th>
                <th className="num">Semantic section@5</th>
                <th className="num">Hybrid section@5</th>
                <th className="num">Default file@5</th>
                <th className="num">Default MRR</th>
                <th className="num">Query ms</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {builds.map((b) => {
                const ev = b.metrics.eval?.modes
                const d = dflt(b)
                const complete = b.coverage.indexed === b.coverage.sources
                return (
                  <tr key={b.id}>
                    <td>
                      <strong>{b.name}</strong> {b.active ? <span className="badge done">active</span> : null}
                    </td>
                    <td className="mono">
                      {b.embed_model}
                      {b.context === 'path' && <div className="small muted">+ folder context</div>}
                    </td>
                    <td className="num">
                      {b.dims}
                      {b.dims !== b.model_dims && <span className="muted"> / {b.model_dims}</span>}
                    </td>
                    <td className={`num ${complete ? '' : 'warn'}`}>
                      {b.coverage.indexed}/{b.coverage.sources}
                    </td>
                    <td className={`num ${mark(b.metrics.index_seconds, bestTime)}`}>
                      {b.metrics.index_seconds != null ? `${b.metrics.index_seconds}s` : '—'}
                    </td>
                    <td className="num">{formatBytes(b.coverage.disk_bytes)}</td>
                    <td className={`num ${mark(d?.['section@5'], bestDefault)}`}>{pct(d?.['section@5'])}</td>
                    <td className={`num ${mark(ev?.semantic?.['section@5'], bestSemantic)}`}>{pct(ev?.semantic?.['section@5'])}</td>
                    <td className="num">{pct(ev?.hybrid?.['section@5'])}</td>
                    <td className="num">{pct(d?.['file@5'])}</td>
                    <td className="num">{d ? d['mrr@10'].toFixed(2) : '—'}</td>
                    <td className="num">{d ? d.ms_per_query : '—'}</td>
                    <td>
                      <div className="row" style={{ justifyContent: 'flex-end', flexWrap: 'nowrap' }}>
                        {!b.active && (
                          <button disabled={!complete} title={complete ? '' : 'index all sources first'} onClick={() => act(`/api/builds/${b.id}/activate`, 'Activate')}>
                            Activate
                          </button>
                        )}
                        <button disabled={!q?.count || !complete} onClick={() => act(`/api/builds/${b.id}/eval`, `Evaluation of ${b.name}`)}>
                          Evaluate
                        </button>
                        {!complete && <button onClick={() => act(`/api/builds/${b.id}/index`, `Indexing ${b.name}`)}>Index</button>}
                        {!b.active && (
                          <ConfirmButton
                            label="Delete"
                            confirm="Delete?"
                            onConfirm={async () => {
                              await del(`/api/builds/${b.id}`)
                              data.reload()
                            }}
                          />
                        )}
                      </div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </div>
      <div className="panel">
        <h2>New build</h2>
        <div className="small muted" style={{ marginBottom: 8 }}>
          Re-embeds every source with another model (or fewer dimensions) into a separate index. Sources and sections are
          shared; nothing is re-read from disk.
        </div>
        {models.data?.error && <div className="err small">{models.data.error}</div>}
        <div className="row">
          <select value={model} onChange={(e) => setModel(e.target.value)} aria-label="Embedding model">
            <option value="">Embedding model…</option>
            {models.data?.models.map((m) => (
              <option key={m.name} value={m.name}>
                {m.name} {m.parameters ? `(${m.parameters}${m.quantization ? `, ${m.quantization}` : ''})` : ''}
              </option>
            ))}
          </select>
          <select value={dims} onChange={(e) => setDims(e.target.value)} aria-label="Dimensions">
            <option value="0">full dimensions</option>
            <option value="1024">1024</option>
            <option value="512">512</option>
            <option value="256">256</option>
          </select>
          <select value={context} onChange={(e) => setContext(e.target.value)} aria-label="Embedding context">
            <option value="file">context: file name + headings</option>
            <option value="path">context: folder path + file + headings</option>
          </select>
          <button className="primary" disabled={!model || busy} onClick={create}>
            Create & index
          </button>
        </div>
        <div className="small muted" style={{ marginTop: 6 }}>
          Fewer dimensions = smaller, faster index (models trained with Matryoshka loss lose little). Only embedding-capable
          models on your Ollama server are listed; pull more with <code>ollama pull</code>.
        </div>
      </div>
    </>
  )
}
