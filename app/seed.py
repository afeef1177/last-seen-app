"""Demo seed data. EVERYTHING here is fictional and labelled DEMO DATA.
No real child, no real incident, no real camera. Candidate factor scores
are simulated inputs; all ranking/feasibility/recommendation results are
computed by the real domain logic from these records.
"""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw

from . import db

CAMERAS = [
    # id, name, org, lat, lng, area, status, offset_min, clock_rel, night_vision, type, retention_h
    ("CAM-01", "Market Gate", "City Traffic Authority", 23.8000, 90.4000, "Central Market", "available", 0, 0.95, 0, "fixed", 72),
    ("CAM-02", "School Crossing", "School District", 23.8060, 90.4060, "School Zone", "available", 3, 0.80, 0, "fixed", 48),
    ("CAM-03", "Bus Terminal", "Metro Transit", 23.8120, 90.4120, "Transit Hub", "available", 47, 0.35, 1, "ptz", 24),
    ("CAM-04", "Pharmacy Corner", "Private Retail Group", 23.8180, 90.4180, "Retail Row", "available", -6, 0.70, 0, "fixed", 36),
    ("CAM-05", "Hospital Entrance", "Hospital Trust", 23.8240, 90.4240, "Hospital District", "available", 2, 0.85, 1, "fixed", 96),
    ("CAM-06", "Riverside Walk", "City Traffic Authority", 23.8300, 90.4300, "Riverside", "available", 9, 0.60, 1, "ir", 72),
    ("CAM-07", "North Market", "Private Retail Group", 23.8060, 90.3880, "North Market", "available", 0, 0.99, 0, "fixed", 24),
    ("CAM-08", "Stadium Gate", "Metro Transit", 23.7940, 90.4180, "Stadium", "unavailable", 12, 0.40, 0, "fixed", 24),
    ("CAM-09", "Old Town Junction", "City Traffic Authority", 23.7920, 90.3920, "Old Town", "restricted", -18, 0.50, 0, "fixed", 48),
    ("CAM-10", "Depot Yard", "Metro Transit", 23.8380, 90.4000, "Depot", "available", 1, 0.99, 1, "ptz", 120),
]
# Note the south-east quadrant has no cameras at all: a deliberate
# coverage gap (Problem 5). CAM-03's clock is +47 min fast (Problem 6).

# id, camera, claimed_time, condition, viewpoint,
# clothing, colour, body, embedding, pose, consistency, evidence_quality, status, note
OBSERVATIONS = [
    # --- main candidate track: day -> dusk -> night -> IR (Problems 2, 3)
    ("OBS-01", "CAM-01", "2026-12-12T15:52:00", "day", "front", .93, .90, .88, .91, .85, .80, .92, "possible", "DEMO: strong match near reference camera"),
    ("OBS-02", "CAM-02", "2026-12-12T16:04:00", "day", "side", .90, .86, .87, .88, .78, .82, .88, "possible", "DEMO: school crossing, similar clothing"),
    ("OBS-03", "CAM-03", "2026-12-12T17:03:00", "day", "front", .89, .84, .86, .87, .80, .79, .85, "possible", "DEMO: claimed 17:03 but camera clock is +47 min fast; adjusted 16:16 fits the track (Problem 6)"),
    ("OBS-04", "CAM-04", "2026-12-12T16:31:00", "dusk", "side", .87, .72, .86, .85, .76, .81, .80, "possible", "DEMO: dusk, colour less reliable"),
    ("OBS-05", "CAM-05", "2026-12-12T16:52:00", "night", "front", .84, .30, .85, .83, .74, .80, .74, "possible", "DEMO: night footage, colour factor auto-downweighted (Problem 2)"),
    ("OBS-06", "CAM-06", "2026-12-12T17:14:00", "ir", "back", .70, .10, .84, .80, .55, .78, .66, "possible", "DEMO: infrared back view; colour absent, pose tolerance widened (Problems 2+3)"),
    # --- clothing-change candidate (Problem 1)
    ("OBS-07", "CAM-05", "2026-12-12T17:05:00", "night", "side", .22, .18, .90, .88, .82, .70, .78, "unverified", "DEMO: clothing does not match but body/embedding do — possible clothing change (Problem 1). Rises in clothing-independent mode"),
    # --- similar-clothing lookalikes (Problem 4): clothing high, body/embedding low
    ("OBS-08", "CAM-07", "2026-12-12T15:58:00", "day", "front", .91, .89, .41, .38, .70, .30, .85, "unverified", "DEMO: lookalike in similar clothing; body/embedding separate it (Problem 4)"),
    ("OBS-09", "CAM-02", "2026-12-12T16:01:00", "day", "front", .90, .87, .45, .42, .72, .28, .86, "unverified", "DEMO: school-uniform lookalike (Problem 4)"),
    ("OBS-10", "CAM-07", "2026-12-12T16:20:00", "day", "side", .88, .85, .39, .35, .66, .25, .82, "unverified", "DEMO: lookalike, no feasible track"),
    ("OBS-11", "CAM-04", "2026-12-12T16:44:00", "dusk", "front", .86, .70, .44, .40, .68, .30, .76, "unverified", "DEMO: lookalike at dusk"),
    # --- impossible-travel pair (Problem 6): same minute, ~3.7 km apart,
    #     both clocks well anchored -> flagged impossible, never deleted
    ("OBS-12", "CAM-10", "2026-12-12T16:10:00", "day", "front", .78, .76, .74, .72, .75, .40, .84, "unverified", "DEMO: strong visual match far north"),
    ("OBS-13", "CAM-07", "2026-12-12T16:09:00", "day", "front", .79, .77, .75, .73, .74, .40, .84, "unverified", "DEMO: near-identical match same minute ~3.7 km away — impossible travel, flagged with alternatives (Problem 6)"),
    # --- weak / partial observations (kept, low rank: never silently discarded)
    ("OBS-14", "CAM-02", "2026-12-12T15:47:00", "day", "high_angle", .55, .52, .60, .50, .40, .35, .48, "unverified", "DEMO: high-angle partial view, low evidence quality (Problem 3)"),
    ("OBS-15", "CAM-04", "2026-12-12T17:02:00", "night", "back", .48, .20, .62, .58, .45, .38, .52, "unverified", "DEMO: night back view, weak"),
    ("OBS-16", "CAM-01", "2026-12-12T15:44:00", "day", "side", .66, .63, .58, .55, .60, .45, .70, "unverified", "DEMO: earlier weak candidate near reference"),
    ("OBS-17", "CAM-10", "2026-12-12T17:40:00", "night", "front", .60, .25, .66, .62, .70, .42, .68, "unverified", "DEMO: late night candidate at depot"),
    ("OBS-18", "CAM-06", "2026-12-12T17:31:00", "ir", "side", .58, .08, .72, .70, .60, .55, .60, "unverified", "DEMO: later IR candidate beyond last track point"),
    ("OBS-19", "CAM-03", "2026-12-12T17:52:00", "dusk", "front", .64, .50, .60, .57, .65, .36, .66, "unverified", "DEMO: claimed 17:52, adjusted 17:05 (mis-clocked camera)"),
    ("OBS-20", "CAM-05", "2026-12-12T15:57:00", "day", "front", .35, .33, .30, .28, .55, .20, .80, "rejected", "DEMO: already rejected by reviewer (audit trail example)"),
]

