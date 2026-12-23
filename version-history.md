# Version History

Versions follow `MAJOR.MINOR.PATCH`. Newest first.

## 0.5.2 - Trusted LAN HTTP configuration

- **Configuration:** non-loopback `host` values no longer require `secure-cookies = true`, allowing plain HTTP deployments on a trusted LAN. Use `secure-cookies = true` behind HTTPS for anything beyond a trusted network.
- **Docker Compose example:** `config.docker.example.toml` now defaults to `secure-cookies = false` for trusted LAN use.

## 0.5.1 - Docker Compose port mapping

- **Docker Compose:** the sample now publishes `8888:8888` directly without a host address, and the container health check was removed.

## 0.5.0 - Organizations, workspace switching, and dark mode

- **Organizations:** added organizations above workspaces. Platform administrators create organizations and appoint organization administrators. Organization administrators manage workspaces and regular accounts in their own organization and can access bookkeeping data for workspaces assigned to them. Accounts and workspaces are isolated by organization.
- **Workspace switcher:** the top bar shows the organization name centered, plus an icon button before Sign out to switch between assigned workspaces and filter the client list.
- **Dark mode:** the top bar has a single theme button on every page, including sign-in. The site follows the system theme by default, remembers an explicit light/dark choice, and resumes following the system when the choice matches it.
- **Password policy:** passwords require at least 8 characters, including an uppercase letter, a lowercase letter, and a special character. Generated temporary administrator passwords meet this policy.
- **Schema:** database schema is version 4; existing databases are archived and rejected. Use new, empty database and upload directories to start fresh.

## 0.4.1 - First-run administrator setup

- **First-run administrator:** On a fresh `/data` volume, set `IBK_ADMIN_EMAIL` in `docker-compose.yml` (or pass `--admin-email EMAIL`) before the first start. IBK creates the platform administrator with a generated temporary password printed in the container logs (`docker compose logs ibk`). The password must be changed at first sign-in; it is not written to the log file. Without an admin email, the server starts and warns that no administrator exists.
- **Database:** 0.4.0 databases upgrade in place; older databases are archived and rejected.

## 0.4.0 - Authentication and workspaces

- **Accounts:** password-based sign-in, 12-hour server-side sessions, CSRF protection, password changes, login throttling, and CLI commands to create the first platform administrator or reset a password.
- **Workspaces:** platform administrators create accounts and workspaces, then assign accounts to one or more workspaces. Admins cannot access bookkeeping data; workspace membership scopes client lists and all client-specific routes.
- **Fresh schema:** old databases are not migrated. An incompatible database is preserved with a timestamped archive containing a consistent SQLite snapshot and uploaded files before startup stops. Use new, empty database and upload directories to start fresh.
- **Security:** non-loopback binds require secure cookies; use HTTPS for remote access.

## 0.3.1 - Review defaults and brand refresh

- **Review focus:** confirmed transactions are hidden by default on the review page; the Show Completed toggle reveals them when needed.
- **Idle Bookkeeper branding:** added the logo as the favicon and header mark, with a logo-blue palette and complementary accents.
- **Typography:** retained the locally bundled Manrope font and refined the header wordmark.

## 0.3.0 - Reliable review and learned transaction types

- **Per-transaction review:** save and confirm transactions individually or in groups. A statement can be completed only after every transaction is confirmed; existing reviewed and completed statements retain their confirmed state after upgrade.
- **Improved matching:** remember confirmed transaction types, reuse prior cheque details, and apply matching history to similar descriptions across statements.
- **Transfer directions:** Sending and Receiving are isolated per transaction and remain saved when confirming multiple transfers.
- **Roadmap:** authentication and workspaces were subsequently delivered in 0.4.0. Global settings remain unimplemented.

## 0.2.1 - Cirrus interface

- **Cirrus-inspired UI:** replaced the terminal styling with a calm cloudy-sky backdrop, translucent white cards, pill controls, soft shadows, and sky-blue, citrus-orange, and meadow-green accents. The font is now locally bundled Manrope.
- **Floating sticky bar:** the main-page bar is now a softly shadowed floating pill with Show/Hide Archived on the left, Download IIF centered, and Add Client on the right.
- **Forms and tables:** cleaner spacing, soft row dividers, rounded status pills, gentle focus rings, and pill primary/secondary buttons across all screens.
- **Roadmap:** authentication and a global settings page remain planned for 0.3.0.

## 0.2.0 - Interface refresh

- **Clean Glitchtype UI:** the whole app uses cream paper surfaces, ink hairline borders, 15px blocks, yellow primary actions, subtle RGB glitch hover/focus effects, and a locally bundled VT323 font with an OFL license. Tables scroll horizontally on narrow screens, and forms, dialogs, dropzones, review cards, and the sticky save bar share the new visual language.
- **Main-page sticky bar:** Show/Hide Archived is on the left, Download IIF is centered, and Add Client is on the right. The bar refreshes with HTMX table updates and reserves bottom space so it never covers the client list.
- **QuickBooks preparation file:** `QuickBooks-Prep.IIF` creates the bank account `Transfer Out`, vendor `00-Vendor`, and customer `00-Customer`; it is downloadable from the main page at `/quickbooks-prep.IIF` and included in the Docker image.
- **Roadmap:** authentication and a global settings page move to 0.3.0.

