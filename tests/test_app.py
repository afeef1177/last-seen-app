"""End-to-end + domain tests. Demo data is fictional; simulated model
output must stay labelled. One test per critical problem included."""
import io
import os
import tempfile

os.environ["LAST_SEEN_DATA"] = tempfile.mkdtemp(prefix="last-seen-test-")

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import config, domain
from app.api import app

CASE = "LS-DEMO-001"


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def auth(client):
    tok = client.post("/api/login", json={"username": "coordinator",
                                          "password": "coord123"}).json()["token"]
    return {"Authorization": f"Bearer {tok}"}


def png_bytes(colour=(180, 40, 40), size=(120, 160)):
    buf = io.BytesIO()
    Image.new("RGB", size, colour).save(buf, format="PNG")
    return buf.getvalue()


# ------------------------------------------------------------------ basics
def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_auth_required_and_roles(client, auth):
    assert client.get("/api/dashboard").status_code == 401
    assert client.post("/api/login", json={"username": "coordinator",
                                           "password": "wrong"}).status_code == 401
    tok = client.post("/api/login", json={"username": "viewer",
                                          "password": "view123"}).json()["token"]
    r = client.post("/api/cameras", headers={"Authorization": f"Bearer {tok}"},
                    json={"id": "CAM-X", "name": "x", "organization": "y",
                          "lat": 0, "lng": 0})
    assert r.status_code == 403  # viewer is read-only


def test_dashboard_computed_from_db(client, auth):
    d = client.get("/api/dashboard", headers=auth).json()
    assert d["cameras_total"] == 10 and d["cameras_available"] == 8
    assert d["candidates"] >= 20 and d["frames_processed"] > 0
    assert d["coverage_gaps"] > 0


# ------------------------------------------------------------------- cases
def test_case_creation_optional_fields(client, auth):
    r = client.post("/api/cases", headers=auth, json={"title": "Test case"})
    assert r.status_code == 201
    case = r.json()
    assert case["last_seen_date"] is None and case["reference_camera_id"] is None
    dup = client.post("/api/cases", headers=auth,
                      json={"id": case["id"], "title": "dup"})
    assert dup.status_code == 409


def test_reference_image_upload_and_validation(client, auth):
    case = client.post("/api/cases", headers=auth,
                       json={"title": "Image case"}).json()
    bad = client.post(f"/api/cases/{case['id']}/reference-image", headers=auth,
                      files={"file": ("x.gif", b"GIF89a", "image/gif")})
    assert bad.status_code == 422
    not_img = client.post(f"/api/cases/{case['id']}/reference-image", headers=auth,
                          files={"file": ("x.png", b"not an image", "image/png")})
    assert not_img.status_code == 422
    ok = client.post(f"/api/cases/{case['id']}/reference-image", headers=auth,
                     files={"file": ("ref.png", png_bytes(), "image/png")})
    assert ok.status_code == 200
    body = ok.json()
    assert body["quality"]["width"] == 120                      # real Pillow analysis
    assert body["quality"]["dominant_colours"][0]["name"] == "red"
    assert body["profile"]["simulated"] is True                 # labelled simulation
    assert "height" in body["profile"]["body"]                  # unknown, not invented


def test_profile_correction(client, auth):
    r = client.put(f"/api/cases/{CASE}/profile", headers=auth,
                   json={"profile": {"clothing": {"upper": {"colour": "red"}}}})
    assert r.status_code == 200
    assert r.json()["profile"]["manually_corrected_by"] == "coordinator"


# ----------------------------------------------------------------- cameras
def test_camera_crud(client, auth):
    cam = {"id": "CAM-T1", "name": "Test Cam", "organization": "Test Org",
           "lat": 23.81, "lng": 90.41, "area": "Test", "offset_minutes": 5,
           "clock_reliability": 0.7}
    assert client.post("/api/cameras", headers=auth, json=cam).status_code == 201
    assert client.post("/api/cameras", headers=auth, json=cam).status_code == 409
    cam["status"] = "unavailable"
    r = client.put("/api/cameras/CAM-T1", headers=auth, json=cam)
    assert r.json()["status"] == "unavailable"
    r = client.post("/api/cameras/CAM-T1/toggle-availability", headers=auth)
    assert r.json()["status"] == "available"
    assert client.delete("/api/cameras/CAM-T1", headers=auth).status_code == 200
    bad = client.post("/api/cameras", headers=auth,
                      json={**cam, "id": "CAM-T2", "lat": 999})
    assert bad.status_code == 422


