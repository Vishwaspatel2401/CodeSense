# CodeSense dashboard (frontend)

React SPA for viewing CodeSense job runs, live SSE streams, and GitHub links. It talks to the **same FastAPI backend** as the webhook service; there is **no separate API** for the UI.

## Stack

| Piece | Role |
|--------|------|
| **Vite 6** | Dev server, production build (`dist/`) |
| **React 18** + **TypeScript** | UI |
| **React Router 7** | `/` (dashboard), `/job/:requestId` (detail) |
| **Tailwind CSS 3** | Styling (`tailwind.config.js`, `postcss.config.js`) |
| **lucide-react** | Icons |

## Project layout

```
frontend/
├── index.html              # Entry HTML (fonts in <head>)
├── vite.config.ts          # Dev server, proxy, path alias
├── tsconfig.json           # `@/*` → `src/*`
├── tailwind.config.js      # Content paths + theme tokens
├── postcss.config.js       # tailwind + autoprefixer
├── Dockerfile              # Multi-stage: npm build → nginx
├── nginx.conf              # SPA + reverse proxy to API (Docker only)
└── src/
    ├── main.tsx            # React root
    ├── App.tsx             # Routes
    ├── index.css           # Tailwind layers + base styles
    ├── components/         # Header, JobList, AgentView, …
    ├── pages/              # Dashboard, JobDetail
    ├── hooks/              # useJobEventStream (SSE), useJobs (polling)
    ├── services/api.ts     # fetch `/api/*`
    └── types/index.ts      # Shared TS types
```

## Path alias

- **Vite:** `@` → `frontend/src` (`vite.config.ts` → `resolve.alias`).
- **TypeScript:** `"@/*": ["src/*"]` in `tsconfig.json`.

Imports use `@/components/...`, `@/hooks/...`, etc.

## Development server (`npm run dev`)

Configured in **`vite.config.ts`**:

| Option | Value |
|--------|--------|
| **Port** | `5173` |
| **Proxy** | Forwards browser requests to the **local API** so the UI avoids CORS during dev |

Proxied paths (all to `http://127.0.0.1:8000`):

| Path | Purpose |
|------|---------|
| `/api` | REST: jobs, repos |
| `/events` | SSE: `/events/stream` |
| `/health` | Optional health check |

**Requirement:** FastAPI must be listening on **port 8000** (host or Docker with `8000:8000`). The UI is opened at **http://127.0.0.1:5173**; API calls go to the same origin (5173) and Vite proxies them to 8000.

**Scripts** (`package.json`):

- `npm run dev` — Vite dev (HMR).
- `npm run build` — TypeScript check via Vite build → `frontend/dist/`.
- `npm run preview` — Serve `dist/` locally (production-like; still no nginx).

## Production / Docker build

1. **`frontend/Dockerfile`**  
   - Stage 1: Node 20 Alpine — `npm install`, `npm run build`.  
   - Stage 2: nginx Alpine — copies `dist/` to `/usr/share/nginx/html`, **`nginx.conf`** as default server.

2. **`frontend/nginx.conf`**  
   - Serves the SPA; **`location /`** uses `try_files` for client-side routing.  
   - Proxies to the **Docker Compose service name** `codesense` on port **8000** (not `localhost`):

   | Location | Upstream |
   |----------|----------|
   | `/api/` | `http://codesense:8000/api/` |
   | `/events/` | `http://codesense:8000/events/` (SSE-friendly: buffering off) |
   | `/health` | `http://codesense:8000/health` |

   The browser only talks to **one origin** (e.g. `:8080`); nginx forwards API/SSE to the backend container.

3. **Compose** (`docker-compose.yml`): dashboard mapped to host **8080** → container **80**.

## Styling (Tailwind)

- **`tailwind.config.js`** — `content` globs for `index.html` and `src/**`.  
- **Extended theme:** `surface`, `surface-card`, `surface-border`, `accent` (see file).  
- **Fonts:** Inter + JetBrains Mono loaded from Google Fonts in `index.html`.

## Environment variables

The dashboard **does not** use a `.env` file for API URLs in the committed setup:

- **Dev:** relative URLs (`/api`, `/events`) + Vite proxy → backend.  
- **Docker + nginx:** same paths; nginx resolves `codesense:8000`.

To point a **standalone** built `dist/` at another host, you would need a different deployment (env-based base URL + nginx or API gateway)—not wired in this POC.

## Backend contract (for reference)

- `GET /api/jobs`, `GET /api/jobs/{request_id}`, `GET /api/jobs/{request_id}/events`  
- `GET /api/repos`, `GET /api/repos/{owner}/{repo}/prs`, …  
- `GET /events/stream?request_id=<optional>` — Server-Sent Events (JSON in `data` field)

See the main app (`app/main.py`, `app/api/jobs.py`) for exact behavior.
