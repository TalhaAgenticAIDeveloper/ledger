import os
import shutil
import sqlite3
import tempfile
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BUNDLED_DB_PATH = os.path.join(BASE_DIR, "ledger.db")


def _get_database_url() -> str:
    url = (
        os.environ.get("POSTGRES_URL")
        or os.environ.get("DATABASE_URL")
        or os.environ.get("POSTGRES_PRISMA_URL")
        or ""
    ).strip()
    if not url:
        return ""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]

    parsed = urlparse(url)
    query_params = [(k, v) for k, v in parse_qsl(parsed.query) if k.lower() != "channel_binding"]
    has_ssl = any(k.lower() == "sslmode" for k, _ in query_params)
    if not has_ssl and parsed.hostname not in ("localhost", "127.0.0.1"):
        query_params.append(("sslmode", "require"))

    return urlunparse(parsed._replace(query=urlencode(query_params)))


def _resolve_db_path() -> str:
    env_path = os.environ.get("LEDGER_DB_PATH")
    if env_path:
        return env_path

    # Vercel serverless functions have a read-only deployment directory; use temp storage as fallback.
    if os.environ.get("VERCEL") or not os.access(BASE_DIR, os.W_OK):
        tmp_db = os.path.join(tempfile.gettempdir(), "ledger.db")
        if not os.path.exists(tmp_db) and os.path.exists(BUNDLED_DB_PATH):
            shutil.copyfile(BUNDLED_DB_PATH, tmp_db)
            os.chmod(tmp_db, 0o644)
        return tmp_db

    return BUNDLED_DB_PATH


DATABASE_URL = _get_database_url()
USE_POSTGRES = bool(DATABASE_URL)
PH = "%s" if USE_POSTGRES else "?"
DB_PATH = "postgresql" if USE_POSTGRES else _resolve_db_path()


def is_persistent_storage() -> bool:
    if USE_POSTGRES:
        return True
    return not bool(os.environ.get("VERCEL"))


def get_connection():
    if USE_POSTGRES:
        import psycopg2
        from psycopg2.extras import RealDictCursor

        return psycopg2.connect(DATABASE_URL, cursor_factory=RealDictCursor)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _insert_returning_id(cursor, sql: str, params: tuple) -> int:
    if USE_POSTGRES:
        cursor.execute(sql + " RETURNING id", params)
        return int(cursor.fetchone()["id"])
    cursor.execute(sql, params)
    return int(cursor.lastrowid)


def normalize_name(name: str) -> str:
    """Collapse extra whitespace so company names don't split on spacing typos."""
    return " ".join((name or "").strip().split())


def get_or_create_company(name: str, conn=None) -> tuple[int, str]:
    clean_name = normalize_name(name)
    if not clean_name:
        raise ValueError("Company name cannot be empty")

    owns_conn = conn is None
    if owns_conn:
        conn = get_connection()

    try:
        cursor = conn.cursor()
        cursor.execute(
            f"SELECT id, name FROM companies WHERE LOWER(name) = LOWER({PH})",
            (clean_name,),
        )
        existing = cursor.fetchone()
        if existing:
            return int(existing["id"]), existing["name"]

        new_id = _insert_returning_id(
            cursor,
            f"INSERT INTO companies (name) VALUES ({PH})",
            (clean_name,),
        )
        if owns_conn:
            conn.commit()
        return new_id, clean_name
    finally:
        if owns_conn:
            conn.close()