JOBS = [
    # camera, filename, status, frames, persons, candidates, error
    ("CAM-01", "demo_market_gate_1540-1610.mp4", "completed", 4500, 132, 2, None),
    ("CAM-02", "demo_school_crossing_1540-1630.mp4", "completed", 7500, 486, 3, None),
    ("CAM-03", "demo_bus_terminal_export.mp4", "completed", 5400, 298, 2, None),
    ("CAM-04", "demo_pharmacy_corner.mp4", "completed", 3900, 87, 3, None),
    ("CAM-05", "demo_hospital_entrance_night.mp4", "completed", 6300, 64, 4, None),
    ("CAM-06", "demo_riverside_ir.mp4", "completed", 4200, 41, 2, None),
    ("CAM-07", "demo_north_market.mp4", "completed", 5100, 203, 3, None),
    ("CAM-10", "demo_depot_yard.mp4", "failed", 0, 0, 0,
     "DEMO: container probe failed (simulated) — retry available"),
]

CROP_COLOURS = {"day": (178, 44, 44), "dusk": (150, 60, 50),
                "night": (90, 70, 80), "ir": (170, 170, 170)}


def _synthetic_crop(path: Path, label: str, condition: str, jacket: tuple) -> None:
    """Abstract synthetic figure — clearly not a real child photograph."""
    img = Image.new("RGB", (240, 320), (18, 24, 38) if condition != "ir" else (30, 30, 30))
    d = ImageDraw.Draw(img)
    d.ellipse([95, 35, 145, 85], fill=(210, 180, 150) if condition != "ir" else (200, 200, 200))
    d.rectangle([80, 90, 160, 195], fill=jacket)                 # torso / jacket
    d.rectangle([88, 195, 115, 285], fill=(40, 45, 70))          # legs
    d.rectangle([125, 195, 152, 285], fill=(40, 45, 70))
    d.rectangle([160, 100, 190, 180], fill=(30, 90, 160))        # backpack
    d.text((8, 296), label, fill=(255, 210, 90))
    img.save(path)


