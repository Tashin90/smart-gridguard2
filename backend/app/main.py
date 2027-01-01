from __future__ import annotations

import asyncio
import itertools
import json
import logging
import math
import os
import random
import re
import secrets
import sys
import time
import urllib.parse
import urllib.request
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import joblib
import numpy as np
from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, roc_auc_score
from sklearn.model_selection import train_test_split
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

FEATURES = ["load_pct", "voltage_deviation", "frequency_deviation", "temperature_c", "power_factor_deficit"]
APP_VERSION = "0.2.0"
ENVIRONMENT = os.getenv("GRIDGUARD_ENV", "development").strip().lower() or "development"
MODEL_PATH = Path(os.getenv("GRIDGUARD_MODEL_PATH", Path(__file__).parent.parent / "data" / "gridguard_model.joblib"))
STARTED_AT = time.monotonic()
MAX_FEEDBACK_ENTRIES = 1000

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("gridguard")
random.seed(24)
np.random.seed(24)


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except ValueError:
        logger.warning("Invalid integer for %s; using default %s", name, default)
        return default


def _cors_origins() -> list[str]:
    raw = os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
    return [origin.strip() for origin in raw.split(",") if origin.strip()]

ZONES: dict[str, dict[str, Any]] = {
    "north": {"id": "north", "name": "North Hub", "substation": "N-04", "load_pct": 68.2, "voltage": 231.6, "frequency": 50.01, "temperature_c": 54.8, "power_factor": 0.96, "status": "online"},
    "east": {"id": "east", "name": "East Industrial", "substation": "E-12", "load_pct": 83.7, "voltage": 226.8, "frequency": 49.96, "temperature_c": 71.2, "power_factor": 0.91, "status": "online"},
    "south": {"id": "south", "name": "South Feeder", "substation": "S-07", "load_pct": 57.4, "voltage": 233.1, "frequency": 50.02, "temperature_c": 48.5, "power_factor": 0.98, "status": "online"},
    "west": {"id": "west", "name": "West Storage", "substation": "W-03", "load_pct": 74.1, "voltage": 229.4, "frequency": 49.99, "temperature_c": 61.3, "power_factor": 0.94, "status": "maintenance"},
}
FEEDBACK: list[dict[str, Any]] = []
_FEEDBACK_IDS = itertools.count(1)
_RATE_LIMIT_STATE: dict[str, deque[float]] = defaultdict(deque)
MODEL: Any = None
MODEL_METRICS: dict[str, float] = {}


def _features(zone: dict[str, Any]) -> np.ndarray:
    return np.array([[
        zone["load_pct"],
        abs(zone["voltage"] - 230.0),
        abs(zone["frequency"] - 50.0),
        zone["temperature_c"],
        max(0.0, 1.0 - zone["power_factor"]),
    ]], dtype=float)


def _train_model() -> tuple[Any, dict[str, float]]:
    count = 6000
    load = np.random.uniform(35, 115, count)
    voltage_dev = np.random.exponential(1.7, count).clip(0, 10)
    frequency_dev = np.random.exponential(0.025, count).clip(0, 0.2)
    temperature = np.random.normal(59, 12, count).clip(25, 115)
    pf_deficit = np.random.uniform(0, 0.22, count)
    x = np.column_stack((load, voltage_dev, frequency_dev, temperature, pf_deficit))
    pressure = (
        (load - 78) / 12
        + voltage_dev / 3.8
        + frequency_dev / 0.075
        + (temperature - 68) / 22
        + pf_deficit / 0.10
    )
    probability = 1 / (1 + np.exp(-pressure))
    labels = (np.random.random(count) < probability).astype(int)
    x_train, x_test, y_train, y_test = train_test_split(x, labels, test_size=0.2, random_state=24, stratify=labels)
    model = make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000, class_weight="balanced"))
    model.fit(x_train, y_train)
    probabilities = model.predict_proba(x_test)[:, 1]
    metrics = {
        "accuracy": round(float(accuracy_score(y_test, model.predict(x_test))), 3),
        "roc_auc": round(float(roc_auc_score(y_test, probabilities)), 3),
        "test_samples": int(len(y_test)),
    }
    return model, metrics


def _load_model() -> None:
    global MODEL, MODEL_METRICS
    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    if MODEL_PATH.exists():
        try:
            saved = joblib.load(MODEL_PATH)
            MODEL, MODEL_METRICS = saved["model"], saved["metrics"]
            logger.info("Loaded persisted model from %s", MODEL_PATH)
            return
        except Exception:  # corrupt/incompatible artifact: retrain instead of crashing
            logger.exception("Persisted model at %s could not be loaded; retraining", MODEL_PATH)
    MODEL, MODEL_METRICS = _train_model()
    # Write atomically so a crash mid-save cannot leave a corrupt artifact.
    tmp_path = MODEL_PATH.with_suffix(MODEL_PATH.suffix + ".tmp")
    joblib.dump({"model": MODEL, "metrics": MODEL_METRICS}, tmp_path)
    tmp_path.replace(MODEL_PATH)
    logger.info("Trained synthetic model; metrics=%s", MODEL_METRICS)


def _risk_level(probability: float) -> str:
    if probability >= 0.82:
        return "critical"
    if probability >= 0.64:
        return "high"
    if probability >= 0.38:
        return "elevated"
    return "low"


def _explain(zone: dict[str, Any]) -> list[dict[str, Any]]:
    pressure = [
        max(0.0, (zone["load_pct"] - 65) / 35),
        min(1.0, abs(zone["voltage"] - 230) / 7),
        min(1.0, abs(zone["frequency"] - 50) / 0.12),
        max(0.0, (zone["temperature_c"] - 48) / 42),
        max(0.0, (0.99 - zone["power_factor"]) / 0.18),
    ]
    labels = [
        ("Load utilization", "load_pct"),
        ("Voltage deviation", "voltage_deviation"),
        ("Frequency deviation", "frequency_deviation"),
        ("Transformer temperature", "temperature_c"),
        ("Power factor", "power_factor_deficit"),
    ]
    total = sum(pressure) or 1.0
    return [
        {"feature": name, "key": key, "contribution_pct": round(value / total * 100, 1), "direction": "increases risk"}
        for value, (name, key) in sorted(zip(pressure, labels, strict=True), reverse=True)
    ]