def init_db():
    conn = get_connection()
    try:
        cursor = conn.cursor()
        if USE_POSTGRES:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS companies (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cursor.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_companies_lower_name ON companies (LOWER(name))"
            )
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS entries (
                    id SERIAL PRIMARY KEY,
                    entry_date TEXT NOT NULL,
                    company_id INTEGER REFERENCES companies(id) ON UPDATE CASCADE ON DELETE RESTRICT,
                    company_name TEXT NOT NULL,
                    description TEXT,
                    amount_type TEXT CHECK(amount_type IN ('debit', 'credit')) NOT NULL,
                    amount DOUBLE PRECISION NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
        else:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS companies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    entry_date TEXT NOT NULL,
                    company_id INTEGER REFERENCES companies(id) ON UPDATE CASCADE ON DELETE RESTRICT,
                    company_name TEXT NOT NULL,
                    description TEXT,
                    amount_type TEXT CHECK(amount_type IN ('debit', 'credit')) NOT NULL,
                    amount REAL NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Auto-migrate older SQLite databases that lack entries.company_id
            columns = {row["name"] for row in cursor.execute("PRAGMA table_info(entries)").fetchall()}
            if "company_id" not in columns:
                cursor.execute(
                    "ALTER TABLE entries ADD COLUMN company_id INTEGER REFERENCES companies(id)"
                )

            unlinked = cursor.execute(
                "SELECT id, company_name FROM entries WHERE company_id IS NULL"
            ).fetchall()
            for row in unlinked:
                comp_id, canonical_name = get_or_create_company(
                    row["company_name"] or "Unknown", conn=conn
                )
                cursor.execute(
                    f"UPDATE entries SET company_id = {PH}, company_name = {PH} WHERE id = {PH}",
                    (comp_id, canonical_name, row["id"]),
                )

        cursor.execute("CREATE INDEX IF NOT EXISTS idx_entries_date ON entries(entry_date)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_entries_company_id ON entries(company_id)")
        conn.commit()
    finally:
        conn.close()


def get_all_companies() -> list[dict]:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, name, created_at FROM companies ORDER BY LOWER(name) ASC"
        )
        rows = cursor.fetchall()
        result = []
        for r in rows:
            d = dict(r)
            if d.get("created_at") is not None:
                d["created_at"] = str(d["created_at"])
            result.append(d)
        return result
    finally:
        conn.close()


def rename_company(company_id: int, new_name: str) -> str:
    clean_name = normalize_name(new_name)
    if not clean_name:
        raise ValueError("Company name cannot be empty")

    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            f"SELECT id FROM companies WHERE LOWER(name) = LOWER({PH}) AND id != {PH}",
            (clean_name, company_id),
        )
        existing = cursor.fetchone()
        if existing:
            raise ValueError(f"Company '{clean_name}' already exists")

        cursor.execute(
            f"UPDATE companies SET name = {PH} WHERE id = {PH}",
            (clean_name, company_id),
        )
        if cursor.rowcount == 0:
            raise ValueError("Company not found")

        cursor.execute(
            f"UPDATE entries SET company_name = {PH} WHERE company_id = {PH}",
            (clean_name, company_id),
        )
        conn.commit()
        return clean_name
    finally:
        conn.close()


def add_entry(
    entry_date: str,
    company_id: Optional[int],
    company_name: Optional[str],
    description: str,
    amount_type: str,
    amount: float,
) -> int:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        if company_id:
            cursor.execute(
                f"SELECT id, name FROM companies WHERE id = {PH}",
                (company_id,),
            )
            comp = cursor.fetchone()
            if not comp:
                raise ValueError("Selected company does not exist")
            resolved_id, resolved_name = int(comp["id"]), comp["name"]
        else:
            resolved_id, resolved_name = get_or_create_company(company_name or "", conn=conn)

        new_id = _insert_returning_id(
            cursor,
            f"""
            INSERT INTO entries (entry_date, company_id, company_name, description, amount_type, amount)
            VALUES ({PH}, {PH}, {PH}, {PH}, {PH}, {PH})
            """,
            (
                entry_date.strip(),
                resolved_id,
                resolved_name,
                (description or "").strip(),
                amount_type.lower().strip(),
                float(amount),
            ),
        )
        conn.commit()
        return new_id
    finally:
        conn.close()


