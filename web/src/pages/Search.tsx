import { useEffect, useState } from 'react'
import { api, type FindResult, type Section } from '../api'
import { href, navigate } from '../router'

export default function Search({ params }: { params: URLSearchParams }) {
  const q = params.get('q') ?? ''
  const mode = params.get('mode') ?? 'rare'
  const [input, setInput] = useState(q)
  const [result, setResult] = useState<FindResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [ms, setMs] = useState<number | null>(null)
  const [open, setOpen] = useState<Record<number, Section | 'loading'>>({})

  useEffect(() => setInput(q), [q])

  useEffect(() => {
    if (!q) {
      setResult(null)
      return
    }
    let alive = true
    setLoading(true)
    const t0 = performance.now()
    api<FindResult>(`/api/find?${new URLSearchParams({ q, mode, k: '10' })}`)
      .then((r) => {
        if (!alive) return
        setResult(r)
        setError(null)
        setMs(Math.round(performance.now() - t0))
      })
      .catch((e: Error) => alive && setError(e.message))
      .finally(() => alive && setLoading(false))
    return () => {
      alive = false
    }
  }, [q, mode])

  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    if (input.trim()) navigate('search', null, { q: input.trim(), mode })
  }

  const toggle = async (sectionId: number) => {
    if (open[sectionId]) {
      const { [sectionId]: _, ...rest } = open
      setOpen(rest)
      return
    }
    setOpen((o) => ({ ...o, [sectionId]: 'loading' }))
    const s = await api<Section>(`/api/sections/${sectionId}`)
    setOpen((o) => ({ ...o, [sectionId]: s }))
  }

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Search</h1>
          <div className="muted">The same search an agent gets through MCP: meaning and keywords, fused.</div>
        </div>
      </div>
      <form className="searchbox" onSubmit={submit}>
        <input
          type="search"
          autoFocus
          placeholder="Describe what you're looking for…"
          value={input}
          onChange={(e) => setInput(e.target.value)}
        />
        <select
          value={mode}
          onChange={(e) => q && navigate('search', null, { q, mode: e.target.value })}
          aria-label="Search mode"
        >
          <option value="rare">meaning + rare words &amp; names</option>
          <option value="semantic">meaning only</option>
          <option value="hybrid">meaning + all words</option>
          <option value="keyword">keyword only</option>
        </select>
        <button className="primary" type="submit">
          Search
        </button>
      </form>

      {error && <div className="panel err">{error}</div>}
      {loading && <div className="muted">Searching…</div>}
      {result && !loading && (
        <div className="panel">
          <div className="muted small" style={{ marginBottom: 4 }}>
            {result.results.length} files{ms != null && ` · ${ms} ms`}
          </div>
          {result.confidence === 'none' && result.results.length > 0 && (
            <div className="warn" style={{ marginBottom: 6 }}>
              Nothing clearly relevant (best similarity {result.top_similarity?.toFixed(2)}) - the index
              probably doesn't cover this. Closest matches:
            </div>
          )}
          {result.confidence === 'low' && (
            <div className="warn" style={{ marginBottom: 6 }}>
              Only weak matches (best similarity {result.top_similarity?.toFixed(2)}).
            </div>
          )}
          {result.results.length === 0 && <div className="empty">No matches.</div>}
          {result.results.map((f, i) => (
            <div className="hit" key={f.source_id}>
              <div className="hit-head">
                <span className="muted">{i + 1}.</span>
                <a href={href('source', f.source_id)}>{f.name}</a>
                <span className="badge">{f.kind}</span>
                <span className="muted small path">{f.path}</span>
              </div>
              {f.sections.map((s) => {
                const o = open[s.section_id]
                return (
                  <div className="sec" key={s.section_id}>
                    <div className="meta">
                      <button className="link mono" onClick={() => toggle(s.section_id)}>
                        L{s.lines}
                      </button>
                      {s.heading && <span>{s.heading}</span>}
                      {s.channels.map((c) => (
                        <span key={c} className={`badge ${c}`}>
                          {c}
                        </span>
                      ))}
                      {s.similarity != null && <span title="cosine similarity">sim {s.similarity.toFixed(2)}</span>}
                    </div>
                    <p>{s.snippet}</p>
                    {o === 'loading' && <div className="muted small">loading…</div>}
                    {o && o !== 'loading' && <pre className="text">{o.text}</pre>}
                  </div>
                )
              })}
            </div>
          ))}
        </div>
      )}
      {!q && <div className="empty">Type a question, a topic, or a name.</div>}
    </>
  )
}