def _prediction(zone: dict[str, Any]) -> dict[str, Any]:
    probability = float(MODEL.predict_proba(_features(zone))[0, 1])
    return {
        "zone_id": zone["id"],
        "overload_probability": round(probability, 4),
        "risk_level": _risk_level(probability),
        "explanations": _explain(zone),
        "model_metrics": MODEL_METRICS,
        "model": "synthetic logistic regression",
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


def _recommendation(zone: dict[str, Any], prediction: dict[str, Any]) -> dict[str, Any]:
    level = prediction["risk_level"]
    if level in ("high", "critical"):
        action = "Redispatch 12 MW to North Hub and defer flexible industrial demand."
        alternative = "Switch in the standby capacitor bank and transfer 6 MW to South Feeder."
        stabilization = 8
        avoided = round(max(0.0, zone["load_pct"] - 72) * 0.42, 1)
    else:
        action = "Hold reserve generation ready and rebalance 4 MW from West Storage."
        alternative = "Enable voltage support and request a 5% voluntary demand response."
        stabilization = 14
        avoided = round(max(0.0, zone["load_pct"] - 70) * 0.25 + 2.8, 1)
    return {
        "zone_id": zone["id"],
        "priority": level,
        "action": action,
        "rationale": f"{zone['name']} is at {zone['load_pct']:.1f}% load with {prediction['overload_probability'] * 100:.0f}% modeled overload probability. Check switching constraints and local operating procedures before acting.",
        "alternative_action": alternative,
        "scenarios": [
            {"id": "hold", "label": "Do nothing", "stabilization_minutes": None, "avoided_overload_mw": 0, "projected_peak_load_pct": min(115, round(zone["load_pct"] + 9, 1)), "risk": "Rising"},
            {"id": "recommended", "label": "Recommended action", "stabilization_minutes": stabilization, "avoided_overload_mw": avoided, "projected_peak_load_pct": round(max(50, zone["load_pct"] - 13), 1), "risk": "Contained"},
            {"id": "alternative", "label": "Alternative action", "stabilization_minutes": stabilization + 6, "avoided_overload_mw": round(avoided * 0.72, 1), "projected_peak_load_pct": round(max(50, zone["load_pct"] - 8), 1), "risk": "Managed"},
        ],
        "requires_operator_approval": True,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


def _historical(zone: dict[str, Any], hours: int = 12) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    points = []
    base = zone["load_pct"]
    for index in range(48):
        wave = 6 * math.sin(index / 5.2) + 2.2 * math.sin(index / 2.7)
        load = round(max(30, base + wave + random.uniform(-2.2, 2.2)), 1)
        anomaly = index in (14, 33) or load > 94
        points.append({
            "timestamp": (now - timedelta(minutes=(47 - index) * hours * 60 / 47)).isoformat(),
            "load_pct": load + (8 if index in (14, 33) else 0),
            "frequency": round(50 - max(0, load - 78) * 0.002 + random.uniform(-0.02, 0.02), 3),
            "anomaly": anomaly,
        })
    anomalies = [point for point in points if point["anomaly"]]
    return {"zone_id": zone["id"], "hours": hours, "points": points, "anomaly_count": len(anomalies), "anomalies": anomalies}


def _tick() -> None:
    for zone in ZONES.values():
        drift = random.uniform(-1.1, 1.1)
        zone["load_pct"] = round(min(110, max(35, zone["load_pct"] + drift)), 1)
        zone["voltage"] = round(min(240, max(215, zone["voltage"] + random.uniform(-0.45, 0.45))), 1)
        zone["frequency"] = round(min(50.15, max(49.8, zone["frequency"] + random.uniform(-0.012, 0.012))), 3)
        zone["temperature_c"] = round(min(100, max(30, zone["temperature_c"] + random.uniform(-0.35, 0.35))), 1)
        zone["power_factor"] = round(min(1, max(0.78, zone["power_factor"] + random.uniform(-0.006, 0.006))), 2)
        zone["updated_at"] = datetime.now(timezone.utc).isoformat()


class FeedbackInput(BaseModel):
    zone_id: str = Field(min_length=1, max_length=32, pattern=r"^[a-z0-9_-]+$")
    recommendation: str = Field(min_length=1, max_length=500)
    decision: str = Field(pattern="^(accepted|rejected)$")
    note: str | None = Field(default=None, max_length=1000)

    @field_validator("recommendation", "note", mode="before")
    @classmethod
    def _strip_text(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class OverloadInput(BaseModel):
    zone_id: str = Field(min_length=1, max_length=32, pattern=r"^[a-z0-9_-]+$")


class ConnectionManager:
    def __init__(self) -> None:
        self.connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket) -> bool:
        if len(self.connections) >= _env_int("GRIDGUARD_MAX_WEBSOCKETS", 100):
            await websocket.close(code=1013)  # try again later
            return False
        await websocket.accept()
        self.connections.append(websocket)
        return True

    def disconnect(self, websocket: WebSocket) -> None:
        if websocket in self.connections:
            self.connections.remove(websocket)

    async def broadcast(self, data: dict[str, Any]) -> None:
        for connection in self.connections.copy():
            try:
                await connection.send_json(data)
            except Exception:
                self.disconnect(connection)


manager = ConnectionManager()


@asynccontextmanager
async def lifespan(application: FastAPI):
    if ENVIRONMENT == "production" and not os.getenv("GRIDGUARD_API_KEY"):
        logger.warning("GRIDGUARD_API_KEY is not set; mutating endpoints are unauthenticated")
    _load_model()
    application.state.telemetry_task = asyncio.create_task(_telemetry_loop())
    try:
        yield
    finally:
        application.state.telemetry_task.cancel()
        try:
            await application.state.telemetry_task
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="Smart GridGuard API",
    version=APP_VERSION,
    description="Synthetic grid telemetry, risk forecasting, and operator decision support.",
    lifespan=lifespan,
    docs_url=None if ENVIRONMENT == "production" else "/docs",
    redoc_url=None if ENVIRONMENT == "production" else "/redoc",
)
_CORS_ORIGINS = _cors_origins()
app.add_middleware(
    CORSMiddleware,
    allow_origins=_CORS_ORIGINS,
    # Credentialed CORS must never be combined with a wildcard origin.
    allow_credentials="*" not in _CORS_ORIGINS,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-API-Key", "X-Request-ID"],
)


@app.middleware("http")
async def security_headers_and_logging(request: Request, call_next):
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
    started = time.monotonic()
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    logger.info(
        "%s %s -> %s in %.1fms request_id=%s",
        request.method, request.url.path, response.status_code,
        (time.monotonic() - started) * 1000, request_id,
    )
    return response


def require_api_key(request: Request) -> None:
    """Require X-API-Key on mutating endpoints when GRIDGUARD_API_KEY is set.

    Unset (the demo default) keeps the API open for local evaluation; set it
    for any shared/hosted deployment.
    """
    expected = os.getenv("GRIDGUARD_API_KEY")
    if expected and not secrets.compare_digest(request.headers.get("x-api-key", ""), expected):
        raise HTTPException(status_code=401, detail="Missing or invalid X-API-Key header")


def rate_limit(request: Request) -> None:
    """Small in-process fixed-window limiter for mutating endpoints.

    Suitable for a single instance; use a gateway/Redis limiter when scaling
    to multiple replicas.
    """
    limit = _env_int("GRIDGUARD_RATE_LIMIT_PER_MINUTE", 60)
    client = request.client.host if request.client else "unknown"
    key = f"{client}:{request.url.path}"
    now = time.monotonic()
    window = _RATE_LIMIT_STATE[key]
    while window and now - window[0] >= 60:
        window.popleft()
    if len(window) >= limit:
        raise HTTPException(status_code=429, detail="Rate limit exceeded; retry in a minute")
    window.append(now)


_MUTATING = [Depends(require_api_key), Depends(rate_limit)]


async def _telemetry_loop() -> None:
    while True:
        await asyncio.sleep(2)
        _tick()
        await manager.broadcast({"type": "telemetry", "timestamp": datetime.now(timezone.utc).isoformat(), "zones": list(ZONES.values())})


@app.get("/api/health")
@app.get("/healthz", include_in_schema=False)
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "version": APP_VERSION,
        "environment": ENVIRONMENT,
        "uptime_seconds": round(time.monotonic() - STARTED_AT, 1),
        "model_loaded": MODEL is not None,
        "model_metrics": MODEL_METRICS,
    }


