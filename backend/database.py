import contextlib
import sqlite3, json, threading, hashlib, secrets
from datetime import datetime, timezone
import os

# Create in backend folder (or DB_PATH env var for Docker volume persistence)
DB_PATH = os.environ.get("DB_PATH") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "vibenote.db")
os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class Database:
    def __init__(self, db_path: str | None = None):
        self.db_path = db_path or DB_PATH
        self._lock = threading.Lock()
        self._init_db()

    @contextlib.contextmanager
    def _get_conn(self):
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _migrate_schema(self, conn):
        """Idempotently migrates existing databases to add missing columns without losing data."""
        meeting_cols = {row["name"] for row in conn.execute("PRAGMA table_info(meetings)").fetchall()}
        if "user_id" not in meeting_cols:
            conn.execute("ALTER TABLE meetings ADD COLUMN user_id INTEGER")
        if "speaker_roles" not in meeting_cols:
            conn.execute("ALTER TABLE meetings ADD COLUMN speaker_roles TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_meetings_user_id ON meetings(user_id)")

        line_cols = {row["name"] for row in conn.execute("PRAGMA table_info(transcript_lines)").fetchall()}
        if "duration_sec" not in line_cols:
            conn.execute("ALTER TABLE transcript_lines ADD COLUMN duration_sec REAL DEFAULT 0.0")

        summary_cols = {row["name"] for row in conn.execute("PRAGMA table_info(summaries)").fetchall()}
        if "speaker_stats" not in summary_cols:
            conn.execute("ALTER TABLE summaries ADD COLUMN speaker_stats TEXT")

    def _init_db(self):
        """Create tables if they don't exist and run migrations."""
        with self._get_conn() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT UNIQUE NOT NULL,
                    name TEXT,
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS api_tokens (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    token_hash TEXT UNIQUE NOT NULL,
                    user_id INTEGER NOT NULL,
                    label TEXT DEFAULT 'chrome-extension',
                    revoked INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL,
                    last_used_at TEXT,
                    FOREIGN KEY (user_id) REFERENCES users(id)
                );

                CREATE TABLE IF NOT EXISTS meetings (
                    meeting_id TEXT PRIMARY KEY,
                    user_id INTEGER,
                    platform TEXT,
                    industry TEXT,
                    email TEXT,
                    speaker_roles TEXT,
                    status TEXT DEFAULT 'active',
                    created_at TEXT,
                    ended_at TEXT,
                    FOREIGN KEY (user_id) REFERENCES users(id)
                );

                CREATE TABLE IF NOT EXISTS transcript_lines (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    meeting_id TEXT,
                    speaker TEXT,
                    text TEXT,
                    emotion TEXT,
                    emotion_confidence REAL,
                    jargon_terms TEXT,
                    insight TEXT,
                    timestamp TEXT,
                    duration_sec REAL DEFAULT 0.0,
                    FOREIGN KEY (meeting_id) REFERENCES meetings(meeting_id)
                );

                CREATE TABLE IF NOT EXISTS summaries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    meeting_id TEXT UNIQUE,
                    summary_text TEXT,
                    key_topics TEXT,
                    decisions TEXT,
                    action_items TEXT,
                    emotional_insights TEXT,
                    overall_sentiment TEXT,
                    speaker_stats TEXT,
                    created_at TEXT,
                    FOREIGN KEY (meeting_id) REFERENCES meetings(meeting_id)
                );

                CREATE TABLE IF NOT EXISTS custom_glossary_terms (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    industry TEXT NOT NULL,
                    term TEXT NOT NULL,
                    full_form TEXT,
                    plain_english TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(user_id, industry, term),
                    FOREIGN KEY (user_id) REFERENCES users(id)
                );
                CREATE INDEX IF NOT EXISTS idx_custom_glossary_user ON custom_glossary_terms(user_id, industry);
            """)
            self._migrate_schema(conn)

    # User & Token operations
    def create_user(self, email: str, password_hash: str, name: str | None = None) -> dict:
        clean_email = email.strip().lower()
        created_at = _utc_now_iso()
        with self._lock:
            with self._get_conn() as conn:
                cur = conn.execute(
                    "INSERT INTO users (email, name, password_hash, created_at) VALUES (?, ?, ?, ?)",
                    (clean_email, (name or "").strip() or None, password_hash, created_at),
                )
                user_id = cur.lastrowid
        return {"id": user_id, "email": clean_email, "name": (name or "").strip() or None, "created_at": created_at}

    def get_user_by_email(self, email: str) -> dict | None:
        clean_email = email.strip().lower()
        with self._get_conn() as conn:
            row = conn.execute("SELECT * FROM users WHERE email=?", (clean_email,)).fetchone()
            return dict(row) if row else None

    def get_user_by_id(self, user_id: int) -> dict | None:
        with self._get_conn() as conn:
            row = conn.execute("SELECT * FROM users WHERE id=?", (int(user_id),)).fetchone()
            return dict(row) if row else None

    def create_api_token(self, user_id: int, label: str = "chrome-extension") -> str:
        raw_token = secrets.token_urlsafe(32)
        token_hash = _hash_token(raw_token)
        now = _utc_now_iso()
        with self._lock:
            with self._get_conn() as conn:
                conn.execute(
                    "INSERT INTO api_tokens (token_hash, user_id, label, revoked, created_at) VALUES (?, ?, ?, 0, ?)",
                    (token_hash, int(user_id), label, now),
                )
        return raw_token

    def get_user_by_token(self, raw_token: str) -> dict | None:
        if not raw_token:
            return None
        token_hash = _hash_token(raw_token)
        now = _utc_now_iso()
        with self._lock:
            with self._get_conn() as conn:
                row = conn.execute("""
                    SELECT u.* FROM api_tokens t
                    JOIN users u ON u.id = t.user_id
                    WHERE t.token_hash=? AND t.revoked=0
                """, (token_hash,)).fetchone()
                if row:
                    conn.execute("UPDATE api_tokens SET last_used_at=? WHERE token_hash=?", (now, token_hash))
                    return dict(row)
                return None

    def revoke_api_token(self, raw_token: str, user_id: int | None = None) -> bool:
        if not raw_token:
            return False
        token_hash = _hash_token(raw_token)
        with self._lock:
            with self._get_conn() as conn:
                if user_id is not None:
                    cur = conn.execute(
                        "UPDATE api_tokens SET revoked=1 WHERE token_hash=? AND user_id=?",
                        (token_hash, int(user_id)),
                    )
                else:
                    cur = conn.execute("UPDATE api_tokens SET revoked=1 WHERE token_hash=?", (token_hash,))
                return cur.rowcount > 0

    def revoke_all_user_tokens(self, user_id: int):
        with self._lock:
            with self._get_conn() as conn:
                conn.execute("UPDATE api_tokens SET revoked=1 WHERE user_id=?", (int(user_id),))

    # Custom User Glossary operations
    def list_custom_glossary_terms(self, user_id: int, industry: str | None = None) -> list[dict]:
        with self._get_conn() as conn:
            if industry:
                norm_ind = industry.strip().lower().replace(" ", "_")
                rows = conn.execute(
                    "SELECT * FROM custom_glossary_terms WHERE user_id=? AND industry=? ORDER BY LOWER(term) ASC",
                    (int(user_id), norm_ind),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM custom_glossary_terms WHERE user_id=? ORDER BY industry ASC, LOWER(term) ASC",
                    (int(user_id),),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_custom_glossary_term(self, term_id: int) -> dict | None:
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM custom_glossary_terms WHERE id=?",
                (int(term_id),),
            ).fetchone()
            return dict(row) if row else None

    def add_custom_glossary_term(
        self,
        user_id: int,
        industry: str,
        term: str,
        full_form: str,
        plain_english: str,
    ) -> dict:
        norm_ind = industry.strip().lower().replace(" ", "_")
        clean_term = term.strip()
        clean_full = (full_form or clean_term).strip() or clean_term
        clean_def = plain_english.strip()
        now = _utc_now_iso()
        with self._lock:
            with self._get_conn() as conn:
                existing = conn.execute(
                    "SELECT id FROM custom_glossary_terms WHERE user_id=? AND industry=? AND LOWER(term)=LOWER(?)",
                    (int(user_id), norm_ind, clean_term),
                ).fetchone()
                if existing:
                    raise ValueError(f"Term '{clean_term}' already exists for this industry.")
                cur = conn.execute(
                    """
                    INSERT INTO custom_glossary_terms
                    (user_id, industry, term, full_form, plain_english, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (int(user_id), norm_ind, clean_term, clean_full, clean_def, now, now),
                )
                row_id = cur.lastrowid
                row = conn.execute("SELECT * FROM custom_glossary_terms WHERE id=?", (row_id,)).fetchone()
                return dict(row)

    def update_custom_glossary_term(
        self,
        term_id: int,
        user_id: int,
        industry: str | None = None,
        term: str | None = None,
        full_form: str | None = None,
        plain_english: str | None = None,
    ) -> dict | None:
        now = _utc_now_iso()
        with self._lock:
            with self._get_conn() as conn:
                row = conn.execute(
                    "SELECT * FROM custom_glossary_terms WHERE id=? AND user_id=?",
                    (int(term_id), int(user_id)),
                ).fetchone()
                if not row:
                    return None
                new_ind = (industry or row["industry"]).strip().lower().replace(" ", "_")
                new_term = (term if term is not None else row["term"]).strip()
                new_full = (full_form if full_form is not None else row["full_form"] or new_term).strip() or new_term
                new_def = (plain_english if plain_english is not None else row["plain_english"]).strip()
                conflict = conn.execute(
                    "SELECT id FROM custom_glossary_terms WHERE user_id=? AND industry=? AND LOWER(term)=LOWER(?) AND id!=?",
                    (int(user_id), new_ind, new_term, int(term_id)),
                ).fetchone()
                if conflict:
                    raise ValueError(f"Term '{new_term}' already exists for this industry.")
                conn.execute(
                    """
                    UPDATE custom_glossary_terms
                    SET industry=?, term=?, full_form=?, plain_english=?, updated_at=?
                    WHERE id=? AND user_id=?
                    """,
                    (new_ind, new_term, new_full, new_def, now, int(term_id), int(user_id)),
                )
                updated = conn.execute("SELECT * FROM custom_glossary_terms WHERE id=?", (int(term_id),)).fetchone()
                return dict(updated) if updated else None

    def delete_custom_glossary_term(self, term_id: int, user_id: int) -> bool:
        with self._lock:
            with self._get_conn() as conn:
                cur = conn.execute(
                    "DELETE FROM custom_glossary_terms WHERE id=? AND user_id=?",
                    (int(term_id), int(user_id)),
                )
                return cur.rowcount > 0

    def save_meeting(self, meeting_id, platform, industry, email=None, user_id=None, speaker_roles=None):
        with self._lock:
            with self._get_conn() as conn:
                conn.execute("""
                    INSERT OR REPLACE INTO meetings 
                    (meeting_id, user_id, platform, industry, email, speaker_roles, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (meeting_id, user_id, platform, industry, email,
                      json.dumps(speaker_roles or {}), _utc_now_iso()))

    def update_speaker_roles(self, meeting_id: str, speaker_roles: dict):
        with self._lock:
            with self._get_conn() as conn:
                conn.execute(
                    "UPDATE meetings SET speaker_roles=? WHERE meeting_id=?",
                    (json.dumps(speaker_roles or {}), meeting_id),
                )

    def get_speaker_roles(self, meeting_id: str) -> dict:
        with self._get_conn() as conn:
            row = conn.execute("SELECT speaker_roles FROM meetings WHERE meeting_id=?", (meeting_id,)).fetchone()
            if not row or not row["speaker_roles"]:
                return {}
            try:
                return json.loads(row["speaker_roles"])
            except Exception:
                return {}

    def save_transcript_line(self, meeting_id: str, line: dict):
        with self._lock:
            with self._get_conn() as conn:
                conn.execute("""
                    INSERT INTO transcript_lines
                    (meeting_id, speaker, text, emotion, emotion_confidence,
                     jargon_terms, insight, timestamp, duration_sec)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    meeting_id,
                    line.get("speaker"),
                    line.get("text"),
                    line.get("emotion"),
                    line.get("emotion_confidence"),
                    json.dumps(line.get("jargon_terms", [])),
                    line.get("insight"),
                    line.get("timestamp") or _utc_now_iso(),
                    float(line.get("duration_sec") or 0.0),
                ))

    def save_summary(self, meeting_id: str, summary: dict):
        now = _utc_now_iso()
        with self._lock:
            with self._get_conn() as conn:
                conn.execute("""
                    INSERT OR REPLACE INTO summaries
                    (meeting_id, summary_text, key_topics, decisions,
                     action_items, emotional_insights, overall_sentiment, speaker_stats, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    meeting_id,
                    summary.get("summary"),
                    json.dumps(summary.get("key_topics", [])),
                    json.dumps(summary.get("decisions", [])),
                    json.dumps(summary.get("action_items", [])),
                    json.dumps(summary.get("emotional_insights", [])),
                    summary.get("overall_sentiment"),
                    json.dumps(summary.get("speaker_stats", [])),
                    now,
                ))
                conn.execute("""
                    UPDATE meetings SET status='ended', ended_at=?
                    WHERE meeting_id=?
                """, (now, meeting_id))

    def end_meeting(self, meeting_id: str):
        with self._lock:
            with self._get_conn() as conn:
                conn.execute("""
                    UPDATE meetings SET status='ended', ended_at=?
                    WHERE meeting_id=?
                """, (_utc_now_iso(), meeting_id))

    def get_meeting(self, meeting_id: str) -> dict | None:
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM meetings WHERE meeting_id=?",
                (meeting_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_transcript(self, meeting_id: str) -> list[dict]:
        with self._get_conn() as conn:
            rows = conn.execute("""
                SELECT * FROM transcript_lines 
                WHERE meeting_id=? ORDER BY id ASC
            """, (meeting_id,)).fetchall()
            lines = []
            for row in rows:
                d = dict(row)
                d["jargon_terms"] = json.loads(d["jargon_terms"] or "[]")
                lines.append(d)
            return lines

    def get_summary(self, meeting_id: str) -> dict | None:
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM summaries WHERE meeting_id=?",
                (meeting_id,)
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            for field in ["key_topics", "decisions", "action_items", "emotional_insights", "speaker_stats"]:
                d[field] = json.loads(d.get(field) or "[]")
            d["summary"] = d.get("summary_text") or ""
            return d

    def get_all_meetings(self, user_id: int | None = None) -> list[dict]:
        with self._get_conn() as conn:
            if user_id is not None:
                rows = conn.execute("""
                    SELECT m.*, s.overall_sentiment 
                    FROM meetings m
                    LEFT JOIN summaries s ON m.meeting_id = s.meeting_id
                    WHERE m.user_id=?
                    ORDER BY m.created_at DESC
                """, (int(user_id),)).fetchall()
            else:
                rows = conn.execute("""
                    SELECT m.*, s.overall_sentiment 
                    FROM meetings m
                    LEFT JOIN summaries s ON m.meeting_id = s.meeting_id
                    ORDER BY m.created_at DESC
                """).fetchall()
            return [dict(r) for r in rows]

# Single global instance
db = Database()
