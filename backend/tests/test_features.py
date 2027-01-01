"""Tests for the unique-features suite endpoints (no network access)."""

import pytest
from fastapi.testclient import TestClient

from app import main
from app.main import app


@pytest.fixture(autouse=True)
def _clear_state():
    main._WEATHER_CACHE.clear()
    main._RATE_LIMIT_STATE.clear()
    yield
    main._WEATHER_CACHE.clear()
    main._RATE_LIMIT_STATE.clear()


def test_digital_twin_zones_links_and_solar():
    with TestClient(app) as client:
        body = client.get("/api/digital-twin").json()
    assert {zone["id"] for zone in body["zones"]} == {"north", "east", "south", "west"}
    assert len(body["links"]) == 5
    for zone in body["zones"]:
        assert 0 <= zone["x"] <= 100 and 0 <= zone["y"] <= 100
        assert zone["current_mw"] > 0
        assert 0 <= zone["solar_mw"] <= zone["solar_capacity_mw"]
        assert zone["risk_level"] in {"low", "elevated", "high", "critical"}
    for link in body["links"]:
        assert link["flow_mw"] > 0 and link["utilization_pct"] > 0
    assert body["total_load_mw"] > 0


def test_carbon_tracker_mix_and_savings():
    with TestClient(app) as client:
        body = client.get("/api/carbon").json()
    assert abs(sum(source["share_pct"] for source in body["sources"]) - 100) < 1.0
    assert body["total_tco2_per_hour"] > 0
    assert 0 < body["intensity_kg_per_kwh"] < 1.5
    assert 0 <= body["renewable_share_pct"] <= 100
    assert len(body["series_24h"]) == 24
    assert "synthetic" in body["note"]


def test_bd_predictor_falls_back_without_network(monkeypatch):
    def _boom(city):
        raise OSError("network down")

    monkeypatch.setattr(main, "_fetch_weather", _boom)
    with TestClient(app) as client:
        body = client.get("/api/bd/load-shedding").json()
    assert {city["id"] for city in body["cities"]} == {
        "dhaka", "chattogram", "khulna", "rajshahi", "sylhet",
    }
    for city in body["cities"]:
        assert city["weather_source"] == "seasonal-estimate"
        assert 0 <= city["probability"] <= 1
        assert len(city["windows"]) == 12
        assert city["peak_window"]["probability"] >= city["windows"][0]["probability"] - 1


def test_bd_predictor_uses_live_weather_when_available(monkeypatch):
    def _fake(city):
        return {
            "current": {"temperature_2m": 36.5, "relative_humidity_2m": 78},
            "hourly": {
                "time": [f"2027-01-01T{hour:02d}:00" for hour in range(24)]
                + [f"2027-01-02T{hour:02d}:00" for hour in range(24)],
                "temperature_2m": [36.5] * 48,
                "relative_humidity_2m": [78] * 48,
            },
        }

    monkeypatch.setattr(main, "_fetch_weather", _fake)
    with TestClient(app) as client:
        body = client.get("/api/bd/load-shedding").json()
    dhaka = next(city for city in body["cities"] if city["id"] == "dhaka")
    assert dhaka["weather_source"] == "open-meteo-live"
    assert dhaka["temperature_c"] == 36.5
    # Hot + humid evening demand must exceed the cool-weather base demand.
    assert dhaka["current_demand_mw"] > main.BD_CITIES["dhaka"]["base_demand_mw"] * 0.9


def test_what_if_temperature_and_outage_raise_risk():
    with TestClient(app) as client:
        calm = client.post("/api/what-if", json={"zone_id": "east"}).json()
        stressed = client.post("/api/what-if", json={
            "zone_id": "east", "temperature_delta_c": 6,
            "plant_outage_mw": 120, "load_growth_pct": 10,
        }).json()
        assert client.post("/api/what-if", json={
            "zone_id": "east", "temperature_delta_c": 99,
        }).status_code == 422
        assert client.post("/api/what-if", json={"zone_id": "nope"}).status_code == 404
    assert stressed["after"]["load_pct"] > calm["after"]["load_pct"]
    assert stressed["after"]["overload_probability"] >= calm["after"]["overload_probability"]
    assert len(stressed["series"]) == 12
    assert stressed["verdict"] in {"stable", "stressed", "critical"}


def test_self_healing_reroutes_and_reports_unserved():
    with TestClient(app) as client:
        body = client.post("/api/self-healing/simulate", json={"zone_id": "east"}).json()
        assert client.post(
            "/api/self-healing/simulate", json={"zone_id": "bad zone!"}
        ).status_code == 422
    assert body["fault_zone_id"] == "east"
    assert [step["phase"] for step in body["steps"]] == [
        "detect", "isolate", "reroute", "stabilize", "restore",
    ]
    assert body["restored_mw"] + body["unserved_mw"] == pytest.approx(body["fault_load_mw"], abs=0.2)
    assert 0 < body["restored_pct"] <= 100
    assert body["after"]["east"]["load_pct"] == 0
    assert body["reroutes"] and all(route["from"] == "east" for route in body["reroutes"])


def test_copilot_answers_in_banglish_and_english(monkeypatch):
    monkeypatch.setattr(main, "_fetch_weather", lambda city: (_ for _ in ()).throw(OSError()))
    with TestClient(app) as client:
        banglish = client.post("/api/copilot", json={
            "question": "East zone e risk keno beshi?",
        }).json()
        english = client.post("/api/copilot", json={
            "question": "Why is the overload risk high and what should the operator do?",
            "zone_id": "east",
        }).json()
        shedding = client.post("/api/copilot", json={
            "question": "Ajke Dhaka te load shedding hobe ki?",
        }).json()
        assert client.post("/api/copilot", json={"question": "  "}).status_code == 422
        assert client.post("/api/copilot", json={
            "question": "status?", "zone_id": "unknown",
        }).status_code == 404
    assert banglish["language"] == "banglish"
    assert banglish["zone_id"] == "east"
    assert "East Industrial" in banglish["answer"]
    assert banglish["data"]["top_drivers"]
    assert english["language"] == "en"
    assert english["intent"] == "recommendation"
    assert shedding["intent"] == "load_shedding"
    assert "Dhaka" in shedding["answer"]
