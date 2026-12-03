# Ledger Bookkeeping Application

A simple, lightweight ledger application with a clean single-page monthly and company-wise Debit/Credit view. Supports **local SQLite** out of the box and **permanent PostgreSQL** storage on Vercel.

## Features
1. **Top Month Selector**:
   - Defaults automatically to the **current month** (`YYYY-MM`), with a dropdown to switch to any previous month or **All Months**.
2. **Monthly Totals**:
   - Shows **Total Debit** and **Total Credit** for the selected month.
3. **Company List & Entries Pop-up**:
   - Lists every company with transactions in the selected month along with its **Total Debit**, **Total Credit**, and **Entries** count.
   - Clicking any company opens a **pop-up modal** displaying every individual entry for that company (with **Add Entry**, **Edit**, **Delete**, **Rename Company**, and **CSV Export**).
4. **New Entry Pop-up**:
   - Date picker, Company dropdown (with inline `+ Add New Company...`), Item/Description, `DEBIT` / `CREDIT`, and Amount (PKR).

## How to Run Locally
- Double-click **`run_ledger.bat`**, or run:
  ```powershell
  python -m uvicorn app:app --host 127.0.0.1 --port 8050 --reload
  ```
- Open **http://localhost:8050** in your browser. Data is stored permanently in `D:\ledger\ledger.db`.

## Permanent Cloud Deployment on Vercel (PostgreSQL)
Vercel serverless functions do not have persistent local disk storage, so SQLite resets across restarts. To keep all additions, edits, and deletions permanently on Vercel:

1. Create a free PostgreSQL database (for example via **Vercel Dashboard → Storage → Neon**, or directly on [neon.tech](https://neon.tech) / [supabase.com](https://supabase.com)).
2. Copy the PostgreSQL connection string and add it in **Vercel Project → Settings → Environment Variables** as `DATABASE_URL` (or `POSTGRES_URL`).
3. Redeploy on Vercel. Tables (`companies`, `entries`) are created automatically on startup.
