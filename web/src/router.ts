import { useEffect, useState } from 'react'

export type Route = { page: string; id: number | null; params: URLSearchParams }

function parse(): Route {
  const raw = window.location.hash.replace(/^#\/?/, '')
  const [path, query = ''] = raw.split('?')
  const [page = 'search', id] = path.split('/')
  return { page: page || 'search', id: id ? Number(id) : null, params: new URLSearchParams(query) }
}

export function useRoute(): Route {
  const [route, setRoute] = useState(parse)
  useEffect(() => {
    const on = () => setRoute(parse())
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])
  return route
}

export function href(page: string, id?: number | null, params?: Record<string, string>): string {
  const q = params ? `?${new URLSearchParams(params)}` : ''
  return `#/${page}${id != null ? `/${id}` : ''}${q}`
}

export function navigate(page: string, id?: number | null, params?: Record<string, string>) {
  window.location.hash = href(page, id, params)
}