# ------------------------------------------------------------- video / jobs
def test_video_upload_processing_and_retry(client, auth):
    bad = client.post(f"/api/cases/{CASE}/videos", headers=auth,
                      data={"camera_id": "CAM-01"},
                      files={"file": ("x.txt", b"hello", "text/plain")})
    assert bad.status_code == 422
    ok = client.post(f"/api/cases/{CASE}/videos", headers=auth,
                     data={"camera_id": "CAM-01", "base_time": "2026-12-12T18:00"},
                     files={"file": ("sample.mp4", b"\x00" * 2048, "video/mp4")})
    assert ok.status_code == 201
    assert ok.json()["simulated"] is True and ok.json()["candidates"]
    jobs = client.get(f"/api/jobs?case_id={CASE}", headers=auth).json()
    failed = [j for j in jobs if j["status"] == "failed"]
    assert failed, "seed must include a failed job for retry demonstration"
    r = client.post(f"/api/jobs/{failed[0]['id']}/retry", headers=auth)
    assert r.json()["status"] == "completed"


# ----------------------------------------------------------------- scoring
def test_scoring_calculation():
    cfg, w = config.scoring_cfg(), config.weights()
    obs = {"condition": "day", "evidence_quality": 1.0,
           **{f"{f}_score": 1.0 for f in domain.FACTORS}}
    assert domain.score_observation(obs, w, cfg)["score"] == 1.0
    obs2 = {**obs, "clothing_score": None}  # missing factor must not punish
    assert domain.score_observation(obs2, w, cfg)["score"] == 1.0


def test_candidates_ranked_with_breakdown(client, auth):
    cands = client.get(f"/api/cases/{CASE}/candidates", headers=auth).json()["candidates"]
    assert cands[0]["id"] == "OBS-01"
    assert cands[0]["scored"]["breakdown"]["clothing"]["value"] > 0.9
    assert all("interval" in c["scored"] for c in cands)


# ------------------------------------------- six critical problems (tests)
def test_problem1_clothing_change_reranks(client, auth):
    std = client.get(f"/api/cases/{CASE}/candidates", headers=auth).json()["candidates"]
    ci = client.post(f"/api/cases/{CASE}/matching", headers=auth,
                     json={"mode": "clothing_independent"}).json()["candidates"]
    rank = lambda lst: next(o["rank"] for o in lst if o["id"] == "OBS-07")
    assert rank(ci) < rank(std)
    obs07 = next(o for o in ci if o["id"] == "OBS-07")
    assert "capped" in obs07["scored"]["confidence"]


def test_problem2_night_colour_downweighted():
    cfg, w = config.scoring_cfg(), config.weights()
    base = {"evidence_quality": 0.8, "clothing_score": 0.9, "colour_score": 0.1,
            "body_score": 0.9, "embedding_score": 0.9, "pose_score": 0.8,
            "consistency_score": 0.8}
    day = domain.score_observation({**base, "condition": "day"}, w, cfg)
    night = domain.score_observation({**base, "condition": "ir"}, w, cfg)
    assert night["score"] > day["score"]  # grey IR jacket must not count against
    assert night["breakdown"]["colour"]["weight"] < day["breakdown"]["colour"]["weight"]


def test_problem3_viewpoint_pose_tolerance(client, auth):
    cands = client.get(f"/api/cases/{CASE}/candidates", headers=auth).json()["candidates"]
    back = next(o for o in cands if o["id"] == "OBS-06")
    assert back["viewpoint"] == "back"
    assert any("viewpoint" in r for r in back["scored"]["reasons"])
    assert back["rank"] <= 8  # still ranked credibly despite back/IR view


def test_problem4_lookalikes_separated(client, auth):
    cands = client.get(f"/api/cases/{CASE}/candidates", headers=auth).json()["candidates"]
    rank = {o["id"]: o["rank"] for o in cands}
    for lookalike in ("OBS-08", "OBS-09", "OBS-10", "OBS-11"):
        assert rank[lookalike] > rank["OBS-06"]  # below whole true track
    tracks = client.get(f"/api/cases/{CASE}/tracks", headers=auth).json()["tracks"]
    main = tracks[0]["observation_ids"]
    assert main == ["OBS-01", "OBS-02", "OBS-03", "OBS-04", "OBS-05", "OBS-06"]