## 0.1.0 - Foundation

- Phases 4 to 8 (complete):
  - **QuickBooks Settings:** summary table (Total, Active, Archived) and a list page per section with Date Imported, Status, Archive and Activate. Add accepts the fields each list needs: accounts need a bank or credit type, tax codes take a description. Vendors and customers added in IBK are sent to QuickBooks as list records when a statement that uses them is exported.
  - **Statement Settings:** IIF export date format (YYYY-MM-DD default, MM/DD/YYYY, DD/MM/YYYY) and payment, return, and deposit keyword lists per client. New clients start with defaults.
  - **Statement upload:** choose the account, a reference name, and one or more PDF, PNG, or JPEG files. Files are analysed in the background. Statuses are Pending, Processing, Failed (with Retry and Cancel), Analyzed, Reviewed, and Completed. The Statements page refreshes while files are processing. Archive hides a statement.
  - **AI analysis:** PDF pages are rendered and the text layer is read. An OpenAI-compatible vision model returns the transactions with signed amounts, dates, cheque numbers, and notes. Parsing flags missing dates, descriptions, and amounts. Requires `api-key` and `ocr-model` in `config.toml`; otherwise the statement fails with a message saying what to set.
  - **Review:** each row has type, date, amount, description, and the fields for its type (vendor, expense account, tax code; customer; other account and direction). Edited cards are marked unsaved, with the same notice in the center of the sticky bar. The sticky bar carries Save and Refresh Matches (save, then run matching) on the left and Save & Close on the right, with a Finalized? checkbox beside it: unchecked, Save & Close saves without changing status; checked, it saves first, stops with problems if any rows are incomplete, and otherwise asks for confirmation; Yes marks Reviewed and closes. Export IIF is no longer on the review page. Saved rows teach IBK the description, and empty guesses on other rows are refreshed by Refresh Matches. A vendor's default expense account and tax code (set on the second line of its row in QuickBooks Settings → Vendors, Save greyed out until changed) fill those fields when matching suggests the vendor, below per-field suggestions and never over hand-set values; archived targets are skipped. During review, hand-changing one of those fields on a vendor with no default for it asks whether to save it as the default.
  - **IIF export:** card charges and cheques are single transactions on the statement account, with the pre-tax amount and the row's tax code in SALESTAXCODE so QuickBooks calculates GST and PST. Card refunds are CCARD REFUND transactions with the same coded reversal. Bank refunds are DEPOSIT transactions with the GST and PST reversals written explicitly (GST/HST Payable and PST Payable), since deposits cannot carry a tax code. Transfers and customer payments are in their own block without the code column. Customer payments post to Undeposited Funds and Accounts Receivable. Export checks every row, marks the statement Completed, and can be repeated.
  - **Client page:** statement counts, Import, View, and Settings are enabled after the QuickBooks lists are applied. The Export Tool exports any Reviewed or Completed statement.
- Changes after the first build:
  - **Database schema:** the app now creates the current schema directly from `src/ibk/schema.sql`. The migration files and `schema_migrations` tracking have been removed, and older databases are not upgraded (breaking change).
  - **Docker:** multi-architecture images (`linux/amd64` and `linux/arm64`) are published to `ghcr.io/harbornode-ca/ibk-idle-bookkeeper`. The sample `docker-compose.yml` uses the published image and keeps the database in an `ibk-data` volume.
  - **HST/GST on bills:** tax is the exact tax (total × rate ÷ (1 + rate)) rounded to the nearest cent. The subtotal is the total minus that tax, so the bill always matches the statement total. The tax can differ by a cent from a vendor's own invoice when the vendor rounds from the subtotal.
  - **Refunds:** a card refund is a CCARD REFUND on the card, and a bank refund is a DEPOSIT into the bank account; both reverse the expense and tax so they reconcile against the statement. Refunds no longer block finalize or export.
  - **Customer payments** are deposited to Undeposited Funds, not the bank account.
  - **Restore archived statements:** an Archived page lists archived statements with a Restore button. Restoring keeps the statement's status.
