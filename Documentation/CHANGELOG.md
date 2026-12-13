# CHANGELOG

## Version 3.0
- Initial documentation package.

## Version 3.1
- Built containerized Python/Flask web application (`Dockerfile`, `docker-compose.yml`, `app.py`, `budget_engine.py`) using LibreOffice Calc (`HomeBudget.ods`) as the default workbook format.
- Implemented first-connect encrypted authentication for `BankAdmin` stored in `/app/data/.auth` (PBKDF2-HMAC-SHA256 + Fernet).
- Implemented all specification ETL functions (`fnImportBankFolder`, `fnFindHeaderRow`, `fnNormalizeHeader`, `fnMakeHeadersUnique`, `fnStandardizeColumns`, `fnEnsureAmountColumns`, `fnNormalizeMerchant`, `fnAssignCategory`, `fnExtractErrorMessage`) with support for headerless CIBC Chequing/VISA/MBNA CSVs and SHA-256 `TransactionKey` deduplication.

## Version 3.2
- Optimized `.ods` workbook loading to single-pass `sheet_name=None` parsing, capped Exceptions Review rendering to the top 50 grouped merchants per load, and increased Gunicorn worker timeout to 120 seconds.
- Seeded canonical fixed merchant categories, merchant normalization rules, and transfer/payment exclusions (`Excluded / Transfer`) from `Budget_AI_Context.md`.
- Replaced free-text category input in Exceptions Review with a governed Category dropdown menu including an **Other (Add New Category)...** option.