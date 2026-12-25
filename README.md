<p align="center">
  <img src="src/management/static/mark.svg" width="96" height="96" alt="RSStT Web logo">
</p>

<h1 align="center">RSStT Web</h1>

<p align="center">
  Self-hosted Telegram RSS bot with a built-in web console — your feeds, destinations, and deliveries in one place.
</p>

<p align="center">
  <a href="https://github.com/Jaaayden/rsstt-web/releases"><img src="https://img.shields.io/github/v/release/Jaaayden/rsstt-web?label=release&color=f26a1b" alt="Latest release"></a>
  <a href="https://github.com/Jaaayden/rsstt-web/actions/workflows/console-test.yml"><img src="https://github.com/Jaaayden/rsstt-web/actions/workflows/console-test.yml/badge.svg" alt="Web console tests"></a>
  <a href="https://github.com/Jaaayden/rsstt-web/actions/workflows/publish-ghcr.yml"><img src="https://github.com/Jaaayden/rsstt-web/actions/workflows/publish-ghcr.yml/badge.svg" alt="Publish GHCR image"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0--or--later-blue" alt="License: AGPL-3.0-or-later"></a>
  <a href="https://jaaayden.github.io/rsstt-web/en/"><img src="https://img.shields.io/badge/docs-GitHub%20Pages-0a7ea4" alt="Documentation"></a>
</p>

<p align="center">
  <strong>English</strong> | <a href="./README.zh.md">简体中文</a>
</p>

<p align="center">
  <a href="#what-you-can-do">Features</a> ·
  <a href="#screenshots">Screenshots</a> ·
  <a href="#deploy-with-an-ai-agent">Deploy with AI</a> ·
  <a href="#quick-start-with-docker-compose">Quick Start</a> ·
  <a href="#data-privacy-and-recovery">Privacy &amp; Data</a> ·
  <a href="#documentation">Documentation</a> ·
  <a href="#contributing">Contributing</a> ·
  <a href="#license">License</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/resources/console-overview-dark.png">
    <img src="docs/resources/console-overview.png" alt="RSStT Web overview console showing chats served, subscriptions, total deliveries, delivery trend, and fetch problems with demo data">
  </picture>
  <br>
  <em>RSStT Web overview console with synthetic demo data (follows your light/dark theme automatically).</em>
</p>

