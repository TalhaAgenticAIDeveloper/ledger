import os
import shutil
import sqlite3
import tempfile
from typing import Optional

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BUNDLED_DB_PATH = os.path.join(BASE_DIR, "ledger.db")


def _resolve_db_path() -> str:
    env_path = os.environ.get("LEDGER_DB_PATH")
    if env_path:
        return env_path

    # Vercel serverless functions have a read-only deployment directory; use temp storage there.
    if os.environ.get("VERCEL") or not os.access(BASE_DIR, os.W_OK):
        tmp_db = os.path.join(tempfile.gettempdir(), "ledger.db")
        if not os.path.exists(tmp_db) and os.path.exists(BUNDLED_DB_PATH):
            shutil.copyfile(BUNDLED_DB_PATH, tmp_db)
            os.chmod(tmp_db, 0o644)
        return tmp_db

    return BUNDLED_DB_PATH


DB_PATH = _resolve_db_path()


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def normalize_name(name: str) -> str:
    """Collapse extra whitespace so company names don't split on spacing typos."""
    return " ".join((name or "").strip().split())


def get_or_create_company(name: str, conn: Optional[sqlite3.Connection] = None) -> tuple[int, str]:
    clean_name = normalize_name(name)
    if not clean_name:
        raise ValueError("Company name cannot be empty")

    owns_conn = conn is None
    if owns_conn:
        conn = get_connection()

    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, name FROM companies WHERE name = ? COLLATE NOCASE",
            (clean_name,),
        )
        existing = cursor.fetchone()
        if existing:
            return existing["id"], existing["name"]

        cursor.execute("INSERT INTO companies (name) VALUES (?)", (clean_name,))
        if owns_conn:
            conn.commit()
        return cursor.lastrowid, clean_name
    finally:
        if owns_conn:
            conn.close()


