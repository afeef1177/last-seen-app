# LAST SEEN — AI-Powered Missing Child Search Intelligence

Decision-support web application for responders searching for a missing child
from **one confirmed camera frame**, across thousands of independently owned
cameras, at an unknown time of day. Design source of truth:
`../last-seen/TECHNICAL_DESIGN.md`.

**Commitments:** the system never declares identity (ranked candidates +
evidence + uncertainty, human confirms); never silently discards a candidate;
demo data is labelled **DEMO DATA**; simulated model output is labelled
**SIMULATED** and never presented as real AI inference.

## Run

```bash
./start.sh
# → http://127.0.0.1:8010/
```

First run creates `.venv`, installs `requirements.txt`, seeds fictional demo
data into `data/last_seen.db` (SQLite). Delete `data/` to reset.

**Demo logins:** `coordinator / coord123` (full), `reviewer / review123`,
`viewer / view123` (read-only). Demo authentication only — replace before any
real deployment.

## Demo walkthrough (2 minutes)

1. Sign in as coordinator → **Dashboard**: stats computed from DB records,
   camera map with coverage gaps.
2. **Candidate Matching**: OBS-01…OBS-06 (day → dusk → night → IR) rank top;
   lookalikes OBS-08…11 sit below. Toggle **clothing-independent mode**:
   OBS-07 (clothing change) jumps from rank 9 to top-5, confidence capped.
3. **Multi-Camera Tracking**: main track OBS-01→06 heading north-east;
   in clothing-independent mode OBS-07 joins it.
4. **Time Analysis**: CAM-03's clock is **+47 min** fast — OBS-03 only fits
   the track after correction. OBS-12/OBS-13 are flagged **impossible travel**
   with alternative explanations (flagged, never deleted).
5. **Map & Routes**: south-east coverage gap; route edges with travel times.
6. **Next-Location Prediction**: ranked next-look actions with why/confidence/
   uncertainty, including canvassing the coverage gap.
7. **Human Verification**: side-by-side reference vs candidates; verify /
   reject (reason required) / request evidence — all audited.
8. **Reports & Audit**: download CSV, printable HTML report (print → PDF),
   full audit log, and a table mapping the six critical problems to demos.
9. **New Search / Reference / Video**: create a case (all fields optional
   except title), upload a reference image (real Pillow quality/colour
   analysis; attributes simulated + manually correctable), upload a sample
   video (simulated detection job with steps/log/retry).

## Architecture

```
app/domain.py    pure logic: scoring, interval timestamps, feasibility,
                 tracks, coverage gaps, recommendations (no framework imports)
app/imaging.py   REAL Pillow analysis: quality, lighting class, dominant colours
app/adapters.py  SIMULATED detection/attributes/embedding adapters (labelled;
                 same interface a real YOLO/pose/Re-ID model would implement)
app/db.py        SQLite schema, audit log, demo auth
app/seed.py      fictional DEMO data (10 cameras, 20 observations, 8 jobs)
app/api.py       FastAPI REST API + serves ui/index.html
ui/index.html    single-page dashboard, inline CSS/JS, SVG map (offline-safe)
config.yaml      scoring weights (EXPERIMENTAL, unvalidated), movement speeds,
                 upload limits — all tunables in one place
tests/           pytest suite (22 tests incl. one per critical problem)
```

## API (selected)

`GET /health` · `POST /api/login` · `GET /api/dashboard` ·
`GET/POST /api/cases` · `POST /api/cases/{id}/reference-image` ·
`PUT /api/cases/{id}/profile` · `GET/POST/PUT/DELETE /api/cameras` ·
`POST /api/cameras/{id}/toggle-availability` ·
`POST /api/cases/{id}/videos` · `GET /api/jobs` · `POST /api/jobs/{id}/retry` ·
`POST /api/cases/{id}/matching` (mode + weight overrides) ·
`POST /api/cases/{id}/candidates/{obs}/decision` ·
`GET /api/cases/{id}/tracks|time-analysis|routes|recommendations|audit` ·
`GET /api/cases/{id}/report.csv|report.html` · interactive docs at `/docs`.

## Tests

```bash
.venv/bin/python -m pytest -q   # 22 passed
```

## Known limitations (honest list)

- **No real person-detection / pose / Re-ID model** in this environment
  (no OpenCV/YOLO weights): those stages are labelled simulation adapters.
  Image quality + dominant colours are real (Pillow). Plugging in real models
  means implementing `app/adapters.py` functions with `simulated: False`.
- Scoring weights are experimental starting points, not validated values.
- Route distances are haversine × detour factor, not road-network routing.
- Demo auth is prototype-grade; no HTTPS, no rate limiting.
- SQLite single-node store; belief map is the recommendation heuristic in
  `domain.recommendations`, not a full Bayesian grid filter.
- All seeded people/cameras/incidents are fictional DEMO DATA.
