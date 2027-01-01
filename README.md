# Smart GridGuard

![Live demo](https://img.shields.io/badge/live%20demo-Render-55d6aa)
![Backend](https://img.shields.io/badge/backend-FastAPI-009688)
![Frontend](https://img.shields.io/badge/frontend-React%20%2B%20TypeScript-38bdf8)
![ML](https://img.shields.io/badge/ML-scikit--learn-e9b760)
![Data](https://img.shields.io/badge/data-synthetic%20demo-e08a4c)

Smart GridGuard is a runnable industrial grid-operations dashboard MVP. It combines simulated multi-zone telemetry, a synthetic-data overload-risk model, explainable risk drivers, and operator-reviewed action scenarios. It is a **decision-support demo**, not a dispatch system: do not connect it to or operate a real grid.

No grid, Honeywell, or other operational data integration is included. The backend generates deterministic seed telemetry and synthetic training/history data. The frontend continues with a clearly labeled local demo feed if the API is unavailable.

## Live demo

- **Dashboard:** <https://smart-gridguard-web.onrender.com/>
- **API:** <https://smart-gridguard-api.onrender.com>
- **Health check:** <https://smart-gridguard-api.onrender.com/healthz>

Hosted free on Render, so the API may take about a minute to wake up on the
first request after inactivity; the dashboard then switches from its labeled
demo feed to live telemetry.

![Animated demo video: telemetry alert, Digital Twin map, AI Copilot Bangla Q&A, Bangladesh predictor and self-healing reroute](docs/demo.svg)

*▶ Animated demo (plays automatically): simulated telemetry streams in, the ML
model raises East Industrial's overload risk to critical, the Digital Twin
shows the whole grid, the AI Copilot explains the cause in Bangla, the
Bangladesh predictor flags load-shedding risk, and the self-healing demo
reroutes load — the operator always reviews, nothing auto-executes.*

## How it works

1. **Simulated telemetry** — the backend simulates four zones (North Hub,
   East Industrial, South Feeder, West Storage) with load, voltage, frequency,
   transformer temperature, and power factor, broadcast over a WebSocket
   (`/ws/telemetry`) about every 2 seconds.
2. **ML overload-risk prediction** — a scikit-learn logistic-regression model
   trained on 6,000 synthetic samples returns an overload probability, a risk
   level (low → critical), and explainable driver contributions per zone.
3. **Live dashboard** — the React dashboard shows zone cards, load trends,
   anomaly markers, asset health, and the selected zone's risk drivers.
4. **Operator scenarios** — for the selected zone the API projects three
   outcomes (do nothing, recommended action, alternative action) with
   stabilization time, avoided overload (MW), and projected peak load.
5. **Operator feedback** — the operator accepts or rejects the recommendation;
   the decision is recorded via `POST /api/feedback`. Recommendations are
   decision support only and never execute grid actions.

## Features

### Core operations dashboard

- Dark, responsive React + TypeScript dashboard with four zones (North Hub,
  East Industrial, South Feeder, West Storage), live measurements, load
  trends, anomaly markers, and asset health.
- FastAPI REST API and a telemetry WebSocket (`/ws/telemetry`, about every
  2 seconds), with a clearly labeled local demo feed if the API is asleep.
- Startup-trained scikit-learn logistic-regression overload-risk model
  (6,000 synthetic samples, 80/20 holdout, local `joblib` persistence),
  risk probability/level, explainable driver contributions, and three
  projected operator scenarios (do nothing / recommended / alternative).
- Synthetic history/anomaly endpoints, overload injection, and
  accept/reject feedback controls. Recommendations never execute grid
  actions.

### 1. AI Copilot — ask the grid in Bangla or English

![AI Copilot panel: operator asks in Banglish why East zone risk is high and the copilot explains the cause and suggests redispatch](docs/features/ai-copilot.svg)

- **What it does:** a chat panel inside the dashboard. Ask
  *"East zone e risk keno beshi?"*, *"Ajke Dhaka te load shedding hobe ki?"*
  or *"What should the operator do now?"* and get an answer grounded in the
  current telemetry, risk drivers, and recommendations.
- **How it works:** `POST /api/copilot` runs a deterministic explanation
  engine over live zone data (risk explanation, recommendation, summary,
  load-shedding, and carbon intents). It detects Bangla (Romanized) vs
  English and replies in the same style. No external LLM API key is
  required; the endpoint contract is LLM-pluggable for a future provider.
- **Try it:** open the live dashboard, scroll to **AI Copilot**, tap a
  suggested question or type your own.

### 2. Digital Twin Map — the whole grid at a glance

![Digital Twin map: four zones as risk-coloured nodes with transmission links and solar infeed](docs/features/digital-twin.svg)

- **What it does:** a live SVG map of the four zones and five transmission
  links. Node colour shows risk (green → amber → orange → red), labels show
  load % and solar infeed, and clicking a zone opens its details.
- **How it works:** `GET /api/digital-twin` returns zone coordinates,
  capacity/current MW, daylight-curve solar MW, overload probability, and
  per-link flow/utilization. No external map tiles or API keys.
- **Try it:** click **East Industrial** on the map and watch its risk and
  link flows update with the telemetry feed.

### 3. Bangladesh Load-Shedding Predictor

![Bangladesh predictor: load-shedding risk bars for Dhaka, Chattogram, Khulna, Rajshahi and Sylhet with temperature and peak-risk hour](docs/features/bd-predictor.svg)

- **What it does:** estimates load-shedding risk for **Dhaka, Chattogram,
  Khulna, Rajshahi, and Sylhet** — current risk %, demand vs supply, the
  peak-risk hour (BDT), and 12 hourly risk windows per city.
- **How it works:** `GET /api/bd/load-shedding` fetches real weather
  (temperature/humidity) from the free **Open-Meteo** API (no key, cached
  ~10 minutes) and combines it with a temperature/humidity/evening-peak
  demand model. If the weather API is unreachable it falls back to a
  clearly labeled seasonal estimate. City supply figures are synthetic
  assumptions, not official grid data.
- **Try it:** check the evening peak window before a hot day — risk rises
  with temperature and humidity.

### 4. What-If Simulator — test scenarios instantly

![What-If simulator: sliders for temperature, plant outage, load growth and solar change with now vs scenario risk](docs/features/what-if.svg)

- **What it does:** drag sliders for temperature delta (−10…+15 °C), plant
  outage (0–500 MW), load growth (−20…+50%), and solar change
  (−100…+200%) and see the selected zone's before/after load and overload
  risk, a verdict, a recommendation, and a 12-hour projected load chart.
- **How it works:** `POST /api/what-if` reapplies the risk model to the
  adjusted zone state; the UI debounces slider input for instant feedback.
- **Try it:** set **+5 °C** and a **100 MW outage** on East Industrial to
  see the scenario turn critical.

### 5. Self-Healing Grid Demo — fault, isolate, reroute

![Self-healing grid: detect, isolate, reroute, stabilize and restore steps with restored and unserved load bars](docs/features/self-healing.svg)

- **What it does:** inject a fault into a zone and watch the recovery
  sequence — **detect → isolate → reroute → stabilize → restore** — animated
  on the Digital Twin map, with restored % and unserved MW.
- **How it works:** `POST /api/self-healing/simulate` redistributes the
  faulted zone's load to neighbours weighted by their headroom and returns
  the step timeline plus before/after loads. It is a non-mutating
  simulation: no real switching is performed.
- **Try it:** select a zone on the twin map and press **Simulate fault**.

### 6. Carbon Tracker — live emissions estimate

![Carbon tracker: total tCO2 per hour and generation mix bars by source](docs/features/carbon-tracker.svg)

- **What it does:** shows estimated CO₂ emissions (tCO₂/hour), carbon
  intensity (kg/kWh), renewable share, solar MW now, the per-source
  generation mix, and the savings potential of doubling solar
  (including a trees-per-year equivalent).
- **How it works:** `GET /api/carbon` applies published lifecycle-style
  emission factors (gas 0.49, coal 0.95, oil 0.75, import 0.60, solar
  0.045, hydro 0.024, wind 0.011 kg CO₂e/kWh) to a synthetic generation
  mix. Clearly labeled as an estimate, not measured emissions.
- **Try it:** open the dashboard in daytime vs night to see solar change
  the mix and renewable share.

## Architecture

```mermaid
flowchart LR
    Browser["React + TypeScript dashboard<br/>(Vite, Recharts)"] -->|"REST /api/*"| API["FastAPI service"]
    Browser -->|"WebSocket /ws/telemetry"| API
    API --> Model["scikit-learn logistic regression<br/>(synthetic training data)"]
    API --> Sim["In-memory zone simulator<br/>+ bounded feedback log"]
    Model -.-> Artifact[("joblib artifact<br/>backend/data/")]
```

The dashboard falls back to a clearly labeled local demo feed when no API is
configured or reachable, so the UI can be evaluated on static hosting alone.

![Architecture diagram: simulated telemetry flows through the FastAPI backend and ML risk model to the React dashboard, with Open-Meteo weather for the BD predictor, the Copilot engine, and operator review](docs/architecture.svg)

## Tech stack

| Layer | Technology |
| --- | --- |
| Frontend | React + TypeScript + Vite, Recharts, Lucide icons |
| Backend | FastAPI (Python 3.12), WebSocket telemetry |
| ML | scikit-learn logistic regression, joblib artifact |
| Weather | Open-Meteo free API (no key) with seasonal fallback |
| Deployment | Render Blueprint (`render.yaml`), Docker Compose locally |
| Quality | Ruff lint, pytest backend tests, TypeScript type-check |

## Prerequisites

- Python 3.10+ (Python 3.12 recommended)
- Node.js 20+ and npm
- Docker (optional, for the backend container)

## Run locally

### 1. Start the API

```bash
cd backend
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt  # runtime + test/lint tools
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

The API trains its synthetic model on first startup and saves it to `backend/data/gridguard_model.joblib` (ignored by Git). Open <http://localhost:8000/docs> for interactive API documentation.

### 2. Start the dashboard

In another terminal:

```bash
cd frontend
npm install
npm run dev
```

Open <http://localhost:5173>. By default, the browser connects to `http://localhost:8000` and `ws://localhost:8000/ws/telemetry`. Set `VITE_API_URL` before starting/building the frontend to use another API origin, for example:

```bash
VITE_API_URL=https://api.example.test npm run build
```

The WebSocket URL is derived from this value. Configure the backend `CORS_ORIGINS` environment variable as a comma-separated list of allowed frontend origins when hosting outside localhost.

## API overview

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/health` | Health and evaluation metrics |
| `GET` | `/api/telemetry` | Current simulated zone readings |
| `WS` | `/ws/telemetry` | Broadcast simulated telemetry about every 2 seconds |
| `GET` | `/api/prediction/{zone_id}` | Overload probability, risk level, normalized explanations |
| `GET` | `/api/recommendation/{zone_id}` | Operator action and three outcome scenarios |
| `POST` | `/api/feedback` | Record an accepted/rejected recommendation |
| `GET` | `/api/feedback` | Read feedback recorded since API startup |
| `GET` | `/api/history/{zone_id}?hours=12` | Synthetic historical series and anomaly flags |
| `GET` | `/api/anomalies/{zone_id}` | Synthetic anomaly list |
| `POST` | `/api/simulate/overload` | Inject a synthetic overload into a zone |
| `GET` | `/api/model` | Model name, features, training description, metrics |
| `POST` | `/api/copilot` | Bangla/English operator Q&A over live telemetry |
| `GET` | `/api/digital-twin` | Zone map data: coordinates, MW, solar, link flows |
| `GET` | `/api/bd/load-shedding` | BD city load-shedding risk from live weather |
| `POST` | `/api/what-if` | Scenario simulation (temperature/outage/growth/solar) |
| `POST` | `/api/self-healing/simulate` | Fault isolation and reroute simulation |
| `GET` | `/api/carbon` | CO₂ estimate, generation mix, renewable share |

Valid zone IDs: `north`, `east`, `south`, `west`.

### Example requests

```bash
curl http://localhost:8000/api/prediction/east
curl http://localhost:8000/api/recommendation/east
curl -X POST http://localhost:8000/api/simulate/overload \
  -H 'Content-Type: application/json' -d '{"zone_id":"east"}'
curl -X POST http://localhost:8000/api/feedback \
  -H 'Content-Type: application/json' \
  -d '{"zone_id":"east","recommendation":"Review reserve dispatch","decision":"accepted"}'
```

## Tests and production build

Backend lint and tests:

```bash
cd backend
ruff check app tests
python -m pytest -q
```

Frontend type-check:

```bash
cd frontend
npm run typecheck
```

Run these checks before pushing; a GitHub Actions workflow can run the same
backend lint/tests and frontend type-check/build on every push and pull request.

Frontend type-check and production bundle:

```bash
cd frontend
npm run build
```

## Configuration

Backend environment variables (see `backend/.env.example`):

| Variable | Default | Purpose |
| --- | --- | --- |
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Comma-separated allowed frontend origins |
| `GRIDGUARD_ENV` | `development` | `production` disables `/docs` and `/redoc` |
| `GRIDGUARD_API_KEY` | unset | When set, `POST` endpoints require the `X-API-Key` header |
| `GRIDGUARD_RATE_LIMIT_PER_MINUTE` | `60` | Per-IP limit on mutating endpoints |
| `GRIDGUARD_MAX_WEBSOCKETS` | `100` | Simultaneous telemetry WebSocket cap |
| `GRIDGUARD_MODEL_PATH` | `backend/data/gridguard_model.joblib` | Persisted model artifact location |
| `LOG_LEVEL` | `INFO` | Application log level |

Frontend: `VITE_API_URL` (build-time, see `frontend/.env.example`) sets the API origin.

## Security notes

- Responses carry `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`,
  `Permissions-Policy`, a per-request `X-Request-ID`, and `Cache-Control: no-store`
  on API routes; requests are logged with method, path, status, and duration.
- Mutating endpoints are rate-limited and can require an API key
  (`GRIDGUARD_API_KEY`). The bundled dashboard does not send a key, so enable it
  only behind a client/proxy that injects `X-API-Key`, or for API-only use.
- Credentialed CORS is automatically disabled if `CORS_ORIGINS` contains `*`.
- The rate limiter and feedback store are in-process: run a single API replica,
  or move them to a gateway/Redis/database before scaling out.

## Run the full stack with Docker Compose

```bash
docker compose up --build
```

Dashboard: <http://localhost:8080> · API: <http://localhost:8000/api/health>.
The API container runs as a non-root user with a `/healthz` healthcheck, and the
model artifact persists in the `gridguard-model` volume.

## Backend container

From the repository root:

```bash
docker build -t smart-gridguard-api ./backend
docker run --rm -p 8000:8000 \
  -e CORS_ORIGINS=http://localhost:5173 \
  smart-gridguard-api
```

For persistent model reuse across container restarts, mount a volume at `/app/data`:

```bash
docker run --rm -p 8000:8000 -v gridguard-model:/app/data \
  -e CORS_ORIGINS=http://localhost:5173 smart-gridguard-api
```

For a frontend deployment, run `npm run build` in `frontend/` and serve the generated `frontend/dist/` directory with any static web server. Set `VITE_API_URL` at build time to the publicly reachable API URL and set the API's `CORS_ORIGINS` to the frontend origin. The API binds to port 8000 in its container.

### Deploy the frontend to Vercel

Import this repository into Vercel and set the project **Root Directory** to `frontend`. The included `frontend/vercel.json` configures the Vite build, static output, SPA route fallback, and baseline browser security headers. Vercel builds with `npm run build` and serves `dist/`.

Without `VITE_API_URL`, the production site deliberately runs in labeled synthetic demo mode. To connect it to a separately hosted API, add `VITE_API_URL` as a Vercel project environment variable (for example, `https://api.example.com`) and redeploy; configure that API's `CORS_ORIGINS` for the deployed Vercel domain. A public frontend deployment does not host the FastAPI backend, and this demo is not approved for live-grid operation.

### Deploy the full stack (Render Blueprint)

The root `render.yaml` Blueprint deploys the FastAPI backend (free Python web service, `/healthz` health check) and the dashboard (static site) together. See [DEPLOYMENT.md](DEPLOYMENT.md) for step-by-step Render instructions, the Railway + Vercel alternative, and the environment variables each part needs.

## Model, explainability, and limitations

The API creates 6,000 synthetic labeled samples per model training, evaluates on a stratified 20% holdout, and reports accuracy and ROC AUC from that split. If `backend/data/gridguard_model.joblib` exists, the API loads that persisted model and its metrics instead of retraining. These metrics describe only the generated dataset and **are not evidence of field performance**.

The explanation bars are deterministic normalized engineering-feature pressure scores, not SHAP values or causal attribution. Historical traces/anomalies and recommendations are also simulated. Validate all outputs and operating procedures with qualified personnel before any real-world use. Authentication is limited to the optional shared API key above; there is no user account system, durable feedback store, real-time grid integration, or safety interlocks.

Feature-suite limitations: the AI Copilot is a deterministic rule-based
explanation engine (not an LLM); Digital Twin coordinates, link flows, the
generation mix, and Bangladesh city supply figures are synthetic; only the
Open-Meteo weather feed is real, and it degrades to a seasonal estimate when
unreachable. The free Render API spins down when idle, so the first request
after inactivity may take about a minute (cold start).
