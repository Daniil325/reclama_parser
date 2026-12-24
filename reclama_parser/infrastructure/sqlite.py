"""SQLite adapter shared by the Chrome host and MCP."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from reclama_parser.application.observations import (
    DetectedSnapshot,
    ScheduledReceipt,
    Snapshot,
    StageCapture,
)
from reclama_parser.domain.reviews import (
    Review,
    ReviewError,
    ReviewFilter,
    ReviewObservation,
    ReviewReport,
)


@contextmanager
def database(
    root: Path, *, write: bool = False
) -> Iterator[sqlite3.Connection]:
    """Open a transaction and close its connection after commit or rollback."""
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    conn = sqlite3.connect(root / "reviews.sqlite3", timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version < 2:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                _migrate(conn)
        with conn:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
    finally:
        conn.close()


def _migrate(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version == 0:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS reviews (
                id TEXT PRIMARY KEY, evidence TEXT NOT NULL,
                image TEXT NOT NULL,
                first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
                observations INTEGER NOT NULL, verdict TEXT, reviewed_at TEXT
            )
        """)
        columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(reviews)")
        }
        for name, spec in (
            ("claim_token", "TEXT"),
            ("claim_until", "INTEGER"),
            ("attempt", "INTEGER NOT NULL DEFAULT 1"),
        ):
            if name not in columns:
                conn.execute(f"ALTER TABLE reviews ADD COLUMN {name} {spec}")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS review_history (
                review_id TEXT NOT NULL, attempt INTEGER NOT NULL,
                verdict TEXT NOT NULL, reviewed_at TEXT NOT NULL,
                PRIMARY KEY(review_id,attempt)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS daily_counts (
                review_id TEXT NOT NULL, day TEXT NOT NULL,
                observations INTEGER NOT NULL, PRIMARY KEY(review_id,day)
            )
        """)
        # A legacy total covering multiple days cannot be allocated by day.
        conn.execute("""
            INSERT OR IGNORE INTO daily_counts
            SELECT id,substr(first_seen,1,10),observations FROM reviews
            WHERE substr(first_seen,1,10)=substr(last_seen,1,10)
        """)
    if version < 2:
        conn.execute("""
            CREATE TABLE capture_receipts (
                id TEXT PRIMARY KEY, result TEXT NOT NULL,
                pending INTEGER NOT NULL DEFAULT 1
            )
        """)
        conn.execute("""
            CREATE INDEX pending_capture_receipts ON capture_receipts(pending)
            WHERE pending = 1
        """)
        conn.execute("PRAGMA user_version=2")


def _enqueue(conn: sqlite3.Connection, snapshot: Snapshot) -> list[str]:
    jobs = []
    for card in snapshot["cards"]:
        observation = ReviewObservation.from_card(
            card,
            site=snapshot["page"],
            source=snapshot["source"],
            captured_at=snapshot["captured_at"],
        )
        if observation is None:
            continue
        card["review_id"] = observation.id
        jobs.append(
            (
                observation.id,
                observation.evidence_json,
                observation.image,
                observation.captured_at,
                observation.captured_at,
            )
        )
    if jobs:
        conn.executemany(
            """
            INSERT INTO reviews(id, evidence, image, first_seen, last_seen,
                                observations)
            VALUES (?, ?, ?, ?, ?, 1)
            ON CONFLICT(id) DO UPDATE SET
                first_seen=min(first_seen, excluded.first_seen),
                last_seen=max(last_seen, excluded.last_seen),
                observations=observations + 1
        """,
            jobs,
        )
        conn.executemany(
            """
            INSERT INTO daily_counts VALUES (?,?,1)
            ON CONFLICT(review_id,day) DO UPDATE SET observations=observations+1
        """,
            [(job[0], job[3][:10]) for job in jobs],
        )

    return [job[0] for job in jobs]


def enqueue(root: Path, snapshot: Snapshot) -> list[str]:
    """Insert observations and counts together and return their review IDs."""
    with database(root, write=True) as conn:
        return _enqueue(conn, snapshot)


class SQLiteCaptureRepository:
    """Persist capture receipts alongside the observation counts."""

    def __init__(self, root: Path) -> None:
        self._root = root

    @staticmethod
    def _get(
        conn: sqlite3.Connection, capture_id: str
    ) -> ScheduledReceipt | None:
        row = conn.execute(
            "SELECT result FROM capture_receipts WHERE id=?", (capture_id,)
        ).fetchone()
        return json.loads(row["result"]) if row is not None else None

    def get(self, capture_id: str) -> ScheduledReceipt | None:
        """Return the committed receipt for a matching capture ID."""
        with database(self._root) as conn:
            return self._get(conn, capture_id)

    def record(
        self, capture_id: str, snapshot: DetectedSnapshot, stage: StageCapture
    ) -> ScheduledReceipt:
        """Stage a file and commit its receipt and counts together."""
        with database(self._root, write=True) as conn:
            existing = self._get(conn, capture_id)
            if existing is not None:
                return existing
            _enqueue(conn, snapshot)
            result = stage(snapshot)
            conn.execute(
                "INSERT INTO capture_receipts(id, result) VALUES (?,?)",
                (capture_id, json.dumps(result, ensure_ascii=False)),
            )
        return result

    def pending(self) -> list[tuple[str, ScheduledReceipt]]:
        """Read committed receipts whose files still need to be published."""
        with database(self._root) as conn:
            return [
                (row["id"], json.loads(row["result"]))
                for row in conn.execute(
                    "SELECT id,result FROM capture_receipts WHERE pending=1"
                )
            ]

    def mark_published(self, capture_id: str) -> None:
        """Record that the snapshot reached its final path."""
        with database(self._root, write=True) as conn:
            conn.execute(
                "UPDATE capture_receipts SET pending=0 WHERE id=?",
                (capture_id,),
            )


def _review(row: sqlite3.Row) -> Review:
    return Review(
        id=row["id"],
        evidence=json.loads(row["evidence"]),
        image=row["image"],
        first_seen=row["first_seen"],
        last_seen=row["last_seen"],
        observations=row["observations"],
        verdict=json.loads(row["verdict"]) if row["verdict"] else None,
        reviewed_at=row["reviewed_at"],
        attempt=row["attempt"],
        claim_token=row["claim_token"],
        claim_until=row["claim_until"],
    )


class SQLiteReviewRepository:
    """Translate SQLite records at the application boundary."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def get(self, review_id: str) -> Review:
        """Load a single review by ID."""
        row = self._conn.execute(
            "SELECT * FROM reviews WHERE id=?", (review_id,)
        ).fetchone()
        if row is None:
            raise ReviewError(
                "ID не найден. Получите его через ads_list_reviews."
            )
        return _review(row)

    def list(
        self, state: ReviewFilter, now: int, limit: int, offset: int
    ) -> tuple[int, list[Review]]:
        """Read a queue page and its total."""
        where = {
            "pending": "WHERE verdict IS NULL "
            "AND (claim_until IS NULL OR claim_until<=?)",
            "claimed": "WHERE verdict IS NULL AND claim_until>?",
            "done": "WHERE verdict IS NOT NULL",
            "all": "",
        }[state]
        args = (now,) if state in ("pending", "claimed") else ()
        total = self._conn.execute(
            f"SELECT count(*) FROM reviews {where}", args
        ).fetchone()[0]
        rows = self._conn.execute(
            f"SELECT * FROM reviews {where} "
            "ORDER BY first_seen,id LIMIT ? OFFSET ?",
            (*args, limit, offset),
        )
        return total, [_review(row) for row in rows]

    def history(self, review_id: str) -> list[dict[str, object]]:
        """Load the historical attempts that preceded the current verdict."""
        return [
            {
                "attempt": row["attempt"],
                "reviewed_at": row["reviewed_at"],
                "report": json.loads(row["verdict"]),
            }
            for row in self._conn.execute(
                "SELECT * FROM review_history WHERE review_id=? "
                "ORDER BY attempt",
                (review_id,),
            )
        ]

    def find_available(
        self, now: int, review_id: str | None, require_screenshot: bool
    ) -> Review | None:
        """Find the oldest available candidate matching the filters."""
        row = self._conn.execute(
            """
            SELECT * FROM reviews WHERE verdict IS NULL
            AND (claim_until IS NULL OR claim_until<=?) AND (? IS NULL OR id=?)
            AND (?=0 OR
                 json_extract(evidence,'$.screenshot_sha256') IS NOT NULL)
            ORDER BY first_seen,id LIMIT 1
        """,
            (now, review_id, review_id, require_screenshot),
        ).fetchone()
        return _review(row) if row is not None else None

    def set_claim(self, review_id: str, token: str, expires_at: int) -> None:
        """Persist the lease on a selected review."""
        self._conn.execute(
            "UPDATE reviews SET claim_token=?, claim_until=? WHERE id=?",
            (token, expires_at, review_id),
        )

    def save(self, review_id: str, report: ReviewReport, stamp: str) -> None:
        """Persist the verdict and clear the lease."""
        encoded = json.dumps(report, ensure_ascii=False, sort_keys=True)
        self._conn.execute(
            """
            UPDATE reviews SET verdict=?, reviewed_at=?, claim_token=NULL,
                               claim_until=NULL WHERE id=?
        """,
            (encoded, stamp, review_id),
        )

    def reopen(self, review: Review) -> None:
        """Move the previous verdict to history before reopening."""
        if review.verdict is not None:
            self._conn.execute(
                "INSERT INTO review_history VALUES (?,?,?,?)",
                (
                    review.id,
                    review.attempt,
                    json.dumps(
                        review.verdict, ensure_ascii=False, sort_keys=True
                    ),
                    review.reviewed_at,
                ),
            )
        self._conn.execute(
            """
            UPDATE reviews
            SET attempt=attempt+1, verdict=NULL, reviewed_at=NULL,
                claim_token=NULL, claim_until=NULL WHERE id=?
        """,
            (review.id,),
        )

    def observations(
        self, start: str | None, end: str | None
    ) -> Iterator[tuple[Review, int]]:
        """Read reviews with whole-archive or daily observation counts."""
        if start is None and end is None:
            query = "SELECT *,observations AS n FROM reviews"
            args = ()
        else:
            query = """
                SELECT r.*,d.n FROM reviews r JOIN (
                    SELECT review_id, sum(observations) AS n FROM daily_counts
                    WHERE day BETWEEN ? AND ? GROUP BY review_id
                ) d ON r.id=d.review_id
            """
            args = (start or "0001-01-01", end or "9999-12-31")
        for row in self._conn.execute(
            query + " ORDER BY last_seen DESC,id", args
        ):
            yield _review(row), row["n"]


class SQLiteReviewStore:
    """Provide a repository per SQLite transaction."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def initialize(self) -> None:
        """Prepare the database before serving read-only requests."""
        with database(self._root):
            pass

    @contextmanager
    def transaction(
        self, write: bool = False
    ) -> Iterator[SQLiteReviewRepository]:
        """Run an application use case in a database transaction."""
        with database(self._root, write=write) as conn:
            yield SQLiteReviewRepository(conn)

    @contextmanager
    def observations(
        self, start: str | None, end: str | None
    ) -> Iterator[Iterator[tuple[Review, int]]]:
        """Stream observations in a single read transaction."""
        with self.transaction() as repo:
            yield repo.observations(start, end)
