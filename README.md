<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="web/public/logo-lockup-dark.svg">
    <img src="web/public/logo-lockup.svg" alt="SignalSlate" width="360">
  </picture>
</p>

# SignalSlate

Every morning, one page: mail, calendar, tasks, and chat from every account you live in,
condensed into a digest and todo list, rendered to PDF, and pushed to a reMarkable tablet.
Self-hosted, LAN-only, runs anywhere Docker runs.

## Sources

| Source | What it reads | Auth |
|---|---|---|
| Microsoft 365 (any number of tenants) | Mail, calendar, Teams chat, Microsoft To Do | Delegated Graph permissions, one-time interactive sign-in per tenant |
| Zoom | Yesterday's meetings, participants, AI Companion summaries | Sign in with Zoom (OAuth), or Server-to-Server |
| Slack (any number of workspaces) | Channels, group DMs, threads since the last run | User token per workspace |
| Gmail (any number of accounts) | Mail | OAuth Desktop client, one-time interactive sign-in per account |
| Domains, Jobs, Packages | Local tables the daily refresh jobs fill (see below); always on, no credentials |
| reMarkable | Delivery target for the rendered PDF (planned, Phase 5) | One-time device pairing via `rmapi` |

Sources are declared in `.env` or added in the web UI's [Management UI](#management-ui), and
toggled per-run there. Adding a tenant, workspace or account is one more block of environment
variables or one more connection; nothing in the code is fixed to a count.

## Phases

1. **Auth plumbing** — every token source works and survives unattended reuse. *(code complete;
   awaiting sign-off against live tenants)*
2. **Collectors** — pull the last 24h from each source (Microsoft 365, Zoom, Slack, Gmail).
   *(built; never yet run against a live API)*
3. Synthesis — digest + todo extraction. *(the map/triage stage exists in `pipeline/triage.py` and
   can be dry-run with `python -m pipeline.triage_cli <source> --dry`; it is not yet wired into a
   run)*
4. Render — PDF. *(not started; `GET /api/runs/{id}/pdf` answers 404 until it exists)*
5. Deliver — push to reMarkable. *(not started)*

