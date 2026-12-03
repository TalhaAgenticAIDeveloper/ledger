import csv
import io
import os
from datetime import date
from typing import Optional
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates

import database

app = FastAPI(title="Simple Ledger System")

# Ensure DB and schema migrations are initialized
database.init_db()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))


def _redirect_url(**params) -> str:
    clean_params = {k: v for k, v in params.items() if v is not None and v != ""}
    if not clean_params:
        return "/"
    return "/?" + urlencode(clean_params)


def _csv_response(headers: list[str], rows: list[list], filename: str) -> StreamingResponse:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    writer.writerows(rows)
    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _parse_optional_int(val: Optional[str]) -> Optional[int]:
    if not val or val.strip() in ("", "new", "all"):
        return None
    try:
        return int(val)
    except ValueError:
        return None


def _resolve_company_args(company_id_raw: Optional[str], new_company_name: Optional[str]):
    parsed_id = _parse_optional_int(company_id_raw)
    if parsed_id is not None:
        return parsed_id, None
    clean_name = database.normalize_name(new_company_name or "")
    if not clean_name:
        raise HTTPException(status_code=400, detail="Please select a company or enter a new company name.")
    return None, clean_name


@app.get("/", response_class=HTMLResponse)
async def index(
    request: Request,
    month: Optional[str] = None,
    open_company_id: Optional[str] = None,
    message: Optional[str] = None,
    error: Optional[str] = None,
):
    current_month = date.today().strftime("%Y-%m")
    db_months = database.get_available_months()
    available_months = sorted({current_month, *db_months}, reverse=True)

    active_month = month.strip() if month and month.strip() else current_month
    month_totals = database.get_month_totals(active_month)
    company_rows = database.get_month_company_breakdown(active_month)
    companies = database.get_all_companies()

    html_content = templates.get_template("index.html").render(
        {
            "request": request,
            "today": date.today().isoformat(),
            "current_month": current_month,
            "active_month": active_month,
            "available_months": available_months,
            "month_totals": month_totals,
            "company_rows": company_rows,
            "companies": companies,
            "open_company_id": _parse_optional_int(open_company_id),
            "is_persistent": database.is_persistent_storage(),
            "storage_mode": "PostgreSQL" if database.USE_POSTGRES else "SQLite",
            "message": message,
            "error": error,
        }
    )
    return HTMLResponse(content=html_content)


@app.get("/api/health", response_class=JSONResponse)
async def health_check():
    return {
        "status": "ok",
        "storage_mode": "postgresql" if database.USE_POSTGRES else "sqlite",
        "persistent": database.is_persistent_storage(),
        "db_path": database.DB_PATH,
        "template_exists": os.path.exists(os.path.join(BASE_DIR, "templates", "index.html")),
    }


@app.get("/api/company-entries", response_class=JSONResponse)
async def api_company_entries(company_id: int, month: Optional[str] = None):
    company = database.get_company_detail(company_id)
    if not company:
        raise HTTPException(status_code=404, detail="Company not found")

    entries = database.get_entries(month=month, company_id=company_id)
    total_debit = round(sum(e["amount"] for e in entries if e["amount_type"] == "debit"), 2)
    total_credit = round(sum(e["amount"] for e in entries if e["amount_type"] == "credit"), 2)

    return {
        "company_id": company["company_id"],
        "company_name": company["company_name"],
        "month": month or "all",
        "total_debit": total_debit,
        "total_credit": total_credit,
        "total_entries": len(entries),
        "entries": entries,
    }


@app.post("/add-entry")
async def add_entry_endpoint(
    entry_date: str = Form(...),
    company_id: Optional[str] = Form(None),
    new_company_name: Optional[str] = Form(None),
    description: str = Form(""),
    amount_type: str = Form(...),
    amount: float = Form(...),
):
    entry_month = entry_date.strip()[:7] if len(entry_date.strip()) >= 7 else date.today().strftime("%Y-%m")

    if amount_type.lower() not in ("debit", "credit"):
        return RedirectResponse(
            url=_redirect_url(month=entry_month, error="Amount type must be Debit or Credit."),
            status_code=303,
        )
    if amount <= 0:
        return RedirectResponse(
            url=_redirect_url(month=entry_month, error="Amount must be greater than 0."),
            status_code=303,
        )

    try:
        resolved_id, resolved_name = _resolve_company_args(company_id, new_company_name)
        database.add_entry(entry_date, resolved_id, resolved_name, description, amount_type, amount)
    except (HTTPException, ValueError) as exc:
        detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
        return RedirectResponse(url=_redirect_url(month=entry_month, error=detail), status_code=303)

    return RedirectResponse(
        url=_redirect_url(month=entry_month, message="Entry saved successfully!"),
        status_code=303,
    )