@app.get("/api/telemetry")
def telemetry() -> dict[str, Any]:
    return {"zones": list(ZONES.values()), "timestamp": datetime.now(timezone.utc).isoformat(), "source": "synthetic demo telemetry"}


@app.websocket("/ws/telemetry")
async def telemetry_socket(websocket: WebSocket) -> None:
    if not await manager.connect(websocket):
        return
    await websocket.send_json({"type": "telemetry", "timestamp": datetime.now(timezone.utc).isoformat(), "zones": list(ZONES.values())})
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)


def _get_zone(zone_id: str) -> dict[str, Any]:
    zone = ZONES.get(zone_id)
    if zone is None:
        raise HTTPException(status_code=404, detail=f"Unknown zone: {zone_id}")
    return zone


@app.get("/api/prediction/{zone_id}")
def prediction(zone_id: str) -> dict[str, Any]:
    return _prediction(_get_zone(zone_id))


@app.get("/api/recommendation/{zone_id}")
def recommendation(zone_id: str) -> dict[str, Any]:
    zone = _get_zone(zone_id)
    return _recommendation(zone, _prediction(zone))


@app.post("/api/feedback", status_code=201, dependencies=_MUTATING)
def submit_feedback(feedback: FeedbackInput) -> dict[str, Any]:
    _get_zone(feedback.zone_id)
    entry = feedback.model_dump()
    entry["id"] = next(_FEEDBACK_IDS)
    entry["timestamp"] = datetime.now(timezone.utc).isoformat()
    FEEDBACK.append(entry)
    del FEEDBACK[:-MAX_FEEDBACK_ENTRIES]  # bounded in-memory store
    return {"status": "recorded", "feedback": entry}


@app.get("/api/feedback")
def feedback_history() -> dict[str, Any]:
    return {"feedback": FEEDBACK}


@app.get("/api/history/{zone_id}")
def historical_data(zone_id: str, hours: int = Query(default=12, ge=1, le=168)) -> dict[str, Any]:
    return _historical(_get_zone(zone_id), hours)


@app.get("/api/anomalies/{zone_id}")
def anomalies(zone_id: str) -> dict[str, Any]:
    history = _historical(_get_zone(zone_id))
    return {"zone_id": zone_id, "count": history["anomaly_count"], "anomalies": history["anomalies"]}


@app.post("/api/simulate/overload", dependencies=_MUTATING)
def inject_overload(request: OverloadInput) -> dict[str, Any]:
    zone = _get_zone(request.zone_id)
    zone["load_pct"] = min(110, round(zone["load_pct"] + 14, 1))
    zone["voltage"] = round(max(215, zone["voltage"] - 2.4), 1)
    zone["frequency"] = round(max(49.8, zone["frequency"] - 0.035), 3)
    zone["temperature_c"] = round(min(100, zone["temperature_c"] + 4.5), 1)
    return {"status": "injected", "zone": zone, "prediction": _prediction(zone)}