The web UI and API are already in place, as are the three consoles that grew beside the digest:
[Domains](#domains), [Jobs](#jobs) and [Packages](#packages), each with its own scheduled refresh.
A "run" today checks every active source's auth, then collects each source's items since its
last successful run (24h on the first run, at most 7 days of backfill after an outage) into the
`collecteditem` table, one source after another. Later phases extend
`pipeline/runner.py::execute_run()` without changing the API or UI.

Every collector's knowledge of its API's response shape comes from documentation, not from live
calls — see [Dry-running a collector](#dry-running-a-collector) before trusting a scheduled run.

Design decisions and the research behind them: [`docs/_research/`](docs/_research/).

## Setup

```
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Fill in `.env` as you complete each app registration below.

### Microsoft 365

One multi-tenant app registration, consented separately in each tenant you use.

Azure Portal > App registrations > New registration:
- Supported account types: **Accounts in any organizational directory**
- Redirect URI: **Mobile and desktop applications** > `http://localhost`
- Authentication > **Allow public client flows: Yes**
- API permissions (delegated): `Mail.Read`, `Calendars.Read`, `Tasks.Read`, `Chat.Read`. Teams
  channel posts are not collected, only chats, so `ChannelMessage.Read.All` is not needed.
  Decide the full list now; adding a scope later forces re-consent in every tenant.

Put the Application (client) ID in `M365_CLIENT_ID` and one `M365_ORG<n>_ALIAS` /
`M365_ORG<n>_TENANT_ID` pair per tenant. A tenant that insists on its own registration can set
`M365_ORG<n>_CLIENT_ID` to override the shared one.

Sign in once per tenant on a machine with a browser, then copy the cache files to the server:

```
python auth/m365_bootstrap.py <alias>
scp tokens/<alias>_cache.bin <host>:/path/to/signalslate/tokens/
```

Device code flow is deliberately not the default: Microsoft ships a managed Conditional Access
policy that blocks it, and a refresh token minted that way is revoked (`AADSTS530036`) when the
policy turns on. `auth/m365_device_auth.py` exists as a fallback for tenants that explicitly
allow it.

The daily run's silent refresh keeps the refresh token alive indefinitely. Password changes, admin
session revocation, sign-in-frequency policies, and Token Protection will kill it; the dashboard
shows the error code, and re-running the bootstrap for that alias fixes it.

If a tenant disables user consent, its admin can approve the app once with:

```
https://login.microsoftonline.com/<TENANT_ID>/v2.0/adminconsent?client_id=<CLIENT_ID>&scope=https://graph.microsoft.com/Mail.Read%20https://graph.microsoft.com/Calendars.Read%20https://graph.microsoft.com/Tasks.Read%20https://graph.microsoft.com/Chat.Read&redirect_uri=http://localhost
```

### Microsoft To Do

To Do lists are read from every tenant you sign in to; `Tasks.Read` is already in the scope list
above. There is no per-tenant switch.

### Zoom

Two ways to connect: **Sign in with Zoom** (recommended — set up from the web UI, no `.env` edit)
or **Server-to-Server** (the original, `.env`-only setup, kept as an alternative). Both read the
same data; S2S additionally sees instant meetings and meetings joined but not hosted (see
[What is collected](#what-is-collected) below).

#### Sign in with Zoom (recommended)

Zoom Marketplace > Develop > Build App > **General App**, user-managed (no account-owner
requirement). Under **Redirect URL for OAuth**, set `<PUBLIC_BASE_URL>/api/oauth/callback/zoom`
and add the same URL to **OAuth allow list**. Zoom only supports a server-side redirect for this
app type — there is no loopback/paste-back option — so `PUBLIC_BASE_URL` must already be a public
`https://` address (see [Signing in from the browser](#signing-in-from-the-browser)).

User scopes:

```
meeting:read:list_summaries  meeting:read:summary
meeting:read:list_meetings   meeting:read:list_past_participants
```

Add `cloud_recording:read:meeting_transcript` too while transcripts are on (the default).

Then, on the **Connections** page: add a Zoom connection, choose "Sign in with Zoom", enter the
app's client id and secret, save, click **Sign in**, approve on Zoom, and press **Test**.

#### Server-to-Server (alternative)

Zoom Marketplace > Develop > Build App > **Server-to-Server OAuth**, created while signed in as the
**account owner** (the scope picker only offers what the creator's role can grant). Activate the app.

| Purpose | Scope |
|---|---|
| List summaries | `meeting:read:list_summaries:admin` |
| Summary body | `meeting:read:summary:admin` |
| List meetings | `meeting:read:list_meetings:admin` |
| Past participants | `meeting:read:list_past_participants:admin` |
| Report: a user's past meetings | `report:read:user:admin` |
| Transcript (optional) | `cloud_recording:read:meeting_transcript:admin` |

Account side: Pro/Business+, "Meeting summary with AI Companion" enabled, and "Only share meeting
summaries by email" **off**.

Collector notes: use `GET /meetings/{uuid}/meeting_summary` (the `/accounts/...` variant is a
master-account endpoint and 403s), read `summary_content`, double-encode UUIDs containing `/`.
Enumerate past meetings via `/users/{id}/meeting_summaries` or `/report/users/{id}/meetings`, not
`/users/{id}/meetings`. Tokens last an hour with no refresh; fetch one per run.

```
python auth/zoom_s2s_auth.py
```

Configure S2S from `.env` (`ZOOM_ACCOUNT_ID` / `ZOOM_CLIENT_ID` / `ZOOM_CLIENT_SECRET`, see
`.env.example`), or add it as a Server-to-Server connection on the Connections page instead.

#### What is collected

One item per meeting in the window, merged from the signed-in user's AI Companion summaries list
and previous scheduled meetings, plus (Server-to-Server only) the meetings report, which also
picks up instant meetings and meetings joined but not hosted. Summary body and participants are
fetched only for meetings this connection hosted — Zoom doesn't expose either to a mere
participant. Transcripts (on by default; toggle `include_transcripts` on the connection) are
fetched for hosted, cloud-recorded meetings, converted to text and capped at 200,000 characters.

#### Limitations

Summaries are host-only. AI Companion's "My Notes" has no API, so it is never collected. A
transcript needs the meeting to have been cloud-recorded; E2EE meetings have no summaries at all.

### Slack

Per workspace: api.slack.com/apps > Create New App > From scratch. One app per workspace,
**distribution never enabled** — internal apps keep full rate limits.

OAuth & Permissions > **User Token Scopes**:

```
channels:history  groups:history  im:history  mpim:history
channels:read     groups:read     im:read     mpim:read
users:read
```

Drop `im:history` / `im:read` if the digest shouldn't read personal DMs. Install to Workspace and
put the `xoxp-...` token in `SLACK_<LABEL>_TOKEN`; the label becomes the source id. Leave token
rotation off. No search scopes: collection is `users.conversations` →
`conversations.history?oldest=` → `conversations.replies`.

```
python auth/slack_verify.py
```

### Gmail

One OAuth Desktop client, one refresh token per account. Only `gmail.readonly` is requested;
`gmail.metadata` cannot search or read bodies, so it is not an option.

1. Google Cloud Console: create **your own** project and enable the **Gmail API** (APIs & Services >
   Library).
2. APIs & Services > OAuth consent screen: user type **External**. Add **only** the
   `https://www.googleapis.com/auth/gmail.readonly` scope.
3. Click **Publish app** so the status is **In production**. In Testing status refresh tokens expire
   after 7 days.
4. APIs & Services > Credentials > Create credentials > OAuth client ID, type **Desktop app**. Put
   its id and secret in `GMAIL_CLIENT_ID` / `GMAIL_CLIENT_SECRET`. Never commit them or share a
   client id between people. A personal-use app with fewer than 100 users is exempt from Google's
   verification; you click through the "unverified app" warning once per sign-in.
5. Sign in once per account on a machine with a browser:

   ```
   python auth/gmail_bootstrap.py <label>
   ```

   Paste the printed `GMAIL_<LABEL>_REFRESH_TOKEN=...` line into `.env` on the server; the label
   becomes the source id (`gmail_<label>`). On a headless box use `--no-browser` (and `--port` to
   pin the port): open the printed URL on any machine. The redirect goes to `127.0.0.1` on the box
   running the script, so SSH-forward that port. A run that signs in mints a new token and Google
   keeps only 100 per account per client, so do not re-run it casually; with a working token the
   script exits 0 without signing in unless you pass `--force`.

What kills the token: a Google account password change, revoked access, six months unused, or the
consent screen left in Testing. The dashboard shows `invalid_grant`; re-running the bootstrap for
that label fixes it.

Day-8 check: after a week, confirm the Gmail health check is still green. That is the point a
Testing-status token would have died.

Workspace accounts follow the same flow. If your organization owns the project, an **Internal**
consent screen skips the unverified-app warning; an admin may still block third-party apps.

### reMarkable

Deferred to Phase 5. Uses `ddvk/rmapi` (the maintained fork). Pair once with the code from
`my.remarkable.com/device/browser/connect` — the tablet must already be linked to the account —
and keep `rmapi.conf` under `tokens/`.

### Done when

Every auth script exits 0 with no prompts on a second run. The health checks verify granted
scopes, not just token validity, so a green run means the Phase 2 collectors have what they need.

Sign-off, repeatable after any token revocation:

```
python auth/m365_bootstrap.py <alias>              # once per tenant, on a machine with a browser
scp tokens/<alias>_cache.bin <host>:/path/to/signalslate/tokens/
```

then, on the server, twice in a row — no prompts, exit 0 both times:

```
python auth/m365_bootstrap.py <alias> && python auth/zoom_s2s_auth.py && python auth/slack_verify.py
```

`m365_bootstrap.py` short-circuits to the health check and exits 0 when the cache is still good,
so it doubles as the second-run check; `python auth/gmail_bootstrap.py <label>` does the same for
Gmail. Set `SLACK_SKIP_DMS=1` in `.env` if you dropped
`im:history` / `im:read`, or the Slack check will fail on the missing scopes.

### Dry-running a collector

Exercises one source against real credentials and prints what came back. Writes nothing — no items,
no cursor advance, no run — so it's safe against production, repeatedly.

```
python -m pipeline.collect                 # list declared sources
python -m pipeline.collect slack_work      # last 24h, one line per item
python -m pipeline.collect m365_work --hours 2 --limit 3
python -m pipeline.collect gmail_personal  # last 24h of one Gmail account
python -m pipeline.collect zoom --raw      # full JSON, for checking field names
python -m pipeline.collect --all
```

Use `--raw` first on each source. The collectors parse fields named in vendor documentation
(`summary_content`, `meeting_uuid`, `lastModifiedDateTime`), and the first live response is what
confirms those names are right.

### Tests

```
pip install -r requirements-assist.txt   # the apply-assist tests drive a real headless Chromium
python -m playwright install chromium
pytest
```

Covers `.env` parsing, scope verification, run orchestration, and every collector's parsing and
pagination against stubbed responses. No network — which is exactly why the dry run above matters.

## Web interface

FastAPI backend + Nuxt 3/Quasar frontend in the same Docker stack. Dashboard, run history, manual
trigger, config editor, connection management and collector tools.

```
cp .env.example .env   # set LAN_HOST to the Docker host's LAN address
docker compose up -d --build
```

- Web UI: `http://<LAN_HOST>:3000`
- API: `http://<LAN_HOST>:8000/api/status`

`data/` (SQLite DB + config.json) and `tokens/` are bind-mounted so they survive rebuilds — back
both up.

### Management UI

The **Connections** page adds, edits, tests, enables and deletes Microsoft 365 tenants, Zoom, Slack
workspaces and Gmail accounts, and signs Microsoft 365, Gmail and Zoom (when set to "Sign in with
Zoom") in from the browser. The
**Collectors** page runs one source, dry-runs it, resets its watermark, clears its failures and
browses the items it collected. Connection ids match the `.env` naming: `m365_<alias>`, `zoom`,
`slack_<label>`, `gmail_<label>`. A new connection is created **inactive**: test it, then switch it
on. Todoist, reMarkable and the Anthropic API key are not managed here; they stay in `.env`, as
does everything else not listed above (`TZ`, `LAN_HOST`, and so on).

**Security model.** There is no login on the interface or the API. Run it on a trusted network or
behind a reverse proxy that authenticates, and never expose ports 3000 and 8000 to the internet.
Secrets are write-only: the API reports which secrets are set, never their values, and nothing
returns or logs a secret after it is saved. Changes are accepted only from the browser origins in
`WEB_ORIGINS` and only with the `X-Requested-With: signalslate` header, which the web app sends, so
another website cannot drive the API from your browser.

**Upgrading: the API now checks the Host header.** To defend against DNS-rebinding reads (a hostile
website pointing its own name at your server to read the API from your browser), the API answers
`400 host_not_allowed`, `/api/health` included, for any `Host` that is not `localhost`,
`127.0.0.1`, `::1`, `LAN_HOST`, the hostname of an entry in `WEB_ORIGINS`, or the host of
`PUBLIC_BASE_URL`. If you reach the API by any other name, or a reverse proxy forwards a different
`Host` (for example the compose service name `api`), list those names in the new optional
`ALLOWED_HOSTS`. It is not authentication: anyone who can reach the ports can still use the API.
`ALLOWED_HOSTS` is comma-separated, hostnames only (no scheme or path; a `:port` suffix is ignored),
case-insensitive, and IPv6 works with or without brackets. Wildcards are dropped, and the number
dropped is logged at startup. `WEB_ORIGINS` and `ALLOWED_HOSTS` are read once at startup, so
changing either needs a restart.

**Encryption key.** Stored secrets are encrypted at rest with `SIGNALSLATE_SECRET_KEY`:

```
python -m pipeline.crypto genkey     # prints one key; put it in .env
```

- Losing the key loses every stored secret. Back it up separately from `data/`, which holds the
  ciphertext.
- `SIGNALSLATE_SECRET_KEY` is a comma-separated list: the first key encrypts, the rest only decrypt.
  Changing the list does **not** re-encrypt anything by itself, so an old key can be dropped only
  after the rotation below has run. To rotate:
  1. `python -m pipeline.crypto genkey`, then put the new key **first** in `SIGNALSLATE_SECRET_KEY`
     and **keep the old key after it** (`new,old`).
  2. Restart the app so it reads the new list (`docker compose up -d`).
  3. Run `python -m pipeline.crypto rotate` where the app's `.env` and `data/` are (in Docker:
     `docker compose exec api python -m pipeline.crypto rotate`). It re-encrypts every stored secret
     under the new key in one transaction and prints only counts and connection ids, never a
     secret or a key. Exit 0 is success, 1 means a connection could not be decrypted (nothing was
     changed; fix the key list or re-enter the secrets of the ids it names, then run it again),
     2 means no usable key is set. Running it again is harmless.
  4. Open the **Connections** page and test each connection; they should all still test ok.
  5. Only now remove the old key from `SIGNALSLATE_SECRET_KEY` and restart. Keep a backup of the
     old key until you have confirmed step 4 with the new list alone.
- With no key set, the app keeps using `.env` exactly as before. The Connections page shows a
  banner and cannot add or edit connections. An unusable key is reported in the API's startup log
  (naming the key's position, never its text) and also falls back to `.env`.

**Store wins.** On the first start with a key, the connections `.env` declares are copied into the
store once. After that the store is authoritative: editing `.env` for a connection that already
exists has no effect, and a connection deleted in the UI stays deleted even if `.env` still lists
it. Change existing connections in the UI. The CLI bootstrap scripts under `auth/` remain as a
fallback for signing in without the UI.

**Settings.**

| Variable | Meaning |
|---|---|
| `SIGNALSLATE_SECRET_KEY` | Encryption key list, see above. |
| `WEB_ORIGINS` | Comma-separated browser origins allowed to make changes, written as typed in the address bar. Blank means `http://localhost:3000` plus `http://<LAN_HOST>:3000`. The first entry is where the automatic sign-in callback returns your browser, so make it the address you browse to. |
| `ALLOWED_HOSTS` | Optional comma-separated extra hostnames the API answers to, on top of `localhost`, `LAN_HOST` and the hosts of `WEB_ORIGINS` and `PUBLIC_BASE_URL`. Hostnames only, no URLs. Read at startup; a change needs a restart, as does `WEB_ORIGINS`. Guards against DNS rebinding; it is not authentication. |
| `PUBLIC_BASE_URL` | Public `https://<your-host>` address, no path. Needed only for the automatic callback; ignored unless it starts with `https://`. |

#### Signing in from the browser

Each Microsoft 365 or Gmail connection has a **Sign in** button with two modes. A Zoom connection
set to "Sign in with Zoom" also has one, but callback-only — Zoom's app type has no paste-back
option, so `PUBLIC_BASE_URL` and the provider callback registration below are required, not
optional, for it (see [Sign in with Zoom](#sign-in-with-zoom-recommended)).

**Paste-back** works with the registrations described in the sections above (Gmail Desktop client,
Microsoft public client) and needs no public address. Open the link the dialog shows and approve
access. Your browser then lands on a page that cannot be reached (`http://127.0.0.1:8765` for Gmail,
`http://localhost` for Microsoft); that is expected. Copy the full address from the address bar and
paste it into the dialog straight away, because Microsoft codes live about a minute.

**Automatic callback** needs the app served on a public HTTPS hostname:

- Set `PUBLIC_BASE_URL=https://<your-host>` and put `https://<your-host>` first in `WEB_ORIGINS`.
- The reverse proxy must route both the web app and `/api` on that one hostname. The sign-in cookie
  is scoped to `/api/oauth`, and the callback then redirects the browser back to the UI.
- The callback URL registered with the provider must use the same host as `PUBLIC_BASE_URL`:
  - Google: create an OAuth client of type **Web application** and add the authorized redirect URI
    `https://<your-host>/api/oauth/callback/google`. A Desktop client cannot use the callback; keep
    paste-back for it.
  - Microsoft: on the **same** app registration, add
    `https://<your-host>/api/oauth/callback/microsoft` as a custom redirect under **Mobile and
    desktop applications**, not under Web or SPA. Whether the Entra portal accepts a custom https
    redirect there has not been confirmed yet; if the portal rejects it, use paste-back.
- The Gmail consent screen must be **In production** (see [Gmail](#gmail)); in Testing status
  refresh tokens expire after 7 days.

### Local dev

The container runs Python 3.12 (`python:3.12-slim`), so create the venv with a 3.12 interpreter to
match; newer interpreters may lack wheels for the pinned dependencies.

```
uvicorn api.main:app --reload --port 8000      # terminal 1
cd web && npm ci && NUXT_PUBLIC_API_BASE=http://localhost:8000 npm run dev   # terminal 2
```

Frontend checks, from `web/`:

```
npm run typecheck
npm test
```

### Pages

- **Dashboard** (`/`) — last run status, per-source health, next scheduled run, "Run now".
- **Connections** (`/connections`) — add, edit, test, enable, delete and sign in sources; see
  [Management UI](#management-ui).
- **Collectors** (`/collectors`) — run one source, dry run, reset watermark, clear failures, browse
  collected items.
- **History** (`/history`, `/history/[id]`) — every run, per-source detail, PDF download once the
  render phase exists.
- **Config** (`/config`) — schedule (cron), active sources, tracker choice. Saving reschedules
  immediately.
- **Domains** (`/domains`, plus `/domains/watchlist`, `/domains/ideas`, `/domains/purchases`) — see
  [Domains](#domains).
- **Jobs** (`/jobs`, plus `/jobs/searches`, `/jobs/companies`, `/jobs/applications`,
  `/jobs/profile`) — see [Jobs](#jobs).
- **Packages** (`/packages`) — see [Packages](#packages).

The sidebar labels the first four Overview, Runs, Schedule and Accounts; the routes are as listed.

No auth on the interface or the API — LAN-only by design. Put it behind your network or an
authenticating reverse proxy before exposing it anywhere else; see the
[security model](#management-ui).

## Domains

A **Domains** page and daily job give a portfolio view of every domain you own, pulled from
Namecheap, GoDaddy and WordPress.com plus anything added manually or by CSV import. For any
domain, owned or not, it shows DNS records, mail posture (SPF/DMARC/DKIM/MTA-STS/BIMI) and RDAP
registration data, and on demand CT-log subdomains and Wayback URLs. It can generate name ideas,
check availability, and — only once you enable it — buy through your Namecheap or GoDaddy account.
A `domains` source feeds the morning digest with what changed: expiry approaching, nameservers or
mail records changed, lock removed.

Registrar connections are added in the **Connections** page like every other source, not in `.env`.
`.env` only holds the purchase guardrails and refresh schedule below.

### Namecheap

The API is off for new accounts until the account qualifies: **20 domains**, a **$50 balance**, or
**$50 spent in the last 2 years** (whichever comes first). Once qualified, enable it under Profile >
Tools > API Access — this page issues **only one credential, the API key**; the connection form's
other fields are not things Namecheap hands you: "Username" is just your existing Namecheap account
username (the form fills the API's separate `ApiUser` parameter with the same value automatically;
only a reseller acting on another account's behalf ever needs those to differ), and "Client IP" is
the server's own public **IPv4** address, which you must *also* add to Namecheap's whitelist on that
same page — the connection dialog's Detect button fills the field for you, but the whitelist entry
on Namecheap's side is a separate, manual step. Calls silently fail if the whitelist and the
server's actual egress address drift apart (common on a home connection with a dynamic IP).
Namecheap accepts IPv4 only. There is a sandbox (`www.sandbox.namecheap.com`) with its own account and
test-registry data; use it to test the purchase flow first.

### GoDaddy

Any account with **at least one domain** gets the Domains API (list, detail, DNS, purchase).
**Availability checks** are a separate, stricter tier: **50 or more domains**, or **average monthly
spend of $20 or more**.

GoDaddy has two credential systems. **developer.godaddy.com** (the current portal) issues a single
**Personal Access Token** — paste it into the connection's "Personal Access Token" field, the
default auth mode. The older key/secret pair (`sso-key`) comes from a separate, deprecated portal,
**classic-developer.godaddy.com**; use it only if that's what you already have, by switching the
connection's auth mode to "Classic key + secret". Both work with this app's GoDaddy calls.

GoDaddy also runs a test environment, **OTE** (`api.ote-godaddy.com`), with its own account — test
purchases there before using a production credential.

### WordPress.com

WordPress.com has no documented domain API. Signing in creates an OAuth app (developer.wordpress.com
> Create New Application) with the `global` scope, and the connection calls an **undocumented**
endpoint (`/rest/v1.1/all-domains`) that may change without notice. WordPress.com also issues no
refresh token, so a lapsed connection just needs signing in again. If that adapter breaks or the
account isn't set up for it, add those domains by pasting names or importing a CSV instead — every
other feature (DNS, RDAP, mail posture, digest alerts) works the same regardless of how a domain
was added.

### Purchasing

Buying a domain is disabled out of the box (`DOMAINS_PURCHASE_ENABLED=false`) and every purchase
goes through a server-issued quote, a price cap, a daily spend cap, and retyping the domain name to
confirm — see `.env.example` for the exact keys. **Test the full quote-then-purchase flow against
the Namecheap sandbox or GoDaddy OTE connection before pointing it at a production account.** A
green sandbox/OTE run is necessary but not sufficient: each registrar's test environment has its
own, different pool of "available" names, so it cannot confirm a specific production domain is
purchasable — only that the flow itself works.

## Jobs

Jobs is search-first: you define [saved searches](#saved-searches), and the daily job matches
postings against them, both from companies you already follow and from a public
[board catalog](#board-catalog-and-sweep). Company-first discovery still works alongside it.

A **Jobs** page and daily job discover companies from a manual watchlist, YC's public "hiring now"
list, HN's "Who is hiring" threads, and job-alert emails already flowing through your Gmail/M365
collectors; resolve each company to a real ATS board (Greenhouse, Lever, Ashby, Workday,
SmartRecruiters, Workable, Rippling, BambooHR, Recruitee, Personio, or a generic schema.org
JSON-LD fallback); poll those boards daily; score new postings against your profile with Claude;
and surface high-fit postings, closures and application updates in the morning digest.

Saved searches, company sources, targeting and your profile/answer bank are configured in the web
UI, not in `.env`; `.env` holds the refresh schedule, the score threshold, the closing and retry
rules, the [sweep settings](#sweep-budget-and-settings), the
[company profile settings](#company-profile-settings) and the two Anthropic API spend caps below.

The daily job (`JOBS_REFRESH_CRON`) runs in this order: resolve companies, poll boards (muted
companies are skipped), import the board catalog if it is empty or more than 7 days old, sweep the
catalog, score, refresh [company profiles](#company-profiles), then re-run every enabled search.

### Saved searches

Create, edit, run and delete them on `/jobs/searches`. A new or edited search matches the stored
postings at once, and the form shows how many match before you save. Results page, sort by posting
date, first match, fit score or salary, and mark new matches as seen. Closed postings are hidden.
A search with notify on puts its new matches in the morning digest (at most 10 per search, then a
count of the rest).

Every filter you set must pass; entries within one "any" list, and multiple places, are
alternatives.

| Filter | API keys |
|---|---|
| Title: any of, all of, none of | `title_any`, `title_all`, `title_none` |
| Title or description: any of, all of, none of | `keywords_any`, `keywords_all`, `keywords_none` |
| Skills: any of, all of (from the bundled list, or your own phrase) | `skills_any`, `skills_all` |
| Places with a radius | `locations` |
| Remote, hybrid, on-site | `workplace` |
| Keep postings with an unknown location (default on) | `include_unknown_location` |
| Seniority | `seniority` |
| Minimum yearly salary and its currency | `salary_min`, `salary_currency` |
| Keep postings with no usable salary (default on) | `include_unknown_salary` |
| Posted within N days | `posted_within_days` |
| Excluded companies | `companies_none` |
| Countries (ISO alpha-2) | `countries` |
| Employment types | `employment_types` |
| ATS platforms | `ats_kinds` |
| Minimum fit score (0-100) | `min_fit_score` |
| Company industry, any of | `industries_any` |
| Company employees, minimum and maximum | `headcount_min`, `headcount_max` |
| Publicly listed or not | `company_public` |
| YC companies only | `yc_only` |
| Company founded in or after a year | `founded_after` |
| Keep companies with unknown details (default on) | `include_unknown_company` |

A quoted term must appear as a phrase; otherwise all of its words must appear somewhere. A posting
that does not state its seniority or employment type is not excluded by those filters. There is no
currency conversion: a salary in another currency counts as unknown. `min_fit_score` excludes
unscored postings (the sweep ignores it, since unstored postings have no score). With
`remote` selected, remote postings are not limited by the radius.

### Board catalog and sweep

The catalog is a list of public company job boards, imported from the per-platform CSVs of
[kalil0321/ats-scrapers](https://github.com/kalil0321/ats-scrapers) at run time (or with **Import**
on `/jobs/searches`, which also shows per-platform counts). The sweep visits a slice of it each
run, never-visited boards first, then the longest unvisited. A board with a posting that matches any
enabled search becomes a followed company with all of its open postings stored; a board with no
match stores no company or postings. With no enabled search, nothing is swept. A board that fails
3 times in a row is marked dead and skipped.

#### Sweep budget and settings

| `.env` key | Default | Meaning |
|---|---|---|
| `JOBS_SWEEP_BOARDS_PER_RUN` | `1500` | Most catalog boards visited per run; `0` visits none |
| `JOBS_SWEEP_DELAY_SECONDS` | `0.5` | Pause between the sweep's board requests |
| `JOBS_CATALOG_KINDS` | `greenhouse,lever,ashby` | Platforms the catalog import covers |
| `JOBS_RESOLVE_RETRY_DAYS` | `7` | Days before retrying a company whose board could not be found (minimum 1) |

### Company profiles

Open a profile from a company's row on `/jobs/companies` or from the company name in a posting's
detail. Each sourced value shows where it came from, and when sources disagree the other reported
values stay visible. The companies list also shows industry, employees and HQ.

| Source | What is collected |
|---|---|
| Wikidata | Description, industry, headquarters, country, founding year, website, employee count with its date, stock exchange and ticker |
| YC directory, via [yc-oss](https://github.com/yc-oss/api) | Batch, team size (active and public companies only), stage, status, one-line description, industry, tags, location, website |
| Your stored postings | Open jobs, weekly trend, remote policy, pay range, top skills, locations, departments, share of postings older than 90 days |
| Hacker News | Stories with at least 5 points that link to the company's own site (the newest 20 are kept) |

Posting stats are recomputed on every daily run for every company that is not muted, without any
network request. The pay range covers open postings in the most common currency: the lowest and highest salary,
or the 10th to 90th percentile once ten or more postings state one, so a single mis-parsed
posting does not set the range. Remote policy needs at least 3 postings that state a workplace type, and they must not be
outnumbered by postings that state none; the share of
old postings needs at least 5 open postings, and the trend compares with a weekly count at least 3
weeks older.

Online lookups cover active companies only, a limited number per run: companies you follow from
anywhere but the catalog go first, longest unrefreshed first. A company whose refresh fails is
retried the next day, and a failed request does not erase what is stored. **Refresh** in the profile
looks one company up immediately.

#### How matching works

- **Wikidata**: by official website first. If no entity claims the site, or the company has no known
  website, by exact name (ignoring suffixes such as Inc) with a description that reads as a
  business, and only if exactly one search result qualifies. When the website is known, a name match
  is kept only if the entity lists that site.
- A name match is marked "name match" in the companies list, and its profile says "Matched by name
  only". Correct it with **Not this company**, or enter the right Wikidata id and use **Set match**.
  After **Not this company**, Wikidata is not looked up again until you set an id.
- **YC directory**: by website only, never by name, so there is YC data only for companies whose
  website is known (or whose hand-set Wikidata entity states one). Rows whose website is a page on a
  shared site (Facebook, Crunchbase and similar) are ignored.
- **Hacker News**: by the company's website only.
- Companies promoted from the board catalog have no website, so they get name-only Wikidata matching
  and no news.

#### What is not available

Funding, ratings, layoffs, H-1B data and SEC filings: none is collected. A stock listing that has no
end date on Wikidata still shows as listed after a delisting.

#### Company filters in saved searches

"Unknown" means the profile has no value for that attribute. With `include_unknown_company` on (the
default), an unknown industry, employee count, founding year or listing status does not exclude a
posting; with it off, it does. Two filters ignore the switch: "not public" excludes only companies
known to be listed, and `yc_only` requires a known YC batch. Industry matches part of any source's
industry name, ignoring case. `founded_after` includes the year given.

During the catalog sweep, a board that is not yet a company has no company details. `yc_only` never
follows a new board; other company filters follow one only as far as "unknown" passes them.

#### Company profile settings

| `.env` key | Default | Meaning |
|---|---|---|
| `JOBS_PROFILE_COMPANIES_PER_RUN` | `40` | Most companies looked up online per run; `0` makes no lookups |
| `JOBS_PROFILE_REFRESH_DAYS` | `7` | Days before a profile is looked up again (minimum 1) |
| `JOBS_PROFILE_DELAY_SECONDS` | `1.0` | Pause between companies |
| `JOBS_PROFILE_SOURCES` | `wikidata,yc,hn` | Public sources to use, comma-separated |

### Postings API

`GET /api/jobs/postings` returns one page (`limit`, default 100, maximum 500; `offset`) sorted in
the API by `sort=last_seen|first_seen|fit`, descending by default. `GET /api/jobs/postings/count`
takes the same filters and returns the total. The posting detail route also returns the plain-text
description.

### Not covered yet

- Aggregator and job-board sources (TheirStack, Adzuna, USAJOBS, SerpApi, remote boards, and
  postings taken from alert emails). Coverage is followed companies plus the board catalog.
- Per-posting ghost-job flags (a company profile only shows the share of postings older than 90
  days), H-1B data, funding, ratings, SEC filings and layoffs.

### Data attribution

- Place data: [GeoNames](https://www.geonames.org/) `cities15000`, licensed
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); shipped trimmed in
  `pipeline/jobs/data/`.
- Board lists: [kalil0321/ats-scrapers](https://github.com/kalil0321/ats-scrapers).
- Company facts: [Wikidata](https://www.wikidata.org/), licensed
  [CC0](https://creativecommons.org/publicdomain/zero/1.0/).
- YC directory: [yc-oss](https://github.com/yc-oss/api).
- News: [HN Algolia API](https://hn.algolia.com/api).

### No LinkedIn or Indeed scraping

Neither site offers a public jobs API, and both actively enforce their Terms of Service against
scraping — the same reason WordPress.com's domain lookup above calls an undocumented endpoint
instead of a real one, except here there is no fallback: LinkedIn and Indeed postings simply are
not a source.

### The resolver ladder

Turning a company into a pollable board is a ladder, cheapest step first: an exact URL pattern
match against the company's known domain; a slug probe (a handful of guessed board slugs tried
against each ATS's own URL scheme); an HTML careers-page fingerprint (looking for a known ATS's
markup on the company's own careers page); Claude web research, only when the first three all
miss, and capped per run; and finally a generic schema.org JSON-LD fallback for a careers page
that publishes structured job data without matching any known ATS.

### Cost controls

Claude calls use `ANTHROPIC_API_KEY` from `.env` (the model id is `SIGNALSLATE_MAP_MODEL`, optional).
Two settings cap the only two places a run can spend on the Anthropic API: `JOBS_MAX_LLM_RESOLVES_PER_RUN`
caps how many companies per run may escalate to the resolver ladder's Claude web-research step, and
`JOBS_MAX_SCORE_PER_RUN` caps how many postings per run Claude scores for fit. Postings that don't
match your profile's targeting are filtered out before ever reaching the model, at no cost. One
exception: a posting that already matches an enabled saved search skips the target-role check and
is scored, counting toward the cap. A saved search with a minimum fit score cannot match a posting
before it is scored, so it gives no such exemption.

### Apply assist

Filling out and submitting an application is never fully automated. A separate desktop runner
(`pipeline.jobs.assist`) opens a **visible** Chrome window on your own machine — never the server,
which runs headless in Docker — walks a checklist filling in what it can from your profile and
answer bank, and then stops for you. Three things it never does on your behalf: solve a CAPTCHA,
confirm a legal attestation, or click the final Submit button. Those are yours, every time, by
design.

### Desktop runner setup

1. Create a virtualenv for the runner (`python -m venv .venv-assist`), or reuse the server's own
   venv if you run the assist tool on the same machine as the server.
2. `pip install -r requirements-assist.txt` — this installs Playwright plus everything in
   `requirements.txt`, separately from the server's own install.
3. `python -m playwright install chromium`.
4. Set `SIGNALSLATE_API_URL` in that machine's environment to the server's address (see
   `.env.example`), and make sure the server's `ALLOWED_HOSTS` includes whatever host or IP the
   runner will call from (see `ALLOWED_HOSTS` above) — restart the server after changing it.
5. Run `python -m pipeline.jobs.assist <application_id>` to walk one application, or
   `python -m pipeline.jobs.assist --watch` to keep polling the queue continuously.

## Packages

A **Packages** page (`/packages`) scans every connected Gmail account (read-only, using the existing
`GMAIL_*` connections) for shipping and order emails, extracts tracking numbers and order ids,
and tracks each package's status. Tracking numbers are matched with the vendored
jkeen/tracking_number_data rules, checksums included (MIT; see `pipeline/packages/data/SOURCE.md`).
It also adds a "packages" source to the morning digest and exposes `GET /api/packages/summary` for
Home Assistant.

### How status is sourced

Email first. Merchant and carrier notification emails drive status: Walmart, Home Depot, Shopify
stores, FedEx Delivery Manager, DHL, eBay and similar. The UPS Track API and USPS Tracking v3 are
polled every 2 hours, and only when their keys are configured. Polling stops 48 hours after
delivery, and a package with no update for `PACKAGES_STALE_DAYS` becomes stale. There is no
scraping, no paid aggregator, and Google search is not used.

FedEx and DHL are not polled; their notification emails provide status.

### Carrier developer keys (optional)

- **UPS**: sign in at developer.ups.com, create an app, add the Tracking API product, and copy the
  client id and secret into `UPS_CLIENT_ID` / `UPS_CLIENT_SECRET`. Tip: a free UPS My Choice account
  also sends delivery emails, which the scanner picks up without any key.
- **USPS**: sign in at developers.usps.com, create an app, and copy the client id and secret for the
  Tracking v3 API into `USPS_CLIENT_ID` / `USPS_CLIENT_SECRET`. The default quota is 60 calls per
  hour; the poller rate-limits itself under it.

### Configuration

| Key | Default | Meaning |
| --- | --- | --- |
| `PACKAGES_REFRESH_CRON` | `23 */2 * * *` | 5-field cron (in `TZ`) for the scan and carrier poll |
| `PACKAGES_SCAN_DAYS` | `60` | How many days of mail each scan looks back (1-365) |
| `PACKAGES_STALE_DAYS` | `30` | Days without an update before a package is marked stale (1-365) |
| `UPS_CLIENT_ID` / `UPS_CLIENT_SECRET` | unset | UPS Tracking API credentials; UPS polling is off without both |
| `USPS_CLIENT_ID` / `USPS_CLIENT_SECRET` | unset | USPS Tracking v3 credentials; USPS polling is off without both |

Malformed values fall back to the defaults with a warning.

### API routes

All under `/api`: `GET /packages`, `GET /packages/summary`, `GET /packages/carriers`,
`POST /packages/scan`, `POST /packages/refresh`, `POST /packages`, `GET|PATCH|DELETE /packages/{id}`.

### Home Assistant

`/api/packages/summary` returns `out_for_delivery_today`, `arriving_today`, `delivered_today`,
`in_transit`, `exceptions` and `generated_at`, bucketed by the local calendar day:

```yaml
sensor:
  - platform: rest
    name: Packages
    resource: http://signalslate.local:8000/api/packages/summary
    value_template: "{{ value_json.in_transit }}"
    json_attributes:
      - out_for_delivery_today
      - arriving_today
      - delivered_today
      - in_transit
      - exceptions
      - generated_at
    scan_interval: 600
```

### Privacy

Email bodies are processed in memory only and are never stored or logged. Stored fields are carrier,
tracking number, order id, merchant, status and events, plus per email only the subject, sender and
received time. Redirect links are decoded locally and never followed.

### Limits

- Walmart last-mile `555...` numbers and store or InHome deliveries have no public carrier API: status
  comes from email only, and the link goes to the Walmart order page.
- Amazon `TBA` numbers have no public API, so status is email only.
- eBay-managed shipping depends on what the email says.
- Freight (SEFL PRO numbers) is link-only.
