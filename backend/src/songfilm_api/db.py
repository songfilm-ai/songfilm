# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""SQLite persistence layer for project studio metadata."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from songfilm_api.config import get_settings

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    mode TEXT,
    music_style TEXT NOT NULL DEFAULT '',
    director_guidance TEXT NOT NULL DEFAULT '',
    exclusions_json TEXT NOT NULL DEFAULT '[]',
    demo_mode INTEGER NOT NULL DEFAULT 1,
    stage TEXT NOT NULL DEFAULT 'inputs',
    prompts_approved INTEGER NOT NULL DEFAULT 0,
    video_prompts_approved INTEGER NOT NULL DEFAULT 0,
    still_approvals_json TEXT NOT NULL DEFAULT '{}',
    video_approvals_json TEXT NOT NULL DEFAULT '{}',
    last_events_json TEXT NOT NULL DEFAULT '[]',
    assembled_video_path TEXT,
    final_render_json TEXT,
    autopilot_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    shot_id TEXT,
    suggested_fix_json TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chat_messages_project_id ON chat_messages(project_id);

CREATE TABLE IF NOT EXISTS mix_files (
    id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    stored_name TEXT NOT NULL,
    kind TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    info_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mix_jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    profile_name TEXT,
    plan_job_id TEXT,
    result_json TEXT,
    plan_payload_json TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_mix_jobs_created_at ON mix_jobs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_mix_jobs_plan_job_id ON mix_jobs(plan_job_id);
"""


def _drop_legacy_user_schema(conn: sqlite3.Connection) -> None:
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(projects)").fetchall()}
    if "user_id" not in cols:
        return
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.executescript(
            """
            BEGIN;
            CREATE TABLE projects_new (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                music_style TEXT NOT NULL DEFAULT '',
                director_guidance TEXT NOT NULL DEFAULT '',
                demo_mode INTEGER NOT NULL DEFAULT 1,
                stage TEXT NOT NULL DEFAULT 'inputs',
                prompts_approved INTEGER NOT NULL DEFAULT 0,
                video_prompts_approved INTEGER NOT NULL DEFAULT 0,
                still_approvals_json TEXT NOT NULL DEFAULT '{}',
                video_approvals_json TEXT NOT NULL DEFAULT '{}',
                last_events_json TEXT NOT NULL DEFAULT '[]',
                assembled_video_path TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            INSERT INTO projects_new (
                id, title, music_style, director_guidance, demo_mode, stage,
                prompts_approved, video_prompts_approved, still_approvals_json,
                video_approvals_json, last_events_json, assembled_video_path,
                created_at, updated_at
            )
            SELECT
                id, title, music_style, director_guidance, demo_mode, stage,
                prompts_approved, video_prompts_approved, still_approvals_json,
                video_approvals_json, last_events_json, assembled_video_path,
                created_at, updated_at
            FROM projects;
            DROP TABLE projects;
            ALTER TABLE projects_new RENAME TO projects;
            DROP TABLE IF EXISTS users;
            COMMIT;
            """
        )
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _ensure_final_render_column(conn: sqlite3.Connection) -> None:
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(projects)").fetchall()}
    if "mode" not in cols:
        conn.execute("ALTER TABLE projects ADD COLUMN mode TEXT")
    if "exclusions_json" not in cols:
        conn.execute("ALTER TABLE projects ADD COLUMN exclusions_json TEXT NOT NULL DEFAULT '[]'")
    if "final_render_json" not in cols:
        conn.execute("ALTER TABLE projects ADD COLUMN final_render_json TEXT")
    if "autopilot_json" not in cols:
        conn.execute("ALTER TABLE projects ADD COLUMN autopilot_json TEXT")


def _fail_interrupted_renders(conn: sqlite3.Connection) -> None:
    for col, label in (
        ("final_render_json", "final render"),
        ("autopilot_json", "autopilot run"),
    ):
        rows = conn.execute(f"SELECT id, {col} FROM projects WHERE {col} IS NOT NULL").fetchall()
        for row in rows:
            try:
                job = json.loads(row[col])
            except (TypeError, ValueError):
                continue
            if isinstance(job, dict) and job.get("status") in ("queued", "running"):
                job["status"] = "failed"
                job["current_shot_id"] = None
                job["error"] = f"Server restarted before the {label} finished. Start it again."
                conn.execute(
                    f"UPDATE projects SET {col} = ? WHERE id = ?",
                    (json.dumps(job), row["id"]),
                )


def _fail_interrupted_mix_jobs(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        UPDATE mix_jobs
        SET status = 'failed',
            error = 'Server restarted before this mix job finished. Please start it again.'
        WHERE status IN ('queued', 'analyzing', 'scoring', 'rendering')
        """
    )


def init_db() -> None:
    with get_db() as conn:
        conn.executescript(SCHEMA_SQL)
        _drop_legacy_user_schema(conn)
        _ensure_final_render_column(conn)
        _fail_interrupted_renders(conn)
        _fail_interrupted_mix_jobs(conn)


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    settings = get_settings()
    conn = sqlite3.connect(str(settings.db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def row_to_project_meta(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "mode": row["mode"],
        "music_style": row["music_style"],
        "director_guidance": row["director_guidance"],
        "exclusions": json.loads(row["exclusions_json"] or "[]"),
        "demo_mode": bool(row["demo_mode"]),
        "stage": row["stage"],
        "prompts_approved": bool(row["prompts_approved"]),
        "video_prompts_approved": bool(row["video_prompts_approved"]),
        "still_approvals": json.loads(row["still_approvals_json"] or "{}"),
        "video_approvals": json.loads(row["video_approvals_json"] or "{}"),
        "last_events": json.loads(row["last_events_json"] or "[]"),
        "assembled_video_path": row["assembled_video_path"],
        "final_render": (
            json.loads(row["final_render_json"]) if row["final_render_json"] else None
        ),
        "autopilot": (json.loads(row["autopilot_json"]) if row["autopilot_json"] else None),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
