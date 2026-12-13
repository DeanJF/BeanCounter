# Home Budget System Technical Specification

## 1. Runtime & Persistence Architecture
- **Application Stack:** Python 3.11, Flask, Gunicorn (`--workers 2 --timeout 120`), `pandas`, `odfpy`, and `cryptography`.
- **Containerization:** Runs in Docker (`home-budget-tool`, port `8080`) with persistent storage mounted at `/app/data` (`./budget_data` on host).
- **Default Spreadsheet Format:** LibreOffice Calc OpenDocument Spreadsheet (`HomeBudget.ods`), recalculated/exported via headless `libreoffice-calc`.

## 2. Authentication & Security (`.auth`)
- **Username:** Fixed to `BankAdmin`.
- **First-Connect Initialization:** When `/app/data/.auth` is absent or empty, `/auth` prompts for initial password creation (minimum 8 characters + confirmation).
- **Encryption:** Derives a 256-bit key using `PBKDF2-HMAC-SHA256` (390,000 iterations, random 16-byte salt), encrypts the JSON verifier payload with `Fernet`, and writes `/app/data/.auth` with `0600` file permissions.

## 3. Workbook Tables (`HomeBudget.ods`)
1. **`tblMerchantRules`**: `RuleID`, `SearchPattern`, `NormalizedMerchant`, `Category`, `Approved`, `UpdatedAt`.
2. **`tblTransactions`**: `TransactionKey`, `Date`, `RawMerchant`, `NormalizedMerchant`, `Description`, `Debit`, `Credit`, `Amount`, `Account`, `Category`, `Status`, `SourceFile`.
3. **`tblAudit`**: `Timestamp`, `Severity`, `Function`, `Message`, `SourceFile`.
4. **`tblImportHistory`**: `ImportID`, `Timestamp`, `FileName`, `AccountType`, `RowsImported`, `Status`.

## 4. Core Pipeline Functions (`budget_engine.py`)
- `fnImportBankFolder`: Orchestrates backup creation, CSV discovery in `/app/data/imports/`, format detection (headered vs. headerless CIBC Chequing/VISA/MBNA exports), SHA-256 `TransactionKey` deduplication (`Date|RawMerchant|Amount|Account`), workbook persistence, and archival to `/app/data/archive/`.
- `fnFindHeaderRow`: Scans the first 15 non-empty lines for standard banking column keywords; returns `-1` for headerless CSV exports.
- `fnNormalizeHeader`: Maps vendor-specific headers (`Transaction Date`, `Payee`, `Withdrawal`, `Deposit`, etc.) to canonical names (`date`, `description`, `debit`, `credit`, `amount`).
- `fnMakeHeadersUnique`: Appends numeric suffixes (`_1`, `_2`) to duplicate column headers.
- `fnStandardizeColumns`: Parses dates into `YYYY-MM-DD`, strips invalid/summary rows, and sets `RawMerchant`, `Description`, and `Account`.
- `fnEnsureAmountColumns`: Strips currency symbols/commas and normalizes `Debit`, `Credit`, and signed `Amount` (`Credit - Debit`).
- `fnNormalizeMerchant`: Applies canonical merchant aliases (`WAL-MART` $\rightarrow$ `WALMART`, `AMZN MKTP*` $\rightarrow$ `AMAZON`, etc.), filters excluded transfers/payments, and evaluates regex/substring patterns against `tblMerchantRules`.
- `fnAssignCategory`: Populates `NormalizedMerchant`, `Category`, and `Status` (`Categorized`, `Excluded`, or `Exception`) across transaction DataFrames.
- `fnExtractErrorMessage`: Formats exception class names and messages for `tblAudit` and UI flash banners.

## 5. Audit Severities
- `INFO`: Normal operational milestones (imports, rule approvals, full refreshes).
- `WARNING`: Governance blocks or non-fatal anomalies.
- `ERROR`: File-level import failures (logged and recorded as `FAILED` in `tblImportHistory` without halting batch imports).
- `FATAL`: Critical system/workbook integrity failures.