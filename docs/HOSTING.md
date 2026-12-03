# Hosting FantasyHoops for friends

The website runs on Vercel. The API and its database stay on this Mac, reached through a Cloudflare Tunnel. A small
Vercel function (`api/proxy.js`) forwards `/api` calls to the tunnel and signs each one with a secret. The server
answers only signed requests, so the tunnel address is useless to anyone who finds it.

```
browser ──► Vercel (site + api/proxy.js) ──signed──► Cloudflare Tunnel ──► 127.0.0.1:8000 (fh.cli serve --public)
```

The site works only while this Mac is on and awake.

## 1. Run the server in public mode

```
cd backend && .venv/bin/python -m fh.cli serve --public
```

This creates `backend/data/proxy_secret` and `backend/data/admin_token` on first run. Both are readable only by you
and are ignored by git and Vercel.

In public mode the server:
- answers only requests carrying the proxy secret (everything else gets 404)
- rate-limits per visitor IP (sign-in: 5 tries per 15 minutes; imports and syncs: 12 per 10 minutes; everything else: 400 per minute)
- requires the site's own header on writes
- sends cookies only over HTTPS
- turns off the API docs

For local development, run `serve` without `--public`.

## 2. Cloudflare Tunnel (free)

You need a Cloudflare account and a domain on Cloudflare.

1. `brew install cloudflared`, then `cloudflared tunnel login`
2. `cloudflared tunnel create fantasyhoops`
3. `cloudflared tunnel route dns fantasyhoops fh-api.<your-domain>`
4. Create `~/.cloudflared/config.yml`:
   ```yaml
   tunnel: fantasyhoops
   credentials-file: /Users/<you>/.cloudflared/<tunnel-id>.json
   ingress:
     - hostname: fh-api.<your-domain>
       service: http://127.0.0.1:8000
     - service: http_status:404
   ```
5. `cloudflared tunnel run fantasyhoops`, or install it as a login service with `sudo cloudflared service install`.

If Cloudflare's Bot Fight Mode is on for the domain, it can block Vercel's servers. Turn it off, or add a WAF skip
rule for the API hostname.

## 3. Vercel

1. Import the repo, or run `vercel` from the project root. Framework: Vite. `vercel.json` sets the build, the proxy
   function, the SPA fallback and the security headers. `.vercelignore` uploads only the website files, never
   `backend/` or the database.
2. Settings → Environment Variables (Production). Turn on **Sensitive** for both:
   - `FH_API_ORIGIN` = `https://fh-api.<your-domain>`
   - `FH_PROXY_SECRET` = the contents of `backend/data/proxy_secret`
3. Settings → Deployment Protection: keep Vercel Authentication on for preview deployments, so only the production
   URL is public.
4. Account → Security: turn on two-factor authentication or a passkey. Do the same on Cloudflare and GitHub.

## 4. Claim your leagues

Leagues belong to the browser that imported them. Your two existing leagues have no owner yet, so they're hidden on
the public site. Open `https://<site>/admin` and sign in with the key in `backend/data/admin_token`. Signing in moves
every unowned league to that browser.

## Rotating secrets

- **Proxy secret:** delete `backend/data/proxy_secret`, restart `serve --public`, then paste the new value into Vercel
  and redeploy.
- **Admin key:** delete `backend/data/admin_token` and restart. Existing admin sessions end.

## Costs

Nothing a visitor does calls a paid service. ESPN and Sleeper are free. The news agent uses your Claude CLI on its
own schedule, and only an admin can trigger it by hand. Vercel Hobby and the Cloudflare Tunnel are free. If traffic
ever exceeded Vercel's free limits, Vercel pauses the project; it doesn't bill you.