def seed_if_empty() -> None:
    db.init_db()
    if db.row("SELECT id FROM cases LIMIT 1"):
        return
    for username, pw, role in [("coordinator", "coord123", "coordinator"),
                               ("reviewer", "review123", "reviewer"),
                               ("viewer", "view123", "viewer")]:
        db.execute("INSERT OR IGNORE INTO users(username,password_hash,role) VALUES(?,?,?)",
                   (username, db.hash_password(pw), role))
    for cam in CAMERAS:
        db.execute(
            "INSERT INTO cameras(id,name,organization,lat,lng,area,status,offset_minutes,"
            "clock_reliability,night_vision,type,retention_hours,is_demo,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1,?)",
            (*cam[:6], cam[6], cam[7], cam[8], cam[9], cam[10], cam[11], db.now()))
        db.execute("INSERT OR IGNORE INTO organizations(name) VALUES(?)", (cam[2],))
    db.execute(
        "INSERT INTO cases(id,title,status,created_at,last_seen_date,last_seen_time,"
        "reference_camera_id,reference_location,notes,is_demo,created_by) "
        "VALUES('LS-DEMO-001','DEMO CASE — fictional search exercise','open',?,"
        "'2026-12-12','15:40','CAM-01','Central Market (fictional)',"
        "'DEMO DATA: entirely fictional. No real child or incident.',1,'coordinator')",
        (db.now(),))
    crops = db.DATA_DIR / "crops"
    crops.mkdir(parents=True, exist_ok=True)
    ref_path = crops / "demo_reference.png"
    _synthetic_crop(ref_path, "DEMO REFERENCE - SYNTHETIC", "day", (178, 44, 44))
    from . import imaging
    quality = imaging.analyse_image(ref_path.read_bytes())
    profile = {
        "simulated": True,
        "method": "SIMULATED attributes (demo) + REAL dominant colours (Pillow)",
        "clothing": {"upper": {"type": "jacket", "colour": "red", "pattern": "plain", "reliability": 0.85},
                     "lower": {"type": "trousers", "colour": "dark blue", "reliability": 0.8},
                     "footwear": {"type": "shoes", "colour": "white", "reliability": 0.6},
                     "accessories": {"bag": "blue backpack", "reliability": 0.75}},
        "body": {"proportion_ratios": {"head_to_body": 0.19, "leg_to_torso": 0.95},
                 "height": "unknown (one frame, no scale reference — not invented)",
                 "reliability": 0.6},
        "viewpoint": "front",
        "note": "DEMO profile. Age/gender/exact height are NOT inferred.",
    }
    db.execute(
        "INSERT INTO reference_images(case_id,filename,path,sha256,width,height,"
        "quality_json,profile_json,created_at) VALUES('LS-DEMO-001','demo_reference.png',"
        "?,?,?,?,?,?,?)",
        (str(ref_path), quality["sha256"], quality["width"], quality["height"],
         json.dumps(quality), json.dumps(profile), db.now()))
    for cam_id, fname, status, frames, persons, cands, err in JOBS:
        steps = [{"step": s, "status": "done" if status == "completed" else "failed",
                  "simulated": True}
                 for s in ("probe", "frame_extraction", "person_detection",
                           "feature_extraction", "candidate_generation")]
        db.execute(
            "INSERT INTO processing_jobs(case_id,camera_id,filename,status,steps_json,log,"
            "frames_processed,persons_detected,candidates_generated,error,simulated,"
            "created_at,updated_at) VALUES('LS-DEMO-001',?,?,?,?,?,?,?,?,?,1,?,?)",
            (cam_id, fname, status, json.dumps(steps),
             "DEMO job. Detection SIMULATED (no model in this environment).",
             frames, persons, cands, err, db.now(), db.now()))
    for (oid, cam, t, cond, view, cloth, colour, body, emb, pose, cons, eq,
         status, note) in OBSERVATIONS:
        crop = crops / f"{oid.lower()}.png"
        jacket = CROP_COLOURS[cond] if cloth > 0.5 else (70, 110, 70)
        _synthetic_crop(crop, f"DEMO {oid}", cond, jacket)
        db.execute(
            "INSERT INTO observations(id,case_id,camera_id,claimed_time,condition,viewpoint,"
            "clothing_score,colour_score,body_score,embedding_score,pose_score,"
            "consistency_score,reliabilities_json,attributes_json,crop_path,"
            "evidence_quality,status,is_demo,source) VALUES(?,'LS-DEMO-001',?,?,?,?,?,?,?,?,"
            "?,?,?,?,?,?,?,1,'demo-seed (simulated attributes)')",
            (oid, cam, t, cond, view, cloth, colour, body, emb, pose, cons,
             json.dumps({"colour": 0.9 if cond == "day" else 0.3, "pose": 0.5 if view in ("back", "high_angle") else 0.85}),
             json.dumps({"note": note, "simulated": True}), str(crop), eq, status))
    db.execute(
        "INSERT INTO decisions(case_id,observation_id,reviewer,decision,reason,notes,created_at) "
        "VALUES('LS-DEMO-001','OBS-20','reviewer','reject','clothing and body both inconsistent',"
        "'DEMO audit example',?)", (db.now(),))
    db.audit("system", "seed_demo_data", "LS-DEMO-001",
             "DEMO DATA seeded: 10 fictional cameras, 20 observations, 8 jobs")
