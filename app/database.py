import logging
import os
import secrets
import sqlite3

from flask import g

logger = logging.getLogger(__name__)

DATABASE_PATH = os.environ.get("DATABASE_PATH", "data/planner.db")


def get_db():
    db = getattr(g, "_database", None)
    if db is None:
        db = g._database = sqlite3.connect(DATABASE_PATH, timeout=30.0)
        # Wait up to 30s on SQLite lock contention before raising OperationalError
        db.execute("PRAGMA busy_timeout = 30000")
        # Enable WAL mode for significantly better concurrency
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        # Enforce foreign key constraints
        db.execute("PRAGMA foreign_keys = ON")
    return db


def init_db():
    db = get_db()
    cursor = db.cursor()

    # 1. Ensure 'events' table exists
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            active_days TEXT NOT NULL,
            admin_secret TEXT NOT NULL,
            slot_count INTEGER DEFAULT 49,
            server_id INTEGER DEFAULT NULL,
            description TEXT DEFAULT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Check if 'slot_count' column exists in existing database
    cursor.execute("PRAGMA table_info(events)")
    columns = [column[1] for column in cursor.fetchall()]
    if "slot_count" not in columns:
        try:
            cursor.execute(
                "ALTER TABLE events ADD COLUMN slot_count INTEGER DEFAULT 49"
            )
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e):
                raise

    if "server_id" not in columns:
        try:
            cursor.execute(
                "ALTER TABLE events ADD COLUMN server_id INTEGER DEFAULT NULL"
            )
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e):
                raise

    if "description" not in columns:
        try:
            cursor.execute(
                "ALTER TABLE events ADD COLUMN description TEXT DEFAULT NULL"
            )
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e):
                raise

    # 2. Ensure 'submissions' table exists and has the correct schema
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS submissions (
            id TEXT PRIMARY KEY,
            event_uid TEXT NOT NULL,
            day_type TEXT NOT NULL,
            player_name TEXT NOT NULL,
            player_id TEXT NOT NULL,
            avatar_url TEXT,
            backpack_url TEXT,
            alliance_name TEXT,
            resources REAL NOT NULL,
            raw_data TEXT NOT NULL,
            feasible_slots TEXT NOT NULL,
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            status TEXT DEFAULT 'Pending',
            FOREIGN KEY (event_uid) REFERENCES events (uid)
        )
    """)

    # Table exists (just created or already there), check if 'avatar_url' column exists
    cursor.execute("PRAGMA table_info(submissions)")
    columns = [column[1] for column in cursor.fetchall()]
    if "avatar_url" not in columns:
        try:
            cursor.execute("ALTER TABLE submissions ADD COLUMN avatar_url TEXT")
        except sqlite3.OperationalError as e:
            # If another worker added it at the same time, ignore the error
            if "duplicate column name" not in str(e):
                raise

    if "backpack_url" not in columns:
        try:
            cursor.execute("ALTER TABLE submissions ADD COLUMN backpack_url TEXT")
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e):
                raise

    # 3. Ensure 'assignments' table exists and has the correct schema
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS assignments (
            event_uid TEXT NOT NULL,
            day_type TEXT NOT NULL,
            slot_index INTEGER NOT NULL,
            player_id TEXT,
            is_locked BOOLEAN DEFAULT FALSE,
            PRIMARY KEY (event_uid, day_type, slot_index),
            FOREIGN KEY (event_uid) REFERENCES events (uid)
        )
    """)

    # Table exists, check if 'day_type' column exists AND is part of the primary key
    cursor.execute("PRAGMA table_info(assignments)")
    columns_info = cursor.fetchall()
    columns = [c[1] for c in columns_info]
    pk_columns = [c[1] for c in columns_info if c[5] > 0]

    # We need day_type to be in the columns AND in the primary key
    if "day_type" not in columns or "day_type" not in pk_columns:
        logger.info("Migrating assignments table to new primary key...")
        try:
            # 0. Drop any old indexes that might be enforcing the old unique constraint
            cursor.execute("DROP INDEX IF EXISTS idx_assignments_unique")

            # 1. Rename existing table
            cursor.execute("ALTER TABLE assignments RENAME TO assignments_old")
            logger.info("Renamed assignments to assignments_old")

            # 2. Create new table with correct PK
            cursor.execute("""
                CREATE TABLE assignments (
                    event_uid TEXT NOT NULL,
                    day_type TEXT NOT NULL,
                    slot_index INTEGER NOT NULL,
                    player_id TEXT,
                    is_locked BOOLEAN DEFAULT FALSE,
                    PRIMARY KEY (event_uid, day_type, slot_index),
                    FOREIGN KEY (event_uid) REFERENCES events (uid)
                )
            """)
            logger.info("Created new assignments table with composite primary key")

            # 3. Copy data
            if "day_type" in columns:
                cursor.execute(
                    "INSERT INTO assignments (event_uid, day_type, slot_index, player_id, is_locked) SELECT event_uid, day_type, slot_index, player_id, is_locked FROM assignments_old"
                )
            else:
                # Legacy data is assumed to be construction
                cursor.execute(
                    "INSERT INTO assignments (event_uid, day_type, slot_index, player_id, is_locked) SELECT event_uid, 'construction', slot_index, player_id, is_locked FROM assignments_old"
                )
            logger.info("Copied data from assignments_old to assignments")

            # 4. Drop old table
            cursor.execute("DROP TABLE assignments_old")
            logger.info("Dropped assignments_old table")
        except sqlite3.OperationalError as e:
            logger.warning(f"Migration error: {e}")
            # Handle concurrency (another worker might be doing this)
            if "already exists" in str(e) or "duplicate column name" in str(e):
                # Check if the new table is actually correct now
                cursor.execute("PRAGMA table_info(assignments)")
                new_cols = cursor.fetchall()
                if any(c[1] == "day_type" and c[5] > 0 for c in new_cols):
                    logger.info("Migration already completed by another worker.")
                else:
                    raise
            elif "no such table" in str(e) and "assignments_old" in str(e):
                logger.info(
                    "assignments_old already dropped, migration likely finished."
                )
            else:
                raise

    # 4. Ensure 'translation_reports' table exists for user-submitted feedback/bugs/i18n
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS translation_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            public_token TEXT,
            report_type TEXT DEFAULT 'translation',
            lang TEXT NOT NULL,
            page_url TEXT,
            original_text TEXT NOT NULL,
            suggested_text TEXT NOT NULL,
            context_notes TEXT,
            status TEXT DEFAULT 'Open',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cursor.execute("PRAGMA table_info(translation_reports)")
    tr_columns = [column[1] for column in cursor.fetchall()]
    if "report_type" not in tr_columns:
        try:
            cursor.execute(
                "ALTER TABLE translation_reports ADD COLUMN report_type TEXT DEFAULT 'translation'"
            )
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e):
                raise

    if "public_token" not in tr_columns:
        try:
            cursor.execute(
                "ALTER TABLE translation_reports ADD COLUMN public_token TEXT"
            )
        except sqlite3.OperationalError as e:
            if "duplicate column name" not in str(e):
                raise

    # Backfill missing public tokens for any legacy reports
    missing_token_rows = cursor.execute(
        "SELECT id FROM translation_reports WHERE public_token IS NULL OR public_token = ''"
    ).fetchall()
    for row in missing_token_rows:
        row_id = row[0]
        token = secrets.token_urlsafe(12)
        cursor.execute(
            "UPDATE translation_reports SET public_token = ? WHERE id = ? AND (public_token IS NULL OR public_token = '')",
            (token, row_id),
        )

    cursor.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_translation_reports_public_token ON translation_reports(public_token)"
    )

    # 5. Ensure 'report_comments' table exists for two-way follow-up threads on reports
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS report_comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            report_id INTEGER NOT NULL,
            author_role TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (report_id) REFERENCES translation_reports (id) ON DELETE CASCADE
        )
    """)
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_report_comments_report_id ON report_comments(report_id, created_at)"
    )

    # 6. Shared SQLite player lookup cache (7-day fresh TTL + permanent 429/outage fallback)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS player_cache (
            player_id TEXT PRIMARY KEY,
            nickname TEXT NOT NULL,
            avatar_url TEXT,
            alliance TEXT DEFAULT '',
            fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            source TEXT DEFAULT 'mightpulse'
        )
    """)

    # Seed player_cache once from historical submissions if empty
    has_cache = cursor.execute("SELECT 1 FROM player_cache LIMIT 1").fetchone()
    if has_cache is None:
        cursor.execute("PRAGMA table_info(submissions)")
        sub_cols = {column[1] for column in cursor.fetchall()}
        ts_expr = (
            "COALESCE(s.timestamp, datetime('now', '-30 days'))"
            if "timestamp" in sub_cols
            else "datetime('now', '-30 days')"
        )
        avatar_expr = "s.avatar_url" if "avatar_url" in sub_cols else "NULL"
        alliance_expr = (
            "COALESCE(s.alliance_name, '')" if "alliance_name" in sub_cols else "''"
        )
        cursor.execute(f"""
            INSERT OR IGNORE INTO player_cache (player_id, nickname, avatar_url, alliance, fetched_at, source)
            SELECT s.player_id, s.player_name, {avatar_expr}, {alliance_expr}, {ts_expr}, 'submission'
            FROM submissions s
            INNER JOIN (
                SELECT player_id, MAX(rowid) AS max_rowid
                FROM submissions
                WHERE player_id IS NOT NULL AND player_name IS NOT NULL AND TRIM(player_name) != ''
                GROUP BY player_id
            ) latest ON s.rowid = latest.max_rowid
        """)

    # 7. Shared key-value state table (e.g. cross-worker API rate-limit cooldown)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS app_state (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)

    db.commit()


def init_app(app):
    @app.teardown_appcontext
    def close_connection(exception):
        db = getattr(g, "_database", None)
        if db is not None:
            db.close()

    with app.app_context():
        # Ensure the data directory exists
        data_dir = os.path.dirname(DATABASE_PATH)
        os.makedirs(data_dir, exist_ok=True)
        init_db()
