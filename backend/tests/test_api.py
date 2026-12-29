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
