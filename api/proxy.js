// Vercel function: forwards the site's /api calls to the FantasyHoops server (on the owner's Mac, reached through
// a Cloudflare Tunnel). It adds the proxy secret, so the server answers only requests that came through this site,
// and the visitor's IP (from Vercel, which can't be spoofed by the browser) for rate limiting.
//
// Environment variables (Vercel → Project → Settings → Environment Variables, marked Sensitive):
//   FH_API_ORIGIN     e.g. https://fh-api.example.com (the tunnel's public hostname, no trailing slash)
//   FH_PROXY_SECRET   the contents of backend/data/proxy_secret

const MAX_BODY = 1_000_000
const PASS_REQUEST = ['accept', 'content-type', 'cookie', 'x-fh-client']
const DROP_RESPONSE = new Set(['connection', 'keep-alive', 'transfer-encoding', 'content-encoding', 'content-length', 'set-cookie', 'server'])

const json = (status, detail) =>
  new Response(JSON.stringify({ detail }), { status, headers: { 'content-type': 'application/json', 'cache-control': 'no-store' } })

function clientIp(request) {
  // Set by Vercel's edge; a browser can't override them.
  const real = request.headers.get('x-real-ip')
  const fwd = request.headers.get('x-forwarded-for')
  return (real || (fwd ? fwd.split(',')[0] : '') || 'unknown').trim().slice(0, 64)
}

export async function proxy(request, env = process.env, fetchImpl = fetch) {
  const origin = env.FH_API_ORIGIN
  const secret = env.FH_PROXY_SECRET
  if (!origin || !secret) return json(503, 'The site is not configured yet.')

  const url = new URL(request.url)
  // vercel.json rewrites /api/<path> to /api/proxy?__p=<path>
  const path = url.searchParams.get('__p') ?? url.pathname.replace(/^\/api\/?/, '')
  if (!/^[A-Za-z0-9/_.-]{1,300}$/.test(path) || path.includes('..')) return json(404, 'Not Found')
  url.searchParams.delete('__p')
  const target = `${origin.replace(/\/+$/, '')}/api/${path}${url.searchParams.size ? `?${url.searchParams}` : ''}`

  const headers = new Headers()
  for (const h of PASS_REQUEST) {
    const v = request.headers.get(h)
    if (v) headers.set(h, v)
  }
  headers.set('x-fh-proxy-secret', secret)
  headers.set('x-fh-client-ip', clientIp(request))

  let body
  if (!['GET', 'HEAD'].includes(request.method)) {
    const buf = await request.arrayBuffer()
    if (buf.byteLength > MAX_BODY) return json(413, 'Request too large.')
    body = buf
  }

  let upstream
  try {
    upstream = await fetchImpl(target, { method: request.method, headers, body, redirect: 'manual', signal: AbortSignal.timeout(55_000) })
  } catch {
    return json(502, 'The server is offline. Try again in a few minutes.')
  }

  const out = new Headers()
  upstream.headers.forEach((v, k) => { if (!DROP_RESPONSE.has(k)) out.set(k, v) })
  for (const c of upstream.headers.getSetCookie?.() ?? []) out.append('set-cookie', c)
  out.set('cache-control', 'private, no-store')
  return new Response(upstream.body, { status: upstream.status, headers: out })
}

export const GET = (request) => proxy(request)
export const POST = (request) => proxy(request)
export const PUT = (request) => proxy(request)
export const PATCH = (request) => proxy(request)
export const DELETE = (request) => proxy(request)
