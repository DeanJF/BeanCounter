import fcntl
import hashlib
import os
import re
import shutil
import subprocess
import uuid
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd


class BudgetEngine:
    """Core ETL, Governance, Reconciliation, and LibreOffice (.ods) persistence engine."""

    APP_VERSION = "0.00"

    REQUIRED_SHEETS = [
        "tblMerchantRules",
        "tblTransactions",
        "tblAudit",
        "tblImportHistory",
    ]

    TX_COLS = [
        "TransactionKey", "Date", "RawMerchant", "NormalizedMerchant",
        "Description", "Debit", "Credit", "Amount", "Account",
        "Category", "Status", "SourceFile",
    ]

    DEFAULT_CATEGORIES = [
        "Groceries", "Entertainment", "Transportation", "Medical",
        "Clothing", "Pets", "Sports & Physical Activity",
        "Vehicle Maintenance", "House Maintenance", "Utilities",
        "Insurance", "Property Taxes", "Mortgage", "Excluded / Transfer",
    ]

    EXCLUDED_PATTERNS = [
        r"\bPAYMENT\b",
        r"TO/FROM ACCOUNT",
        r"TO/FROM CARD",
        r"INTERNET TRANSFER",
        r"INTERNET BILL PAYMENT",
        r"^\*{4,}\d{4}$",
        r"^X{4,}\d{4}$",
    ]

    NORMALIZATION_MAP = [
        (r"WAL-?MART(\s+STORE)?", "WALMART"),
        (r"COSTCO\s+WHOLESALE", "COSTCO"),
        (r"SHOPPERS\s+DRUG\s+M(ART)?", "SHOPPERS DRUG MART"),
        (r"ONCE\s+UPON\s+CHD", "ONCE UPON A CHILD"),
        (r"AMAZON\.CA\*?|AMZN\s+MKTP\*?", "AMAZON"),
        (r"APPLE\.COM/BILL", "APPLE SERVICES"),
        (r"ADVANTAGE\s+AIRTECH\s+CLIMATE", "ADVANTAGE AIRTECH"),
        (r"HARCOURT\s+GENERA(L\s+STORE)?", "HARCOURT GENERAL STORE"),
    ]

    _COMPILED_EXCLUDED = [re.compile(p, flags=re.IGNORECASE) for p in EXCLUDED_PATTERNS]
    _COMPILED_NORM_MAP = [(re.compile(p, flags=re.IGNORECASE), repl) for p, repl in NORMALIZATION_MAP]
    _RE_SPACES = re.compile(r"\s+")
    _RE_ETRANSFER_STATUS = re.compile(r"^INTERNET BANKING\s+E-TRANSFER\s+(RECLAIM|STOP)\s*\d*$")
    _RE_ETRANSFER = re.compile(r"^INTERNET BANKING\s+E-TRANSFER\s+\d+\s+")
    _RE_POS_INTERAC = re.compile(r"^POINT OF SALE\s*-\s*INTERAC\s+(?:RETAIL\s+PURCHASE|REFUND|RETURN)\s+\d*\s*")
    _RE_EFT = re.compile(r"^ELECTRONIC FUNDS TRANSFER\s+(?:PREAUTHORIZED DEBIT|DEPOSIT|PAY|CREDIT|DEBIT|MISC\s+PAYMENT)\s+")
    _RE_IBANK = re.compile(r"^INTERNET BANKING\s+(?:INTERNET\s+BILL\s+PAY|INTERNET\s+DEPOSIT)\s+\d*\s*")
    _RE_BRANCH = re.compile(r"^BRANCH TRANSACTION\s+")
    _RE_ATM = re.compile(r"^AUTOMATED BANKING MACHINE\s+ATM\s+WITHDRAWAL\s+INTERAC(?:/[A-Z0-9\s]+)?$")
    _RE_LEAD_TRACE = re.compile(r"^\d{6,}\s+")
    _RE_STORE_NUM = re.compile(r"\s+#\d+.*$")
    _RE_TRAIL_DIGITS = re.compile(r"\s+\d{4,}$")
    _RE_TRAIL_DOLLAR = re.compile(r"\$\d+(?:\.\d{2})?.*$")

    SEED_RULES = [
        ("COSTCO|WALMART|WAL-MART|JEROME & ALISHA|FOOD BASICS|LONGO'?S|METRO|SOBEYS|LOBLAW", "Groceries", "Groceries"),
        ("AMAZON KIDS\\+", "AMAZON KIDS+", "Entertainment"),
        ("AMAZON|AMZN MKTP|APPLE SERVICES|APPLE\\.COM/BILL|TIM HORTONS|MCDONALDS|WENDY'?S|STARBUCKS|BOOSTER JUICE|A&W|SUBWAY|PIZZA PIZZA|BOSTON PIZZA|DOLLARAMA|CHAPTERS|INDIGO|BEST BUY|GITHUB|MICROSOFT|LCBO|PARTY CITY|DOLLAR TREE|GIANT TIGER|HARCOURT GENERA|REIDS DAIRY", "Entertainment", "Entertainment"),
        ("PETRO-CANADA|SHELL", "Fuel Station", "Transportation"),
        ("SHOPPERS DRUG|HAND & STONE|AJAX COMMUNITY|DR ANGELA FOUNTAIN", "Medical", "Medical"),
        ("ONCE UPON A CHILD|ONCE UPON CHD|VALUE VILLAGE|WINNERS|HOMESENSE", "Clothing", "Clothing"),
        ("PETSMART|GREENHAWK", "Pets", "Pets"),
        ("SPORT CHEK|PRO HOCKEY LIFE|ABC\\*WFCC", "Sports & Physical Activity", "Sports & Physical Activity"),
        ("CANADIAN TIRE|MR LUBE|DURHAM KIA", "Vehicle Maintenance", "Vehicle Maintenance"),
        ("ADVANTAGE AIRTECH|HOME DEPOT", "House Maintenance", "House Maintenance"),
        ("ROGERS|BELL|VIRGIN PLUS|ELEXICON ENERGY|ENBRIDGE|DURHAM WATER", "Utilities", "Utilities"),
        ("CANADA LIFE|MANULIFE|CUMIS|CANADIAN PREMIER LIFE", "Insurance", "Insurance"),
        ("AJAX TAXES|TOWN OF AJAX|DYSART TAX", "Property Taxes", "Property Taxes"),
        ("MORTGAGE PAYMENT|CIBC LOAN LN #3282515986|3282515986", "Mortgage", "Mortgage"),
    ]

    def __init__(self, data_dir: str):
        self.data_dir = Path(data_dir)
        self.imports_dir = self.data_dir / "imports"
        self.archive_dir = self.data_dir / "archive"
        self.backups_dir = self.data_dir / "backups"
        self.workbook_path = self.data_dir / "HomeBudget.ods"
        self.changelog_path = self.data_dir / "CHANGELOG.md"
        self.version_path = self.data_dir / ".version"

        self._cached_mtime_ns: Optional[int] = None
        self._cached_size: Optional[int] = None
        self._cached_tables: Optional[Dict[str, pd.DataFrame]] = None

        for d in (self.data_dir, self.imports_dir, self.archive_dir, self.backups_dir):
            d.mkdir(parents=True, exist_ok=True)

        self._init_storage()

    @contextmanager
    def _exclusive_lock(self):
        """Serialize full read-modify-write workbook transactions across all workers/tabs."""
        lock_file = self.data_dir / ".workbook.lock"
        with lock_file.open("w") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lf, fcntl.LOCK_UN)

    def get_version(self) -> str:
        if not self.version_path.exists():
            return "0.00"
        try:
            raw = self.version_path.read_text(encoding="utf-8").strip()
            val = Decimal(raw).quantize(Decimal("0.00"))
            return f"{val:.2f}"
        except (InvalidOperation, OSError):
            return "0.00"

    def increment_version(self) -> str:
        lock_file = self.data_dir / ".version.lock"
        with lock_file.open("w") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            try:
                current = Decimal(self.get_version())
                updated = (current + Decimal("0.01")).quantize(Decimal("0.00"))
                version_str = f"{updated:.2f}"
                self.version_path.write_text(version_str + "\n", encoding="utf-8")
                return version_str
            finally:
                fcntl.flock(lf, fcntl.LOCK_UN)

    def _sort_rules_df(self, rules_df: pd.DataFrame) -> pd.DataFrame:
        if rules_df.empty:
            return rules_df
        df = rules_df.copy()
        df["_sort_cat"] = df["Category"].fillna("").astype(str).str.strip().str.lower()
        df["_sort_merch"] = df["NormalizedMerchant"].fillna("").astype(str).str.strip().str.lower()
        df["_sort_pat"] = df["SearchPattern"].fillna("").astype(str).str.strip().str.lower()
        return (
            df.sort_values(by=["_sort_cat", "_sort_merch", "_sort_pat"], ascending=[True, True, True])
            .drop(columns=["_sort_cat", "_sort_merch", "_sort_pat"])
            .reset_index(drop=True)
        )

    def _next_rule_id(self, rules_df: pd.DataFrame) -> str:
        if rules_df.empty or "RuleID" not in rules_df.columns:
            return "R001"
        max_num = 0
        for rid in rules_df["RuleID"].dropna().astype(str):
            m = re.match(r"^R(\d+)$", rid.strip(), flags=re.IGNORECASE)
            if m:
                max_num = max(max_num, int(m.group(1)))
        return f"R{max(max_num, len(rules_df)) + 1:03d}"

    def _build_seed_rules_df(self) -> pd.DataFrame:
        now = datetime.utcnow().isoformat(timespec="seconds")
        rows = [
            {
                "RuleID": f"R{idx:03d}",
                "SearchPattern": pattern,
                "NormalizedMerchant": norm_name,
                "Category": category,
                "Approved": True,
                "UpdatedAt": now,
            }
            for idx, (pattern, norm_name, category) in enumerate(self.SEED_RULES, start=1)
        ]
        return self._sort_rules_df(pd.DataFrame(rows))

    def _init_storage(self) -> None:
        with self._exclusive_lock():
            if not self.version_path.exists():
                self.version_path.write_text("0.00\n", encoding="utf-8")

            if not self.changelog_path.exists():
                self.changelog_path.write_text(
                    "# CHANGELOG\n\n## Version 0.00\nInitial Home Budget System release.\n",
                    encoding="utf-8",
                )

            if not self.workbook_path.exists():
                audit_cols = ["Timestamp", "Severity", "Function", "Message", "SourceFile"]
                history_cols = ["ImportID", "Timestamp", "FileName", "AccountType", "RowsImported", "Status"]
                tables = {
                    "tblMerchantRules": self._build_seed_rules_df(),
                    "tblTransactions": pd.DataFrame(columns=self.TX_COLS),
                    "tblAudit": pd.DataFrame(columns=audit_cols),
                    "tblImportHistory": pd.DataFrame(columns=history_cols),
                }
                self._write_workbook_unlocked(tables)

    def _read_workbook_unlocked(self) -> Dict[str, pd.DataFrame]:
        if not self.workbook_path.exists():
            tables = {sheet: pd.DataFrame() for sheet in self.REQUIRED_SHEETS}
            tables["tblTransactions"] = pd.DataFrame(columns=self.TX_COLS)
            return tables

        stat = self.workbook_path.stat()
        if (
            self._cached_tables is not None
            and self._cached_mtime_ns == stat.st_mtime_ns
            and self._cached_size == stat.st_size
        ):
            return {sheet: df.copy() for sheet, df in self._cached_tables.items()}

        tables = {sheet: pd.DataFrame() for sheet in self.REQUIRED_SHEETS}
        loaded = pd.read_excel(self.workbook_path, sheet_name=None, engine="odf")
        for sheet in self.REQUIRED_SHEETS:
            if sheet in loaded:
                tables[sheet] = loaded[sheet]

        if tables["tblTransactions"].empty and list(tables["tblTransactions"].columns) != self.TX_COLS:
            tables["tblTransactions"] = pd.DataFrame(columns=self.TX_COLS)

        for num_col in ("Debit", "Credit", "Amount"):
            if num_col in tables["tblTransactions"].columns:
                tables["tblTransactions"][num_col] = pd.to_numeric(
                    tables["tblTransactions"][num_col], errors="coerce"
                ).fillna(0.0)

        for str_col in self.TX_COLS:
            if str_col not in ("Debit", "Credit", "Amount") and str_col in tables["tblTransactions"].columns:
                tables["tblTransactions"][str_col] = tables["tblTransactions"][str_col].fillna("").astype(str)

        self._cached_mtime_ns = stat.st_mtime_ns
        self._cached_size = stat.st_size
        self._cached_tables = {sheet: df.copy() for sheet, df in tables.items()}
        return tables

    def _write_workbook_unlocked(self, tables: Dict[str, pd.DataFrame]) -> None:
        temp_path = self.data_dir / f"HomeBudget.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp.ods"
        try:
            if "tblMerchantRules" in tables and not tables["tblMerchantRules"].empty:
                tables["tblMerchantRules"] = self._sort_rules_df(tables["tblMerchantRules"])

            with pd.ExcelWriter(temp_path, engine="odf") as writer:
                for sheet in self.REQUIRED_SHEETS:
                    df = tables.get(sheet, pd.DataFrame())
                    df.to_excel(writer, sheet_name=sheet, index=False)
            temp_path.replace(self.workbook_path)

            stat = self.workbook_path.stat()
            self._cached_mtime_ns = stat.st_mtime_ns
            self._cached_size = stat.st_size
            self._cached_tables = {
                sheet: tables.get(sheet, pd.DataFrame()).copy()
                for sheet in self.REQUIRED_SHEETS
            }
        finally:
            if temp_path.exists():
                temp_path.unlink(missing_ok=True)

    def load_workbook(self) -> Dict[str, pd.DataFrame]:
        with self._exclusive_lock():
            return self._read_workbook_unlocked()

    def save_workbook(self, tables: Dict[str, pd.DataFrame]) -> None:
        with self._exclusive_lock():
            self._write_workbook_unlocked(tables)

    def create_dated_backup(self) -> str:
        stamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        backup_file = self.backups_dir / f"HomeBudget_Backup_v{self.get_version()}_{stamp}.ods"
        if self.workbook_path.exists():
            shutil.copy2(self.workbook_path, backup_file)
        return backup_file.name

    def log_audit(
        self,
        tables: Dict[str, pd.DataFrame],
        severity: str,
        function_name: str,
        message: str,
        source_file: str = "",
    ) -> None:
        if severity not in {"INFO", "WARNING", "ERROR", "FATAL"}:
            severity = "INFO"
        new_row = pd.DataFrame([{
            "Timestamp": datetime.utcnow().isoformat(timespec="seconds"),
            "Severity": severity,
            "Function": function_name,
            "Message": message,
            "SourceFile": source_file,
        }])
        if tables["tblAudit"].empty:
            tables["tblAudit"] = new_row
        else:
            tables["tblAudit"] = pd.concat([tables["tblAudit"], new_row], ignore_index=True)

    # -------------------------------------------------------------------------
    # Technical Specification Functions (fn*)
    # -------------------------------------------------------------------------

    def fnExtractErrorMessage(self, exc: Exception) -> str:
        return f"{type(exc).__name__}: {str(exc)}"

    def fnNormalizeHeader(self, header: str) -> str:
        clean = re.sub(r"[^a-zA-Z0-9]+", "_", str(header).strip().lower()).strip("_")
        mapping = {
            "date": "date",
            "transaction_date": "date",
            "trans_date": "date",
            "posted_date": "date",
            "posting_date": "date",
            "description": "description",
            "merchant": "description",
            "merchant_name": "description",
            "payee": "description",
            "details": "description",
            "debit": "debit",
            "withdrawal": "debit",
            "withdrawals": "debit",
            "credit": "credit",
            "deposit": "credit",
            "deposits": "credit",
            "amount": "amount",
        }
        return mapping.get(clean, clean or "col")

    def fnMakeHeadersUnique(self, headers: List[str]) -> List[str]:
        seen: Dict[str, int] = {}
        unique: List[str] = []
        for h in headers:
            if h not in seen:
                seen[h] = 0
                unique.append(h)
            else:
                seen[h] += 1
                unique.append(f"{h}_{seen[h]}")
        return unique

    def fnFindHeaderRow(self, raw_lines: List[str]) -> int:
        keywords = {
            "date", "transactiondate", "posteddate", "description",
            "payee", "debit", "credit", "amount", "withdrawal", "deposit",
        }
        for idx, line in enumerate(raw_lines[:15]):
            tokens = {re.sub(r"[^a-z]", "", cell.lower()) for cell in line.split(",")}
            if len(tokens.intersection(keywords)) >= 2:
                return idx
        return -1

    def fnStandardizeColumns(self, df: pd.DataFrame, account_label: str) -> pd.DataFrame:
        df = df.copy()
        if "date" not in df.columns:
            raise ValueError(f"Missing required 'date' column. Found columns: {list(df.columns)}")
        if "description" not in df.columns:
            df["description"] = "UNKNOWN"

        df["Date"] = pd.to_datetime(df["date"], errors="coerce").dt.strftime("%Y-%m-%d")
        df = df.dropna(subset=["Date"]).copy()
        df["RawMerchant"] = df["description"].fillna("UNKNOWN").astype(str).str.strip()
        df["Description"] = df["RawMerchant"]
        df["Account"] = account_label
        return df

    def fnEnsureAmountColumns(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df.copy()
        for col in ("debit", "credit", "amount"):
            if col in df.columns:
                df[col] = (
                    df[col]
                    .astype(str)
                    .str.replace(r"[$,\s]", "", regex=True)
                    .replace({"": "0", "nan": "0", "None": "0", "<NA>": "0"})
                )
                df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)
            else:
                df[col] = 0.0

        if (df["debit"] == 0).all() and (df["credit"] == 0).all() and (df["amount"] != 0).any():
            df["Debit"] = df["amount"].apply(lambda x: abs(x) if x < 0 else 0.0)
            df["Credit"] = df["amount"].apply(lambda x: x if x > 0 else 0.0)
            df["Amount"] = df["amount"]
        else:
            df["Debit"] = df["debit"].abs()
            df["Credit"] = df["credit"].abs()
            df["Amount"] = df["Credit"] - df["Debit"]

        return df

    def _apply_merchant_normalization(self, raw_merchant: str) -> str:
        cleaned = self._RE_SPACES.sub(" ", str(raw_merchant).upper()).strip()

        for rx, replacement in self._COMPILED_NORM_MAP:
            if rx.search(cleaned):
                return replacement

        stripped = self._RE_ETRANSFER_STATUS.sub(r"E-TRANSFER \1", cleaned)
        stripped = self._RE_ETRANSFER.sub("", stripped)
        stripped = self._RE_POS_INTERAC.sub("", stripped)
        stripped = self._RE_EFT.sub("", stripped)
        stripped = self._RE_IBANK.sub("", stripped)
        stripped = self._RE_BRANCH.sub("", stripped)
        stripped = self._RE_ATM.sub("ATM WITHDRAWAL INTERAC", stripped)
        stripped = self._RE_LEAD_TRACE.sub("", stripped).strip()

        stripped = self._RE_STORE_NUM.sub("", stripped).strip()
        stripped = self._RE_TRAIL_DIGITS.sub("", stripped).strip()
        stripped = self._RE_TRAIL_DOLLAR.sub("", stripped).strip()

        for rx, replacement in self._COMPILED_NORM_MAP:
            if rx.search(stripped):
                return replacement

        return stripped or cleaned

    def _is_excluded_transfer(self, text: str) -> bool:
        return any(rx.search(text) for rx in self._COMPILED_EXCLUDED)

    def fnNormalizeMerchant(self, raw_merchant: str, rules_df: pd.DataFrame) -> Tuple[str, str, bool]:
        cleaned = self._RE_SPACES.sub(" ", str(raw_merchant).upper()).strip()
        normalized_base = self._apply_merchant_normalization(cleaned)

        if self._is_excluded_transfer(cleaned):
            return normalized_base, "Excluded / Transfer", True

        if not rules_df.empty:
            eval_df = rules_df.copy()
            eval_df["_spec_len"] = eval_df["NormalizedMerchant"].fillna("").astype(str).str.strip().str.len()
            eval_df = eval_df.sort_values(by="_spec_len", ascending=False)

            for _, rule in eval_df.iterrows():
                pattern = str(rule.get("SearchPattern", "")).strip()
                if not pattern:
                    continue
                matched = False
                try:
                    if re.search(pattern, cleaned, flags=re.IGNORECASE) or re.search(pattern, normalized_base, flags=re.IGNORECASE):
                        matched = True
                except re.error:
                    pass

                if not matched and (pattern.upper() in cleaned or pattern.upper() in normalized_base):
                    matched = True

                if matched:
                    rule_norm = str(rule.get("NormalizedMerchant", "")).strip()
                    display_norm = normalized_base if normalized_base != cleaned else (rule_norm or normalized_base)
                    return display_norm, str(rule["Category"]), bool(rule.get("Approved", True))

        return normalized_base, "Uncategorized", False

    def fnAssignCategory(self, df: pd.DataFrame, rules_df: pd.DataFrame) -> pd.DataFrame:
        df = df.copy()
        compiled_rules = []
        if not rules_df.empty:
            eval_df = rules_df.copy()
            eval_df["_spec_len"] = eval_df["NormalizedMerchant"].fillna("").astype(str).str.strip().str.len()
            eval_df = eval_df.sort_values(by="_spec_len", ascending=False)
            for _, rule in eval_df.iterrows():
                pattern = str(rule.get("SearchPattern", "")).strip()
                if not pattern:
                    continue
                try:
                    rx = re.compile(pattern, flags=re.IGNORECASE)
                except re.error:
                    rx = None
                compiled_rules.append((
                    rx,
                    pattern.upper(),
                    str(rule.get("NormalizedMerchant", "")).strip(),
                    str(rule["Category"]),
                    bool(rule.get("Approved", True)),
                ))

        norm_merchants, categories, statuses = [], [], []
        for raw in df["RawMerchant"]:
            cleaned = self._RE_SPACES.sub(" ", str(raw).upper()).strip()
            normalized_base = self._apply_merchant_normalization(cleaned)

            if self._is_excluded_transfer(cleaned):
                norm_merchants.append(normalized_base)
                categories.append("Excluded / Transfer")
                statuses.append("Excluded")
                continue

            found = False
            for rx, pat_upper, rule_norm, cat, approved in compiled_rules:
                matched = bool(rx.search(cleaned) or rx.search(normalized_base)) if rx else False
                if not matched and (pat_upper in cleaned or pat_upper in normalized_base):
                    matched = True
                if matched:
                    display_norm = normalized_base if normalized_base != cleaned else (rule_norm or normalized_base)
                    norm_merchants.append(display_norm)
                    categories.append(cat)
                    statuses.append("Categorized" if approved else "Exception")
                    found = True
                    break

            if not found:
                norm_merchants.append(normalized_base)
                categories.append("Uncategorized")
                statuses.append("Exception")

        df["NormalizedMerchant"] = norm_merchants
        df["Category"] = categories
        df["Status"] = statuses
        return df

    def _read_headerless_csv(self, file_path: Path) -> pd.DataFrame:
        df_raw = pd.read_csv(file_path, header=None, encoding="utf-8-sig", index_col=False)
        base_names = ["date", "description", "debit", "credit", "card_number"]
        df_raw.columns = [
            base_names[i] if i < len(base_names) else f"extra_{i}"
            for i in range(df_raw.shape[1])
        ]
        return df_raw

    def fnImportBankFolder(self, account_type: str = "Auto-Detect") -> Dict:
        with self._exclusive_lock():
            tables = self._read_workbook_unlocked()
            self.create_dated_backup()

            csv_files = sorted(self.imports_dir.glob("*.csv"))
            imported_files = 0
            failed_files = 0
            new_tx_count = 0

            existing_keys = set(
                tables["tblTransactions"].get("TransactionKey", pd.Series(dtype=str)).dropna().astype(str)
            )

            for file_path in csv_files:
                try:
                    raw_lines = [
                        ln for ln in file_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
                        if ln.strip()
                    ]
                    if not raw_lines:
                        raise ValueError("Empty CSV file.")

                    header_idx = self.fnFindHeaderRow(raw_lines)
                    if header_idx == -1:
                        df_raw = self._read_headerless_csv(file_path)
                    else:
                        df_raw = pd.read_csv(file_path, skiprows=header_idx, encoding="utf-8-sig", index_col=False)
                        df_raw.columns = self.fnMakeHeadersUnique([self.fnNormalizeHeader(c) for c in df_raw.columns])

                    acct = account_type
                    if acct == "Auto-Detect":
                        fname = file_path.name.lower()
                        if "visa" in fname:
                            acct = "CIBC VISA"
                        elif "mbna" in fname:
                            acct = "MBNA"
                        elif "cibc" in fname or "cheq" in fname:
                            acct = "CIBC Chequing"
                        else:
                            acct = "Bank Account"

                    df_std = self.fnStandardizeColumns(df_raw, acct)
                    if df_std.empty:
                        raise ValueError("No valid dated transaction rows found in file.")

                    df_amt = self.fnEnsureAmountColumns(df_std)
                    df_cat = self.fnAssignCategory(df_amt, tables["tblMerchantRules"])
                    df_cat["SourceFile"] = file_path.name
                    df_cat["TransactionKey"] = [
                        hashlib.sha256(f"{d}|{m}|{float(a):.2f}|{ac}".encode("utf-8")).hexdigest()[:16]
                        for d, m, a, ac in zip(df_cat["Date"], df_cat["RawMerchant"], df_cat["Amount"], df_cat["Account"])
                    ]

                    df_cat = df_cat.drop_duplicates(subset=["TransactionKey"])
                    df_new = df_cat[~df_cat["TransactionKey"].isin(existing_keys)][self.TX_COLS].copy()

                    if not df_new.empty:
                        if tables["tblTransactions"].empty:
                            tables["tblTransactions"] = df_new.reset_index(drop=True)
                        else:
                            tables["tblTransactions"] = pd.concat([tables["tblTransactions"], df_new], ignore_index=True)
                        existing_keys.update(df_new["TransactionKey"].tolist())
                        new_tx_count += len(df_new)

                    hist_row = pd.DataFrame([{
                        "ImportID": f"IMP-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-{imported_files+1}",
                        "Timestamp": datetime.utcnow().isoformat(timespec="seconds"),
                        "FileName": file_path.name,
                        "AccountType": acct,
                        "RowsImported": len(df_new),
                        "Status": "SUCCESS",
                    }])
                    tables["tblImportHistory"] = (
                        hist_row if tables["tblImportHistory"].empty
                        else pd.concat([tables["tblImportHistory"], hist_row], ignore_index=True)
                    )

                    self.log_audit(tables, "INFO", "fnImportBankFolder", f"Imported {len(df_new)} new transactions from {file_path.name}.", file_path.name)
                    archive_target = self.archive_dir / f"{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}_{file_path.name}"
                    shutil.move(str(file_path), str(archive_target))
                    imported_files += 1

                except Exception as exc:
                    failed_files += 1
                    err_msg = self.fnExtractErrorMessage(exc)
                    self.log_audit(tables, "ERROR", "fnImportBankFolder", err_msg, file_path.name)
                    hist_row = pd.DataFrame([{
                        "ImportID": f"IMP-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-ERR",
                        "Timestamp": datetime.utcnow().isoformat(timespec="seconds"),
                        "FileName": file_path.name,
                        "AccountType": account_type,
                        "RowsImported": 0,
                        "Status": "FAILED",
                    }])
                    tables["tblImportHistory"] = (
                        hist_row if tables["tblImportHistory"].empty
                        else pd.concat([tables["tblImportHistory"], hist_row], ignore_index=True)
                    )

            new_version = self.increment_version() if imported_files > 0 else self.get_version()
            if imported_files > 0:
                self.log_audit(tables, "INFO", "fnImportBankFolder", f"Version incremented to v{new_version} after importing {imported_files} file(s).")
                with self.changelog_path.open("a", encoding="utf-8") as f:
                    f.write(f"\n## Version {new_version} ({datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} UTC)\n- Imported {imported_files} statement file(s) ({new_tx_count} new transactions).\n")

            self._write_workbook_unlocked(tables)
            return {
                "files_processed": imported_files,
                "files_failed": failed_files,
                "new_transactions": new_tx_count,
                "version": new_version,
            }

    def refresh_all(self) -> str:
        with self._exclusive_lock():
            tables = self._read_workbook_unlocked()
            existing_rules = tables["tblMerchantRules"]
            seed_df = self._build_seed_rules_df()

            if existing_rules.empty:
                tables["tblMerchantRules"] = seed_df
            else:
                existing_patterns = set(existing_rules["SearchPattern"].astype(str).str.strip())
                missing_seeds = seed_df[~seed_df["SearchPattern"].isin(existing_patterns)].copy()
                if not missing_seeds.empty:
                    next_num = int(self._next_rule_id(existing_rules)[1:])
                    missing_seeds["RuleID"] = [f"R{i:03d}" for i in range(next_num, next_num + len(missing_seeds))]
                    tables["tblMerchantRules"] = pd.concat([existing_rules, missing_seeds], ignore_index=True)

            tables["tblMerchantRules"] = self._sort_rules_df(tables["tblMerchantRules"])

            tx = tables["tblTransactions"]
            if not tx.empty:
                tx = self.fnAssignCategory(tx, tables["tblMerchantRules"])
                categorized = tx[
                    (~tx["Category"].isin(["Uncategorized", "Excluded / Transfer"])) &
                    (tx["NormalizedMerchant"].str.strip() != "")
                ]
                if not categorized.empty:
                    known_map = categorized.groupby("NormalizedMerchant")["Category"].first().to_dict()
                    rules = tables["tblMerchantRules"]
                    existing_norm_rules = set(rules["NormalizedMerchant"].astype(str).str.strip().str.upper()) if not rules.empty else set()
                    promoted_rows = []
                    next_num = int(self._next_rule_id(rules)[1:])
                    now_iso = datetime.utcnow().isoformat(timespec="seconds")

                    for norm_merchant, cat in known_map.items():
                        norm_key = norm_merchant.strip().upper()
                        if norm_key and norm_key not in existing_norm_rules:
                            promoted_rows.append({
                                "RuleID": f"R{next_num:03d}",
                                "SearchPattern": re.escape(norm_merchant.strip()),
                                "NormalizedMerchant": norm_merchant.strip(),
                                "Category": cat,
                                "Approved": True,
                                "UpdatedAt": now_iso,
                            })
                            existing_norm_rules.add(norm_key)
                            next_num += 1

                    if promoted_rows:
                        tables["tblMerchantRules"] = self._sort_rules_df(pd.concat([rules, pd.DataFrame(promoted_rows)], ignore_index=True))
                        tx = self.fnAssignCategory(tx, tables["tblMerchantRules"])

                tables["tblTransactions"] = tx

            new_version = self.increment_version()
            self.log_audit(tables, "INFO", "refresh_all", f"Version incremented to v{new_version}: Sorted and synced MerchantRules and re-evaluated all transactions.")
            self._write_workbook_unlocked(tables)

            with self.changelog_path.open("a", encoding="utf-8") as f:
                f.write(f"\n## Version {new_version} ({datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} UTC)\n- Refreshed all transactions, sorted MerchantRules, and propagated known merchant categories.\n")
            return new_version

    def approve_exception_rule(self, search_pattern: str, normalized_merchant: str, category: str) -> Tuple[bool, str, str]:
        with self._exclusive_lock():
            tables = self._read_workbook_unlocked()
            rules = tables["tblMerchantRules"]
            now_iso = datetime.utcnow().isoformat(timespec="seconds")

            if not rules.empty:
                norm_mask = rules["NormalizedMerchant"].astype(str).str.strip().str.lower() == normalized_merchant.strip().lower()
                if norm_mask.any():
                    existing_cat = str(rules[norm_mask].iloc[0]["Category"]).strip()
                    if existing_cat == category.strip():
                        if not tables["tblTransactions"].empty:
                            tables["tblTransactions"] = self.fnAssignCategory(tables["tblTransactions"], rules)
                            self._write_workbook_unlocked(tables)
                        return True, f"'{normalized_merchant}' is already categorized under '{category}'; transactions synchronized.", self.get_version()

                    msg = f"Governance block: '{normalized_merchant}' is already approved under '{existing_cat}'. Use Manage & Re-categorize to change it."
                    self.log_audit(tables, "WARNING", "approve_exception_rule", msg)
                    self._write_workbook_unlocked(tables)
                    return False, msg, self.get_version()

            next_id = self._next_rule_id(rules)
            new_rule = pd.DataFrame([{
                "RuleID": next_id,
                "SearchPattern": search_pattern.strip(),
                "NormalizedMerchant": normalized_merchant.strip(),
                "Category": category.strip(),
                "Approved": True,
                "UpdatedAt": now_iso,
            }])
            tables["tblMerchantRules"] = self._sort_rules_df(new_rule if rules.empty else pd.concat([rules, new_rule], ignore_index=True))

            if not tables["tblTransactions"].empty:
                tables["tblTransactions"] = self.fnAssignCategory(tables["tblTransactions"], tables["tblMerchantRules"])

            new_version = self.increment_version()
            self.log_audit(tables, "INFO", "approve_exception_rule", f"v{new_version}: Added rule {next_id}: '{search_pattern}' -> {normalized_merchant} ({category}) and sorted MerchantRules")
            self._write_workbook_unlocked(tables)

            with self.changelog_path.open("a", encoding="utf-8") as f:
                f.write(f"\n## Version {new_version} ({datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} UTC)\n- Added Rule `{next_id}`: Pattern=`{search_pattern}`, NormalizedMerchant=`{normalized_merchant}`, Category=`{category}` (rules sorted)\n")

            return True, f"Rule {next_id} saved (v{new_version}), rules sorted, and all matching transactions updated.", new_version

    def update_rule(self, rule_id: str, search_pattern: str, normalized_merchant: str, category: str) -> Tuple[bool, str, str]:
        with self._exclusive_lock():
            tables = self._read_workbook_unlocked()
            rules = tables["tblMerchantRules"]
            if rules.empty or "RuleID" not in rules.columns:
                return False, "No rules found in workbook.", self.get_version()

            mask = rules["RuleID"].astype(str).str.strip() == rule_id.strip()
            if not mask.any():
                return False, f"Rule {rule_id} not found.", self.get_version()

            rules.loc[mask, "SearchPattern"] = search_pattern.strip()
            rules.loc[mask, "NormalizedMerchant"] = normalized_merchant.strip()
            rules.loc[mask, "Category"] = category.strip()
            rules.loc[mask, "Approved"] = True
            rules.loc[mask, "UpdatedAt"] = datetime.utcnow().isoformat(timespec="seconds")

            tables["tblMerchantRules"] = self._sort_rules_df(rules)
            if not tables["tblTransactions"].empty:
                tables["tblTransactions"] = self.fnAssignCategory(tables["tblTransactions"], tables["tblMerchantRules"])

            new_version = self.increment_version()
            self.log_audit(tables, "INFO", "update_rule", f"v{new_version}: Updated rule {rule_id}: '{search_pattern}' -> {normalized_merchant} ({category})")
            self._write_workbook_unlocked(tables)

            with self.changelog_path.open("a", encoding="utf-8") as f:
                f.write(f"\n## Version {new_version} ({datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} UTC)\n- Updated Rule `{rule_id}`: Pattern=`{search_pattern}`, NormalizedMerchant=`{normalized_merchant}`, Category=`{category}`\n")
            return True, f"Rule {rule_id} updated (v{new_version}) and transactions re-categorized.", new_version

    def delete_rule(self, rule_id: str) -> Tuple[bool, str, str]:
        with self._exclusive_lock():
            tables = self._read_workbook_unlocked()
            rules = tables["tblMerchantRules"]
            if rules.empty or "RuleID" not in rules.columns:
                return False, "No rules found in workbook.", self.get_version()

            mask = rules["RuleID"].astype(str).str.strip() == rule_id.strip()
            if not mask.any():
                return False, f"Rule {rule_id} not found.", self.get_version()

            removed = rules[mask].iloc[0]
            tables["tblMerchantRules"] = self._sort_rules_df(rules[~mask].copy())

            if not tables["tblTransactions"].empty:
                tables["tblTransactions"] = self.fnAssignCategory(tables["tblTransactions"], tables["tblMerchantRules"])

            new_version = self.increment_version()
            self.log_audit(tables, "INFO", "delete_rule", f"v{new_version}: Deleted rule {rule_id} ({removed.get('NormalizedMerchant', '')} -> {removed.get('Category', '')})")
            self._write_workbook_unlocked(tables)

            with self.changelog_path.open("a", encoding="utf-8") as f:
                f.write(f"\n## Version {new_version} ({datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} UTC)\n- Deleted Rule `{rule_id}` (`{removed.get('NormalizedMerchant', '')}`).\n")
            return True, f"Rule {rule_id} deleted (v{new_version}) and transactions re-evaluated.", new_version

    def recategorize_merchant(self, normalized_merchant: str, new_category: str) -> Tuple[bool, str, str]:
        with self._exclusive_lock():
            tables = self._read_workbook_unlocked()
            rules = tables["tblMerchantRules"]
            norm_clean = normalized_merchant.strip()
            cat_clean = new_category.strip()

            if not norm_clean or not cat_clean:
                return False, "Merchant and new category are required.", self.get_version()

            now_iso = datetime.utcnow().isoformat(timespec="seconds")
            updated_existing = False

            if not rules.empty:
                norm_mask = rules["NormalizedMerchant"].astype(str).str.strip().str.lower() == norm_clean.lower()
                if norm_mask.any():
                    rules.loc[norm_mask, "Category"] = cat_clean
                    rules.loc[norm_mask, "Approved"] = True
                    rules.loc[norm_mask, "UpdatedAt"] = now_iso
                    updated_existing = True
                else:
                    next_id = self._next_rule_id(rules)
                    new_rule = pd.DataFrame([{
                        "RuleID": next_id,
                        "SearchPattern": re.escape(norm_clean),
                        "NormalizedMerchant": norm_clean,
                        "Category": cat_clean,
                        "Approved": True,
                        "UpdatedAt": now_iso,
                    }])
                    rules = pd.concat([rules, new_rule], ignore_index=True)
            else:
                rules = pd.DataFrame([{
                    "RuleID": "R001",
                    "SearchPattern": re.escape(norm_clean),
                    "NormalizedMerchant": norm_clean,
                    "Category": cat_clean,
                    "Approved": True,
                    "UpdatedAt": now_iso,
                }])

            tables["tblMerchantRules"] = self._sort_rules_df(rules)
            if not tables["tblTransactions"].empty:
                tables["tblTransactions"] = self.fnAssignCategory(tables["tblTransactions"], tables["tblMerchantRules"])

            new_version = self.increment_version()
            action_desc = "Updated existing rule" if updated_existing else "Added override rule"
            self.log_audit(tables, "INFO", "recategorize_merchant", f"v{new_version}: {action_desc} for '{norm_clean}' -> '{cat_clean}'")
            self._write_workbook_unlocked(tables)

            with self.changelog_path.open("a", encoding="utf-8") as f:
                f.write(f"\n## Version {new_version} ({datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} UTC)\n- Re-categorized `{norm_clean}` to `{cat_clean}`.\n")
            return True, f"Re-categorized '{norm_clean}' to '{cat_clean}' (v{new_version}).", new_version

    def get_available_categories(self, rules_df: pd.DataFrame) -> List[str]:
        seen = set(self.DEFAULT_CATEGORIES)
        ordered = list(self.DEFAULT_CATEGORIES)
        if not rules_df.empty and "Category" in rules_df.columns:
            for cat in rules_df["Category"].dropna().astype(str):
                cat_clean = cat.strip()
                if cat_clean and cat_clean not in seen and cat_clean != "Uncategorized":
                    seen.add(cat_clean)
                    ordered.append(cat_clean)
        return sorted(ordered, key=lambda s: s.lower())

    def get_dashboard_metrics(self) -> Dict:
        tables = self.load_workbook()
        tx = tables["tblTransactions"]
        hist = tables["tblImportHistory"]
        audit = tables["tblAudit"]
        rules = self._sort_rules_df(tables["tblMerchantRules"])

        total_tx = len(tx)
        categorized_tx = int((tx["Category"] != "Uncategorized").sum()) if total_tx > 0 else 0
        coverage = round((categorized_tx / total_tx) * 100, 2) if total_tx > 0 else 100.0
        duplicate_keys = int(tx["TransactionKey"].duplicated().sum()) if total_tx > 0 else 0
        files_failed = int((hist["Status"] == "FAILED").sum()) if not hist.empty else 0
        fatal_audits = int((audit["Severity"] == "FATAL").sum()) if not audit.empty else 0
        total_debit = float(tx["Debit"].sum()) if total_tx > 0 else 0.0
        total_credit = float(tx["Credit"].sum()) if total_tx > 0 else 0.0
        net_amount = float(tx["Amount"].sum()) if total_tx > 0 else 0.0

        exceptions = []
        total_exceptions = 0
        if total_tx > 0:
            uncat = tx[tx["Category"] == "Uncategorized"].copy()
            if not uncat.empty:
                uncat["GroupMerchant"] = uncat["RawMerchant"].apply(self._apply_merchant_normalization)
                grouped = (
                    uncat.groupby("GroupMerchant", as_index=False)
                    .agg(
                        SampleRaw=("RawMerchant", "first"),
                        Count=("TransactionKey", "count"),
                        TotalDebit=("Debit", "sum"),
                        TotalCredit=("Credit", "sum"),
                        NetAmount=("Amount", "sum"),
                    )
                    .sort_values(by="Count", ascending=False)
                )
                total_exceptions = len(grouped)
                exceptions = grouped.head(50).to_dict(orient="records")

        category_summary = []
        if total_tx > 0:
            cat_grp = (
                tx.groupby("Category", as_index=False)
                .agg(
                    Transactions=("TransactionKey", "count"),
                    TotalDebit=("Debit", "sum"),
                    TotalCredit=("Credit", "sum"),
                    NetAmount=("Amount", "sum"),
                )
                .sort_values(by="TotalDebit", ascending=False)
            )
            category_summary = cat_grp.to_dict(orient="records")

        return {
            "version": self.get_version(),
            "total_tx": total_tx,
            "total_debit": total_debit,
            "total_credit": total_credit,
            "net_amount": net_amount,
            "coverage": coverage,
            "coverage_ok": coverage >= 95.0,
            "duplicate_keys": duplicate_keys,
            "files_failed": files_failed,
            "fatal_audits": fatal_audits,
            "exceptions": exceptions,
            "total_exceptions": total_exceptions,
            "categories": self.get_available_categories(rules),
            "category_summary": category_summary,
            "rules": rules.to_dict(orient="records") if not rules.empty else [],
            "recent_tx": tx.tail(25).iloc[::-1].to_dict(orient="records") if total_tx > 0 else [],
            "audit_logs": audit.tail(20).iloc[::-1].to_dict(orient="records") if not audit.empty else [],
            "import_history": hist.tail(15).iloc[::-1].to_dict(orient="records") if not hist.empty else [],
        }

    def get_management_data(self) -> Dict:
        tables = self.load_workbook()
        tx = tables["tblTransactions"]
        rules = self._sort_rules_df(tables["tblMerchantRules"])

        rules_list = []
        if not rules.empty:
            for _, r in rules.iterrows():
                norm_m = str(r.get("NormalizedMerchant", "")).strip()
                pat = str(r.get("SearchPattern", "")).strip()
                tx_count, tot_debit, tot_credit, net_amt = 0, 0.0, 0.0, 0.0

                if not tx.empty and pat:
                    try:
                        m = (tx["NormalizedMerchant"].str.upper() == norm_m.upper()) | tx["RawMerchant"].str.contains(pat, case=False, regex=True, na=False)
                    except re.error:
                        m = (tx["NormalizedMerchant"].str.upper() == norm_m.upper()) | tx["RawMerchant"].str.upper().str.contains(pat.upper(), regex=False, na=False)
                    sub = tx[m]
                    tx_count = len(sub)
                    tot_debit = float(sub["Debit"].sum()) if tx_count > 0 else 0.0
                    tot_credit = float(sub["Credit"].sum()) if tx_count > 0 else 0.0
                    net_amt = float(sub["Amount"].sum()) if tx_count > 0 else 0.0

                rules_list.append({
                    "RuleID": str(r.get("RuleID", "")),
                    "SearchPattern": pat,
                    "NormalizedMerchant": norm_m,
                    "Category": str(r.get("Category", "")),
                    "UpdatedAt": str(r.get("UpdatedAt", "")),
                    "TxCount": tx_count,
                    "TotalDebit": tot_debit,
                    "TotalCredit": tot_credit,
                    "NetAmount": net_amt,
                })

        merchants_list = []
        if not tx.empty:
            grouped = (
                tx.groupby(["NormalizedMerchant", "Category"], as_index=False)
                .agg(
                    TxCount=("TransactionKey", "count"),
                    TotalDebit=("Debit", "sum"),
                    TotalCredit=("Credit", "sum"),
                    NetAmount=("Amount", "sum"),
                )
            )
            grouped["_sort_cat"] = grouped["Category"].str.lower()
            grouped["_sort_m"] = grouped["NormalizedMerchant"].str.lower()
            grouped = grouped.sort_values(by=["_sort_cat", "_sort_m"]).drop(columns=["_sort_cat", "_sort_m"])
            merchants_list = grouped.to_dict(orient="records")

        return {
            "version": self.get_version(),
            "total_tx": len(tx),
            "rules": rules_list,
            "merchants": merchants_list,
            "categories": self.get_available_categories(rules),
        }

    def get_merchant_details(self, merchant_query: str) -> Dict:
        tables = self.load_workbook()
        tx = tables["tblTransactions"]
        rules = tables["tblMerchantRules"]
        normalized_suggestion = self._apply_merchant_normalization(merchant_query)

        matches_df = pd.DataFrame(columns=self.TX_COLS)
        if not tx.empty:
            q_upper = merchant_query.strip().upper()
            sug_upper = normalized_suggestion.strip().upper()
            mask = (
                (tx["NormalizedMerchant"].str.upper() == q_upper)
                | (tx["NormalizedMerchant"].str.upper() == sug_upper)
                | (tx["RawMerchant"].str.upper() == q_upper)
            )
            if not mask.any():
                norm_col = tx["RawMerchant"].apply(self._apply_merchant_normalization).str.upper()
                mask = (norm_col == q_upper) | (norm_col == sug_upper)

            matches_df = tx[mask].copy()
            if not matches_df.empty:
                matches_df = matches_df.sort_values(by="Date", ascending=False)

        total_count = len(matches_df)
        total_debit = float(matches_df["Debit"].sum()) if total_count > 0 else 0.0
        total_credit = float(matches_df["Credit"].sum()) if total_count > 0 else 0.0
        net_amount = float(matches_df["Amount"].sum()) if total_count > 0 else 0.0
        accounts = sorted([a for a in matches_df["Account"].unique().tolist() if a]) if total_count > 0 else []
        source_files = sorted([s for s in matches_df["SourceFile"].unique().tolist() if s]) if total_count > 0 else []

        return {
            "version": self.get_version(),
            "raw_merchant": normalized_suggestion,
            "normalized_suggestion": normalized_suggestion,
            "total_count": total_count,
            "total_debit": total_debit,
            "total_credit": total_credit,
            "net_amount": net_amount,
            "accounts": accounts,
            "source_files": source_files,
            "transactions": matches_df.to_dict(orient="records") if total_count > 0 else [],
            "categories": self.get_available_categories(rules),
        }

    def export_recalculated_ods(self) -> Path:
        export_dir = self.data_dir / "exports"
        export_dir.mkdir(exist_ok=True)
        subprocess.run(
            ["libreoffice", "--headless", "--convert-to", "ods", "--outdir", str(export_dir), str(self.workbook_path)],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        exported = export_dir / self.workbook_path.name
        return exported if exported.exists() else self.workbook_path