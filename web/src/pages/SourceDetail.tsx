import { useEffect, useState } from 'react'
import Related from '../components/Related'
import { api, formatBytes, formatTime, useFetch, type Section, type SourceDetail as Detail } from '../api'

export default function SourceDetail({ id, params }: { id: number; params: URLSearchParams }) {
  const src = useFetch<Detail>(`/api/sources/${id}`)
  const focus = params.get('section')
  const [open, setOpen] = useState<Record<number, Section>>({})

  const toggle = async (sid: number) => {
    if (open[sid]) {
      const { [sid]: _, ...rest } = open
      setOpen(rest)
      return
    }
    const s = await api<Section>(`/api/sections/${sid}`)
    setOpen((o) => ({ ...o, [sid]: s }))
  }

  useEffect(() => {
    if (focus && src.data) {
      void toggle(Number(focus))
      document.getElementById(`sec-${focus}`)?.scrollIntoView({ block: 'center' })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focus, src.data?.id])

  if (src.error) return <div className="panel err">{src.error}</div>
  const s = src.data
  if (!s) return <div className="muted">Loading…</div>

  return (
    <>
      <div className="page-head">
        <div style={{ minWidth: 0 }}>
          <h1 className="path">{s.path.split('/').pop()}</h1>
          <div className="muted mono path">{s.path}</div>
        </div>
      </div>
      <div className="stats">
        <div className="stat">
          <b>{s.kind}</b>
          <span>type</span>
        </div>
        <div className="stat">
          <b>{s.n_sections}</b>
          <span>sections</span>
        </div>
        <div className="stat">
          <b>{formatBytes(s.size)}</b>
          <span>size</span>
        </div>
        <div className="stat">
          <b>{formatTime(s.updated_at)}</b>
          <span>indexed</span>
        </div>
      </div>
      <div className="two-col">
      <Related sourceId={s.id} />
      <div className="panel">
        <h2>Sections</h2>
        {s.sections.map((sec) => (
          <div className="sec" key={sec.id} id={`sec-${sec.id}`} style={{ marginLeft: 0 }}>
            <div className="meta">
              <button className="link mono" onClick={() => toggle(sec.id)}>
                L{sec.start_line}-{sec.end_line}
              </button>
              {sec.heading && <span>{sec.heading}</span>}
              <span>· {sec.chars.toLocaleString()} chars</span>
            </div>
            {open[sec.id] ? <pre className="text">{open[sec.id].text}</pre> : <p className="muted small">{sec.preview}…</p>}
          </div>
        ))}
      </div>
      </div>
    </>
  )
}
