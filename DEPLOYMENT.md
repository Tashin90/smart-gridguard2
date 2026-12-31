# Deploying Smart GridGuard

Smart GridGuard has two parts that deploy separately:

| Part | Folder | What it is |
| --- | --- | --- |
| API | `backend/` | FastAPI service (REST + WebSocket telemetry), health check at `/healthz` |
| Dashboard | `frontend/` | React + Vite static site; talks to the API via the build-time variable `VITE_API_URL` |

> This is a synthetic-data decision-support demo. It is not approved for
> live-grid operation.

## Option A: Render (recommended, free tier)

The repository root contains a `render.yaml` Blueprint that creates both
services. You only need a free [Render](https://render.com) account; no
credit card is required for the free plan.

1. Push/merge this branch so `render.yaml` is on the branch you deploy
   (normally `main`).
2. In the Render Dashboard choose **New → Blueprint**.
3. Connect your GitHub account and select the
   `Tashin90/smart-gridguard2` repository.
4. Render reads `render.yaml` and shows two services:
   `smart-gridguard-api` (Python web service, free plan) and
   `smart-gridguard-web` (static site). Click **Apply**.
5. Render prompts for the variables marked `sync: false`:
   - `VITE_API_URL` (web): the API's public URL. If the service name was
     available it is `https://smart-gridguard-api.onrender.com`;
     otherwise copy the exact URL from the API service page after it is
     created. No trailing slash.
   - `CORS_ORIGINS` (api): the dashboard's public URL, e.g.
     `https://smart-gridguard-web.onrender.com`. No trailing slash.
   - `GRIDGUARD_API_KEY` (api): leave **blank** for the public demo. The
     dashboard does not send an `X-API-Key` header, so setting a key
     would block its POST actions (feedback / overload simulation).
6. Wait for both deploys to finish, then verify:
   - Open `https://<your-api>.onrender.com/healthz` — it should return
     JSON with `"status": "ok"`.
   - Open the dashboard URL — zone cards should load live data (not the
     labeled local demo feed).

### If you did not know the URLs during step 5

This is normal on the first deploy. Fix it afterwards:

1. Open the **api** service in Render, copy its URL, then open the
   **web** service → **Environment** → set `VITE_API_URL` to that URL →
   **Manual Deploy → Deploy latest commit** (the variable is baked in at
   build time, so a rebuild is required).
2. Open the **web** service, copy its URL, then open the **api**
   service → **Environment** → set `CORS_ORIGINS` to that URL → save
   (the API restarts automatically).

### Free-tier notes

- Free web services spin down after inactivity, so the first request
  after a quiet period can take ~30–60 seconds. The dashboard may show
  its demo fallback until the API wakes up; refresh once it is awake.
- The filesystem is ephemeral: the trained model artifact
  (`backend/data/gridguard_model.joblib`) is retrained on cold starts.
  That is expected and takes a few seconds.
- Run a single API instance: the rate limiter and feedback store are
  in-process.

### Environment variables reference

Backend (`backend/`, see also `backend/.env.example`):

| Variable | Required | Value |
| --- | --- | --- |
| `GRIDGUARD_ENV` | yes | `production` (disables `/docs` and `/redoc`) |
| `CORS_ORIGINS` | yes | Dashboard origin, comma-separated if several |
| `PORT` | provided by host | Render/Railway inject it; the start command uses `$PORT` |
| `GRIDGUARD_API_KEY` | no | Leave unset for the dashboard demo (see above) |
| `GRIDGUARD_RATE_LIMIT_PER_MINUTE` | no | Default `60` |
| `GRIDGUARD_MAX_WEBSOCKETS` | no | Default `100` |
| `LOG_LEVEL` | no | Default `INFO` |

Frontend (`frontend/`, see also `frontend/.env.example`):

| Variable | Required | Value |
| --- | --- | --- |
| `VITE_API_URL` | yes (for live data) | Public API origin, no trailing slash; WebSocket URL is derived from it. Unset = labeled local demo feed |

## Option B: Railway (backend) + Vercel (frontend)

- **Backend on Railway:** New Project → Deploy from GitHub repo → set
  **Root Directory** to `backend`. Railway detects Python; set the start
  command to `uvicorn app.main:app --host 0.0.0.0 --port $PORT` if it is
  not picked up automatically. Add `GRIDGUARD_ENV=production` and
  `CORS_ORIGINS=<your frontend origin>` in Variables, then generate a
  public domain under Settings → Networking. Health check path:
  `/healthz`.
- **Frontend on Vercel:** Import the repository, set **Root Directory**
  to `frontend` (the included `frontend/vercel.json` handles the build,
  SPA fallback, and security headers), add `VITE_API_URL=<your API URL>`
  as an environment variable, and deploy. Afterwards set the API's
  `CORS_ORIGINS` to the Vercel domain and restart/redeploy the API.

## Local full stack (no hosting account)

```bash
docker compose up --build
# Dashboard: http://localhost:8080   API: http://localhost:8000/api/health
```

## CI workflow

`.github/workflows/ci.yml` (backend ruff + pytest, frontend type-check +
build) must be added through the GitHub web UI if the automation app
lacks the `workflows` permission: repository → **Actions** tab → **New
workflow** → **set up a workflow yourself** → name it `ci.yml`, paste the
YAML from the pull-request description, and commit. After that, CI runs
on every push to `main` and every pull request.