def init_db():
    conn = get_connection()
    try:
        cursor = conn.cursor()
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

        # Auto-migrate older databases that lack entries.company_id
        columns = {row["name"] for row in cursor.execute("PRAGMA table_info(entries)").fetchall()}
        if "company_id" not in columns:
            cursor.execute(
                "ALTER TABLE entries ADD COLUMN company_id INTEGER REFERENCES companies(id)"
            )

        # Backfill any legacy rows missing company_id
        unlinked = cursor.execute(
            "SELECT id, company_name FROM entries WHERE company_id IS NULL"
        ).fetchall()
        for row in unlinked:
            comp_id, canonical_name = get_or_create_company(row["company_name"] or "Unknown", conn=conn)
            cursor.execute(
                "UPDATE entries SET company_id = ?, company_name = ? WHERE id = ?",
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
        rows = conn.execute(
            "SELECT id, name, created_at FROM companies ORDER BY name COLLATE NOCASE ASC"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def rename_company(company_id: int, new_name: str) -> str:
    clean_name = normalize_name(new_name)
    if not clean_name:
        raise ValueError("Company name cannot be empty")

    conn = get_connection()
    try:
        cursor = conn.cursor()
        existing = cursor.execute(
            "SELECT id FROM companies WHERE name = ? COLLATE NOCASE AND id != ?",
            (clean_name, company_id),
        ).fetchone()
        if existing:
            raise ValueError(f"Company '{clean_name}' already exists")

        cursor.execute("UPDATE companies SET name = ? WHERE id = ?", (clean_name, company_id))
        if cursor.rowcount == 0:
            raise ValueError("Company not found")

        cursor.execute("UPDATE entries SET company_name = ? WHERE company_id = ?", (clean_name, company_id))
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
            comp = cursor.execute(
                "SELECT id, name FROM companies WHERE id = ?",
                (company_id,),
            ).fetchone()
            if not comp:
                raise ValueError("Selected company does not exist")
            resolved_id, resolved_name = comp["id"], comp["name"]
        else:
            resolved_id, resolved_name = get_or_create_company(company_name or "", conn=conn)

        cursor.execute(
            """
            INSERT INTO entries (entry_date, company_id, company_name, description, amount_type, amount)
            VALUES (?, ?, ?, ?, ?, ?)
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
        return cursor.lastrowid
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
            comp = cursor.execute(
                "SELECT id, name FROM companies WHERE id = ?",
                (company_id,),
            ).fetchone()
            if not comp:
                raise ValueError("Selected company does not exist")
            resolved_id, resolved_name = comp["id"], comp["name"]
        else:
            resolved_id, resolved_name = get_or_create_company(company_name or "", conn=conn)

        cursor.execute(
            """
            UPDATE entries
            SET entry_date = ?, company_id = ?, company_name = ?, description = ?, amount_type = ?, amount = ?
            WHERE id = ?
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
        cursor.execute("DELETE FROM entries WHERE id = ?", (entry_id,))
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
        conditions = []
        params = []

        if month and month != "all":
            conditions.append("strftime('%Y-%m', e.entry_date) = ?")
            params.append(month.strip())
        if company_id:
            conditions.append("e.company_id = ?")
            params.append(company_id)
        if amount_type and amount_type.lower() in ("debit", "credit"):
            conditions.append("e.amount_type = ?")
            params.append(amount_type.lower())
        if search and search.strip():
            like_val = f"%{search.strip()}%"
            conditions.append("(COALESCE(c.name, e.company_name) LIKE ? OR COALESCE(e.description, '') LIKE ?)")
            params.extend([like_val, like_val])

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        limit_clause = "LIMIT ?" if limit is not None else ""
        if limit is not None:
            params.append(limit)

        query = f"""
            SELECT
                e.id,
                e.entry_date,
                strftime('%Y-%m', e.entry_date) AS month,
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
        rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_all_entries(limit: Optional[int] = None) -> list[dict]:
    return get_entries(limit=limit)


def get_available_months() -> list[str]:
    conn = get_connection()
    try:
        rows = conn.execute("""
            SELECT DISTINCT strftime('%Y-%m', entry_date) AS month
            FROM entries
            WHERE entry_date IS NOT NULL AND entry_date != ''
            ORDER BY month DESC
        """).fetchall()
        return [r["month"] for r in rows if r["month"]]
    finally:
        conn.close()


def _format_summary_row(row, extra_fields: dict) -> dict:
    deb = float(row["total_debit"] or 0.0)
    cred = float(row["total_credit"] or 0.0)
    result = {
        **extra_fields,
        "total_debit": round(deb, 2),
        "total_credit": round(cred, 2),
        "total_entries": int(row["total_entries"] or 0),
    }
    return result


def get_monthly_summary():
    """Returns month-wise Debit, Credit, and grand totals."""
    conn = get_connection()
    try:
        rows = conn.execute("""
            SELECT
                strftime('%Y-%m', entry_date) AS month,
                SUM(CASE WHEN amount_type = 'debit' THEN amount ELSE 0 END) AS total_debit,
                SUM(CASE WHEN amount_type = 'credit' THEN amount ELSE 0 END) AS total_credit,
                COUNT(*) AS total_entries
            FROM entries
            GROUP BY strftime('%Y-%m', entry_date)
            ORDER BY month DESC
        """).fetchall()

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
        params = []
        where_clause = ""
        if month and month != "all":
            where_clause = "WHERE strftime('%Y-%m', entry_date) = ?"
            params.append(month.strip())

        row = conn.execute(
            f"""
            SELECT
                COALESCE(SUM(CASE WHEN amount_type = 'debit' THEN amount ELSE 0 END), 0) AS total_debit,
                COALESCE(SUM(CASE WHEN amount_type = 'credit' THEN amount ELSE 0 END), 0) AS total_credit,
                COUNT(*) AS total_entries
            FROM entries
            {where_clause}
            """,
            params,
        ).fetchone()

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
        params = []
        where_clause = ""
        if month and month != "all":
            where_clause = "WHERE strftime('%Y-%m', e.entry_date) = ?"
            params.append(month.strip())

        rows = conn.execute(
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
            ORDER BY (total_debit + total_credit) DESC, company_name COLLATE NOCASE ASC
            """,
            params,
        ).fetchall()

        return [
            _format_summary_row(
                row,
                {
                    "month": month or "all",
                    "company_id": row["company_id"],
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
        rows = conn.execute(
            """
            SELECT
                strftime('%Y-%m', e.entry_date) AS month,
                e.company_id,
                COALESCE(c.name, e.company_name) AS company_name,
                SUM(CASE WHEN e.amount_type = 'debit' THEN e.amount ELSE 0 END) AS total_debit,
                SUM(CASE WHEN e.amount_type = 'credit' THEN e.amount ELSE 0 END) AS total_credit,
                COUNT(*) AS total_entries
            FROM entries e
            LEFT JOIN companies c ON e.company_id = c.id
            GROUP BY strftime('%Y-%m', e.entry_date), e.company_id, COALESCE(c.name, e.company_name)
            ORDER BY month DESC, (total_debit + total_credit) DESC, company_name COLLATE NOCASE ASC
            """
        ).fetchall()

        return [
            _format_summary_row(
                row,
                {
                    "month": row["month"] or "Unknown",
                    "company_id": row["company_id"],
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
        rows = conn.execute("""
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
            ORDER BY (total_debit + total_credit) DESC, c.name COLLATE NOCASE ASC
        """).fetchall()

        companies = []
        grand_debit = 0.0
        grand_credit = 0.0
        for row in rows:
            item = _format_summary_row(
                row,
                {
                    "company_id": row["company_id"],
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
        row = conn.execute(
            """
            SELECT
                c.id AS company_id,
                c.name AS company_name,
                COALESCE(SUM(CASE WHEN e.amount_type = 'debit' THEN e.amount ELSE 0 END), 0) AS total_debit,
                COALESCE(SUM(CASE WHEN e.amount_type = 'credit' THEN e.amount ELSE 0 END), 0) AS total_credit,
                COUNT(e.id) AS total_entries
            FROM companies c
            LEFT JOIN entries e ON e.company_id = c.id
            WHERE c.id = ?
            GROUP BY c.id, c.name
            """,
            (company_id,),
        ).fetchone()
        if not row:
            return None
        return _format_summary_row(
            row,
            {"company_id": row["company_id"], "company_name": row["company_name"]},
        )
    finally:
        conn.close()


def get_company_monthly_breakdown(company_id: int) -> list[dict]:
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT
                strftime('%Y-%m', entry_date) AS month,
                SUM(CASE WHEN amount_type = 'debit' THEN amount ELSE 0 END) AS total_debit,
                SUM(CASE WHEN amount_type = 'credit' THEN amount ELSE 0 END) AS total_credit,
                COUNT(*) AS total_entries
            FROM entries
            WHERE company_id = ?
            GROUP BY strftime('%Y-%m', entry_date)
            ORDER BY month DESC
            """,
            (company_id,),
        ).fetchall()
        return [
            _format_summary_row(row, {"month": row["month"] or "Unknown"})
            for row in rows
        ]
    finally:
        conn.close()
