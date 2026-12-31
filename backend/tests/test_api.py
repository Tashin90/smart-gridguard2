from fastapi.testclient import TestClient

from app.main import app


def test_health_and_prediction_explanations():
    with TestClient(app) as client:
        assert client.get("/api/health").json()["status"] == "ok"
        result = client.get("/api/prediction/east")
        assert result.status_code == 200
        prediction = result.json()
        assert 0 <= prediction["overload_probability"] <= 1
        assert prediction["risk_level"] in {"low", "elevated", "high", "critical"}
        contributions = prediction["explanations"]
        assert contributions
        assert abs(sum(item["contribution_pct"] for item in contributions) - 100) < 0.2


def test_recommendation_scenarios_feedback_and_unknown_zone():
    with TestClient(app) as client:
        recommendation = client.get("/api/recommendation/north").json()
        assert len(recommendation["scenarios"]) == 3
        assert recommendation["requires_operator_approval"] is True
        feedback = client.post("/api/feedback", json={
            "zone_id": "north",
            "recommendation": recommendation["action"],
            "decision": "accepted",
            "note": "Test decision",
        })
        assert feedback.status_code == 201
        assert client.get("/api/prediction/unknown").status_code == 404


def test_overload_injection_and_history():
    with TestClient(app) as client:
        before = client.get("/api/telemetry").json()["zones"]
        east_before = next(zone for zone in before if zone["id"] == "east")["load_pct"]
        result = client.post("/api/simulate/overload", json={"zone_id": "east"})
        assert result.status_code == 200
        assert result.json()["zone"]["load_pct"] > east_before
        history = client.get("/api/history/east").json()
        assert len(history["points"]) == 48
        assert history["anomaly_count"] > 0
        anomalies = client.get("/api/anomalies/east")
        assert anomalies.status_code == 200
        assert anomalies.json()["count"] > 0
        assert client.get("/api/history/east?hours=0").status_code == 422


def test_model_metadata_and_feedback_rejection():
    with TestClient(app) as client:
        model = client.get("/api/model")
        assert model.status_code == 200
        assert model.json()["features"]
        response = client.post("/api/feedback", json={
            "zone_id": "south",
            "recommendation": "Test recommendation",
            "decision": "rejected",
        })
        assert response.status_code == 201
        assert response.json()["feedback"]["decision"] == "rejected"


def test_websocket_starts_with_zone_snapshot():
    with TestClient(app) as client:
        with client.websocket_connect("/ws/telemetry") as websocket:
            message = websocket.receive_json()
            assert message["type"] == "telemetry"
            assert {zone["id"] for zone in message["zones"]} == {"north", "east", "south", "west"}


def test_security_headers_request_id_and_health_metadata():
    with TestClient(app) as client:
        response = client.get("/api/health")
        assert response.status_code == 200
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-request-id"]
        body = response.json()
        assert body["version"]
        assert body["environment"]
        assert client.get("/healthz").status_code == 200


def test_input_validation_rejects_blank_and_oversized_fields():
    with TestClient(app) as client:
        blank = client.post("/api/feedback", json={
            "zone_id": "north", "recommendation": "   ", "decision": "accepted",
        })
        assert blank.status_code == 422
        bad_zone = client.post("/api/simulate/overload", json={"zone_id": "North Zone!"})
        assert bad_zone.status_code == 422
        assert client.get("/api/history/east?hours=169").status_code == 422


def test_api_key_required_when_configured(monkeypatch):
    monkeypatch.setenv("GRIDGUARD_API_KEY", "test-secret")
    payload = {"zone_id": "north", "recommendation": "Review reserve", "decision": "accepted"}
    with TestClient(app) as client:
        assert client.post("/api/feedback", json=payload).status_code == 401
        assert client.post(
            "/api/feedback", json=payload, headers={"X-API-Key": "wrong"}
        ).status_code == 401
        assert client.post(
            "/api/feedback", json=payload, headers={"X-API-Key": "test-secret"}
        ).status_code == 201


def test_rate_limit_on_mutating_endpoints(monkeypatch):
    from app import main

    monkeypatch.setenv("GRIDGUARD_RATE_LIMIT_PER_MINUTE", "2")
    main._RATE_LIMIT_STATE.clear()
    payload = {"zone_id": "south", "recommendation": "Hold reserve", "decision": "rejected"}
    with TestClient(app) as client:
        assert client.post("/api/feedback", json=payload).status_code == 201
        assert client.post("/api/feedback", json=payload).status_code == 201
        assert client.post("/api/feedback", json=payload).status_code == 429
    main._RATE_LIMIT_STATE.clear()
