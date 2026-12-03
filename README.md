# Ledger Bookkeeping Application

A simple, lightweight local ledger application running from **`D:\ledger`** with a clean single-page monthly and company-wise Debit/Credit view.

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
5. **Data Storage**:
   - All data is stored locally in SQLite (`D:\ledger\ledger.db`). Zero cloud dependency, 100% private.

## How to Run
- Double-click **`run_ledger.bat`**, or run:
  ```powershell
  python -m uvicorn app:app --host 127.0.0.1 --port 8050
  ```
- Open **http://localhost:8050** in your browser.