def update_entry(
    entry_id: int,
    entry_date: str,
    company_id: Optional[int],
    company_name: Optional[str],
    description: str,
    amount_type: str,
    amount: float,
) -> bool:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        if company_id:
            cursor.execute(
                f"SELECT id, name FROM companies WHERE id = {PH}",
                (company_id,),
            )
            comp = cursor.fetchone()
            if not comp:
                raise ValueError("Selected company does not exist")
            resolved_id, resolved_name = int(comp["id"]), comp["name"]
        else:
            resolved_id, resolved_name = get_or_create_company(company_name or "", conn=conn)

        cursor.execute(
            f"""
            UPDATE entries
            SET entry_date = {PH}, company_id = {PH}, company_name = {PH}, description = {PH}, amount_type = {PH}, amount = {PH}
            WHERE id = {PH}
            """,
            (
                entry_date.strip(),
                resolved_id,
                resolved_name,
                (description or "").strip(),
                amount_type.lower().strip(),
                float(amount),
                entry_id,
            ),
        )
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def delete_entry(entry_id: int) -> bool:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(f"DELETE FROM entries WHERE id = {PH}", (entry_id,))
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def get_entries(
    month: Optional[str] = None,
    company_id: Optional[int] = None,
    amount_type: Optional[str] = None,
    search: Optional[str] = None,
    limit: Optional[int] = None,
) -> list[dict]:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        conditions = []
        params = []

        if month and month != "all":
            conditions.append(f"SUBSTR(e.entry_date, 1, 7) = {PH}")
            params.append(month.strip())
        if company_id:
            conditions.append(f"e.company_id = {PH}")
            params.append(company_id)
        if amount_type and amount_type.lower() in ("debit", "credit"):
            conditions.append(f"e.amount_type = {PH}")
            params.append(amount_type.lower())
        if search and search.strip():
            like_val = f"%{search.strip()}%"
            conditions.append(
                f"(LOWER(COALESCE(c.name, e.company_name)) LIKE LOWER({PH}) "
                f"OR LOWER(COALESCE(e.description, '')) LIKE LOWER({PH}))"
            )
            params.extend([like_val, like_val])

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        limit_clause = f"LIMIT {PH}" if limit is not None else ""
        if limit is not None:
            params.append(limit)

        query = f"""
            SELECT
                e.id,
                e.entry_date,
                SUBSTR(e.entry_date, 1, 7) AS month,
                e.company_id,
                COALESCE(c.name, e.company_name) AS company_name,
                e.description,
                e.amount_type,
                e.amount,
                e.created_at
            FROM entries e
            LEFT JOIN companies c ON e.company_id = c.id
            {where_clause}
            ORDER BY e.entry_date DESC, e.id DESC
            {limit_clause}
        """
        cursor.execute(query, tuple(params))
        rows = cursor.fetchall()
        result = []
        for r in rows:
            d = dict(r)
            d["amount"] = float(d["amount"])
            if d.get("created_at") is not None:
                d["created_at"] = str(d["created_at"])
            result.append(d)
        return result
    finally:
        conn.close()


def get_all_entries(limit: Optional[int] = None) -> list[dict]:
    return get_entries(limit=limit)