def test_problem5_coverage_gaps_and_recommendations(client, auth):
    routes = client.get(f"/api/cases/{CASE}/routes", headers=auth).json()
    assert routes["coverage_gaps"], "south-east gap must be detected"
    recs = client.get(f"/api/cases/{CASE}/recommendations",
                      headers=auth).json()["recommendations"]
    assert any(r["location_id"].startswith("GAP-") for r in recs)
    assert all("why" in r and "uncertainty" in r for r in recs)


def test_problem6_timestamp_correction_and_impossible(client, auth):
    ta = client.get(f"/api/cases/{CASE}/time-analysis", headers=auth).json()
    impossible = [p for p in ta["pairs"] if p["verdict"] == "impossible"]
    assert any({p["from"], p["to"]} == {"OBS-12", "OBS-13"} for p in impossible)
    assert impossible[0]["alternatives"]  # flagged with alternatives, not deleted
    # OBS-03 claimed 17:03 on +47min camera -> adjusted 16:16, fits main track
    cands = client.get(f"/api/cases/{CASE}/candidates", headers=auth).json()["candidates"]
    obs03 = next(o for o in cands if o["id"] == "OBS-03")
    assert obs03["adjusted_time"].startswith("2026-12-12T16:16")


def test_timestamp_correction_unit():
    from datetime import datetime
    adj, lo, hi = domain.adjusted_interval(datetime(2026, 12, 12, 17, 3), 47, 0.35)
    assert adj.hour == 16 and adj.minute == 16
    assert lo < adj < hi


def test_route_feasibility_possible_and_impossible():
    cfg = config.movement_cfg()
    cam_a = {"lat": 23.800, "lng": 90.400, "offset_minutes": 0, "clock_reliability": 0.99}
    cam_b = {"lat": 23.806, "lng": 90.406, "offset_minutes": 0, "clock_reliability": 0.99}
    ok = domain.feasibility({"claimed_time": "2026-12-12T15:52:00"}, cam_a,
                            {"claimed_time": "2026-12-12T16:07:00"}, cam_b, cfg)
    assert ok["verdict"] == "plausible"
    far = {"lat": 23.838, "lng": 90.400, "offset_minutes": 0, "clock_reliability": 0.99}
    bad = domain.feasibility({"claimed_time": "2026-12-12T16:10:00"}, far,
                             {"claimed_time": "2026-12-12T16:09:00"},
                             {"lat": 23.806, "lng": 90.388, "offset_minutes": 0,
                              "clock_reliability": 0.99}, cfg)
    assert bad["verdict"] == "impossible" and bad["alternatives"]


# ------------------------------------------------------- verification/report
def test_human_verification_workflow(client, auth):
    r = client.post(f"/api/cases/{CASE}/candidates/OBS-07/decision", headers=auth,
                    json={"decision": "verify_investigation",
                          "notes": "clothing-change hypothesis"})
    assert r.json()["status"] == "investigation"
    no_reason = client.post(f"/api/cases/{CASE}/candidates/OBS-14/decision",
                            headers=auth, json={"decision": "reject"})
    assert no_reason.status_code == 422
    audit = client.get(f"/api/cases/{CASE}/audit", headers=auth).json()
    assert any(d["observation_id"] == "OBS-07" for d in audit["decisions"])
    assert audit["audit_logs"]


def test_reports(client, auth):
    csv_r = client.get(f"/api/cases/{CASE}/report.csv", headers=auth)
    assert csv_r.status_code == 200 and "OBS-01" in csv_r.text
    html_r = client.get(f"/api/cases/{CASE}/report.html", headers=auth)
    assert html_r.status_code == 200
    assert "Limitations" in html_r.text and "DEMO DATA" in html_r.text


def test_next_location_ranking(client, auth):
    recs = client.get(f"/api/cases/{CASE}/recommendations",
                      headers=auth).json()["recommendations"]
    assert recs and recs[0]["rank"] == 1
    assert recs == sorted(recs, key=lambda r: r["value"], reverse=True)
    assert all(r["suggested_action"] for r in recs)


def test_ui_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "LAST SEEN" in r.text
