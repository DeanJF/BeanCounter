import fcntl
import hashlib
import os
import re
import shutil
import subprocess
import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Dict, List, Tuple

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
        "Groceries",
        "Entertainment",
        "Transportation",
        "Medical",
        "Clothing",
        "Pets",
        "Sports & Physical Activity",
        "Vehicle Maintenance",
        "House Maintenance",
        "Utilities",
        "Insurance",
        "Property Taxes",
        "Mortgage",
        "Excluded / Transfer",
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

        for d in (self.data_dir, self.imports_dir, self.archive_dir, self.backups_dir):
            d.mkdir(parents=True, exist_ok=True)

        self._init_storage()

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
        df = (
            df.sort_values(by=["_sort_cat", "_sort_merch", "_sort_pat"], ascending=[True, True, True])
            .drop(columns=["_sort_cat", "_sort_merch", "_sort_pat"])
            .reset_index(drop=True)
        )
        return df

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
        rows = []
        for idx, (pattern, norm_name, category) in enumerate(self.SEED_RULES, start=1):
            rows.append({
                "RuleID": f"R{idx:03d}",
                "SearchPattern": pattern,
                "NormalizedMerchant": norm_name,
                "Category": category,
                "Approved": True,
                "UpdatedAt": now,
            })
        return self._sort_rules_df(pd.DataFrame(rows))

    def _init_storage(self) -> None:
        lock_file = self.data_dir / ".init.lock"
        with lock_file.open("w") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            try:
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
                    self.save_workbook(tables)
            finally:
                fcntl.flock(lf, fcntl.LOCK_UN)

    def load_workbook(self) -> Dict[str, pd.DataFrame]:
        tables = {sheet: pd.DataFrame() for sheet in self.REQUIRED_SHEETS}
        try:
            loaded = pd.read_excel(self.workbook_path, sheet_name=None, engine="odf")
            for sheet in self.REQUIRED_SHEETS:
                if sheet in loaded:
                    tables[sheet] = loaded[sheet]
        except Exception:
            pass

        if tables["tblTransactions"].empty and list(tables["tblTransactions"].columns) != self.TX_COLS:
            tables["tblTransactions"] = pd.DataFrame(columns=self.TX_COLS)

        for num_col in ("Debit", "Credit", "Amount"):
            if num_col in tables["tblTransactions"].columns:
                tables["tblTransactions"][num_col] = pd.to_numeric(
                    tables["tblTransactions"][num_col], errors="coerce"
                ).fillna(0.0)

        for str_col in ("TransactionKey", "Date", "RawMerchant", "NormalizedMerchant", "Description", "Account", "Category", "Status", "SourceFile"):
            if str_col in tables["tblTransactions"].columns:
                tables["tblTransactions"][str_col] = tables["tblTransactions"][str_col].fillna("").astype(str)

        return tables

    def save_workbook(self, tables: Dict[str, pd.DataFrame]) -> None:
        lock_file = self.data_dir / ".workbook.lock"
        with lock_file.open("w") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            temp_path = self.data_dir / f"HomeBudget.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp.ods"
            try:
                if "tblMerchantRules" in tables and not tables["tblMerchantRules"].empty:
                    tables["tblMerchantRules"] = self._sort_rules_df(tables["tblMerchantRules"])

                with pd.ExcelWriter(temp_path, engine="odf") as writer:
                    for sheet in self.REQUIRED_SHEETS:
                        df = tables.get(sheet, pd.DataFrame())
                        df.to_excel(writer, sheet_name=sheet, index=False)
                temp_path.replace(self.workbook_path)
            finally:
                if temp_path.exists():
                    temp_path.unlink(missing_ok=True)
                fcntl.flock(lf, fcntl.LOCK_UN)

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
        cleaned = re.sub(r"\s+", " ", str(raw_merchant).upper()).strip()

        for pat, replacement in self.NORMALIZATION_MAP:
            if re.search(pat, cleaned, flags=re.IGNORECASE):
                return replacement

        stripped = re.sub(
            r"^POINT OF SALE\s*-\s*INTERAC\s+RETAIL\s+PURCHASE\s+\d+\s+",
            "",
            cleaned,
        )
        stripped = re.sub(
            r"^ELECTRONIC FUNDS TRANSFER\s+(?:PREAUTHORIZED DEBIT|DEPOSIT|PAY)\s+",
            "",
            stripped,
        )
        stripped = re.sub(
            r"^INTERNET BANKING\s+INTERNET\s+BILL\s+PAY\s+\d+\s+",
            "",
            stripped,
        )
        stripped = re.sub(
            r"^BRANCH TRANSACTION\s+",
            "",
            stripped,
        )
        stripped = re.sub(
            r"^AUTOMATED BANKING MACHINE\s+ATM\s+WITHDRAWAL\s+INTERAC(?:/[A-Z0-9\s]+)?$",
            "ATM WITHDRAWAL INTERAC",
            stripped,
        )

        stripped = re.sub(r"\s+#\d+.*$", "", stripped).strip()
        stripped = re.sub(r"\s+\d{4,}$", "", stripped).strip()
        stripped = re.sub(r"\$\d+(?:\.\d{2})?.*$", "", stripped).strip()

        for pat, replacement in self.NORMALIZATION_MAP:
            if re.search(pat, stripped, flags=re.IGNORECASE):
                return replacement

        return stripped or cleaned

    def _is_excluded_transfer(self, text: str) -> bool:
        for pat in self.EXCLUDED_PATTERNS:
            if re.search(pat, text, flags=re.IGNORECASE):
                return True
        return False

    def fnNormalizeMerchant(self, raw_merchant: str, rules_df: pd.DataFrame) -> Tuple[str, str, bool]:
        cleaned = re.sub(r"\s+", " ", str(raw_merchant).upper()).strip()
        normalized_base = self._apply_merchant_normalization(cleaned)

        if self._is_excluded_transfer(cleaned):
            return normalized_base, "Excluded / Transfer", True

        if not rules_df.empty:
            eval_df = rules_df.copy()
            eval_df["_spec_len"]