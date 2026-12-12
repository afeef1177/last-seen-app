"""Pure domain logic for LAST SEEN.

No framework, DB, HTTP or ML imports here. Everything in this module is
deterministic and unit-testable: multi-factor scoring with reliability
weighting, interval timestamps, movement feasibility, track building,
coverage-gap detection and next-location recommendation.

Design commitments (TECHNICAL_DESIGN.md):
- Never declare identity: outputs are ranked candidates with uncertainty.
- Never silently discard: impossibility flags, it does not delete.
- Absence of evidence is not evidence of absence: missing/unreliable
  factors contribute ~0 instead of counting against a candidate.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta

EARTH_R_M = 6_371_000.0
FACTORS = ("clothing", "colour", "body", "embedding", "pose", "consistency")


# ---------------------------------------------------------------- geography
def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R_M * math.asin(math.sqrt(a))


def travel_time_range_s(distance_m: float, modes: dict, detour: float = 1.3) -> dict:
    """Per-mode [min_s, max_s] travel time for a straight-line distance.

    Straight-line distance is inflated by a detour factor to approximate
    network distance (roads are not straight lines; barriers exist).
    """
    eff = distance_m * detour
    out = {}
    for mode, (lo, hi) in modes.items():
        out[mode] = (eff / hi, eff / lo)  # fastest .. slowest
    return out


# --------------------------------------------------------------------- time
def parse_time(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def adjusted_interval(claimed: datetime, offset_minutes: float,
                      clock_reliability: float) -> tuple[datetime, datetime, datetime]:
    """Return (adjusted, earliest, latest).

    Camera clock model: claimed = true + offset, so true = claimed - offset.
    Uncertainty half-width grows as reliability falls: a perfectly anchored
    clock still gets +-2 min; an unanchored one gets up to +-60 min.
    """
    adjusted = claimed - timedelta(minutes=offset_minutes)
    half_min = 2.0 + (1.0 - max(0.0, min(1.0, clock_reliability))) * 58.0
    return adjusted, adjusted - timedelta(minutes=half_min), adjusted + timedelta(minutes=half_min)


# ------------------------------------------------------------------ scoring
def effective_weights(weights: dict, condition: str, mode: str, cfg: dict) -> dict:
    """Weights after condition/mode adjustment (Problems 1 and 2)."""
    w = dict(weights)
    if condition in ("night", "ir"):
        w["colour"] = w.get("colour", 0) * cfg.get("night_colour_weight_factor", 0.05)
    elif condition == "dusk":
        w["colour"] = w.get("colour", 0) * cfg.get("dusk_colour_weight_factor", 0.4)
    if mode == "clothing_independent":
        # Problem 1: clothing may have changed. Zero clothing evidence and
        # lean on body / embedding / pose / consistency instead.
        w["clothing"] = 0.0
        w["colour"] = 0.0
    return w


def score_observation(obs: dict, weights: dict, cfg: dict,
                      mode: str = "standard") -> dict:
    """Reliability-weighted multi-factor score in [0,1] with an interval.

    obs factor fields: <factor>_score in [0,1] or None if unavailable.
    obs reliabilities: dict factor -> [0,1] (defaults from evidence quality).
    """
    condition = obs.get("condition", "day")
    w = effective_weights(weights, condition, mode, cfg)
    rel = obs.get("reliabilities") or {}
    eq = obs.get("evidence_quality", 0.7)
    num = den = 0.0
    breakdown = {}
    for f in FACTORS:
        val = obs.get(f"{f}_score")
        r = rel.get(f, eq)
        if val is None or w.get(f, 0) <= 0:
            breakdown[f] = {"value": val, "weight": round(w.get(f, 0), 3),
                            "reliability": round(r, 2), "contribution": None,
                            "note": "unavailable or zero-weighted in this mode/condition"}
            continue
        contrib = w[f] * r * val
        num += contrib
        den += w[f] * r
        breakdown[f] = {"value": round(val, 3), "weight": round(w[f], 3),
                        "reliability": round(r, 2), "contribution": round(contrib, 4)}
    score = (num / den) if den > 0 else 0.0
    # Uncertainty widens when evidence is weak / factors are missing.
    present = sum(1 for f in FACTORS if breakdown[f]["contribution"] is not None)
    uncertainty = 0.05 + 0.25 * (1 - eq) + 0.04 * (len(FACTORS) - present)
    if mode == "clothing_independent":
        # Ranking uses the body/embedding score; *confidence* is what is
        # reduced (capped at medium, wider interval), per Problem 1.
        uncertainty += 0.10
    lo = max(0.0, score - uncertainty)
    hi = min(1.0, score + uncertainty)
    confidence = "high" if score >= 0.75 and eq >= 0.6 else \
        "medium" if score >= 0.5 else "low"
    if mode == "clothing_independent" and confidence == "high":
        confidence = "medium (capped: clothing evidence unavailable)"
    reasons = []
    ranked = sorted((f for f in FACTORS if breakdown[f]["contribution"] is not None),
                    key=lambda f: breakdown[f]["contribution"], reverse=True)
    for f in ranked[:2]:
        reasons.append(f"{f} agreement {breakdown[f]['value']:.2f} "
                       f"(weight {breakdown[f]['weight']}, reliability {breakdown[f]['reliability']})")
    if condition in ("night", "ir"):
        reasons.append("night/IR footage: colour factor auto-downweighted (colour is unreliable in the dark)")
    if mode == "clothing_independent":
        reasons.append("clothing-independent mode: clothing evidence ignored, confidence capped — "
                       "match rests on body/embedding/pose only")
    if obs.get("viewpoint") in ("back", "high_angle"):
        reasons.append(f"{obs['viewpoint']} viewpoint: pose compatibility carries wider tolerance")
    return {"score": round(score, 4), "interval": [round(lo, 4), round(hi, 4)],
            "confidence": confidence, "breakdown": breakdown, "reasons": reasons,
            "mode": mode, "condition": condition}


# --------------------------------------------------------------- feasibility
def feasibility(obs_a: dict, cam_a: dict, obs_b: dict, cam_b: dict,
                movement_cfg: dict) -> dict:
    """Could the same child have produced observation A then B?

    Uses interval timestamps (clock offsets + uncertainty). Verdicts:
    plausible / suspicious / impossible — but 'impossible' never deletes a
    candidate; it flags it with alternative explanations (Problem 6).
    """
    ta, tb = parse_time(obs_a.get("claimed_time")), parse_time(obs_b.get("claimed_time"))
    dist = haversine_m(cam_a["lat"], cam_a["lng"], cam_b["lat"], cam_b["lng"])
    modes = movement_cfg["modes"]
    detour = movement_cfg.get("network_detour_factor", 1.3)
    tt = travel_time_range_s(dist, modes, detour)
    base = {"distance_m": round(dist), "effective_distance_m": round(dist * detour),
            "travel_time_s": {m: [round(lo), round(hi)] for m, (lo, hi) in tt.items()}}
    if ta is None or tb is None:
        return {**base, "verdict": "unknown", "probability": 0.5,
                "explanation": "Missing timestamp(s): ordering cannot be tested. "
                               "Candidate kept; clock anchoring recommended.",
                "alternatives": ["obtain timestamp or footage-internal ordering"]}
    adj_a, lo_a, hi_a = adjusted_interval(ta, cam_a.get("offset_minutes", 0),
                                          cam_a.get("clock_reliability", 0.5))
    adj_b, lo_b, hi_b = adjusted_interval(tb, cam_b.get("offset_minutes", 0),
                                          cam_b.get("clock_reliability", 0.5))
    dt_nominal = (adj_b - adj_a).total_seconds()
    dt_min = (lo_b - hi_a).total_seconds()   # shortest possible gap
    dt_max = (hi_b - lo_a).total_seconds()   # longest possible gap
    base.update({"adjusted_a": adj_a.isoformat(), "adjusted_b": adj_b.isoformat(),
                 "dt_nominal_s": round(dt_nominal),
                 "dt_interval_s": [round(dt_min), round(dt_max)]})
    if dist < 30:  # same place: only ordering matters
        ok = dt_max >= 0
        return {**base, "verdict": "plausible" if ok else "suspicious",
                "probability": 0.9 if ok else 0.3,
                "explanation": "Same location; only time ordering tested.",
                "alternatives": [] if ok else ["clock offset larger than modelled"]}
    # Best mode = the one whose travel-time range best overlaps dt interval.
    best_mode, best_prob = None, 0.0
    for mode, (tlo, thi) in tt.items():
        overlap = max(0.0, min(dt_max, thi) - max(dt_min, tlo))
        span = max(1.0, dt_max - dt_min)
        prob = min(1.0, overlap / span + (0.35 if tlo <= dt_nominal <= thi else 0.0))
        if prob > best_prob:
            best_mode, best_prob = mode, prob
    fastest = min(lo for lo, _ in tt.values())
    if dt_max < fastest:
        verdict, prob = "impossible", 0.02
        expl = (f"Even with clock uncertainty, at most {dt_max/60:.0f} min is available but the "
                f"fastest mode needs {fastest/60:.0f} min for {dist:.0f} m. Flagged, NOT discarded.")
        alts = ["the two observations are different children (lookalikes)",
                "a camera clock offset is larger than modelled — re-anchor the clock",
                "a camera location in the registry is wrong",
                "footage was mislabelled by its owner"]
    elif best_prob >= 0.45:
        verdict, prob = "plausible", round(best_prob, 3)
        expl = (f"{dist:.0f} m in a nominal {dt_nominal/60:.0f} min is consistent with "
                f"{best_mode} travel after clock-offset correction.")
        alts = []
    else:
        verdict, prob = "suspicious", round(max(best_prob, 0.1), 3)
        expl = (f"{dist:.0f} m with nominal gap {dt_nominal/60:.0f} min is only weakly "
                f"consistent (best mode: {best_mode}). Kept, down-weighted.")
        alts = ["clock offset error", "vehicle/transit movement",
                "different children", "long stop en route"]
    return {**base, "verdict": verdict, "probability": prob, "best_mode": best_mode,
            "explanation": expl, "alternatives": alts}


def visual_similarity(a: dict, b: dict, mode: str = "standard") -> float:
    """Mean agreement of shared visual factors between two observations.
    In clothing-independent mode clothing is ignored (Problem 1)."""
    factors = ("body", "embedding") if mode == "clothing_independent" \
        else ("clothing", "body", "embedding")
    vals = []
    for f in factors:
        va, vb = a.get(f"{f}_score"), b.get(f"{f}_score")
        if va is not None and vb is not None:
            vals.append(1.0 - abs(va - vb))
    return sum(vals) / len(vals) if vals else 0.0


# -------------------------------------------------------------------- tracks
def build_tracks(observations: list[dict], cameras: dict, weights: dict,
                 cfg: dict, movement_cfg: dict, mode: str = "standard") -> list[dict]:
    """Link observations into candidate tracks (hypotheses, not identities).

    Edge exists when visual similarity is decent and movement is not
    impossible. Tracks are connected components ordered by adjusted time.
    """
    obs = [o for o in observations if o.get("status") != "rejected"]
    for o in obs:
        cam = cameras.get(o["camera_id"], {})
        t = parse_time(o.get("claimed_time"))
        o["_adjusted"] = (adjusted_interval(t, cam.get("offset_minutes", 0),
                                            cam.get("clock_reliability", 0.5))[0]
                          if t else None)
        o["_scored"] = score_observation(o, weights, cfg, mode)
    parent = {o["id"]: o["id"] for o in obs}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    edges = []
    ordered = sorted(obs, key=lambda o: o["_adjusted"] or datetime.max)
    for i, a in enumerate(ordered):
        for b in ordered[i + 1:]:
            if a["camera_id"] == b["camera_id"]:
                continue
            sim = visual_similarity(a, b, mode)
            if sim < 0.88:
                continue
            # Body/embedding must individually agree: prevents weak
            # observations bridging lookalikes into the main track.
            if abs((a.get("body_score") or 0) - (b.get("body_score") or 0)) > 0.08:
                continue
            if abs((a.get("embedding_score") or 0) - (b.get("embedding_score") or 0)) > 0.08:
                continue
            if sim < 0.93 and min(a["_scored"]["score"], b["_scored"]["score"]) < 0.65:
                continue
            if a["_adjusted"] and b["_adjusted"]:
                gap_h = abs((b["_adjusted"] - a["_adjusted"]).total_seconds()) / 3600
                if gap_h > 4:
                    continue
            feas = feasibility(a, cameras[a["camera_id"]], b, cameras[b["camera_id"]],
                               movement_cfg)
            if feas["verdict"] == "impossible" or feas["probability"] < 0.25:
                edges.append({"from": a["id"], "to": b["id"], "similarity": round(sim, 3),
                              "feasibility": feas, "linked": False})
                continue
            parent[find(a["id"])] = find(b["id"])
            edges.append({"from": a["id"], "to": b["id"], "similarity": round(sim, 3),
                          "feasibility": feas, "linked": True})
    groups: dict[str, list[dict]] = {}
    for o in ordered:
        groups.setdefault(find(o["id"]), []).append(o)
    tracks = []
    for members in groups.values():
        scores = [m["_scored"]["score"] for m in members]
        consistency_bonus = min(0.12, 0.04 * (len(members) - 1))
        track_score = min(1.0, sum(scores) / len(scores) + consistency_bonus)
        statuses = {m.get("status", "unverified") for m in members}
        state = ("confirmed" if "confirmed" in statuses else
                 "investigation" if "investigation" in statuses else
                 "possible" if track_score >= cfg.get("review_threshold", 0.45)
                 else "unverified")
        tracks.append({
            "observation_ids": [m["id"] for m in members],
            "camera_ids": [m["camera_id"] for m in members],
            "score": round(track_score, 4),
            "state": state,
            "first_seen": members[0]["_adjusted"].isoformat() if members[0]["_adjusted"] else None,
            "last_seen": members[-1]["_adjusted"].isoformat() if members[-1]["_adjusted"] else None,
            "direction": _direction(members, cameras),
            "observations": [{k: v for k, v in m.items() if not k.startswith("_")}
                             | {"scored": m["_scored"],
                                "adjusted_time": m["_adjusted"].isoformat() if m["_adjusted"] else None}
                             for m in members],
        })
    tracks.sort(key=lambda t: t["score"], reverse=True)
    for i, t in enumerate(tracks, 1):
        t["track_id"] = f"TRK-{i:02d}"
        t["rank"] = i
    return tracks


def _direction(members: list[dict], cameras: dict) -> str:
    if len(members) < 2:
        return "unknown (single observation)"
    a = cameras[members[0]["camera_id"]]
    b = cameras[members[-1]["camera_id"]]
    dlat, dlng = b["lat"] - a["lat"], b["lng"] - a["lng"]
    if abs(dlat) < 1e-4 and abs(dlng) < 1e-4:
        return "no net movement"
    ns = "north" if dlat > 0 else "south"
    ew = "east" if dlng > 0 else "west"
    if abs(dlat) > 2 * abs(dlng):
        return ns
    if abs(dlng) > 2 * abs(dlat):
        return ew
    return f"{ns}-{ew}"


# ------------------------------------------------------------- coverage gaps
def coverage_gaps(cameras: list[dict], cell_m: float = 900.0,
                  cover_radius_m: float = 900.0) -> list[dict]:
    """Grid cells over the camera bounding box with no available camera nearby.

    Problem 5: absence of cameras is mapped, not ignored.
    """
    if not cameras:
        return []
    lats = [c["lat"] for c in cameras]
    lngs = [c["lng"] for c in cameras]
    lat_step = cell_m / 111_320.0
    lng_step = cell_m / (111_320.0 * max(0.2, math.cos(math.radians(sum(lats) / len(lats)))))
    gaps = []
    lat = min(lats) - lat_step / 2
    while lat <= max(lats) + lat_step / 2:
        lng = min(lngs) - lng_step / 2
        while lng <= max(lngs) + lng_step / 2:
            nearest = min((haversine_m(lat, lng, c["lat"], c["lng"]), c)
                          for c in cameras)
            nearest_avail = min(
                ((haversine_m(lat, lng, c["lat"], c["lng"]), c)
                 for c in cameras if c.get("status") == "available"),
                default=(float("inf"), None))
            if nearest_avail[0] > cover_radius_m:
                gaps.append({"lat": round(lat, 6), "lng": round(lng, 6),
                             "nearest_camera_m": round(nearest[0]),
                             "nearest_available_m": (round(nearest_avail[0])
                                                     if nearest_avail[1] else None),
                             "nearest_camera_id": nearest[1]["id"]})
            lng += lng_step
        lat += lat_step
    return gaps


# ------------------------------------------------------------- recommendations
def recommendations(observations: list[dict], cameras: dict, weights: dict,
                    cfg: dict, movement_cfg: dict,
                    processed_camera_ids: set | None = None) -> list[dict]:
    """Ranked next-look actions. Never claims the child's actual location.

    Value ≈ belief (distance-decayed from latest credible observation,
    boosted by candidate evidence) × overwrite urgency ÷ responder cost.
    Negative evidence: cameras already processed with no candidate reduce
    the value of re-searching their area.
    """
    processed_camera_ids = processed_camera_ids or set()
    scored = []
    for o in observations:
        if o.get("status") == "rejected":
            continue
        s = score_observation(o, weights, cfg)
        cam = cameras.get(o["camera_id"], {})
        t = parse_time(o.get("claimed_time"))
        adj = (adjusted_interval(t, cam.get("offset_minutes", 0),
                                 cam.get("clock_reliability", 0.5))[0] if t else None)
        scored.append((o, s, adj))
    strong = [(o, s, t) for o, s, t in scored if s["score"] >= 0.65 and t]
    credible = strong or [(o, s, t) for o, s, t in scored
                          if s["score"] >= cfg.get("review_threshold", 0.45) and t]
    recs = []
    if credible:
        anchor_o, anchor_s, anchor_t = max(credible, key=lambda x: x[2])
        anchor_cam = cameras[anchor_o["camera_id"]]
        latest_t = max(t for _, _, t in credible)
        for cam in cameras.values():
            dist = haversine_m(anchor_cam["lat"], anchor_cam["lng"], cam["lat"], cam["lng"])
            belief = math.exp(-dist / 2500.0) * (0.4 + 0.6 * anchor_s["score"])
            evidence = [o["id"] for o, s, t in credible if o["camera_id"] == cam["id"]]
            if evidence:
                belief *= 1.35
            negative = cam["id"] in processed_camera_ids and not evidence
            if negative:
                belief *= 0.35
            urgency = 1.0
            if cam.get("retention_hours"):
                urgency = 1.0 + max(0.0, (72 - cam["retention_hours"]) / 72.0)
            cost = 1.0 if cam.get("status") == "available" else 1.8
            value = belief * urgency / cost
            if cam["id"] == anchor_cam["id"]:
                action = "Re-examine footage after last credible observation; request later time window"
                why = "Camera of the most recent credible observation — the search re-anchors here."
            elif negative:
                action = "Low priority: footage already processed with no candidate (negative evidence)"
                why = "Processed footage produced no candidate, reducing belief along this route."
            elif cam.get("status") != "available":
                action = "Contact owner / canvass area: camera unavailable, coverage hole"
                why = "Unavailable camera inside the plausible movement area."
            else:
                action = "Request footage for the window after the last credible observation"
                why = (f"{dist:.0f} m from last credible observation; reachable within the "
                       f"elapsed window at walking/vehicle speeds.")
            recs.append({
                "location_id": f"REC-{cam['id']}", "lat": cam["lat"], "lng": cam["lng"],
                "camera_ids": [cam["id"]], "supporting_observations": evidence,
                "why": why, "confidence": round(min(0.95, belief), 3),
                "uncertainty": round(min(0.95, 1 - belief + (0.15 if negative else 0)), 3),
                "suggested_action": action, "value": round(value, 4),
                "distance_from_anchor_m": round(dist),
                "anchor_observation": anchor_o["id"],
                "anchor_time": anchor_t.isoformat(),
            })
    # Coverage-gap recommendations (Problem 5).
    for i, gap in enumerate(coverage_gaps(list(cameras.values()))[:4], 1):
        recs.append({
            "location_id": f"GAP-{i:02d}", "lat": gap["lat"], "lng": gap["lng"],
            "camera_ids": [gap["nearest_camera_id"]], "supporting_observations": [],
            "why": (f"No available camera within {gap['nearest_available_m']} m. "
                    "Absence of footage here is not evidence the child did not pass."),
            "confidence": 0.3, "uncertainty": 0.8,
            "suggested_action": "Physical search / canvass owners (shops, buses, doorbells) for footage",
            "value": 0.22, "distance_from_anchor_m": None,
            "anchor_observation": None, "anchor_time": None,
        })
    recs.sort(key=lambda r: r["value"], reverse=True)
    for i, r in enumerate(recs, 1):
        r["rank"] = i
    return recs
