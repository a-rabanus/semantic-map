import { useState } from 'react'
import { formatBytes, useFetch, useServerEvents, type Status } from './api'
import { href, useRoute } from './router'
import Builds from './pages/Builds'
import Eval from './pages/Eval'
import Jobs from './pages/Jobs'
import MapPage from './pages/Map'
import Search from './pages/Search'
import SourceDetail from './pages/SourceDetail'
import Sources from './pages/Sources'

const NAV = [
  { page: 'search', label: 'Search' },
  { page: 'map', label: 'Map' },
  { page: 'sources', label: 'Sources' },
  { page: 'builds', label: 'Builds' },
  { page: 'eval', label: 'Eval questions' },
  { page: 'jobs', label: 'Jobs' },
]

export default function App() {
  const route = useRoute()
  const status = useFetch<Status>('/api/status')
  const [running, setRunning] = useState<number | null>(null)

  useServerEvents((e) => {
    if (e.type === 'job') {
      setRunning(e.job.status === 'running' || e.job.status === 'queued' ? e.job.id : null)
    } else if (e.type === 'sources_changed') {
      status.reload()
    }
  })

  const s = status.data
  const active = route.page === 'source' ? 'sources' : route.page
  return (
    <div className="shell">
      <nav className="side">
        <div className="brand">
          <img src="/favicon.svg" alt="" />
          semantic-map
        </div>
        {s?.project && (
          <div className="project-name" title={s.project}>
            {s.project.split('/').filter(Boolean).pop()}
          </div>
        )}
        {NAV.map((n) => (
          <a key={n.page} className={`nav ${active === n.page ? 'active' : ''}`} href={href(n.page)}>
            {n.label}
            {n.page === 'jobs' && (running != null || (s?.jobs_running ?? 0) > 0) && (
              <span className="badge running">running</span>
            )}
          </a>
        ))}
        <div className="side-foot">
          {status.error && <span className="err">service unreachable</span>}
          {s && (
            <>
              <span>
                {s.sources.toLocaleString()} files · {formatBytes(s.bytes)}
              </span>
              <span>{s.sections.toLocaleString()} sections</span>
              <span title="active build: embedding model">
                {s.active_build ? `${s.active_build.embed_model} · ${s.active_build.dims}d` : 'no build yet'}
              </span>
              <span className={s.ollama.startsWith('unreachable') ? 'err' : ''}>ollama {s.ollama}</span>
            </>
          )}
        </div>
      </nav>
      <main className={`main ${route.page === 'map' || route.page === 'builds' ? 'wide' : ''}`}>
        {route.page === 'search' && <Search params={route.params} />}
        {route.page === 'sources' && <Sources />}
        {route.page === 'source' && route.id != null && <SourceDetail id={route.id} params={route.params} />}
        {route.page === 'jobs' && <Jobs />}
        {route.page === 'map' && <MapPage />}
        {route.page === 'builds' && <Builds />}
        {route.page === 'eval' && <Eval />}
      </main>
    </div>
  )
}