@app.get("/api/model")
def model_info() -> dict[str, Any]:
    return {"name": "synthetic logistic regression", "features": FEATURES, "metrics": MODEL_METRICS, "training_data": "6,000 generated samples with an 80/20 stratified split"}


# ---------------------------------------------------------------------------
# Unique-features suite: AI Copilot, Digital Twin, Bangladesh load-shedding
# predictor, What-If simulator, Self-Healing demo, Carbon Tracker.
# All grid data remains synthetic; only the weather feed is real (Open-Meteo,
# no API key) and it degrades to a seasonal estimate when unreachable.
# ---------------------------------------------------------------------------

ZONE_META: dict[str, dict[str, Any]] = {
    "north": {"capacity_mw": 420, "solar_capacity_mw": 60, "x": 50, "y": 14},
    "east": {"capacity_mw": 520, "solar_capacity_mw": 45, "x": 86, "y": 46},
    "south": {"capacity_mw": 380, "solar_capacity_mw": 80, "x": 50, "y": 86},
    "west": {"capacity_mw": 340, "solar_capacity_mw": 110, "x": 14, "y": 46},
}
GRID_LINKS: list[dict[str, Any]] = [
    {"id": "north-east", "from": "north", "to": "east", "capacity_mw": 260},
    {"id": "east-south", "from": "east", "to": "south", "capacity_mw": 220},
    {"id": "south-west", "from": "south", "to": "west", "capacity_mw": 200},
    {"id": "west-north", "from": "west", "to": "north", "capacity_mw": 240},
    {"id": "north-south", "from": "north", "to": "south", "capacity_mw": 300},
]


def _solar_now_mw(zone_id: str) -> float:
    """Synthetic solar infeed from a daylight curve (Asia/Dhaka, UTC+6)."""
    hour = (datetime.now(timezone.utc).hour + 6) % 24
    daylight = max(0.0, math.sin(math.pi * (hour - 6) / 12)) if 6 <= hour <= 18 else 0.0
    return round(ZONE_META[zone_id]["solar_capacity_mw"] * daylight * 0.82, 1)


def _zone_mw(zone: dict[str, Any]) -> float:
    return round(ZONE_META[zone["id"]]["capacity_mw"] * zone["load_pct"] / 100, 1)


def _twin_zone(zone: dict[str, Any]) -> dict[str, Any]:
    meta = ZONE_META[zone["id"]]
    prediction = _prediction(zone)
    return {
        **zone,
        "x": meta["x"],
        "y": meta["y"],
        "capacity_mw": meta["capacity_mw"],
        "current_mw": _zone_mw(zone),
        "solar_capacity_mw": meta["solar_capacity_mw"],
        "solar_mw": _solar_now_mw(zone["id"]),
        "overload_probability": prediction["overload_probability"],
        "risk_level": prediction["risk_level"],
        "fault": zone["status"] != "online",
    }


def _link_flow(link: dict[str, Any], loads: dict[str, float]) -> dict[str, Any]:
    flow = round(abs(loads[link["from"]] - loads[link["to"]]) * 0.55 + 40, 1)
    utilization = round(min(130.0, flow / link["capacity_mw"] * 100), 1)
    return {
        **link,
        "flow_mw": flow,
        "utilization_pct": utilization,
        "status": "congested" if utilization >= 85 else "normal",
    }


@app.get("/api/digital-twin")
def digital_twin() -> dict[str, Any]:
    zones = [_twin_zone(zone) for zone in ZONES.values()]
    loads = {zone["id"]: zone["current_mw"] for zone in zones}
    return {
        "zones": zones,
        "links": [_link_flow(link, loads) for link in GRID_LINKS],
        "total_load_mw": round(sum(loads.values()), 1),
        "total_solar_mw": round(sum(zone["solar_mw"] for zone in zones), 1),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "source": "synthetic digital twin",
    }


# --- Carbon Tracker ---------------------------------------------------------
# Emission factors are lifecycle-style kg CO2e/kWh estimates (IPCC AR5 medians,
# rounded); the generation mix itself is synthetic and labelled as such.
EMISSION_FACTORS_KG_PER_KWH = {
    "gas": 0.49, "coal": 0.95, "oil": 0.75, "hydro": 0.024,
    "solar": 0.045, "wind": 0.011, "import": 0.60,
}
RENEWABLE_SOURCES = {"hydro", "solar", "wind"}


def _generation_mix(total_mw: float, solar_mw: float) -> dict[str, float]:
    solar_share = min(0.35, solar_mw / total_mw) if total_mw else 0.0
    base = {"gas": 0.52, "coal": 0.20, "oil": 0.08, "hydro": 0.04, "wind": 0.01, "import": 0.15}
    scale = 1.0 - solar_share
    mix = {source: round(total_mw * share * scale, 1) for source, share in base.items()}
    mix["solar"] = round(total_mw * solar_share, 1)
    return mix