RSStT Web is a self-hosted Telegram RSS bot with a built-in web console. It builds on [RSS-to-Telegram-Bot](https://github.com/Rongronggg9/RSS-to-Telegram-Bot) and keeps every upstream Telegram command, fetcher, formatter, and delivery path — everything you can do in the bot still works; the web console is an extra way in.

The console runs in the same Python process as the bot. Its front end is build-free static files (**Preact 10 + htm 3.1.1**: ~13 KB raw / 5.4 KB gzip; all 18 console assets combined: ~483 KiB raw / ~137 KiB gzip), so no Node.js service is needed in production and memory usage stays low on small servers.

> [!IMPORTANT]
> This repository is the web fork. The upstream public bot, the `rongronggg9/rss-to-telegram` image, and the upstream PyPI package do not include this console. Deploy using `ghcr.io/jaaayden/rsstt-web` and [`compose.console.yaml`](compose.console.yaml) below.

## What you can do

| Page          | Features                                                                                                                                                                         |
| ------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Overview      | Private chats, groups, and channels being served; active and paused subscriptions; total deliveries and new posts; hourly/daily trend; the feeds failing most.                   |
| Chats         | Search and filter chats; set roles (`admin`/`user`/`guest`/`blocked`), block strangers, make the bot leave groups or channels; edit delivery defaults; view activity history.    |
| Subscriptions | Filter by chat or status, pause/resume/unsubscribe in bulk, add feeds, import/export OPML. Edit formatting, recipients, recent posts, fetch now, and guard rules per feed.       |
| Logs          | Every fetch failure, delivery problem, notification, and system event with the cause spelled out (e.g. “HTTP 403 · access denied”, “timed out”).                                 |
| Settings      | Global subscription rules, notifications (DM via this bot, or Telegram/Bark/ntfy/Webhook), runtime configuration, backup & restore, API tokens, and account security.            |

- **Shared fetching:** a feed subscribed by several chats is fetched once and delivered to each. Add or remove chats under a subscription's **Recipients** instead of `/unsub` + `/sub` in the bot.
- **No retroactive history:** statistics, logs, recent posts, and activity history start accumulating once the console is enabled; older history cannot be recovered.
- **Delivery guard (optional, off by default):** prevents sudden backlogs of old posts from flooding your chats after enabling Bark notifications in **Settings → Notifications**.

<details>
<summary><strong>Delivery guard rules and hold behavior</strong></summary>

- Enable notifications and Bark in **Settings → Notifications**, then enable protection. A feed can inherit, disable, or customize protection for all its recipients under **Subscriptions → Guard**.
- Scheduled and manual update checks count unseen posts older than **72 hours** per feed. More than **20** in one fetch or more than **30** in a rolling **60-minute** window blocks only old posts in the triggering batch. Recent and undated posts pass through. Earlier deliveries are not recalled.
- A fixed **6-hour** hold blocks further old posts without extending the timer. All five limits are configurable. Counting starts over after release. Bark alerts immediately and sends one inclusive digest if more blocks occur within **15 minutes**.
- **Settings → Guard history** lets admins release a hold, replay selected posts to their original chat, or ignore the remaining batch for that chat. Permissions are rechecked; unconfirmed sends are not retried automatically. Local snapshots expire after **7 days** with hourly cleanup. Logical backups retain feed overrides but exclude active holds, counters, and replay records. Global rules are part of notification configuration.

</details>

## Screenshots

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/resources/console-chats.png" width="100%" alt="Chat management drawer showing access roles, sync status, and bot leave action">
      <br>
      <em>Chat management &amp; service control (light)</em>
    </td>
    <td width="50%" align="center">
      <img src="docs/resources/console-subscription.png" width="100%" alt="Subscription recipients panel in dark mode showing shared feed delivery targets">
      <br>
      <em>Shared subscription recipients (dark)</em>
    </td>
  </tr>
</table>

## Deploy with an AI Agent

The fastest way to install or migrate an existing RSStT bot (without duplicate posts) is to hand the step-by-step playbook [`deploy.md`](https://jaaayden.github.io/rsstt-web/deploy.md) (source: [`website/public/deploy.md`](website/public/deploy.md)) to your AI coding agent (Antigravity, Codex, Cursor, etc.).

Copy this prompt to your agent:

```text
Please read https://jaaayden.github.io/rsstt-web/deploy.md and follow it step by step to deploy (or migrate) RSStT Web on my server. Stop at every Check if anything fails, never print secrets, and report the console URL, sign-in username, how to read WEB_PASSWORD on the server, backup location, and rollback command when finished.
```

The playbook covers preconditions (`x86_64`, Docker Engine 24+, Compose v2), fresh install, zero-duplicate migration from upstream `RSS-to-Telegram-Bot`, verification, optional HTTPS via Caddy/nginx, rollback, and upgrades.

## Quick start with Docker Compose

You need Docker with the Compose plugin, a Telegram Bot Token from [BotFather](https://t.me/BotFather), and your numeric Telegram user ID for `MANAGER`.

1. Clone the repository:

   ```sh
   git clone https://github.com/Jaaayden/rsstt-web.git
   cd rsstt-web
   ```

2. Create a private `.env` next to `compose.console.yaml`, replacing the placeholders (`WEB_PASSWORD` must be 16–512 characters, e.g. from `openssl rand -hex 24`):

   ```dotenv
   TOKEN=replace-with-your-botfather-token
   MANAGER=123456789
   WEB_PASSWORD=replace-with-a-private-random-password
   WEB_ORIGIN=http://127.0.0.1:8730
   ```

   `MANAGER` identifies a Telegram administrator; it is separate from the console login. Existing `API_ID`, `API_HASH`, `TELEGRAPH_TOKEN`, `MULTIUSER`, and proxy variables can also be supplied through `.env`.

3. Restrict `.env` permissions, pull the prebuilt image, and start:

   ```sh
   chmod 600 .env
   docker compose -f compose.console.yaml pull
   docker compose -f compose.console.yaml up -d
   docker compose -f compose.console.yaml logs -f --tail=100 rsstt
   ```

4. Open **http://127.0.0.1:8730** and sign in with username **`admin`** and your initial `WEB_PASSWORD`. Change both later under **Settings → Account**.

The supplied Compose file pulls the prebuilt image `ghcr.io/jaaayden/rsstt-web` (`linux/amd64`, bot and console in one image built by GitHub Actions), enables the console, and persists `./config` at `/app/config`. Inside the container the console listens on `0.0.0.0:8730`; the published host port is bound only to `127.0.0.1`.

- **Remote access without a domain:** keep the loopback binding and open an SSH tunnel:

  ```sh
  ssh -N -L 8730:127.0.0.1:8730 user@server
  ```

- **HTTPS reverse proxy:** set `WEB_ORIGIN` to the exact origin used by the browser (e.g. `https://rss.example.org`), proxy to `127.0.0.1:8730`, and keep the console at the origin root.
- **Upgrading an existing bot:** back up its data and stop the old process before starting this image. Keep the existing Token, Telegram session, and data directory. Never run two bot processes on the same session/database. The upstream `docker-compose.yml.sample` is retained only as a reference.

<details>
<summary><strong>Run from source</strong></summary>

Use Python 3.12 or 3.13 for the console. The Dockerfile uses Python 3.13.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

With the `.env` above and any required upstream network settings in place, start the original entry point with the console enabled:

```sh
WEB_ENABLED=1 WEB_HOST=127.0.0.1 WEB_PORT=8730 \
  .venv/bin/python telegramRSSbot.py -c ./config
```

`WEB_ENABLED` is off by default. See the [console guide](docs/web-console.md) for source deployment, authentication, reverse proxies, and snapshot previews, and the [upstream deployment guide](docs/deployment-guide.md) for Bot dependencies and Telegram configuration.

</details>

<details>
<summary><strong>Try the interface without a bot (Demo)</strong></summary>

The local demo uses synthetic sample data and offline RSS/Telegram substitutes. It binds to loopback, requires a private login password, and stores its independent databases in `.demo/`.

```sh
export WEB_PASSWORD="$(.venv/bin/python -c 'import getpass; print(getpass.getpass("Initial console password: "))')"
.venv/bin/python -m src.management.demo
```

Open **http://127.0.0.1:8730** and sign in with username **`preview-admin`** and the password you entered. Stop the demo with `Ctrl+C`. Use `WEB_PORT` and `WEB_DEMO_CONFIG` to choose a different port and work directory. An existing demo keeps its stored password; setting a new environment variable does not reset it.

For testing with an existing bot's SQLite data, the [offline snapshot workflow](docs/web-console.md#用线上真实数据做离线测试) creates an independent local working copy without logging in to Telegram or fetching RSS. Treat snapshots as private data and keep them out of Git, screenshots, and public artifacts.

</details>

## Data, privacy, and recovery

| Area              | Details                                                                                                                                                                                                  |
| ----------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Storage paths** | Persist the whole `./config` directory (`/app/config` in Docker): upstream Bot DB (SQLite or PostgreSQL), Telegram session, additive `console.sqlite3`, and `runtime-config.json` overrides.             |
| **Credentials**   | `.env` should use mode `0600`. `WEB_PASSWORD` initializes the empty `admin` account once; later changes belong in **Settings → Account** and revoke browser sessions. Browser cookies use `HttpOnly`, `SameSite=Strict`, `max_age=28800` (8h), and `Secure` over HTTPS. No CORS is enabled; `X-Real-IP` is trusted only from local/private proxy addresses. |
| **Logs & backups**| Diagnostic logs exclude chat content, response bodies, cookies, tokens, and URL paths/queries. Logical exports (SQLite, ≤ 32 MiB; auto-restore requires POSIX) exclude login credentials, Agent tokens, and notification secrets unless explicitly chosen, and never include the Bot Token or Telegram session. |
| **Network**       | No built-in analytics or telemetry. Outbound traffic goes only to configured RSS feeds, Telegram APIs, optional notification channels you enable, and any proxy you explicitly configure.                |

- Runtime settings marked **Restart required** are saved to `runtime-config.json` for the next process start. Manager identity, database locations, listener options, and process settings remain deployment variables.
- Web backup/export and automatic restore support **file-based SQLite**; PostgreSQL maintenance uses its separate documented database procedure. Read [backup and restore](docs/pr-06-backups.md) before restoring data — a logical backup does not replace protecting `./config` and the Telegram session.

## Connect an Agent

In **Settings → API access**, create a named token with a permission preset or custom capabilities, choose its authorized chats and feeds, and set an expiry and optional reminder. Tokens can be edited, disabled, revoked, or rotated; the full secret is displayed once at creation and rotation. Existing read/subscription read-write tokens keep their original contract.

The API uses `Authorization: Bearer <token>`. The authenticated OpenAPI document at `/api/openapi.json` advertises installed operations and permission requirements; `/api/session` reports the current token's capabilities, scopes, and expiry. Account security, token administration, privilege elevation, and backup restore require an administrator browser session.

```sh
.venv/bin/python -m src.management.agent_cli \
  --url http://127.0.0.1:8730 \
  --token-file /path/to/private/token-file \
  --permissions
```

Store the token file with mode `0600` (or pass via environment variable / stdin). Use `--openapi` to fetch the installed contract. Writes print a redacted local plan unless `--apply` is supplied; deletion and recipient replacement/removal also require `--confirm-delete`, and delivery or other high-impact operations require `--confirm-risk`. See [API & agents](website/en/guide/api.md) and [auth & agent design](docs/pr-01-auth-agent.md).

## Documentation

- **Online docs:** [jaaayden.github.io/rsstt-web/en](https://jaaayden.github.io/rsstt-web/en/) · [RSStT Web changelog (zh)](website/changelog.md) · [AI deployment guide](website/public/deploy.md)
- **Console & operations:** [Web console & offline snapshots](docs/web-console.md) · [Chat service control & activity](docs/chat-service-control.md) · [User roles & runtime settings](docs/pr-02-users-settings.md)
- **Features & maintenance:** [Subscriptions & per-feed UA](docs/pr-03-subscriptions.md) · [Statistics](docs/pr-04-statistics.md) · [Notifications](docs/pr-05-notifications.md) · [Backup & restore](docs/pr-06-backups.md) · [CI coverage](docs/ci.md)
- **Upstream guides:** [Formatting](docs/formatting-settings.md) · [Advanced Bot settings](docs/advanced-settings.md) · [Translation guide](docs/translation-guide.md) · [FAQ](docs/FAQ.md)

<details>
<summary><strong>Development and verification</strong></summary>

Use Python 3.12/3.13 and Node.js 22 for browser tests. Node.js is only a development dependency.

```sh
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
npm ci
npx playwright install --with-deps chromium
npm run test:e2e
```

Browser tests create their own demo database and password. CI also checks Bot compatibility (Python 3.9–3.13), legacy database migrations (SQLite & PostgreSQL 16), installed-wheel resources and startup, Docker isolation, bounded-resource workloads, and Python/JavaScript CodeQL. See [CI coverage](docs/ci.md) for the matrix and its limits.

</details>

## Contributing

Issues for bug reports and feature suggestions are welcome. Pull requests are also appreciated — for larger changes, please open an Issue first to discuss scope and approach.

Before opening a PR, run the relevant local checks:

```sh
.venv/bin/python -m pytest -q
npm run test:e2e
```

> [!WARNING]
> **Security disclosures:** please do not post vulnerabilities, Bot tokens, Telegram sessions, console passwords, cookies, or private feed URLs in public Issues. Report security concerns privately to the maintainer (e.g. via GitHub Private Vulnerability Reporting if enabled on the repository).

## Upstream, acknowledgements, and license

RSStT Web builds on the work of **Rongrong and the RSS-to-Telegram-Bot contributors**. The upstream project originated as a fork of [BoKKeR/RSS-to-Telegram-Bot](https://github.com/BoKKeR/RSS-to-Telegram-Bot) in 2020 and subsequently developed a separate codebase. Upstream's [public bot](https://t.me/RSStT_Bot) and community are separate from this fork; they are not a hosted demo or support service for this console.

The build-free console front end bundles **[Preact 10 and htm 3.1.1](https://github.com/developit/htm)** (MIT License, © Jason Miller and Preact contributors). Core Python runtime dependencies listed in [`requirements.txt`](requirements.txt) include Telethon, aiohttp, Tortoise ORM, Aerich, feedparser, BeautifulSoup4, lxml, APScheduler, Pillow, and matplotlib.

### License

RSStT Web is licensed under **[GNU AGPLv3 or later](LICENSE)**. In plain terms, you may use, modify, and redistribute it (including commercially), provided you keep the copyright and license notices, share the corresponding source code when distributing modifications or running a modified network service, and point your deployed source link to the matching code. The original notice is retained verbatim below.

```text
RSS to Telegram Bot
Copyright (C) 2020-2024  Rongrong <i@rong.moe>

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU Affero General Public License as
published by the Free Software Foundation, either version 3 of the
License, or (at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU Affero General Public License for more details.

You should have received a copy of the GNU Affero General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.
```
