import Graph from 'graphology'
import FA2Layout from 'graphology-layout-forceatlas2/worker'
import forceAtlas2 from 'graphology-layout-forceatlas2'
import { useEffect, useMemo, useRef, useState } from 'react'
import Sigma from 'sigma'
import { api, useFetch, useServerEvents } from '../api'
import { href, navigate } from '../router'
import { convexHull, padPoints, type Pt } from '../hull'

type HNode = { id: number; name: string; path: string; kind: string; size: number; sections: number; topics: number }
type HEdge = { id: number; label: string; coherence: number; sections: number; order: number; members: number[]; weights: number[]; truncated: boolean }
type HData = {
  nodes: HNode[]
  hyperedges: HEdge[]
  dyads: { source: number; target: number; weight: number }[]
  manual: { source: number; target: number; note: string }[]
  threshold: number | null
}
type Topic = {
  id: number
  label: string
  coherence: number
  sections: number
  files: { source_id: number; path: string; sections: number }[]
  examples: { id: number; source_id: number; heading: string; start_line: number; end_line: number; preview: string }[]
}
type View = 'hulls' | 'bipartite' | 'pairwise'

const isDark = () => window.matchMedia('(prefers-color-scheme: dark)').matches
// Theme colours for canvas drawing (sigma/canvas can't read CSS variables).
const theme = () =>
  isDark()
    ? { node: '#7fb0e0', nodeFade: '#2a303a', topic: '#d95926', text: '#e3e7ee', halo: '#1a1f27', hull: [57, 135, 229], hot: [217, 89, 38], edge: '#3a4352', manual: '#e0a957' }
    : { node: '#2f5d8a', nodeFade: '#e2e6eb', topic: '#eb6834', text: '#1c2430', halo: '#ffffff', hull: [42, 120, 214], hot: [235, 104, 52], edge: '#d3d8df', manual: '#a8660b' }

// Rank topics by coherence with a capped size bonus: very large topics are usually generic hubs.
const score = (h: HEdge) => h.coherence * Math.log(1 + Math.min(h.order, 12)) * (h.order > 30 ? 0.5 : 1)