@app.get("/api/carbon")
def carbon_tracker() -> dict[str, Any]:
    total_mw = round(sum(_zone_mw(zone) for zone in ZONES.values()), 1)
    solar_mw = round(sum(_solar_now_mw(zone_id) for zone_id in ZONES), 1)
    mix = _generation_mix(total_mw, solar_mw)
    sources = []
    total_tco2_per_hour = 0.0
    renewable_mw = 0.0
    for source, mw in sorted(mix.items(), key=lambda item: -item[1]):
        factor = EMISSION_FACTORS_KG_PER_KWH[source]
        tco2 = mw * factor  # MW * kg/kWh == t/h
        total_tco2_per_hour += tco2
        if source in RENEWABLE_SOURCES:
            renewable_mw += mw
        sources.append({
            "source": source, "mw": mw,
            "share_pct": round(mw / total_mw * 100, 1) if total_mw else 0.0,
            "emission_factor_kg_per_kwh": factor,
            "tco2_per_hour": round(tco2, 2),
            "renewable": source in RENEWABLE_SOURCES,
        })
    # Savings if solar capacity doubled and displaced gas generation.
    extra_solar_mw = min(solar_mw, mix.get("gas", 0.0))
    savings = extra_solar_mw * (EMISSION_FACTORS_KG_PER_KWH["gas"] - EMISSION_FACTORS_KG_PER_KWH["solar"])
    series = []
    now = datetime.now(timezone.utc)
    for index in range(24):
        hour = (now.hour + 6 - 23 + index) % 24
        daylight = max(0.0, math.sin(math.pi * (hour - 6) / 12)) if 6 <= hour <= 18 else 0.0
        demand_curve = 0.82 + 0.18 * math.sin(math.pi * (hour - 5) / 16) if 5 <= hour <= 21 else 0.78
        series_total = total_mw * demand_curve
        series_solar = sum(meta["solar_capacity_mw"] for meta in ZONE_META.values()) * daylight * 0.82
        series_mix = _generation_mix(series_total, series_solar)
        series.append({
            "hour_bdt": hour,
            "tco2_per_hour": round(sum(mw * EMISSION_FACTORS_KG_PER_KWH[s] for s, mw in series_mix.items()), 1),
            "renewable_share_pct": round(
                sum(mw for s, mw in series_mix.items() if s in RENEWABLE_SOURCES) / series_total * 100, 1
            ) if series_total else 0.0,
        })
    return {
        "total_load_mw": total_mw,
        "sources": sources,
        "total_tco2_per_hour": round(total_tco2_per_hour, 2),
        "intensity_kg_per_kwh": round(total_tco2_per_hour / total_mw, 3) if total_mw else 0.0,
        "renewable_share_pct": round(renewable_mw / total_mw * 100, 1) if total_mw else 0.0,
        "solar_mw": solar_mw,
        "potential_savings": {
            "scenario": "Double current solar infeed, displacing gas",
            "extra_solar_mw": round(extra_solar_mw, 1),
            "tco2_saved_per_hour": round(savings, 2),
            "tco2_saved_per_day": round(savings * 8, 1),
            "trees_equivalent_per_year": int(savings * 8 * 365 / 0.021),
        },
        "series_24h": series,
        "note": "Estimate from a synthetic generation mix and published emission factors; not metered data.",
        "generated_at": now.isoformat(),
    }


# --- Bangladesh load-shedding predictor ------------------------------------
BD_CITIES: dict[str, dict[str, Any]] = {
    "dhaka": {"name": "Dhaka", "lat": 23.8103, "lon": 90.4125, "base_demand_mw": 4200, "supply_mw": 5050},
    "chattogram": {"name": "Chattogram", "lat": 22.3569, "lon": 91.7832, "base_demand_mw": 1400, "supply_mw": 1680},
    "khulna": {"name": "Khulna", "lat": 22.8456, "lon": 89.5403, "base_demand_mw": 620, "supply_mw": 745},
    "rajshahi": {"name": "Rajshahi", "lat": 24.3745, "lon": 88.6042, "base_demand_mw": 580, "supply_mw": 695},
    "sylhet": {"name": "Sylhet", "lat": 24.9045, "lon": 91.8611, "base_demand_mw": 460, "supply_mw": 560},
}
_WEATHER_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
WEATHER_CACHE_SECONDS = 600


def _fetch_weather(city: dict[str, Any]) -> dict[str, Any]:
    """Fetch current + hourly temperature from Open-Meteo (free, no key)."""
    params = urllib.parse.urlencode({
        "latitude": city["lat"], "longitude": city["lon"],
        "current": "temperature_2m,relative_humidity_2m",
        "hourly": "temperature_2m,relative_humidity_2m",
        "forecast_days": 2, "timezone": "Asia/Dhaka",
    })
    request = urllib.request.Request(
        f"https://api.open-meteo.com/v1/forecast?{params}",
        headers={"User-Agent": "SmartGridGuard/0.3 (demo)"},
    )
    with urllib.request.urlopen(request, timeout=4) as response:  # noqa: S310 - fixed https host
        return json.loads(response.read().decode("utf-8"))


def _seasonal_estimate(city: dict[str, Any]) -> dict[str, Any]:
    """Fallback weather estimate when Open-Meteo is unreachable."""
    now_bdt = datetime.now(timezone.utc) + timedelta(hours=6)
    monthly_base = [24, 26, 29, 32, 33, 32, 31, 31, 31, 30, 27, 24]
    base = monthly_base[now_bdt.month - 1]
    hourly = []
    for offset in range(24):
        hour = (now_bdt.hour + offset) % 24
        diurnal = 4.5 * math.sin(math.pi * (hour - 6) / 14) if 6 <= hour <= 20 else -2.0
        hourly.append({"hour_bdt": hour, "temperature_c": round(base + diurnal, 1), "humidity_pct": 72})
    return {
        "temperature_c": hourly[0]["temperature_c"], "humidity_pct": 72,
        "hourly": hourly, "source": "seasonal-estimate",
    }


def _weather_for_city(city_id: str, city: dict[str, Any]) -> dict[str, Any]:
    cached = _WEATHER_CACHE.get(city_id)
    if cached and time.monotonic() - cached[0] < WEATHER_CACHE_SECONDS:
        return cached[1]
    try:
        raw = _fetch_weather(city)
        current = raw["current"]
        times = raw["hourly"]["time"]
        temps = raw["hourly"]["temperature_2m"]
        humidity = raw["hourly"]["relative_humidity_2m"]
        # Open-Meteo returns naive local (Asia/Dhaka) timestamps.
        now_bdt = (datetime.now(timezone.utc) + timedelta(hours=6)).replace(tzinfo=None)
        hourly = []
        for stamp, temp, hum in zip(times, temps, humidity, strict=False):
            parsed = datetime.fromisoformat(stamp)
            if parsed >= now_bdt.replace(minute=0, second=0, microsecond=0) and len(hourly) < 24:
                hourly.append({
                    "hour_bdt": parsed.hour, "temperature_c": temp,
                    "humidity_pct": hum if hum is not None else 70,
                })
        if not hourly:
            raise ValueError("empty hourly forecast")
        weather = {
            "temperature_c": current["temperature_2m"],
            "humidity_pct": current.get("relative_humidity_2m") or 70,
            "hourly": hourly, "source": "open-meteo-live",
        }
    except Exception:  # network/parse failure: seasonal fallback, never crash
        logger.warning("Weather fetch failed for %s (%s); using seasonal estimate", city_id, type(sys.exc_info()[1]).__name__)
        weather = _seasonal_estimate(city)
    _WEATHER_CACHE[city_id] = (time.monotonic(), weather)
    return weather


