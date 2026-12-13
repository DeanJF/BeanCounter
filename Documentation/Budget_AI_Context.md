# BeanCounter/Documentation/Budget_AI_Context.md

## Project Goal
Operate the Home Budget 2026 system as a containerized Python/Flask web application backed by LibreOffice Calc (`HomeBudget.ods`) as the semi-automated budgeting datastore.

## Short Context Summary
- `tblMerchantRules` in `HomeBudget.ods` is the source of truth.
- Auto-categorize 95%+ of transactions.
- Normalize merchant names on import and refresh.
- Exceptions Review displays only unknown, non-excluded merchants.
- Preserve approved category assignments via governance checks.

# Critical Rules

## Fixed Merchant Categories
### Groceries
COSTCO, WALMART, JEROME & ALISHA, FOOD BASICS, LONGO'S, METRO, SOBEYS, LOBLAW

### Entertainment
AMAZON, AMAZON KIDS+, APPLE SERVICES, TIM HORTONS, MCDONALDS, WENDY'S, STARBUCKS, BOOSTER JUICE, A&W, SUBWAY, PIZZA PIZZA, BOSTON PIZZA, DOLLARAMA, CHAPTERS, INDIGO, BEST BUY, GITHUB, MICROSOFT, LCBO, PARTY CITY, DOLLAR TREE, GIANT TIGER, HARCOURT GENERAL STORE, REIDS DAIRY

### Transportation
PETRO-CANADA, SHELL

### Medical
SHOPPERS DRUG MART, HAND & STONE, AJAX COMMUNITY, DR ANGELA FOUNTAIN

### Clothing
ONCE UPON A CHILD, VALUE VILLAGE, WINNERS, HOMESENSE

### Pets
PETSMART, GREENHAWK

### Sports & Physical Activity
SPORT CHEK, PRO HOCKEY LIFE, ABC*WFCC

### Vehicle Maintenance
CANADIAN TIRE, MR LUBE, DURHAM KIA

### House Maintenance
ADVANTAGE AIRTECH, HOME DEPOT

### Utilities
ROGERS, BELL, VIRGIN PLUS, ELEXICON ENERGY, ENBRIDGE, DURHAM WATER

### Insurance
CANADA LIFE, MANULIFE, CUMIS, CANADIAN PREMIER LIFE

### Property Taxes
AJAX TAXES, TOWN OF AJAX, DYSART TAX

### Mortgage
MORTGAGE PAYMENT, CIBC LOAN LN #3282515986

## Protected Rules
- COSTCO returns/refunds remain `Groceries`.
- SHOPPERS DRUG MART is always `Medical`.
- CANADIAN TIRE is always `Vehicle Maintenance`.
- CANADA LIFE deposits are always `Insurance`.
- CIBC Loan LN #3282515986 is always `Mortgage`.
- Exclude `PAYMENT`, `TO/FROM ACCOUNT`, `TO/FROM CARD`, `INTERNET TRANSFER`, `INTERNET BILL PAYMENT`, and masked card numbers (classified as `Excluded / Transfer`).

# Merchant Normalization Rules
- `WAL-MART` / `WALMART STORE` $\rightarrow$ `WALMART`
- `COSTCO WHOLESALE` $\rightarrow$ `COSTCO`
- `SHOPPERS DRUG M` $\rightarrow$ `SHOPPERS DRUG MART`
- `ONCE UPON CHD` $\rightarrow$ `ONCE UPON A CHILD`
- `AMAZON.CA*` / `AMZN MKTP*` $\rightarrow$ `AMAZON`
- `APPLE.COM/BILL` $\rightarrow$ `APPLE SERVICES`
- `ADVANTAGE AIRTECH CLIMATE` $\rightarrow$ `ADVANTAGE AIRTECH`

# Reconciliation & Validation Checklist
- `tblMerchantRules` populated and synced.
- `Duplicate Keys = 0` (enforced via SHA-256 `TransactionKey`).
- `Files Failed = 0` and `Fatal Audits = 0`.
- Exceptions Review contains only unknown merchants (with dropdown selection + custom category support).
- Category totals and monthly totals reconcile against `tblTransactions`.
- Categorization coverage $\ge 95\%$.

# Future AI Session Instructions
Use `tblMerchantRules` in `HomeBudget.ods` as the source of truth. Do not alter approved categories without explicit user review. Maintain Python/Flask + LibreOffice `.ods` compatibility and encrypted `.auth` (`BankAdmin`) authentication.