- Matching and review (latest):
  - **Matching order:** learned rule (100%), name in the description, then the AI method selected by `matching-method`. The default is `decision` (Jev through the Decisions API); `chat` uses `chat-model` (or `ocr-model` when blank), and `none` disables AI matching. AI matches fill automatically at or above `match-threshold` (default 85%) and show their score on the row.
  - **Embedding removed:** embedding matching filled only 11/45 sample cases in evaluation, so `embedding-model`, its price setting, and `matching-method = "embedding"` have been removed from the config, app, and comparison tool. Migration `0006_drop_text_embeddings.sql` drops the unused vector cache table.
  - **Update** now redraws the whole review list, so changes to other rows show straight away. Matching re-runs for every row of the current statement. A value you set by hand is kept, and its note says "set by you".
  - **Payment field visibility:** non-matching field groups are rendered hidden by the server, the type-change script updates only the edited card, and app.css/app.js URLs are cache-busted so stale copies cannot leave every group visible.
  - **Update locking fix:** the edited row is committed before AI matching, each refreshed row commits separately, and the database uses WAL with a 30-second busy timeout. Matching calls time out at 10 seconds, one Update has a 20-second AI budget, and answers are cached by kind, description, candidates, examples, method, and model. Rows beyond the budget show "AI matching pending" with a Run AI matching button, the Update button changes to "Updating…" while AI runs, and unexpected save errors are shown on the row instead of failing the request.
  - **Accents** are folded before matching, so "Ministère du Revenu" matches its accented and unaccented forms.
  - **Processing** shows `Page N/T $cost` in the Processing table, and a Cost column in the Analyzed, Reviewed, and Completed tables.
  - **Statements watcher:** while any statement is pending or processing, the Statements page re-fetches its tables every 3 seconds (and immediately when the tab becomes visible again) so a finished item moves to Analyzed with its Review button without a manual reload. The watcher stops once nothing is pending/processing — a failed item alone does not keep it polling.
  - **Refresh Matches gating:** on the review page, Refresh Matches is greyed out while there are unsaved changes; save first, then it becomes available again.
  - **Tax codes:** rows store the 1-letter QuickBooks tax code (S/G/P/Z/E) instead of a single component tax rate, and export lets QuickBooks calculate the tax from `SALESTAXCODE` on coded lines (tested in the mixed and segmented variants). PST is tracked in PST Payable, matching the company's tax setup. Existing single-component values were mapped to the closest code (GST On Purchase → G, PST On Purchase → P, 0% rates → Z) by migration 0009.
  - **No per-row payment method on expenses:** the payment type and account for paying a bill come from the statement account itself (CHECK for bank, CREDIT CARD for card), so the old per-row payment method field, its matching/vendor defaults, and its export validation were removed (migration 0010). Cheque numbers on bank expenses are kept.
  - **Logging** writes to the terminal and to `log-file`. The startup log shows the model's prices and the matching setup.
  - **Tools:** `tools/match_eval.py` compares the decision and chat methods on `tools/match_eval_cases.json` (45 labelled cases). The labels were checked against the active QuickBooks lists, and the comparison was re-run live. At the 85% threshold no method filled a wrong value automatically: Jev 34/45 ($0.0015, 0.10 s/row) and the chat model 37/45 (0.79 s/row). Jev stays the default app decision model, with chat available through `matching-method = "chat"`. Provider-reported decision and chat costs are recorded.
  - **Config:** `matching-method` (`decision` default, `chat`, or `none`), `decision-model`, dedicated `chat-model` with optional `chat-input-price-per-million` and `chat-output-price-per-million` (blank `chat-model` uses `ocr-model`), `match-threshold`, `input-price-per-million`, `output-price-per-million`, `log-file`.
  - Restoring archived statements, customer payments to Undeposited Funds, refunds as bills, and nearest-cent tax are in the entries above.
- Tests: 236 in total, including the parser, classification, matching, extraction (with a mocked AI service), IIF writer (every transaction balances), statement pipeline, and HTTP flows. The full flow was also run in headless Chrome against a fake extractor.
- Project scaffold: uv project, `ibk` command with `--config`, FastAPI app factory.
- Configuration loader for `config.toml` (`[general]` table) with defaults and validation.
- SQLite database with a single current schema (`schema.sql`); there is no migration history or `schema_migrations` table.
- Web shell with the base layout and vendored HTMX 2.0.4.
- `GET /health` endpoint.
- Clients (Phase 2): main page with Active/Archived status, Show Archived (count) / Hide Archived toggle, Add Client dialog, Archive and Activate, and Open. Names are trimmed, limited to 120 characters, and unique regardless of case.
- Client page: breadcrumb back to Clients, Rename dialog, and the QuickBooks and Bank Statements boxes. Their buttons are disabled until later phases; the statements box is greyed out until a QuickBooks import exists.
- Dialogs use the native `<dialog>` element, opened by HTMX swaps. Errors stay in the dialog.
- Missing pages show a styled error page.
- Tests for configuration, schema creation, the app, the client service, and the client routes. The main flows were also checked in headless Chrome.
- QuickBooks list import (Phase 3): upload an IIF lists export with a reference name, review each section's new, changed, and not-in-file items with the field-level changes, then apply or discard. Nothing changes until applied. Items missing from a new export are kept, never deleted.
- The import reads accounts (bank and credit, including lines of credit as credit accounts), expense accounts, customers, vendors, payment methods, tax codes, and tax rates (sales and purchase, from the COMPTAX items and STAX groups). Archived (hidden in QuickBooks) items are imported as archived. Windows-1252 files are supported.
- Warns when the file was not exported from QuickBooks Desktop 2024 (version 34).
- Client page: Import is now enabled, a pending import links to its review, and the last applied import date shows under QuickBooks Data. The statements box unlocks after the first applied import.
- Test fixture `tests/fixtures/full-sample-qb.IIF` is the sample QuickBooks export, committed with the owner's approval.
