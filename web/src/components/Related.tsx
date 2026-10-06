import { useEffect, useState } from 'react'
import { api, del, post, useFetch, useServerEvents, type SourceRow } from '../api'
import { href } from '../router'

type Evidence = {
  section: number
  other_section: number
  section_similarity: number
  section_loc?: string
  section_heading?: string
  other_loc?: string
  other_heading?: string
  shared_terms?: string[]
}
type RelatedItem = { source_id: number; path?: string; name?: string; similarity: number; linked: boolean; cluster: number; evidence: Evidence; reason?: string; shared_topics?: string[] }
type ManualLink = { id: number; note: string; other: number; path: string | null; name: string | null }
type RelatedResult = { source_id: number; related: RelatedItem[]; manual: ManualLink[]; threshold: number | null; baseline?: Record<string, number>; topics?: { id: number; label: string; files: number }[] }

function LinkForm({ sourceId, onDone }: { sourceId: number; onDone: () => void }) {
  const [q, setQ] = useState('')
  const [options, setOptions] = useState<SourceRow[]>([])
  const [target, setTarget] = useState<SourceRow | null>(null)
  const [note, setNote] = useState('')
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (q.length < 2 || target) {
      setOptions([])
      return
    }
    const t = setTimeout(() => {
      api<{ items: SourceRow[] }>(`/api/sources?${new URLSearchParams({ q, limit: '8' })}`).then((r) =>
        setOptions(r.items.filter((s) => s.id !== sourceId)),
      )
    }, 200)
    return () => clearTimeout(t)
  }, [q, target, sourceId])

  const save = async () => {
    if (!target) return
    try {
      await post('/api/links', { a: sourceId, b: target.id, note })
      setQ('')
      setNote('')
      setTarget(null)
      setError(null)
      onDone()
    } catch (e) {
      setError((e as Error).message)
    }
  }

  return (
    <div style={{ marginTop: 10 }}>
      <div className="row">
        {target ? (
          <span className="badge path">
            {target.path.split('/').pop()}{' '}
            <button className="link" onClick={() => setTarget(null)} aria-label="clear">
              ✕
            </button>
          </span>
        ) : (
          <input type="search" className="grow" placeholder="Link to another file… (type part of its path)" value={q} onChange={(e) => setQ(e.target.value)} />
        )}
        <input type="text" className="grow" placeholder="Note (why they belong together)" value={note} onChange={(e) => setNote(e.target.value)} />
        <button className="primary" disabled={!target} onClick={save}>
          Link
        </button>
      </div>
      {options.length > 0 && (
        <div className="panel" style={{ padding: 6, marginTop: 4 }}>
          {options.map((o) => (
            <div key={o.id} className="dir" onClick={() => setTarget(o)}>
              <span>{o.path.split('/').pop()}</span>
              <span className="muted small path">{o.path}</span>
            </div>
          ))}
        </div>
      )}
      {error && <div className="err small">{error}</div>}
    </div>
  )
}

export default function Related({ sourceId }: { sourceId: number }) {
  const rel = useFetch<RelatedResult>(`/api/sources/${sourceId}/related?k=10`)
  useServerEvents((e) => {
    if (e.type === 'sources_changed' || e.type === 'links_changed') rel.reload()
  })
  const d = rel.data

  return (
    <div className="panel">
      <h2>Related files</h2>
      {rel.loading && !d && <div className="muted">Computing…</div>}
      {rel.error && <div className="err">{rel.error}</div>}
      {d && (
        <div className="small muted" style={{ marginBottom: 4 }}>
          Ranked by centred similarity of the whole file. "strong" = above this corpus's baseline (p97 of random pairs ={' '}
          {d.threshold ?? '—'}).
        </div>
      )}
      {d?.topics && d.topics.length > 0 && (
        <div className="row small" style={{ marginBottom: 6 }}>
          <span className="muted">This file is in {d.topics.length} topics:</span>
          {d.topics.map((t) => (
            <span key={t.id} className="badge" title={`${t.files} files`}>{t.label}</span>
          ))}
        </div>
      )}
      {d?.related.map((r) => (
        <div className="rel" key={r.source_id}>
          <div className="row">
            <a href={href('source', r.source_id)} className="path">
              <strong>{r.name}</strong>
            </a>
            <span className={`badge ${r.linked ? 'semantic' : ''}`}>{r.linked ? 'strong' : 'weak'}</span>
            <span className="simbar" title={`similarity ${r.similarity}`}>
              <i style={{ width: `${Math.max(0, Math.min(1, r.similarity)) * 100}%` }} />
            </span>
            <span className="mono small muted">{r.similarity.toFixed(2)}</span>
          </div>
          <div className="small" style={{ marginTop: 3 }}>
            {r.evidence.shared_terms && r.evidence.shared_terms.length > 0 && (
              <span>
                both cover <strong>{r.evidence.shared_terms.join(', ')}</strong> ·{' '}
              </span>
            )}
            closest:{' '}
            <a href={href('source', sourceId, { section: String(r.evidence.section) })}>
              {r.evidence.section_heading || r.evidence.section_loc}
            </a>{' '}
            ↔{' '}
            <a href={href('source', r.source_id, { section: String(r.evidence.other_section) })}>
              {r.evidence.other_heading || r.evidence.other_loc}
            </a>{' '}
            <span className="muted">(sim {r.evidence.section_similarity.toFixed(2)})</span>
          </div>
          {r.shared_topics && r.shared_topics.length > 0 && (
            <div className="row small" style={{ marginTop: 3 }}>
              <span className="muted">shared topics:</span>
              {r.shared_topics.map((t) => (
                <span key={t} className="badge">{t}</span>
              ))}
            </div>
          )}
        </div>
      ))}
      <h2 style={{ marginTop: 16 }}>Manual links</h2>
      {d?.manual.length === 0 && <div className="muted small">None yet.</div>}
      {d?.manual.map((m) => (
        <div className="rel row" key={m.id}>
          <a href={href('source', m.other)} className="grow path">
            {m.name}
          </a>
          <span className="muted small grow">{m.note}</span>
          <button
            className="danger"
            onClick={async () => {
              await del(`/api/links/${m.id}`)
              rel.reload()
            }}
          >
            Unlink
          </button>
        </div>
      ))}
      <LinkForm sourceId={sourceId} onDone={rel.reload} />
    </div>
  )
}
