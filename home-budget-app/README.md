# Home Budgeting Tool (Containerized Web App & LibreOffice Workbook)

See `Budget_System_Specification.md` for full architectural, authentication, and ETL technical details.

## Overview
The Home Budgeting Tool is a Dockerized Python/Flask web application backed by **LibreOffice Calc (`HomeBudget.ods`)** as its native spreadsheet datastore. It provides encrypted single-admin authentication (`BankAdmin` via `.auth`), automated CSV bank statement ingestion, deterministic deduplication, rule-based merchant normalization, an Exceptions Review workflow with category dropdowns, and automated archival/backups.

## Quick Start (Docker)
1. Build and launch the container:
   ```bash
   docker compose up -d --build
   ```
2. Open `http://localhost:8080` in a browser.
3. **First-Connect Setup:** Enter and confirm a password (minimum 8 characters) for `BankAdmin`. The credential payload is encrypted via PBKDF2-HMAC-SHA256 + Fernet and persisted to `/app/data/.auth` (`chmod 600`).

## Monthly Workflow
1. Download CIBC Chequing, CIBC VISA, and MBNA CSV exports.
2. Sign in to the web dashboard (`http://localhost:8080`) as `BankAdmin`.
3. Select the account type (or leave on **Auto-Detect**) and upload the CSV files in **Upload Bank Statements**.
   - The engine automatically creates a dated backup of `HomeBudget.ods`, normalizes headers/amounts, deduplicates transactions via `TransactionKey`, categorizes rows against `tblMerchantRules`, and moves processed CSVs to `/app/data/archive/`.
4. Review **System Audit Log (`tblAudit`)** and KPI cards on the dashboard.
5. Review **Reconciliation by Category** and **Recent Transactions (`tblTransactions`)**.
6. Review **Exceptions Review** (uncategorized merchants):
   - Select an existing category from the dropdown or choose **Other (Add New Category)...** to create a new category.
   - Click **Approve** to save the rule to `tblMerchantRules`, log the change in `CHANGELOG.md`, and immediately re-evaluate all remaining uncategorized transactions.
7. Click **Refresh All & Sync Rules** if needed, then click **Download HomeBudget.ods** (or open `./budget_data/HomeBudget.ods` directly in LibreOffice Calc).

## Success Criteria
- **Categorization Coverage:** $\ge 95\%$
- **Duplicate Keys:** $0$
- **Files Failed:** $0$
- **Fatal Audit Records:** $0$