import { useState } from 'react'
import { api, del, formatTime, post, useFetch, type FindResult } from '../api'
import { href } from '../router'

type Grade = 0 | 1 | 2
type Candidate = { section_id: number; source_id: number; path: string; name: string; heading: string; lines: string; snippet: string }
type HumanQ = {
  id: string
  question: string
  note: string
  created_at: number
  grades: { path: string; heading: string; start: number; end: number; grade: number }[]
}

const LABELS: Record<Grade, string> = { 0: 'not', 1: 'partly', 2: 'answers' }

/** Flatten find results into ranked sections. */
function sections(r: FindResult): Candidate[] {
  return r.results.flatMap((f) =>
    f.sections.map((s) => ({ section_id: s.section_id, source_id: f.source_id, path: f.path, name: f.name, heading: s.heading, lines: s.lines, snippet: s.snippet })),
  )
}

export default function Eval() {
  const list = useFetch<{ path: string; items: HumanQ[] }>('/api/eval/human')
  const [question, setQuestion] = useState('')
  const [lookup, setLookup] = useState('')
  const [cands, setCands] = useState<Candidate[]>([])
  const [grades, setGrades] = useState<Record<number, Grade>>({})
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<string | null>(null)

  const merge = (more: Candidate[]) =>
    setCands((prev) => {
      const seen = new Set(prev.map((c) => c.section_id))
      return [...prev, ...more.filter((c) => !seen.has(c.section_id))]
    })

  const search = async (q: string, reset: boolean) => {
    if (!q.trim()) return
    setBusy(true)
    try {
      // Pool two different searches so the marking isn't biased toward one system.
      const [a, b] = await Promise.all([
        api<FindResult>(`/api/find?${new URLSearchParams({ q, mode: 'semantic', k: '6' })}`),
        api<FindResult>(`/api/find?${new URLSearchParams({ q, mode: 'keyword', k: '6' })}`),
      ])
      const pooled = [...sections(a).slice(0, 8), ...sections(b).slice(0, 8)]
      if (reset) {
        setCands([])
        setGrades({})
      }
      merge(pooled)
    } finally {
      setBusy(false)
    }
  }

  const save = async () => {
    try {
      await post('/api/eval/human', {
        question,
        note,
        marks: Object.entries(grades).map(([section_id, grade]) => ({ section_id: Number(section_id), grade })),
      })
      setMessage(`Saved: "${question}"`)
      setQuestion('')
      setLookup('')
      setNote('')
      setCands([])
      setGrades({})
      list.reload()
    } catch (e) {
      setMessage((e as Error).message)
    }
  }

  const answers = Object.values(grades).filter((g) => g === 2).length

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Your eval questions</h1>
          <div className="muted">
            Write a question you'd really ask about your files, then mark which sections answer it. These hand-written
            questions are the reference that keeps the generated eval set honest.
          </div>
        </div>
      </div>
      {message && (
        <div className="panel row">
          <span className="grow">{message}</span>
          <button className="link" onClick={() => setMessage(null)}>
            dismiss
          </button>
        </div>
      )}
      <div className="panel">
        <h2>1. Ask</h2>
        <form
          className="searchbox"
          onSubmit={(e) => {
            e.preventDefault()
            void search(question, true)
          }}
        >
          <input type="search" placeholder="A question about your notes, research or code…" value={question} onChange={(e) => setQuestion(e.target.value)} />
          <button className="primary" type="submit" disabled={!question.trim() || busy}>
            Show candidates
          </button>
        </form>
        <div className="small muted">
          Tip: write it the way you'd ask before knowing the exact words in the file. Results from meaning search and keyword
          search are pooled.
        </div>
      </div>

      {cands.length > 0 && (
        <div className="panel">
          <div className="row" style={{ marginBottom: 6 }}>
            <h2 className="grow" style={{ margin: 0 }}>
              2. Mark the sections
            </h2>
            <span className="small muted">
              {answers} answering · {Object.values(grades).filter((g) => g === 1).length} partly
            </span>
          </div>
          {cands.map((c) => (
            <div className="rel" key={c.section_id}>
              <div className="row">
                <div className="seg" role="radiogroup" aria-label={`Relevance of ${c.name}`}>
                  {([2, 1, 0] as Grade[]).map((g) => (
                    <button
                      key={g}
                      role="radio"
                      aria-checked={(grades[c.section_id] ?? 0) === g}
                      className={(grades[c.section_id] ?? 0) === g ? 'on' : ''}
                      onClick={() => setGrades((x) => ({ ...x, [c.section_id]: g }))}
                    >
                      {LABELS[g]}
                    </button>
                  ))}
                </div>
                <a href={href('source', c.source_id, { section: String(c.section_id) })} target="_blank" rel="noreferrer" className="path">
                  <strong>{c.name}</strong>
                </a>
                <span className="small muted">
                  L{c.lines} {c.heading}
                </span>
              </div>
              <p className="small" style={{ margin: '4px 0 0' }}>
                {c.snippet}
              </p>
            </div>
          ))}
          <form
            className="row"
            style={{ marginTop: 10 }}
            onSubmit={(e) => {
              e.preventDefault()
              void search(lookup, false)
            }}
          >
            <input
              type="search"
              className="grow"
              placeholder="Answer not listed? Search for it with other words (adds candidates)"
              value={lookup}
              onChange={(e) => setLookup(e.target.value)}
            />
            <button type="submit" disabled={!lookup.trim() || busy}>
              Find more
            </button>
          </form>
          <div className="row" style={{ marginTop: 10 }}>
            <input type="text" className="grow" placeholder="Note (optional)" value={note} onChange={(e) => setNote(e.target.value)} />
            <button className="primary" disabled={answers === 0} onClick={save} title={answers ? '' : 'mark at least one section as answering'}>
              Save question
            </button>
          </div>
        </div>
      )}

      <div className="panel">
        <h2>Saved ({list.data?.items.length ?? 0})</h2>
        <div className="small muted" style={{ marginBottom: 6 }}>
          Stored in <code>{list.data?.path}</code>. Aim for 30-50, mixing notes, research and code.
        </div>
        {list.data?.items.length === 0 && <div className="muted small">None yet.</div>}
        {list.data?.items
          .slice()
          .reverse()
          .map((q) => (
            <div className="rel row" key={q.id}>
              <div className="grow">
                <div>{q.question}</div>
                <div className="small muted">
                  {q.grades.filter((g) => g.grade === 2).map((g) => g.path.split('/').pop()).join(', ')} · {formatTime(q.created_at)}
                </div>
              </div>
              <button
                className="danger"
                onClick={async () => {
                  await del(`/api/eval/human/${q.id}`)
                  list.reload()
                }}
              >
                Delete
              </button>
            </div>
          ))}
      </div>
    </>
  )
}
