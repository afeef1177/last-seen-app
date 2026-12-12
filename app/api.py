"""LAST SEEN API. Decision support only: no endpoint declares identity.
Simulated model output is labelled SIMULATED everywhere it appears."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import (Depends, FastAPI, File, Form, Header, HTTPException,
                     Request, UploadFile)
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from pydantic import BaseModel

from . import adapters, config, db, domain, imaging, seed

ROOT = Path(__file__).resolve().parent.parent
app = FastAPI(title="LAST SEEN — Missing Child Search Intelligence",
              description="Decision support for responders. Never declares identity. "
                          "Demo data and simulated model output are labelled.")


@app.on_event("startup")
def _startup():
    seed.seed_if_empty()


# ---------------------------------------------------------------------- auth
class Login(BaseModel):
    username: str
    password: str


def current_user(authorization: str | None = Header(None)) -> dict:
    token = authorization.removeprefix("Bearer ").strip() if authorization else None
    user = db.user_for_token(token)
    if not user:
        raise HTTPException(401, "login required (demo: coordinator/coord123)")
    return user


def require_write(user: dict = Depends(current_user)) -> dict:
    if user["role"] == "viewer":
        raise HTTPException(403, "viewer role is read-only")
    return user


@app.get("/health")
def health():
    db.init_db()
    return {"status": "ok", "service": "last-seen",
            "demo_data_labelled": True, "simulated_models_labelled": True}


@app.post("/api/login")
def login(body: Login):
    u = db.row("SELECT * FROM users WHERE username=?", (body.username,))
    if not u or u["password_hash"] != db.hash_password(body.password):
        raise HTTPException(401, "invalid credentials")
    token = db.create_session(body.username)
    db.audit(body.username, "login", "auth", f"role={u['role']}")
    return {"token": token, "username": body.username, "role": u["role"],
            "note": "DEMO authentication for prototype use"}


# ------------------------------------------------------------------ helpers
def cameras_dict() -> dict:
    return {c["id"]: c for c in db.rows("SELECT * FROM cameras")}


def case_or_404(case_id: str) -> dict:
    case = db.row("SELECT * FROM cases WHERE id=?", (case_id,))
    if not case:
        raise HTTPException(404, f"case {case_id} not found")
    return case


def observations(case_id: str) -> list[dict]:
    return [db.obs_from_row(r) for r in
            db.rows("SELECT * FROM observations WHERE case_id=? ORDER BY claimed_time",
                    (case_id,))]


def scored_candidates(case_id: str, mode: str = "standard",
                      weights: dict | None = None) -> list[dict]:
    cfg = config.scoring_cfg()
    w = weights or config.weights()
    cams = cameras_dict()
    out = []
    for o in observations(case_id):
        s = domain.score_observation(o, w, cfg, mode)
        cam = cams.get(o["camera_id"], {})
        t = domain.parse_time(o.get("claimed_time"))
        adj = (domain.adjusted_interval(t, cam.get("offset_minutes", 0),
                                        cam.get("clock_reliability", 0.5))
               if t else (None, None, None))
        out.append({**o, "camera_name": cam.get("name"), "area": cam.get("area"),
                    "lat": cam.get("lat"), "lng": cam.get("lng"),
                    "adjusted_time": adj[0].isoformat() if adj[0] else None,
                    "time_interval": [adj[1].isoformat() if adj[1] else None,
                                      adj[2].isoformat() if adj[2] else None],
                    "clock_offset_minutes": cam.get("offset_minutes"),
                    "clock_reliability": cam.get("clock_reliability"),
                    "crop_url": f"/media/crops/{Path(o['crop_path']).name}"
                    if o.get("crop_path") else None,
                    "scored": s})
    out.sort(key=lambda x: x["scored"]["score"], reverse=True)
    for i, o in enumerate(out, 1):
        o["rank"] = i
    return out


# ---------------------------------------------------------------- dashboard
@app.get("/api/dashboard")
def dashboard(user: dict = Depends(current_user)):
    cams = db.rows("SELECT * FROM cameras")
    jobs = db.rows("SELECT * FROM processing_jobs")
    obs = db.rows("SELECT * FROM observations")
    cfg = config.scoring_cfg()
    high = 0
    for case in db.rows("SELECT id FROM cases"):
        high += sum(1 for o in scored_candidates(case["id"])
                    if o["scored"]["score"] >= cfg["high_priority_threshold"]
                    and o["status"] != "rejected")
    by_condition: dict[str, int] = {}
    for o in obs:
        by_condition[o["condition"]] = by_condition.get(o["condition"], 0) + 1
    score_buckets = [0] * 5
    for case in db.rows("SELECT id FROM cases"):
        for o in scored_candidates(case["id"]):
            score_buckets[min(4, int(o["scored"]["score"] * 5))] += 1
    return {
        "cameras_total": len(cams),
        "cameras_available": sum(1 for c in cams if c["status"] == "available"),
        "cameras_unavailable": sum(1 for c in cams if c["status"] != "available"),
        "organisations": len({c["organization"] for c in cams}),
        "frames_processed": sum(j["frames_processed"] for j in jobs),
        "persons_detected": sum(j["persons_detected"] for j in jobs),
        "candidates": len(obs),
        "high_priority": high,
        "cases_open": db.row("SELECT COUNT(*) n FROM cases WHERE status='open'")["n"],
        "jobs": {"total": len(jobs),
                 "completed": sum(1 for j in jobs if j["status"] == "completed"),
                 "failed": sum(1 for j in jobs if j["status"] == "failed"),
                 "processing": sum(1 for j in jobs if j["status"] == "processing")},
        "candidates_by_condition": by_condition,
        "score_distribution": score_buckets,
        "recent_activity": db.rows(
            "SELECT * FROM audit_logs ORDER BY id DESC LIMIT 10"),
        "recent_observations": db.rows(
            "SELECT id,case_id,camera_id,claimed_time,condition,status FROM observations "
            "ORDER BY claimed_time DESC LIMIT 8"),
        "coverage_gaps": len(domain.coverage_gaps(cams)),
        "note": "All statistics computed from database records. DEMO records are fictional.",
    }


# --------------------------------------------------------------------- cases
class CaseIn(BaseModel):
    id: str | None = None
    title: str
    last_seen_date: str | None = None
    last_seen_time: str | None = None
    reference_camera_id: str | None = None
    reference_location: str | None = None
    notes: str | None = None


@app.get("/api/cases")
def list_cases(user: dict = Depends(current_user)):
    return db.rows("SELECT * FROM cases ORDER BY created_at DESC")


@app.post("/api/cases", status_code=201)
def create_case(body: CaseIn, user: dict = Depends(require_write)):
    case_id = body.id or f"LS-{uuid.uuid4().hex[:8].upper()}"
    if not re.fullmatch(r"[A-Za-z0-9_-]{3,40}", case_id):
        raise HTTPException(422, "case id must be 3-40 chars [A-Za-z0-9_-]")
    if db.row("SELECT id FROM cases WHERE id=?", (case_id,)):
        raise HTTPException(409, f"case {case_id} already exists")
    if body.reference_camera_id and not db.row(
            "SELECT id FROM cameras WHERE id=?", (body.reference_camera_id,)):
        raise HTTPException(422, "reference_camera_id does not exist")
    db.execute(
        "INSERT INTO cases(id,title,created_at,last_seen_date,last_seen_time,"
        "reference_camera_id,reference_location,notes,is_demo,created_by) "
        "VALUES(?,?,?,?,?,?,?,?,0,?)",
        (case_id, body.title, db.now(), body.last_seen_date, body.last_seen_time,
         body.reference_camera_id, body.reference_location, body.notes,
         user["username"]))
    db.audit(user["username"], "create_case", case_id, body.title)
    return db.row("SELECT * FROM cases WHERE id=?", (case_id,))


@app.get("/api/cases/{case_id}")
def get_case(case_id: str, user: dict = Depends(current_user)):
    case = case_or_404(case_id)
    ref = db.row("SELECT * FROM reference_images WHERE case_id=? ORDER BY id DESC",
                 (case_id,))
    if ref:
        ref = {**ref, "quality": json.loads(ref.pop("quality_json") or "{}"),
               "profile": json.loads(ref.pop("profile_json") or "{}"),
               "image_url": f"/media/crops/{Path(ref['path']).name}"}
    return {**case, "reference": ref,
            "observation_count": db.row(
                "SELECT COUNT(*) n FROM observations WHERE case_id=?", (case_id,))["n"]}


@app.post("/api/cases/{case_id}/reference-image")
async def upload_reference(case_id: str, file: UploadFile = File(...),
                           user: dict = Depends(require_write)):
    case_or_404(case_id)
    ext = Path(file.filename or "").suffix.lower()
    if ext not in config.load()["uploads"]["image_extensions"]:
        raise HTTPException(422, "only JPG/JPEG/PNG reference images are accepted")
    data = await file.read()
    if len(data) > config.load()["uploads"]["max_image_bytes"]:
        raise HTTPException(413, "image too large (max 10 MB)")
    if not data:
        raise HTTPException(422, "empty file")
    try:
        quality = imaging.analyse_image(data)
    except Exception:
        raise HTTPException(422, "file is not a readable image")
    dest = db.DATA_DIR / "crops" / f"ref_{case_id}_{uuid.uuid4().hex[:8]}{ext}"
    dest.write_bytes(data)
    profile = adapters.reference_attributes(quality["sha256"],
                                            quality["dominant_colours"])
    db.execute(
        "INSERT INTO reference_images(case_id,filename,path,sha256,width,height,"
        "quality_json,profile_json,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (case_id, file.filename, str(dest), quality["sha256"], quality["width"],
         quality["height"], json.dumps(quality), json.dumps(profile), db.now()))
    db.audit(user["username"], "upload_reference_image", case_id,
             f"{file.filename} sha256={quality['sha256'][:12]}")
    return {"case_id": case_id, "quality": quality, "profile": profile,
            "image_url": f"/media/crops/{dest.name}",
            "honesty": "Quality/colours REAL (Pillow). Clothing/body attributes "
                       "SIMULATED — correct them manually before searching."}


class ProfileCorrection(BaseModel):
    profile: dict


@app.put("/api/cases/{case_id}/profile")
def correct_profile(case_id: str, body: ProfileCorrection,
                    user: dict = Depends(require_write)):
    case_or_404(case_id)
    ref = db.row("SELECT * FROM reference_images WHERE case_id=? ORDER BY id DESC",
                 (case_id,))
    if not ref:
        raise HTTPException(404, "no reference image analysed yet")
    profile = {**body.profile, "manually_corrected_by": user["username"],
               "corrected_at": db.now()}
    db.execute("UPDATE reference_images SET profile_json=? WHERE id=?",
               (json.dumps(profile), ref["id"]))
    db.audit(user["username"], "correct_profile", case_id, "manual correction saved")
    return {"case_id": case_id, "profile": profile}


# ------------------------------------------------------------------- cameras
class CameraIn(BaseModel):
    id: str
    name: str
    organization: str
    lat: float
    lng: float
    area: str = ""
    status: str = "available"
    timezone: str = "Asia/Dhaka"
    offset_minutes: float = 0
    clock_reliability: float = 0.5
    night_vision: bool = False
    type: str = "fixed"
    retention_hours: float | None = None


def _validate_camera(c: CameraIn):
    if c.status not in ("available", "unavailable", "restricted"):
        raise HTTPException(422, "status must be available/unavailable/restricted")
    if not (-90 <= c.lat <= 90 and -180 <= c.lng <= 180):
        raise HTTPException(422, "lat/lng out of range")
    if not (0 <= c.clock_reliability <= 1):
        raise HTTPException(422, "clock_reliability must be 0..1")


@app.get("/api/cameras")
def list_cameras(user: dict = Depends(current_user)):
    cams = db.rows("SELECT * FROM cameras ORDER BY id")
    for c in cams:
        c["jobs"] = db.row("SELECT COUNT(*) n FROM processing_jobs WHERE camera_id=?",
                           (c["id"],))["n"]
        c["observations"] = db.row(
            "SELECT COUNT(*) n FROM observations WHERE camera_id=?", (c["id"],))["n"]
    return cams


@app.post("/api/cameras", status_code=201)
def create_camera(body: CameraIn, user: dict = Depends(require_write)):
    _validate_camera(body)
    if db.row("SELECT id FROM cameras WHERE id=?", (body.id,)):
        raise HTTPException(409, f"camera {body.id} already exists")
    db.execute(
        "INSERT INTO cameras(id,name,organization,lat,lng,area,status,timezone,"
        "offset_minutes,clock_reliability,night_vision,type,retention_hours,is_demo,"
        "created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,0,?)",
        (body.id, body.name, body.organization, body.lat, body.lng, body.area,
         body.status, body.timezone, body.offset_minutes, body.clock_reliability,
         int(body.night_vision), body.type, body.retention_hours, db.now()))
    db.execute("INSERT OR IGNORE INTO organizations(name) VALUES(?)", (body.organization,))
    db.audit(user["username"], "create_camera", body.id, body.name)
    return db.row("SELECT * FROM cameras WHERE id=?", (body.id,))


@app.put("/api/cameras/{camera_id}")
def update_camera(camera_id: str, body: CameraIn, user: dict = Depends(require_write)):
    _validate_camera(body)
    if not db.row("SELECT id FROM cameras WHERE id=?", (camera_id,)):
        raise HTTPException(404, "camera not found")
    db.execute(
        "UPDATE cameras SET name=?,organization=?,lat=?,lng=?,area=?,status=?,"
        "timezone=?,offset_minutes=?,clock_reliability=?,night_vision=?,type=?,"
        "retention_hours=? WHERE id=?",
        (body.name, body.organization, body.lat, body.lng, body.area, body.status,
         body.timezone, body.offset_minutes, body.clock_reliability,
         int(body.night_vision), body.type, body.retention_hours, camera_id))
    db.audit(user["username"], "update_camera", camera_id,
             f"status={body.status} offset={body.offset_minutes}min")
    return db.row("SELECT * FROM cameras WHERE id=?", (camera_id,))


@app.post("/api/cameras/{camera_id}/toggle-availability")
def toggle_camera(camera_id: str, user: dict = Depends(require_write)):
    cam = db.row("SELECT * FROM cameras WHERE id=?", (camera_id,))
    if not cam:
        raise HTTPException(404, "camera not found")
    new = "unavailable" if cam["status"] == "available" else "available"
    db.execute("UPDATE cameras SET status=? WHERE id=?", (new, camera_id))
    db.audit(user["username"], "toggle_camera_availability", camera_id, new)
    return db.row("SELECT * FROM cameras WHERE id=?", (camera_id,))


@app.delete("/api/cameras/{camera_id}")
def delete_camera(camera_id: str, user: dict = Depends(require_write)):
    if db.row("SELECT id FROM observations WHERE camera_id=? LIMIT 1", (camera_id,)):
        raise HTTPException(409, "camera has observations; mark unavailable instead")
    db.execute("DELETE FROM cameras WHERE id=?", (camera_id,))
    db.audit(user["username"], "delete_camera", camera_id, "")
    return {"deleted": camera_id}


# ------------------------------------------------------------- video / jobs
def run_job(job_id: int, case_id: str, camera_id: str, filename: str,
            size: int, base_time: str | None) -> dict:
    steps = []
    log = []
    try:
        for step in ("probe", "frame_extraction", "person_detection",
                     "feature_extraction", "candidate_generation"):
            steps.append({"step": step, "status": "done", "simulated": True})
            log.append(f"{step}: done (SIMULATED — no OpenCV/YOLO in this environment)")
        result = adapters.simulate_video_detections(case_id, camera_id, filename,
                                                    size, base_time)
        base = domain.parse_time(base_time) or datetime.now()
        cam = db.row("SELECT * FROM cameras WHERE id=?", (camera_id,))
        created = []
        for i, cand in enumerate(result["candidates"]):
            oid = f"OBS-{uuid.uuid4().hex[:8].upper()}"
            claimed = base + timedelta(minutes=cand["minute_offset"]
                                       + (cam["offset_minutes"] if cam else 0))
            db.execute(
                "INSERT INTO observations(id,case_id,camera_id,job_id,claimed_time,"
                "condition,viewpoint,clothing_score,colour_score,body_score,"
                "embedding_score,pose_score,consistency_score,reliabilities_json,"
                "attributes_json,evidence_quality,status,is_demo,source) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'unverified',0,?)",
                (oid, case_id, camera_id, job_id, claimed.isoformat(),
                 cand["condition"], cand["viewpoint"], cand["clothing_score"],
                 cand["colour_score"], cand["body_score"], cand["embedding_score"],
                 cand["pose_score"], cand["consistency_score"], "{}",
                 json.dumps(cand["attributes"]), cand["evidence_quality"],
                 "video-upload (SIMULATED detection)"))
            created.append(oid)
        db.execute(
            "UPDATE processing_jobs SET status='completed',steps_json=?,log=?,"
            "frames_processed=?,persons_detected=?,candidates_generated=?,error=NULL,"
            "updated_at=? WHERE id=?",
            (json.dumps(steps), "\n".join(log), result["frames_processed"],
             result["persons_detected"], len(created), db.now(), job_id))
        return {"job_id": job_id, "status": "completed", "candidates": created,
                "simulated": True, "method": result["method"]}
    except Exception as exc:  # pragma: no cover
        db.execute("UPDATE processing_jobs SET status='failed',error=?,updated_at=? "
                   "WHERE id=?", (str(exc), db.now(), job_id))
        raise


@app.post("/api/cases/{case_id}/videos", status_code=201)
async def upload_video(case_id: str, camera_id: str = Form(...),
                       base_time: str | None = Form(None),
                       file: UploadFile = File(...),
                       user: dict = Depends(require_write)):
    case_or_404(case_id)
    if not db.row("SELECT id FROM cameras WHERE id=?", (camera_id,)):
        raise HTTPException(422, "camera_id does not exist")
    ext = Path(file.filename or "").suffix.lower()
    if ext not in config.load()["uploads"]["video_extensions"]:
        raise HTTPException(422, "unsupported video type (mp4/mov/avi/mkv/webm)")
    data = await file.read()
    if len(data) > config.load()["uploads"]["max_video_bytes"]:
        raise HTTPException(413, "video too large (max 100 MB)")
    if not data:
        raise HTTPException(422, "empty file")
    dest = db.DATA_DIR / "uploads" / f"{case_id}_{uuid.uuid4().hex[:8]}{ext}"
    dest.write_bytes(data)
    job_id = db.execute(
        "INSERT INTO processing_jobs(case_id,camera_id,filename,status,simulated,"
        "created_at,updated_at) VALUES(?,?,?,'processing',1,?,?)",
        (case_id, camera_id, file.filename, db.now(), db.now()))
    db.audit(user["username"], "upload_video", case_id,
             f"{file.filename} -> {camera_id} sha256={hashlib.sha256(data).hexdigest()[:12]}")
    return run_job(job_id, case_id, camera_id, file.filename, len(data), base_time)


@app.get("/api/jobs")
def list_jobs(case_id: str | None = None, user: dict = Depends(current_user)):
    sql = "SELECT * FROM processing_jobs"
    params = ()
    if case_id:
        sql += " WHERE case_id=?"
        params = (case_id,)
    jobs = db.rows(sql + " ORDER BY id DESC", params)
    for j in jobs:
        j["steps"] = json.loads(j.pop("steps_json") or "[]")
        j["simulated"] = bool(j["simulated"])
    return jobs


@app.post("/api/jobs/{job_id}/retry")
def retry_job(job_id: int, user: dict = Depends(require_write)):
    job = db.row("SELECT * FROM processing_jobs WHERE id=?", (job_id,))
    if not job:
        raise HTTPException(404, "job not found")
    db.execute("UPDATE processing_jobs SET status='processing',error=NULL WHERE id=?",
               (job_id,))
    db.audit(user["username"], "retry_job", str(job_id), job["filename"])
    return run_job(job_id, job["case_id"], job["camera_id"], job["filename"],
                   1_000_000, None)


# ----------------------------------------------------------------- matching
class MatchingIn(BaseModel):
    mode: str = "standard"           # standard | clothing_independent
    weights: dict | None = None


@app.get("/api/config")
def get_config(user: dict = Depends(current_user)):
    return {"scoring": config.scoring_cfg(), "movement": config.load()["movement"],
            "weights_note": "EXPERIMENTAL starting weights, not scientifically validated"}


@app.post("/api/cases/{case_id}/matching")
def matching(case_id: str, body: MatchingIn, user: dict = Depends(current_user)):
    case_or_404(case_id)
    if body.mode not in ("standard", "clothing_independent"):
        raise HTTPException(422, "mode must be standard or clothing_independent")
    weights = {**config.weights(), **(body.weights or {})}
    return {"case_id": case_id, "mode": body.mode, "weights": weights,
            "candidates": scored_candidates(case_id, body.mode, weights),
            "note": "Ranked candidates for human verification. "
                    "No candidate is identified as the missing child."}


@app.get("/api/cases/{case_id}/candidates")
def candidates(case_id: str, mode: str = "standard",
               user: dict = Depends(current_user)):
    case_or_404(case_id)
    return {"case_id": case_id, "mode": mode,
            "candidates": scored_candidates(case_id, mode)}


class DecisionIn(BaseModel):
    decision: str   # verify_investigation | reject | request_evidence | unverified | note
    reason: str = ""
    notes: str = ""


DECISION_STATUS = {"verify_investigation": "investigation", "reject": "rejected",
                   "request_evidence": "unverified", "unverified": "unverified",
                   "note": None, "confirm": "confirmed"}


@app.post("/api/cases/{case_id}/candidates/{obs_id}/decision")
def decide(case_id: str, obs_id: str, body: DecisionIn,
           user: dict = Depends(require_write)):
    case_or_404(case_id)
    obs = db.row("SELECT * FROM observations WHERE id=? AND case_id=?",
                 (obs_id, case_id))
    if not obs:
        raise HTTPException(404, "candidate not found")
    if body.decision not in DECISION_STATUS:
        raise HTTPException(422, f"decision must be one of {list(DECISION_STATUS)}")
    if body.decision == "reject" and not body.reason.strip():
        raise HTTPException(422, "rejecting a candidate requires a reason")
    new_status = DECISION_STATUS[body.decision]
    if new_status:
        db.execute("UPDATE observations SET status=? WHERE id=?", (new_status, obs_id))
    db.execute(
        "INSERT INTO decisions(case_id,observation_id,reviewer,decision,reason,notes,"
        "created_at) VALUES(?,?,?,?,?,?,?)",
        (case_id, obs_id, user["username"], body.decision, body.reason,
         body.notes, db.now()))
    db.audit(user["username"], f"decision:{body.decision}", case_id,
             f"{obs_id} {body.reason}")
    return {"observation_id": obs_id, "decision": body.decision,
            "status": new_status or obs["status"]}


# ------------------------------------------------- tracks / time / routes
@app.get("/api/cases/{case_id}/tracks")
def tracks(case_id: str, mode: str = "standard", user: dict = Depends(current_user)):
    case_or_404(case_id)
    tr = domain.build_tracks(observations(case_id), cameras_dict(),
                             config.weights(), config.scoring_cfg(),
                             config.movement_cfg(), mode)
    return {"case_id": case_id, "mode": mode, "tracks": tr,
            "note": "Tracks are hypotheses, not identities. "
                    "States: confirmed / investigation / possible / unverified / rejected."}


@app.get("/api/cases/{case_id}/time-analysis")
def time_analysis(case_id: str, user: dict = Depends(current_user)):
    case_or_404(case_id)
    cams = cameras_dict()
    obs = observations(case_id)
    pairs = []
    for i, a in enumerate(obs):
        for b in obs[i + 1:]:
            if a["camera_id"] == b["camera_id"]:
                continue
            if domain.visual_similarity(a, b) < 0.5:
                continue
            feas = domain.feasibility(a, cams[a["camera_id"]], b,
                                      cams[b["camera_id"]], config.movement_cfg())
            pairs.append({"from": a["id"], "to": b["id"],
                          "from_camera": a["camera_id"], "to_camera": b["camera_id"],
                          "claimed_a": a["claimed_time"], "claimed_b": b["claimed_time"],
                          "similarity": round(domain.visual_similarity(a, b), 3),
                          **feas})
    pairs.sort(key=lambda p: (p["verdict"] == "impossible", p["probability"]),
               reverse=True)
    clock_table = [{"camera_id": c["id"], "offset_minutes": c["offset_minutes"],
                    "clock_reliability": c["clock_reliability"],
                    "timezone": c["timezone"],
                    "warning": ("large offset — claimed times are misleading until corrected"
                                if abs(c["offset_minutes"]) >= 15 else None)}
                   for c in cams.values()]
    return {"case_id": case_id, "clocks": clock_table, "pairs": pairs,
            "note": "Impossible travel flags a pair with alternative explanations; "
                    "it never auto-discards a candidate."}


@app.get("/api/cases/{case_id}/routes")
def routes(case_id: str, user: dict = Depends(current_user)):
    case_or_404(case_id)
    cams = cameras_dict()
    obs = observations(case_id)
    edges = []
    seen = set()
    for i, a in enumerate(obs):
        for b in obs[i + 1:]:
            key = tuple(sorted((a["camera_id"], b["camera_id"])))
            if key in seen or a["camera_id"] == b["camera_id"]:
                continue
            seen.add(key)
            feas = domain.feasibility(a, cams[a["camera_id"]], b,
                                      cams[b["camera_id"]], config.movement_cfg())
            edges.append({"from_camera": a["camera_id"], "to_camera": b["camera_id"],
                          "distance_m": feas["distance_m"],
                          "travel_time_s": feas["travel_time_s"],
                          "verdict": feas["verdict"],
                          "feasibility_probability": feas["probability"],
                          "confidence": round(
                              (cams[a["camera_id"]]["clock_reliability"]
                               + cams[b["camera_id"]]["clock_reliability"]) / 2, 2)})
    return {"case_id": case_id,
            "nodes": list(cams.values()), "edges": edges,
            "coverage_gaps": domain.coverage_gaps(list(cams.values())),
            "note": "Edges use haversine distance x detour factor (network "
                    "approximation); straight lines are not claimed routes."}


@app.get("/api/cases/{case_id}/recommendations")
def recommendations(case_id: str, user: dict = Depends(current_user)):
    case_or_404(case_id)
    processed = {j["camera_id"] for j in db.rows(
        "SELECT camera_id FROM processing_jobs WHERE case_id=? AND status='completed'",
        (case_id,))}
    recs = domain.recommendations(observations(case_id), cameras_dict(),
                                  config.weights(), config.scoring_cfg(),
                                  config.movement_cfg(), processed)
    return {"case_id": case_id, "recommendations": recs,
            "note": "Ranked places to look next with uncertainty. "
                    "This is NOT the child's confirmed location."}


@app.get("/api/cases/{case_id}/audit")
def audit(case_id: str, user: dict = Depends(current_user)):
    case_or_404(case_id)
    return {"case_id": case_id,
            "decisions": db.rows("SELECT * FROM decisions WHERE case_id=? ORDER BY id",
                                 (case_id,)),
            "audit_logs": db.rows(
                "SELECT * FROM audit_logs WHERE object_ref=? OR object_ref IN "
                "(SELECT id FROM observations WHERE case_id=?) ORDER BY id",
                (case_id, case_id))}


# ------------------------------------------------------------------- reports
@app.get("/api/cases/{case_id}/report.csv")
def report_csv(case_id: str, user: dict = Depends(current_user)):
    case = case_or_404(case_id)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["LAST SEEN case report", case_id, case["title"],
                "DEMO DATA" if case["is_demo"] else ""])
    w.writerow(["rank", "observation", "camera", "claimed_time", "adjusted_time",
                "condition", "viewpoint", "score", "interval", "confidence", "status"])
    for o in scored_candidates(case_id):
        w.writerow([o["rank"], o["id"], o["camera_id"], o["claimed_time"],
                    o["adjusted_time"], o["condition"], o["viewpoint"],
                    o["scored"]["score"], o["scored"]["interval"],
                    o["scored"]["confidence"], o["status"]])
    db.audit(user["username"], "generate_report_csv", case_id, "")
    return PlainTextResponse(buf.getvalue(), media_type="text/csv",
                             headers={"Content-Disposition":
                                      f"attachment; filename={case_id}-report.csv"})


@app.get("/api/cases/{case_id}/report.html", response_class=HTMLResponse)
def report_html(case_id: str, user: dict = Depends(current_user)):
    case = case_or_404(case_id)
    cands = scored_candidates(case_id)
    recs = domain.recommendations(observations(case_id), cameras_dict(),
                                  config.weights(), config.scoring_cfg(),
                                  config.movement_cfg())
    rows = "".join(
        f"<tr><td>{o['rank']}</td><td>{o['id']}</td><td>{o['camera_id']}</td>"
        f"<td>{o['adjusted_time']}</td><td>{o['condition']}</td>"
        f"<td>{o['scored']['score']:.2f}</td><td>{o['scored']['confidence']}</td>"
        f"<td>{o['status']}</td></tr>" for o in cands)
    rec_rows = "".join(
        f"<tr><td>{r['rank']}</td><td>{r['location_id']}</td><td>{r['why']}</td>"
        f"<td>{r['confidence']}</td><td>{r['suggested_action']}</td></tr>"
        for r in recs[:8])
    decisions = db.rows("SELECT * FROM decisions WHERE case_id=? ORDER BY id",
                        (case_id,))
    dec_rows = "".join(
        f"<tr><td>{d['observation_id']}</td><td>{d['decision']}</td>"
        f"<td>{d['reviewer']}</td><td>{d['reason']}</td><td>{d['created_at']}</td></tr>"
        for d in decisions) or "<tr><td colspan=5>No decisions yet</td></tr>"
    db.audit(user["username"], "generate_report_html", case_id, "")
    return f"""<!doctype html><html><head><meta charset="utf-8">
