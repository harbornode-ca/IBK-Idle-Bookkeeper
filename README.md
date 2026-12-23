# IBK - Idle Bookkeeper

IBK helps a bookkeeper turn bank and credit card statements into QuickBooks Desktop 2024 IIF imports. It keeps the QuickBooks lists (accounts, customers, vendors, payment methods, tax codes) up to date, reviews each statement's transactions, and exports bills, payments, and transfers as IIF files.

> **Security:** IBK requires an account. Keep `host` on `127.0.0.1` unless deployed behind HTTPS; set `secure-cookies = true` when HTTPS terminates at the app or trusted reverse proxy. Plain HTTP on a LAN requires `secure-cookies = false` and is only appropriate on a trusted network.

## Status

Version 0.5.2 allows plain HTTP deployments on a trusted LAN with `secure-cookies = false`. It includes the 0.5.0 additions: organizations, workspace switching, and dark mode, plus the simplified Docker Compose port mapping from 0.5.1.

1. Create a client and import the QuickBooks lists (IIF). Review the differences before applying.
2. Adjust the lists in QuickBooks Settings and set the statement settings (IIF date format, keywords).
3. Upload bank or credit card statements. They are analysed in the background with an AI vision model.
4. Review each transaction (confirmed transactions are hidden by default), complete the statement, and export an IIF file to import into QuickBooks.

Deposits are kept for review but are not exported. Customer payments go to Undeposited Funds in QuickBooks. Refunds are exported as reversing deposits (bank) or card refunds (card). Archived statements can be restored from the Statements page.

Organizations contain workspaces and accounts. The platform administrator manages organizations, appoints organization administrators, and can manage any organization's accounts and workspaces, but cannot access bookkeeping data. Organization administrators manage workspaces and regular accounts in their own organization; they can access bookkeeping data only for workspaces assigned to them. Workspace users see data only for workspaces assigned to them. A user assigned to several workspaces sees their clients together.

## Requirements