def get_available_months() -> list[str]:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT DISTINCT SUBSTR(entry_date, 1, 7) AS month
            FROM entries
            WHERE entry_date IS NOT NULL AND entry_date != ''
            ORDER BY month DESC
        """)
        rows = cursor.fetchall()
        return [r["month"] for r in rows if r["month"]]
    finally:
        conn.close()


def _format_summary_row(row, extra_fields: dict) -> dict:
    deb = float(row["total_debit"] or 0.0)
    cred = float(row["total_credit"] or 0.0)
    return {
        **extra_fields,
        "total_debit": round(deb, 2),
        "total_credit": round(cred, 2),
        "total_entries": int(row["total_entries"] or 0),
    }


def get_monthly_summary():
    """Returns month-wise Debit, Credit, and grand totals."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT
                SUBSTR(entry_date, 1, 7) AS month,
                SUM(CASE WHEN amount_type = 'debit' THEN amount ELSE 0 END) AS total_debit,
                SUM(CASE WHEN amount_type = 'credit' THEN amount ELSE 0 END) AS total_credit,
                COUNT(*) AS total_entries
            FROM entries
            GROUP BY SUBSTR(entry_date, 1, 7)
            ORDER BY month DESC
        """)
        rows = cursor.fetchall()

        summary = []
        grand_total_debit = 0.0
        grand_total_credit = 0.0
        total_entries = 0

        for row in rows:
            item = _format_summary_row(row, {"month": row["month"] or "Unknown"})
            grand_total_debit += item["total_debit"]
            grand_total_credit += item["total_credit"]
            total_entries += item["total_entries"]
            summary.append(item)

        grand_totals = {
            "grand_total_debit": round(grand_total_debit, 2),
            "grand_total_credit": round(grand_total_credit, 2),
            "total_months": len(summary),
            "total_entries": total_entries,
        }
        return summary, grand_totals
    finally:
        conn.close()


def get_month_totals(month: Optional[str] = None) -> dict:
    """Returns Total Debit, Total Credit, and entry count for a specific month (or all months if month is None/'all')."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        params = []
        where_clause = ""
        if month and month != "all":
            where_clause = f"WHERE SUBSTR(entry_date, 1, 7) = {PH}"
            params.append(month.strip())

        cursor.execute(
            f"""
            SELECT
                COALESCE(SUM(CASE WHEN amount_type = 'debit' THEN amount ELSE 0 END), 0) AS total_debit,
                COALESCE(SUM(CASE WHEN amount_type = 'credit' THEN amount ELSE 0 END), 0) AS total_credit,
                COUNT(*) AS total_entries
            FROM entries
            {where_clause}
            """,
            tuple(params),
        )
        row = cursor.fetchone()

        return {
            "total_debit": round(float(row["total_debit"] or 0.0), 2),
            "total_credit": round(float(row["total_credit"] or 0.0), 2),
            "total_entries": int(row["total_entries"] or 0),
        }
    finally:
        conn.close()