@app.post("/edit-entry/{entry_id}")
async def edit_entry_endpoint(
    entry_id: int,
    entry_date: str = Form(...),
    company_id: Optional[str] = Form(None),
    new_company_name: Optional[str] = Form(None),
    description: str = Form(""),
    amount_type: str = Form(...),
    amount: float = Form(...),
    return_month: Optional[str] = Form(None),
    return_company_id: Optional[str] = Form(None),
):
    target_month = return_month or (entry_date.strip()[:7] if len(entry_date.strip()) >= 7 else None)

    if amount_type.lower() not in ("debit", "credit") or amount <= 0:
        return RedirectResponse(
            url=_redirect_url(
                month=target_month,
                open_company_id=return_company_id,
                error="Invalid amount or transaction type.",
            ),
            status_code=303,
        )

    try:
        resolved_id, resolved_name = _resolve_company_args(company_id, new_company_name)
        updated = database.update_entry(
            entry_id, entry_date, resolved_id, resolved_name, description, amount_type, amount
        )
    except (HTTPException, ValueError) as exc:
        detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
        return RedirectResponse(
            url=_redirect_url(month=target_month, open_company_id=return_company_id, error=detail),
            status_code=303,
        )

    msg = "Entry updated successfully!" if updated else "Entry not found."
    return RedirectResponse(
        url=_redirect_url(month=target_month, open_company_id=return_company_id, message=msg),
        status_code=303,
    )


@app.post("/delete-entry/{entry_id}")
async def delete_entry_endpoint(
    entry_id: int,
    return_month: Optional[str] = Form(None),
    return_company_id: Optional[str] = Form(None),
):
    database.delete_entry(entry_id)
    return RedirectResponse(
        url=_redirect_url(
            month=return_month,
            open_company_id=return_company_id,
            message="Entry deleted successfully!",
        ),
        status_code=303,
    )


@app.post("/rename-company/{company_id}")
async def rename_company_endpoint(
    company_id: int,
    new_name: str = Form(...),
    return_month: Optional[str] = Form(None),
):
    try:
        renamed = database.rename_company(company_id, new_name)
        return RedirectResponse(
            url=_redirect_url(
                month=return_month,
                open_company_id=company_id,
                message=f"Company renamed to '{renamed}'!",
            ),
            status_code=303,
        )
    except ValueError as exc:
        return RedirectResponse(
            url=_redirect_url(month=return_month, open_company_id=company_id, error=str(exc)),
            status_code=303,
        )


@app.get("/download-month-company-summary")
async def download_month_company_summary(month: Optional[str] = None):
    if month and month != "all":
        breakdown = database.get_month_company_breakdown(month)
        rows = [
            [
                month,
                row["company_name"],
                f"{row['total_debit']:.2f}",
                f"{row['total_credit']:.2f}",
                row["total_entries"],
            ]
            for row in breakdown
        ]
        suffix = month
    else:
        breakdown = database.get_month_company_all_rows()
        rows = [
            [
                row["month"],
                row["company_name"],
                f"{row['total_debit']:.2f}",
                f"{row['total_credit']:.2f}",
                row["total_entries"],
            ]
            for row in breakdown
        ]
        suffix = "all_months"

    return _csv_response(
        ["Month", "Company Name", "Total Debit", "Total Credit", "Entries Count"],
        rows,
        f"ledger_month_company_{suffix}_{date.today().isoformat()}.csv",
    )


@app.get("/download-company-ledger/{company_id}")
async def download_company_ledger(company_id: int, month: Optional[str] = None):
    company = database.get_company_detail(company_id)
    if not company:
        raise HTTPException(status_code=404, detail="Company not found")

    entries = database.get_entries(month=month, company_id=company_id)
    total_debit = round(sum(e["amount"] for e in entries if e["amount_type"] == "debit"), 2)
    total_credit = round(sum(e["amount"] for e in entries if e["amount_type"] == "credit"), 2)

    rows = [
        [
            e["id"],
            e["entry_date"],
            e["company_name"],
            e["description"] or "",
            e["amount_type"].upper(),
            f"{e['amount']:.2f}",
        ]
        for e in entries
    ]
    rows.append([])
    rows.append(["TOTAL DEBIT", f"{total_debit:.2f}", "TOTAL CREDIT", f"{total_credit:.2f}", "ENTRIES", len(entries)])

    safe_name = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in company["company_name"])
    suffix = month if (month and month != "all") else "all_months"
    return _csv_response(
        ["ID", "Date", "Company Name", "Description", "Type (Debit/Credit)", "Amount"],
        rows,
        f"ledger_{safe_name}_{suffix}_{date.today().isoformat()}.csv",
    )


@app.get("/download-all-entries")
async def download_all_entries(month: Optional[str] = None):
    entries = database.get_entries(month=month)
    rows = [
        [
            e["id"],
            e["entry_date"],
            e["company_name"],
            e["description"] or "",
            e["amount_type"].upper(),
            f"{e['amount']:.2f}",
        ]
        for e in entries
    ]
    suffix = month if (month and month != "all") else "all_months"
    return _csv_response(
        ["ID", "Date", "Company Name", "Description", "Type (Debit/Credit)", "Amount"],
        rows,
        f"ledger_entries_{suffix}_{date.today().isoformat()}.csv",
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="127.0.0.1", port=8050, reload=True)
