import { useEffect, useState } from 'react'
import { api, type Browse } from '../api'

/** Browse directories on the service machine and pick one (or type a path). */
export default function FolderPicker({ onPick, onClose }: { onPick: (path: string) => void; onClose: () => void }) {
  const [path, setPath] = useState<string | null>(null)
  const [data, setData] = useState<Browse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [typed, setTyped] = useState('')
  const [hidden, setHidden] = useState(false)

  useEffect(() => {
    const qs = new URLSearchParams()
    if (path) qs.set('path', path)
    if (hidden) qs.set('hidden', '1')
    api<Browse>(`/api/fs?${qs}`)
      .then((d) => {
        setData(d)
        setTyped(d.path)
        setError(null)
      })
      .catch((e: Error) => setError(e.message))
  }, [path, hidden])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const parts = data ? data.path.split('/').filter(Boolean) : []

  return (
    <div className="backdrop" onClick={onClose}>
      <div className="modal" role="dialog" aria-label="Add a folder" onClick={(e) => e.stopPropagation()}>
        <header>
          <h2>Add a folder or file</h2>
          <form
            className="row"
            onSubmit={(e) => {
              e.preventDefault()
              setPath(typed)
            }}
          >
            <input type="text" className="grow mono" value={typed} onChange={(e) => setTyped(e.target.value)} aria-label="Path" />
            <button type="submit">Go</button>
          </form>
          {data && (
            <div className="crumbs" style={{ marginTop: 8 }}>
              <button onClick={() => setPath('/')}>/</button>
              {parts.map((p, i) => (
                <span key={i}>
                  <button onClick={() => setPath('/' + parts.slice(0, i + 1).join('/'))}>{p}</button>/
                </span>
              ))}
            </div>
          )}
        </header>
        <div className="body">
          {error && <div className="err">{error}</div>}
          {data?.parent && (
            <div className="dir" onClick={() => setPath(data.parent)}>
              ↑ <span className="muted">parent folder</span>
            </div>
          )}
          {data?.dirs.map((d) => (
            <div className="dir" key={d} onClick={() => setPath(`${data.path}/${d}`.replace('//', '/'))}>
              📁 {d}
            </div>
          ))}
          {data && data.dirs.length === 0 && <div className="muted small">No subfolders.</div>}
        </div>
        <footer>
          <label className="small muted row grow">
            <input type="checkbox" checked={hidden} onChange={(e) => setHidden(e.target.checked)} /> show hidden
          </label>
          <span className="small muted">{data ? `${data.files} files here` : ''}</span>
          <button onClick={onClose}>Cancel</button>
          <button
            className="primary"
            disabled={!typed || data?.is_root}
            onClick={() => onPick(typed)}
            title={data?.is_root ? 'already added' : ''}
          >
            {data?.is_root ? 'Already added' : 'Add this path'}
          </button>
        </footer>
      </div>
    </div>
  )
}
