import { useEffect, useState } from 'react'
import { del, formatBytes, formatTime, post, useFetch, useServerEvents, type Root, type SourceRow, type Status } from '../api'
import FolderPicker from '../components/FolderPicker'
import { href } from '../router'

const PAGE = 50

/** A button that asks for a second click instead of a browser confirm dialog. */
export function ConfirmButton({ label, confirm, onConfirm }: { label: string; confirm: string; onConfirm: () => void }) {
  const [armed, setArmed] = useState(false)
  useEffect(() => {
    if (!armed) return
    const t = setTimeout(() => setArmed(false), 3000)
    return () => clearTimeout(t)
  }, [armed])
  return (
    <button className="danger" onClick={() => (armed ? onConfirm() : setArmed(true))}>
      {armed ? confirm : label}
    </button>
  )
}

export default function Sources() {
  const [picking, setPicking] = useState(false)
  const [filter, setFilter] = useState('')
  const [sort, setSort] = useState('path')
  const [page, setPage] = useState(0)
  const [rootFilter, setRootFilter] = useState<number | null>(null)
  const [message, setMessage] = useState<string | null>(null)

  const roots = useFetch<Root[]>('/api/roots')
  const status = useFetch<Status>('/api/status')
  const project = status.data?.project ?? null
  const qs = new URLSearchParams({ limit: String(PAGE), offset: String(page * PAGE), sort, q: filter })
  if (rootFilter != null) qs.set('root', String(rootFilter))
  const sources = useFetch<{ total: number; items: SourceRow[] }>(`/api/sources?${qs}`)

  useServerEvents((e) => {
    if (e.type === 'sources_changed') {
      roots.reload()
      sources.reload()
      status.reload()
    }
  })

  useEffect(() => setPage(0), [filter, sort, rootFilter])

  const add = async (path: string) => {
    setPicking(false)
    try {
      const r = await post<{ job_id: number }>('/api/roots', { path })
      setMessage(`Added ${path} - indexing in the background (job ${r.job_id}).`)
      roots.reload()
    } catch (e) {
      setMessage(`Could not add ${path}: ${(e as Error).message}`)
    }
  }

  const rescan = async (r: Root, force: boolean) => {
    const j = await post<{ job_id: number }>(`/api/roots/${r.id}/rescan${force ? '?force=1' : ''}`)
    setMessage(`${force ? 'Re-indexing every file in' : 'Rescanning'} ${r.path} (job ${j.job_id}).`)
  }

  const total = sources.data?.total ?? 0
  const projectRoot = project ? roots.data?.find((r) => r.path === project) : undefined
  const st = status.data
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Sources</h1>
          <div className="muted">
            {project ? (
              <>
                Everything in <span className="mono">{project}</span> except ignored files (.gitignore, secrets, build
                output). Originals are never modified.
              </>
            ) : (
              'Folders and files in the map. Originals are never modified.'
            )}
          </div>
        </div>
        {project ? (
          projectRoot && (
            <div className="row">
              <button title="re-index every file, also unchanged ones (after an update of the extractors)" onClick={() => rescan(projectRoot, true)}>
                Full re-index
              </button>
              <button className="primary" onClick={() => rescan(projectRoot, false)}>
                Rescan project
              </button>
            </div>
          )
        ) : (
          <button className="primary" onClick={() => setPicking(true)}>
            Add folder or file…
          </button>
        )}
      </div>
      {st && (
        <div className="panel small muted row" style={{ flexWrap: 'wrap', gap: '4px 16px' }}>
          <span>
            Indexing:{' '}
            {st.role === 'indexer' ? (
              <strong>this service</strong>
            ) : (
              <span title="another process (e.g. an agent's MCP session) holds the project's indexer lock; this service takes over when it exits">
                <strong>another process</strong> (an agent session) - updates are polled
              </span>
            )}
          </span>
          {st.watch ? (
            <span>
              Watching {st.watch.watched_dirs.toLocaleString()} folders ({st.watch.backend})
              {st.watch.roots_polling.length > 0 && <span className="warn"> · {st.watch.roots_polling.length} root(s) polled every few minutes</span>}
              {st.watch.pending.length > 0 && ' · changes pending, rescan soon'}
            </span>
          ) : (
            st.role === 'indexer' && <span>File watcher off - use Rescan after changes</span>
          )}
        </div>
      )}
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
        <h2>Folders</h2>
        {roots.data?.length === 0 && <div className="empty">Nothing added yet. Add a folder to start.</div>}
        {roots.data && roots.data.length > 0 && (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Path</th>
                  <th className="num">Files</th>
                  <th className="num">Size</th>
                  <th>Last scan</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {roots.data.map((r) => (
                  <tr key={r.id}>
                    <td className="path">
                      <button className="link mono" onClick={() => setRootFilter(rootFilter === r.id ? null : r.id)}>
                        {r.path}
                      </button>
                      {rootFilter === r.id && <span className="badge" style={{ marginLeft: 6 }}>filtered</span>}
                    </td>
                    <td className="num">{r.sources.toLocaleString()}</td>
                    <td className="num">{formatBytes(r.bytes)}</td>
                    <td>{formatTime(r.last_scan_at)}</td>
                    <td>
                      <div className="row" style={{ justifyContent: 'flex-end' }}>
                        <button onClick={() => rescan(r, false)}>Rescan</button>
                        {!project && <ConfirmButton
                          label="Remove"
                          confirm="Remove from map?"
                          onConfirm={async () => {
                            const out = await del<{ deleted_sources: number }>(`/api/roots/${r.id}`)
                            setMessage(`Removed ${r.path} (${out.deleted_sources} files) from the map. Files on disk are untouched.`)
                            if (rootFilter === r.id) setRootFilter(null)
                            roots.reload()
                            sources.reload()
                          }}
                        />}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="panel">
        <div className="row" style={{ marginBottom: 8 }}>
          <h2 className="grow" style={{ margin: 0 }}>
            Files <span className="muted small">({total.toLocaleString()})</span>
          </h2>
          <input type="search" placeholder="Filter by path…" value={filter} onChange={(e) => setFilter(e.target.value)} />
          <select value={sort} onChange={(e) => setSort(e.target.value)} aria-label="Sort">
            <option value="path">path</option>
            <option value="updated">recently updated</option>
            <option value="size">size</option>
            <option value="sections">sections</option>
          </select>
        </div>
        {sources.error && <div className="err">{sources.error}</div>}
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>File</th>
                <th>Type</th>
                <th className="num">Sections</th>
                <th className="num">Size</th>
                <th>Updated</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {sources.data?.items.map((s) => (
                <tr key={s.id}>
                  <td className="path">
                    <a href={href('source', s.id)}>{s.path.split('/').pop()}</a>
                    <div className="muted small">{s.path}</div>
                  </td>
                  <td>
                    <span className="badge">{s.kind}</span>
                  </td>
                  <td className="num">{s.n_sections}</td>
                  <td className="num">{formatBytes(s.size)}</td>
                  <td>{formatTime(s.updated_at)}</td>
                  <td>
                    <ConfirmButton
                      label="Delete"
                      confirm="Delete?"
                      onConfirm={async () => {
                        await del(`/api/sources/${s.id}`)
                        sources.reload()
                      }}
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {total > PAGE && (
          <div className="row" style={{ justifyContent: 'flex-end', marginTop: 8 }}>
            <button disabled={page === 0} onClick={() => setPage(page - 1)}>
              Previous
            </button>
            <span className="muted small">
              {page * PAGE + 1}–{Math.min(total, (page + 1) * PAGE)} of {total.toLocaleString()}
            </span>
            <button disabled={(page + 1) * PAGE >= total} onClick={() => setPage(page + 1)}>
              Next
            </button>
          </div>
        )}
      </div>
      {picking && <FolderPicker onPick={add} onClose={() => setPicking(false)} />}
    </>
  )
}