def get_month_company_breakdown(month: Optional[str] = None) -> list[dict]:
    """Returns company-wise Debit and Credit breakdown for a specific month (or all months if month is None/'all')."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        params = []
        where_clause = ""
        if month and month != "all":
            where_clause = f"WHERE SUBSTR(e.entry_date, 1, 7) = {PH}"
            params.append(month.strip())

        cursor.execute(
            f"""
            SELECT
                e.company_id,
                COALESCE(c.name, e.company_name) AS company_name,
                SUM(CASE WHEN e.amount_type = 'debit' THEN e.amount ELSE 0 END) AS total_debit,
                SUM(CASE WHEN e.amount_type = 'credit' THEN e.amount ELSE 0 END) AS total_credit,
                COUNT(*) AS total_entries
            FROM entries e
            LEFT JOIN companies c ON e.company_id = c.id
            {where_clause}
            GROUP BY e.company_id, COALESCE(c.name, e.company_name)
            ORDER BY
                (COALESCE(SUM(CASE WHEN e.amount_type = 'debit' THEN e.amount ELSE 0 END), 0)
                 + COALESCE(SUM(CASE WHEN e.amount_type = 'credit' THEN e.amount ELSE 0 END), 0)) DESC,
                LOWER(COALESCE(c.name, e.company_name)) ASC
            """,
            tuple(params),
        )
        rows = cursor.fetchall()

        return [
            _format_summary_row(
                row,
                {
                    "month": month or "all",
                    "company_id": int(row["company_id"]),
                    "company_name": row["company_name"],
                },
            )
            for row in rows
        ]
    finally:
        conn.close()


def get_month_company_all_rows() -> list[dict]:
    """Returns (month, company) rows across all months for CSV export."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT
                SUBSTR(e.entry_date, 1, 7) AS month,
                e.company_id,
                COALESCE(c.name, e.company_name) AS company_name,
                SUM(CASE WHEN e.amount_type = 'debit' THEN e.amount ELSE 0 END) AS total_debit,
                SUM(CASE WHEN e.amount_type = 'credit' THEN e.amount ELSE 0 END) AS total_credit,
                COUNT(*) AS total_entries
            FROM entries e
            LEFT JOIN companies c ON e.company_id = c.id
            GROUP BY SUBSTR(e.entry_date, 1, 7), e.company_id, COALESCE(c.name, e.company_name)
            ORDER BY
                month DESC,
                (COALESCE(SUM(CASE WHEN e.amount_type = 'debit' THEN e.amount ELSE 0 END), 0)
                 + COALESCE(SUM(CASE WHEN e.amount_type = 'credit' THEN e.amount ELSE 0 END), 0)) DESC,
                LOWER(COALESCE(c.name, e.company_name)) ASC
        """)
        rows = cursor.fetchall()

        return [
            _format_summary_row(
                row,
                {
                    "month": row["month"] or "Unknown",
                    "company_id": int(row["company_id"]),
                    "company_name": row["company_name"],
                },
            )
            for row in rows
        ]
    finally:
        conn.close()


def get_company_summary():
    """Returns company-wise Debit, Credit, and grand totals across all companies."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT
                c.id AS company_id,
                c.name AS company_name,
                COALESCE(SUM(CASE WHEN e.amount_type = 'debit' THEN e.amount ELSE 0 END), 0) AS total_debit,
                COALESCE(SUM(CASE WHEN e.amount_type = 'credit' THEN e.amount ELSE 0 END), 0) AS total_credit,
                COUNT(e.id) AS total_entries,
                MAX(e.entry_date) AS last_entry_date
            FROM companies c
            LEFT JOIN entries e ON e.company_id = c.id
            GROUP BY c.id, c.name
            ORDER BY
                (COALESCE(SUM(CASE WHEN e.amount_type = 'debit' THEN e.amount ELSE 0 END), 0)
                 + COALESCE(SUM(CASE WHEN e.amount_type = 'credit' THEN e.amount ELSE 0 END), 0)) DESC,
                LOWER(c.name) ASC
        """)
        rows = cursor.fetchall()

        companies = []
        grand_debit = 0.0
        grand_credit = 0.0
        for row in rows:
            item = _format_summary_row(
                row,
                {
                    "company_id": int(row["company_id"]),
                    "company_name": row["company_name"],
                    "last_entry_date": row["last_entry_date"],
                },
            )
            grand_debit += item["total_debit"]
            grand_credit += item["total_credit"]
            companies.append(item)

        totals = {
            "total_companies": len(companies),
            "active_companies": sum(1 for c in companies if c["total_entries"] > 0),
            "grand_total_debit": round(grand_debit, 2),
            "grand_total_credit": round(grand_credit, 2),
        }
        return companies, totals
    finally:
        conn.close()


def get_company_detail(company_id: int) -> Optional[dict]:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            f"""
            SELECT
                c.id AS company_id,
                c.name AS company_name,
                COALESCE(SUM(CASE WHEN e.amount_type = 'debit' THEN e.amount ELSE 0 END), 0) AS total_debit,
                COALESCE(SUM(CASE WHEN e.amount_type = 'credit' THEN e.amount ELSE 0 END), 0) AS total_credit,
                COUNT(e.id) AS total_entries
            FROM companies c
            LEFT JOIN entries e ON e.company_id = c.id
            WHERE c.id = {PH}
            GROUP BY c.id, c.name
            """,
            (company_id,),
        )
        row = cursor.fetchone()
        if not row:
            return None
        return _format_summary_row(
            row,
            {"company_id": int(row["company_id"]), "company_name": row["company_name"]},
        )
    finally:
        conn.close()


def get_company_monthly_breakdown(company_id: int) -> list[dict]:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            f"""
            SELECT
                SUBSTR(entry_date, 1, 7) AS month,
                SUM(CASE WHEN amount_type = 'debit' THEN amount ELSE 0 END) AS total_debit,
                SUM(CASE WHEN amount_type = 'credit' THEN amount ELSE 0 END) AS total_credit,
                COUNT(*) AS total_entries
            FROM entries
            WHERE company_id = {PH}
            GROUP BY SUBSTR(entry_date, 1, 7)
            ORDER BY month DESC
            """,
            (company_id,),
        )
        rows = cursor.fetchall()
        return [
            _format_summary_row(row, {"month": row["month"] or "Unknown"})
            for row in rows
        ]
    finally:
        conn.close()
