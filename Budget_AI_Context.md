# Budget_AI_Context.md

## Project Goal
Convert the Home Budget 2026 workbook into a semi-automated budgeting system.

## Short Context Summary
- MerchantRules is the source of truth.
- Auto-categorize 95%+ of transactions.
- Normalize merchant names.
- ExceptionsReport should contain only unknown merchants.
- Preserve approved category assignments.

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
- COSTCO returns/refunds remain Groceries.
- SHOPPERS DRUG MART is always Medical.
- CANADIAN TIRE is always Vehicle Maintenance.
- CANADA LIFE deposits are always Insurance.
- CIBC Loan LN #3282515986 is always Mortgage.
- Exclude PAYMENT, TO/FROM ACCOUNT, TO/FROM CARD, INTERNET TRANSFER, INTERNET BILL PAYMENT.
- Exclude masked card numbers.

# Merchant Normalization Rules
- WAL-MART -> WALMART
- WALMART STORE -> WALMART
- COSTCO WHOLESALE -> COSTCO
- SHOPPERS DRUG M -> SHOPPERS DRUG MART
- ONCE UPON CHD -> ONCE UPON A CHILD
- AMAZON.CA* -> AMAZON
- AMZN MKTP* -> AMAZON
- APPLE.COM/BILL -> APPLE SERVICES
- ADVANTAGE AIRTECH CLIMATE -> ADVANTAGE AIRTECH

# Excel Formulas

## Net Amount
```excel
=IF(C2<>"",C2,-D2)
```

## Category Lookup
```excel
=IFERROR(INDEX(MerchantRules!$C$2:$C$200,MATCH(TRUE,ISNUMBER(SEARCH(MerchantRules!$A$2:$A$200,B2)),0)),"Review Needed")
```

## Normalized Merchant
```excel
=IFERROR(INDEX(MerchantRules!$B$2:$B$200,MATCH(TRUE,ISNUMBER(SEARCH(MerchantRules!$A$2:$A$200,B2)),0)),B2)
```

# Reconciliation Checks
- Uncategorized transactions should equal 0.
- Category totals must equal transaction totals.
- Monthly category totals must equal monthly transaction totals.
- Categorization coverage target: 95%+.
- Exceptions should contain only unknown merchants.

# Validation Checklist
- MerchantRules populated.
- No duplicate merchant rules.
- No formula errors.
- Exceptions report contains only unknown merchants.
- Category totals reconcile.
- Monthly totals reconcile.
- 95%+ transactions categorized.

# Future AI Session Instructions
Use MerchantRules as the source of truth. Do not change approved categories without explicit approval. Review only unknown merchants and update MerchantRules after approval.
