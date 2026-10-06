export type Pt = { x: number; y: number; r?: number }

/** Replace each point by a ring of points at its radius + pad, so the hull is padded and rounded. */
export function padPoints(points: Pt[], pad: number, steps = 12): Pt[] {
  const out: Pt[] = []
  for (const p of points) {
    const r = (p.r ?? 0) + pad
    for (let i = 0; i < steps; i++) {
      const a = (2 * Math.PI * i) / steps
      out.push({ x: p.x + r * Math.cos(a), y: p.y + r * Math.sin(a) })
    }
  }
  return out
}

/** Andrew's monotone chain convex hull. */
export function convexHull(points: Pt[]): Pt[] {
  const pts = [...points].sort((a, b) => a.x - b.x || a.y - b.y)
  if (pts.length < 3) return pts
  const cross = (o: Pt, a: Pt, b: Pt) => (a.x - o.x) * (b.y - o.y) - (a.y - o.y) * (b.x - o.x)
  const lower: Pt[] = []
  for (const p of pts) {
    while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], p) <= 0) lower.pop()
    lower.push(p)
  }
  const upper: Pt[] = []
  for (let i = pts.length - 1; i >= 0; i--) {
    const p = pts[i]
    while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], p) <= 0) upper.pop()
    upper.push(p)
  }
  upper.pop()
  lower.pop()
  return lower.concat(upper)
}
