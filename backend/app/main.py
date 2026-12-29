from __future__ import annotations

import asyncio
import math
import os
import random
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import joblib
import numpy as np
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, roc_auc_score
from sklearn.model_selection import train_test_split
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

FEATURES = ["load_pct", "voltage_deviation", "frequency_deviation", "temperature_c", "power_factor_deficit"]
MODEL_PATH = Path(os.getenv("GRIDGUARD_MODEL_PATH", Path(__file__).parent.parent / "data" / "gridguard_model.joblib"))
random.seed(24)
np.random.seed(24)

ZONES: dict[str, dict[str, Any]] = {
    "north": {"id": "north", "name": "North Hub", "substation": "N-04", "load_pct": 68.2, "voltage": 231.6, "frequency": 50.01, "temperature_c": 54.8, "power_factor": 0.96, "status": "online"},
    "east": {"id": "east", "name": "East Industrial", "substation": "E-12", "load_pct": 83.7, "voltage": 226.8, "frequency": 49.96, "temperature_c": 71.2, "power_factor": 0.91, "status": "online"},
    "south": {"id": "south", "name": "South Feeder", "substation": "S-07", "load_pct": 57.4, "voltage": 233.1, "frequency": 50.02, "temperature_c": 48.5, "power_factor": 0.98, "status": "online"},
    "west": {"id": "west", "name": "West Storage", "substation": "W-03", "load_pct": 74.1, "voltage": 229.4, "frequency": 49.99, "temperature_c": 61.3, "power_factor": 0.94, "status": "maintenance"},
}
FEEDBACK: list[dict[str, Any]] = []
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
            return
        except (KeyError, OSError, ValueError):
            pass
    MODEL, MODEL_METRICS = _train_model()
    joblib.dump({"model": MODEL, "metrics": MODEL_METRICS}, MODEL_PATH)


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
        for value, (name, key) in sorted(zip(pressure, labels), reverse=True)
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
    zone_id: str
    recommendation: str
    decision: str = Field(pattern="^(accepted|rejected)$")
    note: str | None = None


class OverloadInput(BaseModel):
    zone_id: str


class ConnectionManager:
    def __init__(self) -> None:
        self.connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.connections.append(websocket)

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
    version="0.1.0",
    description="Synthetic grid telemetry, risk forecasting, and operator decision support.",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


async def _telemetry_loop() -> None:
    while True:
        await asyncio.sleep(2)
        _tick()
        await manager.broadcast({"type": "telemetry", "timestamp": datetime.now(timezone.utc).isoformat(), "zones": list(ZONES.values())})


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "model_loaded": MODEL is not None, "model_metrics": MODEL_METRICS}


@app.get("/api/telemetry")
def telemetry() -> dict[str, Any]:
    return {"zones": list(ZONES.values()), "timestamp": datetime.now(timezone.utc).isoformat(), "source": "synthetic demo telemetry"}


@app.websocket("/ws/telemetry")
async def telemetry_socket(websocket: WebSocket) -> None:
    await manager.connect(websocket)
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


@app.post("/api/feedback", status_code=201)
def submit_feedback(feedback: FeedbackInput) -> dict[str, Any]:
    _get_zone(feedback.zone_id)
    entry = feedback.model_dump()
    entry["id"] = len(FEEDBACK) + 1
    entry["timestamp"] = datetime.now(timezone.utc).isoformat()
    FEEDBACK.append(entry)
    return {"status": "recorded", "feedback": entry}


@app.get("/api/feedback")
def feedback_history() -> dict[str, Any]:
    return {"feedback": FEEDBACK}


@app.get("/api/history/{zone_id}")
def historical_data(zone_id: str, hours: int = 12) -> dict[str, Any]:
    if hours < 1 or hours > 168:
        raise HTTPException(status_code=422, detail="hours must be between 1 and 168")
    return _historical(_get_zone(zone_id), hours)


@app.get("/api/anomalies/{zone_id}")
def anomalies(zone_id: str) -> dict[str, Any]:
    history = _historical(_get_zone(zone_id))
    return {"zone_id": zone_id, "count": history["anomaly_count"], "anomalies": history["anomalies"]}


@app.post("/api/simulate/overload")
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