def _bd_demand_mw(city: dict[str, Any], temperature_c: float, humidity_pct: float, hour_bdt: int) -> float:
    """Demand model: base + AC load above 28C + humidity + evening peak."""
    ac_load = max(0.0, temperature_c - 28) * 0.045  # +4.5% per degree above 28C
    humidity_load = max(0.0, humidity_pct - 65) * 0.0015
    if 18 <= hour_bdt <= 23:
        peak = 1.16
    elif 10 <= hour_bdt <= 17:
        peak = 1.08
    elif 0 <= hour_bdt <= 5:
        peak = 0.72
    else:
        peak = 0.95
    return round(city["base_demand_mw"] * peak * (1 + ac_load + humidity_load), 0)


def _shedding_risk(demand_mw: float, supply_mw: float) -> tuple[str, float]:
    ratio = demand_mw / supply_mw if supply_mw else 0.0
    probability = 1 / (1 + math.exp(-(ratio - 0.97) * 14))
    level = "critical" if ratio >= 1.05 else "high" if ratio >= 0.98 else "elevated" if ratio >= 0.90 else "low"
    return level, round(probability, 3)


@app.get("/api/bd/load-shedding")
def bd_load_shedding() -> dict[str, Any]:
    cities = []
    for city_id, city in BD_CITIES.items():
        weather = _weather_for_city(city_id, city)
        windows = []
        for point in weather["hourly"][:12]:
            demand = _bd_demand_mw(city, point["temperature_c"], point["humidity_pct"], point["hour_bdt"])
            level, probability = _shedding_risk(demand, city["supply_mw"])
            windows.append({
                "hour_bdt": point["hour_bdt"], "temperature_c": point["temperature_c"],
                "demand_mw": demand, "supply_mw": city["supply_mw"],
                "gap_mw": round(demand - city["supply_mw"], 0),
                "risk_level": level, "probability": probability,
            })
        peak_window = max(windows, key=lambda item: item["probability"])
        current_demand = _bd_demand_mw(
            city, weather["temperature_c"], weather["humidity_pct"], windows[0]["hour_bdt"]
        )
        level, probability = _shedding_risk(current_demand, city["supply_mw"])
        cities.append({
            "id": city_id, "name": city["name"],
            "temperature_c": weather["temperature_c"], "humidity_pct": weather["humidity_pct"],
            "weather_source": weather["source"],
            "current_demand_mw": current_demand, "supply_mw": city["supply_mw"],
            "gap_mw": round(current_demand - city["supply_mw"], 0),
            "risk_level": level, "probability": probability,
            "peak_window": peak_window, "windows": windows,
        })
    return {
        "cities": cities,
        "model": "temperature/humidity-driven demand vs assumed supply (synthetic supply figures)",
        "weather_provider": "Open-Meteo (free, no key) with seasonal fallback",
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


# --- What-If simulator ------------------------------------------------------

class WhatIfInput(BaseModel):
    zone_id: str = Field(min_length=1, max_length=32, pattern=r"^[a-z0-9_-]+$")
    temperature_delta_c: float = Field(default=0, ge=-10, le=15)
    plant_outage_mw: float = Field(default=0, ge=0, le=500)
    load_growth_pct: float = Field(default=0, ge=-20, le=50)
    solar_change_pct: float = Field(default=0, ge=-100, le=200)


@app.post("/api/what-if", dependencies=_MUTATING)
def what_if(request: WhatIfInput) -> dict[str, Any]:
    zone = _get_zone(request.zone_id)
    meta = ZONE_META[zone["id"]]
    before = _prediction(zone)
    solar_now = _solar_now_mw(zone["id"])
    solar_delta_mw = solar_now * request.solar_change_pct / 100
    load_delta_pct = (
        request.load_growth_pct
        + request.temperature_delta_c * 1.8          # AC demand sensitivity
        + request.plant_outage_mw / meta["capacity_mw"] * 100
        - solar_delta_mw / meta["capacity_mw"] * 100
    )
    adjusted = dict(zone)
    adjusted["load_pct"] = round(min(130, max(20, zone["load_pct"] + load_delta_pct)), 1)
    adjusted["temperature_c"] = round(min(115, max(25, zone["temperature_c"] + request.temperature_delta_c * 0.9)), 1)
    adjusted["voltage"] = round(min(242, max(210, zone["voltage"] - load_delta_pct * 0.12)), 1)
    adjusted["frequency"] = round(min(50.2, max(49.7, zone["frequency"] - load_delta_pct * 0.0018)), 3)
    after = _prediction(adjusted)
    series = []
    for index in range(12):
        wave = 6 * math.sin(index / 2.4)
        series.append({
            "hour_offset": index,
            "baseline_load_pct": round(min(115, zone["load_pct"] + wave), 1),
            "scenario_load_pct": round(min(130, adjusted["load_pct"] + wave), 1),
        })
    verdict = (
        "critical" if after["risk_level"] == "critical"
        else "stressed" if after["risk_level"] in ("high", "elevated")
        else "stable"
    )
    return {
        "zone_id": zone["id"], "zone_name": zone["name"],
        "inputs": request.model_dump(),
        "before": {"load_pct": zone["load_pct"], **{k: before[k] for k in ("overload_probability", "risk_level")}},
        "after": {"load_pct": adjusted["load_pct"], **{k: after[k] for k in ("overload_probability", "risk_level")}},
        "load_delta_pct": round(load_delta_pct, 1),
        "solar_delta_mw": round(solar_delta_mw, 1),
        "verdict": verdict,
        "recommendation": _recommendation(adjusted, after)["action"],
        "series": series,
        "assumptions": "AC sensitivity +1.8% load/°C; outage and solar deltas spread over zone capacity; synthetic model.",
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


# --- Self-Healing grid demo -------------------------------------------------

class SelfHealingInput(BaseModel):
    zone_id: str = Field(min_length=1, max_length=32, pattern=r"^[a-z0-9_-]+$")


@app.post("/api/self-healing/simulate", dependencies=_MUTATING)
def self_healing(request: SelfHealingInput) -> dict[str, Any]:
    fault_zone = _get_zone(request.zone_id)
    fault_load_mw = _zone_mw(fault_zone)
    neighbours = [
        ZONES[link["to"] if link["from"] == fault_zone["id"] else link["from"]]
        for link in GRID_LINKS if fault_zone["id"] in (link["from"], link["to"])
    ]
    # Headroom-weighted redistribution to neighbouring zones.
    headrooms = {
        zone["id"]: max(0.0, ZONE_META[zone["id"]]["capacity_mw"] * 0.92 - _zone_mw(zone))
        for zone in neighbours
    }
    total_headroom = sum(headrooms.values()) or 1.0
    transferable = min(fault_load_mw * 0.85, total_headroom)
    unserved = round(fault_load_mw - transferable, 1)
    before = {zone["id"]: {"name": zone["name"], "load_pct": zone["load_pct"], "mw": _zone_mw(zone)} for zone in ZONES.values()}
    after: dict[str, dict[str, Any]] = {}
    reroutes = []
    for zone in ZONES.values():
        if zone["id"] == fault_zone["id"]:
            after[zone["id"]] = {"name": zone["name"], "load_pct": 0.0, "mw": 0.0, "status": "isolated"}
            continue
        received = transferable * headrooms.get(zone["id"], 0.0) / total_headroom if zone["id"] in headrooms else 0.0
        new_mw = _zone_mw(zone) + received
        after[zone["id"]] = {
            "name": zone["name"],
            "load_pct": round(new_mw / ZONE_META[zone["id"]]["capacity_mw"] * 100, 1),
            "mw": round(new_mw, 1),
            "status": "supporting" if received > 0 else zone["status"],
        }
        if received > 0:
            reroutes.append({"from": fault_zone["id"], "to": zone["id"], "mw": round(received, 1)})
    fault_links = [link["id"] for link in GRID_LINKS if fault_zone["id"] in (link["from"], link["to"])]
    steps = [
        {"step": 1, "phase": "detect", "offset_seconds": 0,
         "detail": f"Protection relay trips at {fault_zone['name']} ({fault_zone['substation']}); fault current detected."},
        {"step": 2, "phase": "isolate", "offset_seconds": 2,
         "detail": f"Breakers open on links {', '.join(fault_links)}; {fault_zone['name']} isolated from the grid."},
        {"step": 3, "phase": "reroute", "offset_seconds": 6,
         "detail": "Automatic transfer scheme reroutes load to neighbouring zones by available headroom."},
        {"step": 4, "phase": "stabilize", "offset_seconds": 14,
         "detail": "Frequency and voltage settle within nominal band on the healthy network."},
        {"step": 5, "phase": "restore", "offset_seconds": 45,
         "detail": f"{round(transferable, 1)} MW restored via reroute; {unserved} MW remains unserved pending repair crew."},
    ]
    return {
        "fault_zone_id": fault_zone["id"], "fault_zone_name": fault_zone["name"],
        "fault_links": fault_links,
        "fault_load_mw": fault_load_mw,
        "restored_mw": round(transferable, 1),
        "unserved_mw": unserved,
        "restored_pct": round(transferable / fault_load_mw * 100, 1) if fault_load_mw else 100.0,
        "reroutes": reroutes, "steps": steps, "before": before, "after": after,
        "note": "Simulation only — no real switching is performed.",
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


# --- AI Copilot -------------------------------------------------------------
# Deterministic explanation engine over live telemetry/risk/scenarios.
# No external LLM key is required; swap `_copilot_answer` for an LLM provider
# later without changing the API contract.

class CopilotInput(BaseModel):
    question: str = Field(min_length=2, max_length=500)
    zone_id: str | None = Field(default=None, max_length=32, pattern=r"^[a-z0-9_-]+$")

    @field_validator("question", mode="before")
    @classmethod
    def _strip_question(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


_BANGLISH_MARKERS = {
    "keno", "ki", "kivabe", "kemon", "bolo", "bolen", "hobe", "hocche", "ache",
    "zone", "risk", "load", "shedding", "ajke", "ekhon", "beshi", "kom",
    "korbo", "korte", "chai", "janau", "bujhai", "mane", "tahole", "ar",
}
_ZONE_ALIASES = {
    "east": "east", "purbo": "east", "industrial": "east",
    "north": "north", "uttor": "north", "hub": "north",
    "south": "south", "dokkhin": "south", "feeder": "south",
    "west": "west", "poschim": "west", "storage": "west",
}


def _detect_language(text: str) -> str:
    if re.search(r"[ঀ-৿]", text):
        return "bn"
    words = set(re.findall(r"[a-z]+", text.lower()))
    return "banglish" if len(words & _BANGLISH_MARKERS) >= 2 else "en"


def _detect_zone(text: str, fallback: str | None) -> dict[str, Any]:
    words = re.findall(r"[a-z]+", text.lower())
    for word in words:
        if word in _ZONE_ALIASES:
            return ZONES[_ZONE_ALIASES[word]]
    if fallback and fallback in ZONES:
        return ZONES[fallback]
    return max(ZONES.values(), key=lambda zone: _prediction(zone)["overload_probability"])


def _copilot_answer(question: str, zone_id: str | None) -> dict[str, Any]:
    language = _detect_language(question)
    lower = question.lower()
    zone = _detect_zone(question, zone_id)
    prediction = _prediction(zone)
    recommendation = _recommendation(zone, prediction)
    drivers = prediction["explanations"][:3]
    driver_text = ", ".join(f"{d['feature']} {d['contribution_pct']:.0f}%" for d in drivers)
    risk_pct = prediction["overload_probability"] * 100

    if any(word in lower for word in ("load shedding", "load-shedding", "current jabe", "biddut")):
        intent = "load_shedding"
        bd = bd_load_shedding()
        dhaka = next(city for city in bd["cities"] if city["id"] == "dhaka")
        if language == "en":
            answer = (
                f"Dhaka is at {dhaka['temperature_c']}°C now. Modeled demand is "
                f"{dhaka['current_demand_mw']:.0f} MW vs {dhaka['supply_mw']} MW assumed supply, so "
                f"load-shedding risk is {dhaka['risk_level']} ({dhaka['probability'] * 100:.0f}%). "
                f"Peak risk window: {dhaka['peak_window']['hour_bdt']}:00 BDT. "
                "Check the Bangladesh Predictor panel for all five cities."
            )
        else:
            answer = (
                f"Dhaka te ekhon {dhaka['temperature_c']}°C. Model onujayi demand "
                f"{dhaka['current_demand_mw']:.0f} MW, supply dhora hoyeche {dhaka['supply_mw']} MW, tai "
                f"load-shedding risk {dhaka['risk_level']} ({dhaka['probability'] * 100:.0f}%). "
                f"Shobcheye beshi risk {dhaka['peak_window']['hour_bdt']}:00 BDT te. "
                "Baki city gulo Bangladesh Predictor panel e dekho."
            )
    elif any(word in lower for word in ("carbon", "co2", "emission", "poribesh")):
        intent = "carbon"
        carbon = carbon_tracker()
        if language == "en":
            answer = (
                f"Current estimated emissions are {carbon['total_tco2_per_hour']} tCO2/hour at "
                f"{carbon['intensity_kg_per_kwh']} kg/kWh, with {carbon['renewable_share_pct']}% renewable share. "
                f"Doubling solar infeed could save about {carbon['potential_savings']['tco2_saved_per_hour']} tCO2/hour."
            )
        else:
            answer = (
                f"Ekhon estimated emission {carbon['total_tco2_per_hour']} tCO2/hour, intensity "
                f"{carbon['intensity_kg_per_kwh']} kg/kWh, renewable share {carbon['renewable_share_pct']}%. "
                f"Solar double korle proti ghontay pray {carbon['potential_savings']['tco2_saved_per_hour']} tCO2 bachano jabe."
            )
    elif any(word in lower for word in ("ki korbo", "korbo", "action", "solution", "what should", "recommend", "upay")):
        intent = "recommendation"
        if language == "en":
            answer = (
                f"For {zone['name']} ({risk_pct:.0f}% overload probability, {prediction['risk_level']} risk): "
                f"{recommendation['action']} Alternative: {recommendation['alternative_action']} "
                "Operator approval is required before any action."
            )
        else:
            answer = (
                f"{zone['name']} er jonno (overload probability {risk_pct:.0f}%, risk {prediction['risk_level']}): "
                f"{recommendation['action']} Alternative holo: {recommendation['alternative_action']} "
                "Kono action er age operator approval lagbe."
            )
    elif any(word in lower for word in ("highest", "shobcheye", "sobcheye", "worst", "summary", "status", "obostha")):
        intent = "summary"
        ranked = sorted(ZONES.values(), key=lambda item: _prediction(item)["overload_probability"], reverse=True)
        lines = [
            f"{item['name']}: {item['load_pct']:.0f}% load, {_prediction(item)['overload_probability'] * 100:.0f}% risk"
            for item in ranked
        ]
        if language == "en":
            answer = "Current zone ranking by overload risk — " + "; ".join(lines) + "."
        else:
            answer = "Ekhon overload risk onujayi zone gulo — " + "; ".join(lines) + "."
    else:
        intent = "explain_risk"
        if language == "en":
            answer = (
                f"{zone['name']} is at {zone['load_pct']:.1f}% load with {risk_pct:.0f}% modeled overload "
                f"probability ({prediction['risk_level']} risk). Main drivers: {driver_text}. "
                f"Voltage is {zone['voltage']:.1f} V, frequency {zone['frequency']:.2f} Hz, transformer "
                f"{zone['temperature_c']:.1f}°C, power factor {zone['power_factor']:.2f}. "
                f"Suggested action: {recommendation['action']}"
            )
        else:
            answer = (
                f"{zone['name']} e ekhon load {zone['load_pct']:.1f}%, overload probability {risk_pct:.0f}% "
                f"(risk {prediction['risk_level']}). Risk barar main karon: {driver_text}. "
                f"Voltage {zone['voltage']:.1f} V, frequency {zone['frequency']:.2f} Hz, transformer temp "
                f"{zone['temperature_c']:.1f}°C, power factor {zone['power_factor']:.2f}. "
                f"Poramorsho: {recommendation['action']}"
            )
    return {
        "answer": answer,
        "language": language,
        "intent": intent,
        "zone_id": zone["id"],
        "engine": "deterministic-explanation-v1 (LLM-pluggable)",
        "data": {
            "load_pct": zone["load_pct"],
            "overload_probability": prediction["overload_probability"],
            "risk_level": prediction["risk_level"],
            "top_drivers": drivers,
        },
        "suggested_followups": [
            "East zone e risk keno beshi?",
            "Ajke Dhaka te load shedding hobe ki?",
            "What should the operator do now?",
            "Carbon emission koto hocche?",
        ],
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


@app.post("/api/copilot", dependencies=_MUTATING)
def copilot(request: CopilotInput) -> dict[str, Any]:
    if request.zone_id:
        _get_zone(request.zone_id)
    return _copilot_answer(request.question, request.zone_id)
