# Merchant Rules Governance

## Principles
- `tblMerchantRules` in `HomeBudget.ods` is the single categorization authority.
- Approved merchants (`Approved = True`) cannot have their category silently overwritten; conflicting rule submissions trigger a governance warning in `tblAudit`.
- New merchants must be added through the **Exceptions Review** workflow on the web dashboard.
- Transfers, credit card payments, and masked card numbers (`PAYMENT`, `TO/FROM ACCOUNT`, `TO/FROM CARD`, `INTERNET TRANSFER`, `INTERNET BILL PAYMENT`) are automatically classified as `Excluded / Transfer` (`Status = Excluded`) so they do not pollute unknown merchant exceptions.

## Canonical Categories
The Exceptions Review dropdown enforces consistency across these standard categories (while supporting **Other (Add New Category)...** when genuinely needed):
1. `Groceries`
2. `Entertainment`
3. `Transportation`
4. `Medical`
5. `Clothing`
6. `Pets`
7. `Sports & Physical Activity`
8. `Vehicle Maintenance`
9. `House Maintenance`
10. `Utilities`
11. `Insurance`
12. `Property Taxes`
13. `Mortgage`
14. `Excluded / Transfer`

## Rule Management Workflow
1. Open **Exceptions Review** (displays top uncategorized merchants grouped by frequency and total debit).
2. Review/refine the `SearchPattern` (supports regular expressions) and `NormalizedMerchant`.
3. Select a category from the **Category** dropdown (or select **Other (Add New Category)...** and enter a custom category name).
4. Click **Approve**. The system automatically:
   - Appends the new rule (`R###`) to `tblMerchantRules` with `Approved = True`.
   - Re-evaluates all transactions in `tblTransactions` and removes all newly matched rows from Exceptions Review.
   - Logs the rule addition to `tblAudit` and appends an entry to `CHANGELOG.md`.

## Change Control
- All manual rule approvals are automatically recorded in `/app/data/CHANGELOG.md` with UTC timestamps, `RuleID`, `SearchPattern`, `NormalizedMerchant`, and `Category`.
- Clicking **Refresh All & Sync Rules** synchronizes canonical seed rules from `Budget_AI_Context.md` without overwriting existing approved rules.