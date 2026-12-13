# Disaster Recovery

## Automated Backups & Archival
- **Workbook Backups:** Every execution of `fnImportBankFolder` automatically copies `HomeBudget.ods` to `/app/data/backups/HomeBudget_Backup_YYYYMMDD_HHMMSS.ods` before modifying data.
- **Source CSV Archival:** Successfully imported bank statement CSVs are moved from `/app/data/imports/` to `/app/data/archive/YYYYMMDD_HHMMSS_<filename>.csv`.
- **Credentials & Change Log:** `/app/data/.auth` and `/app/data/CHANGELOG.md` reside on the persistent host-mounted volume (`./budget_data`).

## Recovery Procedure
1. Stop the running container if active:
   ```bash
   docker compose down
   ```
2. Restore the latest clean workbook snapshot from `./budget_data/backups/`:
   ```bash
   cp ./budget_data/backups/HomeBudget_Backup_<TIMESTAMP>.ods ./budget_data/HomeBudget.ods
   ```
3. *(Optional)* If re-ingesting archived statements, copy the desired CSV files from `./budget_data/archive/` back into `./budget_data/imports/`.
4. Restart the container:
   ```bash
   docker compose up -d
   ```
5. Sign in as `BankAdmin` at `http://localhost:8080`, click **Refresh All & Sync Rules**, and re-import any staged CSVs.

## Verification Checklist
- Categorization coverage $\ge 95\%$
- Duplicate Keys $= 0$
- Files Failed $= 0$
- Fatal Audit Records $= 0$
- `HomeBudget.ods` opens cleanly in LibreOffice Calc across all four sheets (`tblMerchantRules`, `tblTransactions`, `tblAudit`, `tblImportHistory`).