<title>LAST SEEN report {case_id}</title>
<style>body{{font-family:system-ui;margin:2rem;color:#14213d}}
table{{border-collapse:collapse;width:100%;margin:1rem 0}}
td,th{{border:1px solid #ccc;padding:.4rem;text-align:left}}
@media print{{button{{display:none}}}}</style></head><body>
<h1>LAST SEEN — Case Report {case_id}</h1>
<p><b>{case['title']}</b> {'· DEMO DATA (fictional)' if case['is_demo'] else ''}
· Status: {case['status']} · Generated {db.now()}</p>
<p><i>Decision support only. No candidate below is identified as the missing
child. Simulated model outputs are labelled in the application.</i></p>
<button onclick="window.print()">Print / Save as PDF</button>
<h2>Candidate ranking</h2>
<table><tr><th>#</th><th>Observation</th><th>Camera</th><th>Adjusted time</th>
<th>Condition</th><th>Score</th><th>Confidence</th><th>Status</th></tr>{rows}</table>
<h2>Recommended next locations</h2>
<table><tr><th>#</th><th>Location</th><th>Why</th><th>Confidence</th>
<th>Suggested action</th></tr>{rec_rows}</table>
<h2>Human verification</h2>
<table><tr><th>Observation</th><th>Decision</th><th>Reviewer</th><th>Reason</th>
<th>At</th></tr>{dec_rows}</table>
<h2>Limitations</h2>
<ul><li>One reference frame: weak visual evidence; clothing may have changed.</li>
<li>Camera clocks may be wrong; times shown are offset-corrected intervals.</li>
<li>Night/IR footage: colour evidence downweighted.</li>
<li>Coverage gaps mean absence of footage is not evidence of absence.</li>
<li>Scoring weights are experimental and require validation.</li></ul>
</body></html>"""


# --------------------------------------------------------------------- media
@app.get("/media/crops/{name}")
def media(name: str):
    if "/" in name or ".." in name:
        raise HTTPException(404, "not found")
    path = db.DATA_DIR / "crops" / name
    if not path.exists():
        raise HTTPException(404, "not found")
    return FileResponse(path)


@app.get("/", response_class=HTMLResponse)
def index():
    return (ROOT / "ui" / "index.html").read_text()