export default function MapPage() {
  const [scope, setScope] = useState('')
  const folders = useFetch<{ path: string; folder: string; files: number }[]>('/api/folders')
  const data = useFetch<HData>(`/api/hypergraph${scope ? `?${new URLSearchParams({ scope })}` : ''}`)
  const container = useRef<HTMLDivElement>(null)
  const overlay = useRef<HTMLCanvasElement>(null)
  const sigmaRef = useRef<Sigma | null>(null)
  const [view, setView] = useState<View>('hulls')
  const [shown, setShown] = useState(20)
  const [showDyads, setShowDyads] = useState(false)
  const [hoverNode, setHoverNode] = useState<string | null>(null)
  const [selNode, setSelNode] = useState<number | null>(null)
  const [selTopic, setSelTopic] = useState<number | null>(null)
  const [topic, setTopic] = useState<Topic | null>(null)
  const [query, setQuery] = useState('')
  const [arranging, setArranging] = useState(false)

  useServerEvents((e) => {
    if (e.type === 'sources_changed') {
      data.reload()
      folders.reload()
    }
  })

  useEffect(() => {
    setSelNode(null)
    setSelTopic(null)
  }, [scope])

  useEffect(() => {
    if (selTopic == null) return setTopic(null)
    api<Topic>(`/api/topics/${selTopic}`).then(setTopic).catch(() => setTopic(null))
  }, [selTopic])

  const d = data.data
  const ranked = useMemo(() => [...(d?.hyperedges ?? [])].sort((a, b) => score(b) - score(a)), [d])
  const topicsOf = useMemo(() => {
    const m = new Map<string, number[]>()
    d?.hyperedges.forEach((h) => h.members.forEach((s) => m.set(String(s), [...(m.get(String(s)) ?? []), h.id])))
    return m
  }, [d])

  // One graph for layout and display: files, a phantom node per hyperedge linked to its
  // members (XGI's barycenter spring layout), and pairwise semantic links ("dyads").
  const graph = useMemo(() => {
    const g = new Graph({ type: 'undirected', multi: false })
    if (!d) return g
    const t = theme()
    d.nodes.forEach((n, i) => {
      const a = (i * 2.399963) % (2 * Math.PI) // golden-angle spiral seed
      const r = 8 * Math.sqrt(i + 1)
      g.addNode(String(n.id), {
        label: n.name, path: n.path, kind: 'file', topics: n.topics,
        x: Math.cos(a) * r, y: Math.sin(a) * r, size: 3 + Math.sqrt(n.sections) * 0.9, color: t.node,
      })
    })
    d.hyperedges.forEach((h) => {
      const key = `h${h.id}`
      const members = h.members.filter((m) => g.hasNode(String(m)))
      if (members.length < 2) return
      const cx = members.reduce((s, m) => s + g.getNodeAttribute(String(m), 'x'), 0) / members.length
      const cy = members.reduce((s, m) => s + g.getNodeAttribute(String(m), 'y'), 0) / members.length
      g.addNode(key, { label: h.label, kind: 'topic', topic: h.id, x: cx, y: cy, size: 2 + Math.sqrt(h.order), color: t.topic })
      // Pull of a topic on its members: stronger for coherent topics, weaker for big hubs.
      const pull = (h.coherence * 6) / Math.sqrt(h.order)
      members.forEach((m, i) => g.addEdge(key, String(m), { kind: 'member', weight: pull * (1 + Math.log(h.weights[i])), size: 0.6 }))
    })
    d.dyads.forEach((e) => {
      const s = String(e.source)
      const tt = String(e.target)
      // Pairwise links shape the layout less than topics do (weight x0.3).
      if (g.hasNode(s) && g.hasNode(tt) && !g.hasEdge(s, tt)) g.addEdge(s, tt, { kind: 'dyad', weight: 0.3 * e.weight, sim: e.weight, size: 0.5 + 1.5 * e.weight })
    })
    d.manual.forEach((e) => {
      const s = String(e.source)
      const tt = String(e.target)
      if (!g.hasNode(s) || !g.hasNode(tt)) return
      if (g.hasEdge(s, tt)) g.mergeEdgeAttributes(g.edge(s, tt)!, { manual: true, note: e.note })
      else g.addEdge(s, tt, { kind: 'dyad', manual: true, note: e.note, weight: 1, size: 2 })
    })
    return g
  }, [d])

  // Sigma + layout. The container div is always rendered so sigma finds it on init.
  useEffect(() => {
    if (!container.current || graph.order === 0) return
    const t = theme()
    const sigma = new Sigma(graph, container.current, {
      labelColor: { color: t.text },
      labelSize: 12,
      labelRenderedSizeThreshold: 8,
      defaultEdgeColor: t.edge,
      zIndex: true,
    })
    sigma.on('enterNode', ({ node }) => setHoverNode(node))
    sigma.on('leaveNode', () => setHoverNode(null))
    sigma.on('clickNode', ({ node }) => {
      const a = graph.getNodeAttributes(node)
      if (a.kind === 'topic') {
        setSelTopic(a.topic as number)
        setSelNode(null)
      } else {
        setSelNode(Number(node))
      }
    })
    sigma.on('doubleClickNode', ({ node, event }) => {
      event.preventSigmaDefault()
      if (graph.getNodeAttribute(node, 'kind') === 'file') navigate('source', Number(node))
    })
    sigma.on('clickStage', () => {
      setSelNode(null)
      setSelTopic(null)
    })
    sigmaRef.current = sigma
    // Debug/measurement hook (used to tune the layout from the browser console).
    ;(window as unknown as { __semanticMap: unknown }).__semanticMap = { graph, sigma }
    const layout = new FA2Layout(graph, {
      settings: {
        ...forceAtlas2.inferSettings(graph),
        linLogMode: true, // separates clusters much better than the default model
        barnesHutOptimize: graph.order > 400,
        gravity: 0.3,
        scalingRatio: 6,
        slowDown: 3,
        edgeWeightInfluence: 1,
      },
      getEdgeWeight: 'weight',
    })
    layout.start()
    setArranging(true)
    const stop = setTimeout(() => {
      layout.stop()
      setArranging(false)
    }, Math.min(15000, 4000 + graph.order * 8))
    return () => {
      clearTimeout(stop)
      layout.kill()
      sigma.kill()
      sigmaRef.current = null
    }
  }, [graph])

  // Which hyperedges get hulls: the top-N by coherence x log(order), plus every topic of the
  // hovered/selected file, plus the selected topic.
  const visibleTopics = useMemo(() => {
    const ids = new Set(ranked.slice(0, shown).map((h) => h.id))
    const focus = hoverNode ?? (selNode != null ? String(selNode) : null)
    if (focus) (topicsOf.get(focus) ?? []).forEach((id) => ids.add(id))
    if (selTopic != null) ids.add(selTopic)
    return ids
  }, [ranked, shown, hoverNode, selNode, selTopic, topicsOf])

  // Reducers: what's visible and highlighted in each view.
  useEffect(() => {
    const sigma = sigmaRef.current
    if (!sigma || !d) return
    const t = theme()
    const q = query.trim().toLowerCase()
    const focus = hoverNode ?? (selNode != null ? String(selNode) : null)
    const focusTopics = focus ? new Set(topicsOf.get(focus) ?? []) : null
    const topicMembers = selTopic != null ? new Set(d.hyperedges.find((h) => h.id === selTopic)?.members.map(String)) : null
    const neighbours = focus && graph.hasNode(focus)
      ? new Set([
          ...graph.neighbors(focus).filter((n) => graph.getNodeAttribute(n, 'kind') === 'file'),
          ...[...(focusTopics ?? [])].flatMap((h) => d.hyperedges.find((x) => x.id === h)?.members.map(String) ?? []),
        ])
      : null
    sigma.setSetting('nodeReducer', (node, a) => {
      const res = { ...a }
      if (a.kind === 'topic') {
        if (view !== 'bipartite') return { ...res, hidden: true }
        res.label = a.label
        if (selTopic != null && a.topic !== selTopic) {
          res.color = t.nodeFade
          res.label = ''
        }
        return res
      }
      let dim = false
      if (topicMembers) dim = !topicMembers.has(node)
      else if (focus) dim = node !== focus && !neighbours?.has(node)
      if (q && !(a.label as string).toLowerCase().includes(q) && !(a.path as string).toLowerCase().includes(q)) dim = true
      if (dim) {
        res.color = t.nodeFade
        res.label = ''
        res.zIndex = 0
      } else {
        res.zIndex = 1
        if (q || node === focus || topicMembers) res.forceLabel = true
      }
      if (node === focus) res.highlighted = true
      return res
    })
    sigma.setSetting('edgeReducer', (edge, a) => {
      const res = { ...a }
      if (a.kind === 'member') {
        if (view !== 'bipartite') return { ...res, hidden: true }
        const tnode = graph.source(edge).startsWith('h') ? graph.source(edge) : graph.target(edge)
        const tid = graph.getNodeAttribute(tnode, 'topic')
        if (selTopic != null && tid !== selTopic) res.hidden = true
        else if (focusTopics && !focusTopics.has(tid)) res.hidden = true
        return res
      }
      // dyads (pairwise semantic links) and manual links
      if (a.manual) {
        res.color = t.manual
        return res
      }
      if (view === 'pairwise' || showDyads) {
        if (focus) {
          const [s, tt] = graph.extremities(edge)
          if (s !== focus && tt !== focus) res.hidden = true
          else res.color = t.node
        }
        return res
      }
      return { ...res, hidden: true }
    })
    sigma.refresh({ skipIndexation: true })
  }, [view, showDyads, hoverNode, selNode, selTopic, query, graph, d, topicsOf])

  // Hull overlay: padded convex hulls around each visible hyperedge's members, drawn under
  // the labels on a canvas that follows the camera (redrawn after every sigma render).
  useEffect(() => {
    const sigma = sigmaRef.current
    const canvas = overlay.current
    if (!sigma || !canvas || !d) return
    const byId = new Map(d.hyperedges.map((h) => [h.id, h]))
    const draw = () => {
      const { width, height } = sigma.getDimensions()
      const dpr = window.devicePixelRatio || 1
      if (canvas.width !== width * dpr) {
        canvas.width = width * dpr
        canvas.height = height * dpr
        canvas.style.width = `${width}px`
        canvas.style.height = `${height}px`
      }
      const ctx = canvas.getContext('2d')!
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
      ctx.clearRect(0, 0, width, height)
      if (view !== 'hulls') return
      const t = theme()
      const focus = hoverNode ?? (selNode != null ? String(selNode) : null)
      const focusTopics = new Set(focus ? topicsOf.get(focus) ?? [] : [])
      const maxCoh = Math.max(...d.hyperedges.map((h) => h.coherence), 0.01)
      const labels: { x: number; y: number; text: string; hot: boolean }[] = []
      // Larger hulls first so small ones stay visible on top.
      const order = [...visibleTopics].map((id) => byId.get(id)!).filter(Boolean).sort((a, b) => b.order - a.order)
      const diag = Math.hypot(width, height)
      for (const h of order) {
        const pts: Pt[] = []
        for (const m of h.members) {
          const dd = sigma.getNodeDisplayData(String(m))
          if (!dd) continue
          const p = sigma.framedGraphToViewport(dd)
          pts.push({ x: p.x, y: p.y, r: sigma.scaleSize(dd.size) + 6 })
        }
        if (pts.length < 2) continue
        const hot = h.id === selTopic || focusTopics.has(h.id)
        const dim = selTopic != null && h.id !== selTopic
        const [r, g, b] = hot ? t.hot : t.hull
        // Sequential encoding: one hue, opacity grows with coherence.
        const strength = 0.25 + 0.75 * (h.coherence / maxCoh)
        const cx = pts.reduce((s, p) => s + p.x, 0) / pts.length
        const cy = pts.reduce((s, p) => s + p.y, 0) / pts.length
        const spread = pts.reduce((s, p) => s + Math.hypot(p.x - cx, p.y - cy), 0) / pts.length
        const alpha = (a: number) => (dim ? a * 0.15 : a * strength)
        if (spread < 0.06 * diag || hot) {
          // Compact topic: padded convex hull around its members.
          const hull = convexHull(padPoints(pts, 10))
          ctx.beginPath()
          hull.forEach((p, i) => (i ? ctx.lineTo(p.x, p.y) : ctx.moveTo(p.x, p.y)))
          ctx.closePath()
          ctx.lineJoin = 'round'
          ctx.fillStyle = `rgba(${r},${g},${b},${alpha(hot ? 0.16 : 0.08)})`
          ctx.strokeStyle = `rgba(${r},${g},${b},${alpha(hot ? 0.9 : 0.5)})`
          ctx.lineWidth = hot ? 2 : 1.2
          ctx.fill()
          ctx.stroke()
          const top = Math.min(...hull.map((p) => p.y))
          if (!dim) labels.push({ x: (Math.min(...hull.map((p) => p.x)) + Math.max(...hull.map((p) => p.x))) / 2, y: top - 4, text: `${h.label} (${h.order})`, hot })
        } else {
          // Spread-out topic: hub-and-spoke from the members' barycenter (a hull would cover the map).
          ctx.strokeStyle = `rgba(${r},${g},${b},${alpha(0.35)})`
          ctx.lineWidth = 1
          ctx.setLineDash([3, 3])
          for (const p of pts) {
            ctx.beginPath()
            ctx.moveTo(cx, cy)
            ctx.lineTo(p.x, p.y)
            ctx.stroke()
          }
          ctx.setLineDash([])
          ctx.fillStyle = `rgba(${r},${g},${b},${alpha(0.9)})`
          ctx.beginPath()
          ctx.moveTo(cx, cy - 6)
          ctx.lineTo(cx + 6, cy)
          ctx.lineTo(cx, cy + 6)
          ctx.lineTo(cx - 6, cy)
          ctx.closePath()
          ctx.fill()
          if (!dim) labels.push({ x: cx, y: cy - 10, text: `${h.label} (${h.order})`, hot })
        }
      }
      ctx.font = '600 11.5px Inter, system-ui, sans-serif'
      ctx.textAlign = 'center'
      for (const l of labels.slice(-14)) {
        ctx.lineWidth = 3
        ctx.strokeStyle = t.halo
        ctx.strokeText(l.text, l.x, l.y)
        ctx.fillStyle = l.hot ? `rgb(${t.hot.join(',')})` : t.text
        ctx.fillText(l.text, l.x, l.y)
      }
    }
    sigma.on('afterRender', draw)
    draw()
    return () => {
      sigma.off('afterRender', draw)
    }
  }, [view, visibleTopics, hoverNode, selNode, selTopic, graph, d, topicsOf])

  const sel = selNode != null ? d?.nodes.find((n) => n.id === selNode) : null
  const selTopics = sel ? (topicsOf.get(String(sel.id)) ?? []).map((id) => d!.hyperedges.find((h) => h.id === id)!) : []

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Similarity map</h1>
          <div className="muted">
            Files (dots) and the <strong>topics</strong> they share (hulls). A topic is a hyperedge: a tight group of sections
            from several files - one file can sit in many. Click a file or topic for details; double-click a file to open it.
          </div>
        </div>
      </div>
      {data.error && <div className="panel err">{data.error}</div>}
      <div className="map-layout">
        <div className="panel map-panel">
          <div className="row map-controls">
            <div className="seg" role="tablist" aria-label="View">
              {(['hulls', 'bipartite', 'pairwise'] as View[]).map((v) => (
                <button key={v} role="tab" aria-selected={view === v} className={view === v ? 'on' : ''} onClick={() => setView(v)}>
                  {v === 'hulls' ? 'Topic hulls' : v === 'bipartite' ? 'Bipartite' : 'Pairwise'}
                </button>
              ))}
            </div>
            {view === 'hulls' && (
              <label className="row small muted">
                topics
                <input type="range" min={0} max={Math.max(1, ranked.length)} value={shown} onChange={(e) => setShown(Number(e.target.value))} aria-label="Topics shown" />
                <span className="mono">{Math.min(shown, ranked.length)}</span>
              </label>
            )}
            {view !== 'pairwise' && (
              <label className="row small muted">
                <input type="checkbox" checked={showDyads} onChange={(e) => setShowDyads(e.target.checked)} /> pairwise links
              </label>
            )}
            <select value={scope} onChange={(e) => setScope(e.target.value)} aria-label="Folder">
              <option value="">all folders</option>
              {folders.data?.map((f) => (
                <option key={f.path} value={f.path}>
                  {f.folder}/ ({f.files})
                </option>
              ))}
            </select>
            <input type="search" placeholder="Highlight files…" value={query} onChange={(e) => setQuery(e.target.value)} />
          </div>
          <div className="small muted" style={{ margin: '0 0 6px 2px' }}>
            {d ? `${d.nodes.length} files · ${d.hyperedges.length} topics · ${d.dyads.length} pairwise links` : 'loading…'}
            {arranging && ' · arranging…'}
          </div>
          <div className="map-stage">
            <div ref={container} className="map-canvas" style={{ visibility: d && d.nodes.length ? 'visible' : 'hidden' }} />
            <canvas ref={overlay} className="map-overlay" />
          </div>
          {d && d.nodes.length === 0 && <div className="empty">No files indexed yet - add a folder on the Sources page.</div>}
          <div className="small muted map-legend">
            <span><i className="dot" /> file (size = sections)</span>
            {view === 'hulls' && <span><i className="hull-swatch" /> compact topic (stronger = more coherent)</span>}
            {view === 'hulls' && <span><i className="spoke-swatch" /> spread-out topic: spokes from its centre</span>}
            {view === 'bipartite' && <span><i className="dot topic" /> topic node, linked to its files</span>}
            <span><span className="legend-line" /> manual link</span>
          </div>
        </div>
        <aside className="map-side">
          {topic && (
            <div className="panel">
              <div className="small muted">Topic · {topic.files.length} files · {topic.sections} sections · coherence {topic.coherence}</div>
              <h2>{topic.label}</h2>
              <div className="topic-files">
                {topic.files.slice(0, 12).map((f) => (
                  <div key={f.source_id} className="row small">
                    <a className="grow path" href={href('source', f.source_id)}>{f.path.split('/').pop()}</a>
                    <span className="muted">{f.sections} §</span>
                  </div>
                ))}
                {topic.files.length > 12 && <div className="small muted">+ {topic.files.length - 12} more</div>}
              </div>
              <div className="small muted" style={{ marginTop: 8 }}>Most central sections:</div>
              {topic.examples.slice(0, 4).map((s) => (
                <div key={s.id} className="sec small" style={{ marginLeft: 0 }}>
                  <a href={href('source', s.source_id, { section: String(s.id) })}>{s.heading || `L${s.start_line}-${s.end_line}`}</a>
                  <p className="muted">{s.preview}…</p>
                </div>
              ))}
            </div>
          )}
          {sel && (
            <div className="panel">
              <h2 className="path">{sel.name}</h2>
              <div className="small muted path mono">{sel.path}</div>
              <div className="small" style={{ marginTop: 8 }}>In {selTopics.length} topics:</div>
              {selTopics.map((h) => (
                <button key={h.id} className="legend-item" onClick={() => setSelTopic(h.id)}>
                  <span className="grow">{h.label}</span>
                  <span className="muted">{h.order}</span>
                </button>
              ))}
              <div style={{ marginTop: 8 }}>
                <a href={href('source', sel.id)}>Open file details & related →</a>
              </div>
            </div>
          )}
          <div className="panel">
            <h2>Topics</h2>
            <div className="small muted" style={{ marginBottom: 6 }}>
              Ranked by coherence × size. Named by distinctive words in their sections. Click to isolate.
            </div>
            <div className="topic-list">
              {ranked.map((h, i) => (
                <button key={h.id} className={`legend-item ${selTopic === h.id ? 'on' : ''}`} onClick={() => setSelTopic(selTopic === h.id ? null : h.id)}>
                  <span className={`rank ${i < shown ? 'in' : ''}`}>{i + 1}</span>
                  <span className="grow">{h.label}</span>
                  <span className="muted" title="files in this topic">{h.order}</span>
                </button>
              ))}
            </div>
          </div>
        </aside>
      </div>
    </>
  )
}
