"""SQLite persistence (stdlib sqlite3). One transactional store keeps
provenance consistent. Bystanders below candidate threshold are stored as
counts only — never crops (data minimisation by schema)."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("LAST_SEEN_DATA", ROOT / "data"))
DB_PATH = DATA_DIR / "last_seen.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, username TEXT UNIQUE, password_hash TEXT, role TEXT);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, username TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS organizations(id INTEGER PRIMARY KEY, name TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS cameras(
  id TEXT PRIMARY KEY, name TEXT, organization TEXT, lat REAL, lng REAL,
  area TEXT, status TEXT DEFAULT 'available', timezone TEXT DEFAULT 'Asia/Dhaka',
  offset_minutes REAL DEFAULT 0, clock_reliability REAL DEFAULT 0.5,
  night_vision INTEGER DEFAULT 0, type TEXT DEFAULT 'fixed',
  retention_hours REAL, is_demo INTEGER DEFAULT 0, created_at TEXT);
CREATE TABLE IF NOT EXISTS cases(
  id TEXT PRIMARY KEY, title TEXT, status TEXT DEFAULT 'open', created_at TEXT,
  last_seen_date TEXT, last_seen_time TEXT, reference_camera_id TEXT,
  reference_location TEXT, notes TEXT, is_demo INTEGER DEFAULT 0, created_by TEXT);
CREATE TABLE IF NOT EXISTS reference_images(
  id INTEGER PRIMARY KEY, case_id TEXT REFERENCES cases(id), filename TEXT,
  path TEXT, sha256 TEXT, width INTEGER, height INTEGER,
  quality_json TEXT, profile_json TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS processing_jobs(
  id INTEGER PRIMARY KEY, case_id TEXT, camera_id TEXT, filename TEXT,
  status TEXT DEFAULT 'queued', steps_json TEXT, log TEXT,
  frames_processed INTEGER DEFAULT 0, persons_detected INTEGER DEFAULT 0,
  candidates_generated INTEGER DEFAULT 0, error TEXT,
  simulated INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS observations(
  id TEXT PRIMARY KEY, case_id TEXT, camera_id TEXT, job_id INTEGER,
  claimed_time TEXT, condition TEXT DEFAULT 'day', viewpoint TEXT DEFAULT 'front',
  clothing_score REAL, colour_score REAL, body_score REAL, embedding_score REAL,
  pose_score REAL, consistency_score REAL, reliabilities_json TEXT,
  attributes_json TEXT, crop_path TEXT, evidence_quality REAL DEFAULT 0.7,
  status TEXT DEFAULT 'unverified', is_demo INTEGER DEFAULT 0, source TEXT);
CREATE TABLE IF NOT EXISTS decisions(
  id INTEGER PRIMARY KEY, case_id TEXT, observation_id TEXT, reviewer TEXT,
  decision TEXT, reason TEXT, notes TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS audit_logs(
  id INTEGER PRIMARY KEY, actor TEXT, action TEXT, object_ref TEXT,
  details TEXT, created_at TEXT);
CREATE INDEX IF NOT EXISTS idx_obs_case ON observations(case_id);
CREATE INDEX IF NOT EXISTS idx_jobs_case ON processing_jobs(case_id);
CREATE INDEX IF NOT EXISTS idx_audit_case ON audit_logs(object_ref);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "uploads").mkdir(exist_ok=True)
    (DATA_DIR / "crops").mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    with connect() as c:
        c.executescript(SCHEMA)


def rows(sql: str, params=()) -> list[dict]:
    with connect() as c:
        return [dict(r) for r in c.execute(sql, params)]


def row(sql: str, params=()) -> dict | None:
    r = rows(sql, params)
    return r[0] if r else None


def execute(sql: str, params=()) -> int:
    with connect() as c:
        cur = c.execute(sql, params)
        c.commit()
        return cur.lastrowid


def audit(actor: str, action: str, object_ref: str, details: str = "") -> None:
    execute("INSERT INTO audit_logs(actor,action,object_ref,details,created_at) "
            "VALUES(?,?,?,?,?)", (actor, action, object_ref, details, now()))


# --------------------------------------------------------------------- auth
def hash_password(pw: str) -> str:
    return hashlib.sha256(("last-seen-demo-salt::" + pw).encode()).hexdigest()


def create_session(username: str) -> str:
    token = secrets.token_hex(24)
    execute("INSERT INTO sessions(token,username,created_at) VALUES(?,?,?)",
            (token, username, now()))
    return token


def user_for_token(token: str | None) -> dict | None:
    if not token:
        return None
    return row("SELECT u.username,u.role FROM sessions s JOIN users u "
               "ON u.username=s.username WHERE s.token=?", (token,))


def obs_from_row(r: dict) -> dict:
    o = dict(r)
    o["reliabilities"] = json.loads(o.pop("reliabilities_json") or "{}")
    o["attributes"] = json.loads(o.pop("attributes_json") or "{}")
    o["is_demo"] = bool(o.get("is_demo"))
    return o