- Python 3.11 or newer
- [uv](https://docs.astral.sh/uv/)

## Setup

```bash
uv sync
cp config.example.toml config.toml   # then edit config.toml
uv run ibk --config ./config.toml --admin-email admin@example.com
```

On the first run, when no platform administrator exists, `--admin-email` creates the administrator and generates a temporary password. The temporary password is printed once to the server console and must be changed at first sign-in. After an administrator exists, `--admin-email` exits with an error; omit it for later runs. Start the server afterward (or instead use `IBK_ADMIN_EMAIL=admin@example.com` in the environment). In **Admin**, create organizations, create workspaces, create user accounts, and appoint organization administrators. Organization administrators manage workspaces and regular accounts in their own organization from **Organization**. Passwords need at least 8 characters, including an uppercase letter, a lowercase letter, and a special character. Users can change their password from the account menu; the platform administrator can reset any account password from the CLI:

```bash
uv run ibk --config ./config.toml reset-password admin@example.com
```

The platform administrator has no workspace membership and cannot view bookkeeping data. Organization administrators can only access clients and financial data for workspaces they are assigned to. Workspace users can only access clients and financial data in their assigned workspaces. Disable an account or remove a workspace assignment in **Admin** or **Organization** to revoke access.

### Upgrade from 0.4.1 or earlier

This release changes the database schema and does not migrate existing databases. On detecting an incompatible database, IBK saves a timestamped ZIP archive under `<database-dir>/backups/` containing a consistent SQLite snapshot, a manifest, and files from `upload-dir`, then stops without changing the existing database. Keep the archive as a preservation copy; it is not an import or restore mechanism. To start fresh, point both `database-dir` and `upload-dir` at new, empty locations. Do not delete the old database or archive until you have verified that you no longer need them.

## Running

```bash
uv run ibk --config ./config.toml
```

Then open http://127.0.0.1:8888 (or the host and port set in the config).

The health endpoint `GET /health` returns the running version as JSON.

## Docker

Multi-architecture images (`linux/amd64` and `linux/arm64`) are published to GitHub Container Registry. The sample `docker-compose.yml` uses the published image, not a local build.

```bash
cp config.docker.example.toml config.toml   # then set api-key, models, etc.
# set IBK_ADMIN_EMAIL to your admin email in docker-compose.yml
docker compose up -d
docker compose logs ibk
```

On the first start with no administrator, `IBK_ADMIN_EMAIL` creates the platform administrator and prints the generated temporary password to the container logs. Sign in with that password and change it when prompted. The variable is ignored once an administrator exists. Open http://127.0.0.1:8888. The config is mounted at `/config/config.toml`; the database, backups, and uploads live in the `ibk-data` volume. The sample publishes port 8888 on all interfaces and uses `secure-cookies = false` so plain HTTP works on a trusted LAN. Set `secure-cookies = true` and put IBK behind an HTTPS reverse proxy before exposing it beyond a trusted network. Change the image tag in `docker-compose.yml` to run another version.

When starting with an older database, the first run creates a pre-change archive in `/data/backups/` and exits without modifying the old database. To start fresh while retaining that archive, change `database-dir` to a new directory inside the volume (for example `/data/fresh`) and set `upload-dir` to `/data/fresh/uploads`, then recreate the container.

## Statement analysis (AI)

Statements are read by an OpenAI-compatible vision model. Set these in `config.toml`:

- `openai-compatible = true` (Anthropic-compatible endpoints are not supported yet)
- `api-endpoint`, `api-key`, and `ocr-model` (a model that accepts images)

Without them, uploads are accepted but fail with a message saying which setting is missing.

Statements are sent to the endpoint you configure. Use a provider you trust with financial data.

## Configuration

`config.toml` has one `[general]` table:

```toml
[general]
database-dir = "/opt/ibk"
upload-dir = "/opt/ibk/uploads"   # optional, defaults to <database-dir>/uploads

host = "127.0.0.1"
secure-cookies = false
port = 8888
max-upload-mb = 50

openai-compatible = true
# anthropic-compatible = false

api-endpoint = "https://openrouter.ai/api/v1"
api-key = "put-key-here"
ocr-model = "put-vision-model-here"
```

| Key | Default | Notes |
|---|---|---|
| `database-dir` | required | Folder for `ibk.db` and pre-change archives. Created on startup. |
| `upload-dir` | `<database-dir>/uploads` | Uploaded statements and IIF files. |
| `host` | `127.0.0.1` | Use `0.0.0.0` to listen on all interfaces. |
| `secure-cookies` | `false` | Mark session and CSRF cookies Secure. Set `true` when using HTTPS; `false` sends cookies over plain HTTP and is only appropriate on a trusted LAN. |
| `port` | `8888` | 1 to 65535. |
| `max-upload-mb` | `50` | Upload size limit. |
| `openai-compatible` / `anthropic-compatible` | `true` / `false` | Which API style the AI endpoint uses. |
| `api-endpoint`, `api-key`, `ocr-model` | placeholders | Needed for statement analysis, and for chat matching when `chat-model` is blank. |
| `decision-model` | placeholder | Decisions API model used when `matching-method` is `decision` (e.g. `typesafe/jev-1.14`). |
| `matching-method` | `decision` | AI matching method: `decision` (default), `chat`, or `none`. |
| `chat-model` | blank | Chat model used when `matching-method` is `chat`. Blank or a placeholder falls back to `ocr-model`. |
| `chat-input-price-per-million`, `chat-output-price-per-million` | unset | Prices for a dedicated `chat-model`. When unset, a dedicated chat model falls back to the `ocr-model` prices. |
| `match-threshold` | `85` | Percent. Matches at or above this are filled automatically and show their score. |
| `input-price-per-million`, `output-price-per-million` | `0` | Price of `ocr-model` per million tokens. Used when the provider does not report a cost. |
| `log-file` | `<database-dir>/ibk.log` | Where log lines are written, in addition to the terminal. |

Never commit a real `config.toml`, databases, or uploads. They are git-ignored.

## Organizations, accounts, and workspaces

- The hierarchy is **Organization → Workspace → Account**. Every account except the platform administrator belongs to one organization and can be assigned to workspaces in that organization.
- The first platform administrator is bootstrapped on startup by setting `IBK_ADMIN_EMAIL` or passing `--admin-email EMAIL` when no administrator exists. IBK generates a temporary password, prints it once to the console, and requires it to be changed at first sign-in. After that, `--admin-email` errors and `IBK_ADMIN_EMAIL` is ignored. Only one platform administrator is supported. If the administrator password is lost, use `ibk reset-password EMAIL` on the server.
- Platform administrators create organizations, workspaces, and accounts, and appoint organization administrators. They are deliberately denied access to all bookkeeping routes.
- Organization administrators manage workspaces and regular accounts in their own organization, but cannot appoint other organization administrators. They can access bookkeeping data only for workspaces they are assigned to.
- Workspace accounts have no data access until assigned. A user can belong to multiple workspaces within their organization; clients in all assigned workspaces appear together, and the workspace switcher in the top bar filters the client list to one workspace (or back to all). The organization name is shown in the center of the top bar.
- Passwords must be at least 8 characters and include an uppercase letter, a lowercase letter, and a special character. Sessions expire after 12 hours. Sign out to end a session early.
- The theme button in the top bar switches between light and dark with one click. By default it follows the system theme; an explicit choice is remembered, and switching back to the system theme resumes following system changes.
- Protect non-local deployments with HTTPS and `secure-cookies = true`. The setting secures authentication cookies; it does not configure TLS.

## Matching

Each description is matched to a vendor, customer, or expense account in this order:

1. **Learned rule.** A description you have corrected before. Score 100%.
2. **Name in the description.** For example "DANS AUTO EMPORIUM" matches "Dan's Auto Emporium". No score.
3. **Configured AI method.** `matching-method` selects one AI stage; it defaults to `decision`.
   - `decision`: Jev chooses from the active list, with your past corrections as examples. A choice at or above `match-threshold` is filled as "AI choice". "No matching option" is allowed.
   - `chat`: the `chat-model` chat model (or `ocr-model` when `chat-model` is blank) chooses from the active list and reports a confidence. A choice at or above `match-threshold` is filled as "AI choice".
   - `none`: no AI stage runs.

Automatic values are shown with their score on each row. Edited cards are marked "Unsaved changes", and the same notice appears in the center of the sticky bar while any edits are unsaved. The sticky bar has **Save** and **Refresh Matches** on the left — Save stores your choices as learned rules, and Refresh Matches (greyed out while there are unsaved changes, so Save first) then re-runs matching for the statement — and **Save & Close** on the right, next to a **Finalized?** checkbox. Save and an unchecked Save & Close do not change the statement status. Checking Finalized? before Save & Close saves first, stops with the problems listed if any rows are incomplete, and otherwise asks for confirmation; confirming marks the statement Reviewed and closes the review. Values you set by hand are never overwritten by matching. While an action runs, its button changes to "Updating…". AI answers are cached, and matching for one Refresh Matches has a 20-second budget; rows it does not reach are marked pending until the next Refresh Matches.

If the selected method's model is not configured, only steps 1 and 2 run.

A vendor can also have defaults — a default expense account and tax code — set on its second line in QuickBooks Settings → Vendors (each field optional; the Save button there is greyed out until you change something). When matching suggests that vendor, any of those fields still empty are filled from the defaults (noted as "vendor default") and marked automatic, so they can be refreshed later but never overwrite a value you set by hand. A per-field suggestion from the steps above wins over the default, and a default whose target has been archived is skipped. During review, changing an expense account or tax code by hand on a row whose vendor has no default for that field asks whether to save the new value as that vendor's default; Yes saves it immediately (only into a still-blank default), No does not ask again for that vendor and field on that page load.

### Comparing matching methods

`tools/match_eval.py` runs the sample list in `tools/match_eval_cases.json` through the decision model and the chat model, and writes a report with automatic matches, correct and wrong automatic matches, misses, cost, and disagreements:

```bash
uv run python tools/match_eval.py --dry-run      # check the sample list only, no API calls
uv run python tools/match_eval.py --out report.md
```

The sample names come from `tests/fixtures/full-sample-qb.IIF`. Check the answers in the sample list before trusting the figures.

In the latest live run (45 cases, 85% threshold), no method filled a wrong value automatically. Jev filled 34 rows (all correct, $0.0015 total, about 0.10 seconds per row), and the chat model filled 37 (all correct, 0.79 seconds per row). Embedding matching was also tried earlier and filled only 11 rows, so it has been removed from the config, app, and comparison tool. Jev is the default; chat is available with `matching-method = "chat"`.

## QuickBooks files

- Import the lists from QuickBooks Desktop 2024 as an IIF file (lists export). IBK warns if the file came from another version.
- Export statements as IIF and import them with File > Utilities > Import > IIF Files. Test with a copy of your company file first. Card charges and cheques are single transactions with the pre-tax amount and the tax code (SALESTAXCODE), so QuickBooks calculates GST and PST. Card refunds are CCARD REFUND transactions with the same coded reversal. Bank refunds are DEPOSIT transactions with the GST and PST reversals written explicitly to GST/HST Payable and PST Payable, because deposits cannot carry a tax code. Transfers and payments are in their own block without the code column. Variant files for the tax tests are in dev-files/.

## Development

```bash
uv run pytest
```

Project layout, progress, and decisions are in `dev-docs/` (git-ignored, local only).
