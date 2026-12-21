<p align="center">
  <img src="src/management/static/mark.svg" width="88" height="88" alt="RSStT Web">
</p>

<h1 align="center">RSStT Web</h1>

<p align="center">Your feeds. Your destinations. One console.</p>

<p align="center">
  English · <a href="README.zh.md">简体中文</a> · <a href="https://jaaayden.github.io/rsstt-web/en/">Documentation</a> · <a href="https://jaaayden.github.io/rsstt-web/deploy.md">Deploy with AI</a> · <a href="LICENSE">AGPLv3+</a>
</p>

![RSStT Web overview with demonstration data](docs/resources/console-overview.png)

RSStT Web is a self-hosted Telegram RSS bot with a web console. It builds on [RSS-to-Telegram-Bot](https://github.com/Rongronggg9/RSS-to-Telegram-Bot) and keeps every upstream Telegram command, fetcher, formatter and delivery path — everything you can do in the bot still works; the web console is an extra way in.

The console runs in the same Python process as the bot. The front end is build-free static files (Preact + htm, ~13 KB), so no Node.js service is needed and it stays light on small servers.

> This repository is the web fork. The upstream public bot, the `rongronggg9/rss-to-telegram` image and the upstream PyPI package don't include this console; build from this repository with the Compose file below.

## What you can do

| Page          | Features                                                                                                                                                                         |
| ------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Overview      | Private chats, groups and channels being served; active and paused subscriptions; total deliveries and new posts; hourly/daily trend; the feeds failing most.                  |
| Chats         | Search and filter chats; set roles (admin/user/guest/blocked), block strangers, make the bot leave groups or channels; edit delivery defaults; see the activity history.       |
| Subscriptions | Filter by chat or status, pause/resume/unsubscribe in bulk, add feeds, import/export OPML. Each subscription lets you edit formatting, recipients, recent posts and fetch now. |
| Logs          | Every fetch failure, delivery problem, notification and system event, with the cause spelled out (e.g. “HTTP 403 · access denied”, “timed out”).                               |
| Settings      | Global subscription rules, notifications (DM via this bot, or Telegram/Bark/ntfy/Webhook), runtime configuration, backup & restore, API tokens, account security.               |

**Delivery guard** is off by default. Enable notifications and Bark in Settings → Notifications, then enable protection. A feed can inherit, disable or customize protection for all its recipients under Subscriptions → Guard.

- Scheduled and manual update checks count unseen posts older than 72 hours per feed. More than 20 in one fetch or more than 30 in a rolling 60-minute window blocks only old posts in the triggering batch. Recent and undated posts pass through. Earlier deliveries are not recalled.
- A fixed 6-hour hold blocks further old posts without extending the timer. All five limits are configurable. Counting starts over after release. Bark alerts immediately and sends one inclusive digest if more blocks occur within 15 minutes.
- Settings → Guard history lets admins release a hold, replay selected posts to their original chat or ignore the remaining batch for that chat. Permissions are rechecked. Unconfirmed sends are not retried automatically. Local snapshots expire after 7 days with hourly cleanup. Logical backups retain feed overrides but exclude active holds, counters and replay records. Global rules are part of notification configuration.

<p align="center">
  <img src="docs/resources/console-chats.png" width="49%" alt="Chat management">
  <img src="docs/resources/console-subscription.png" width="49%" alt="Subscription recipients (dark)">
</p>

A feed subscribed by several chats is fetched once and delivered to each. Add or remove chats under a subscription's “Recipients” instead of `/unsub` + `/sub` in the bot. Statistics, logs, recent posts and activity history start accumulating once the console is enabled; older history can't be recovered.

## Quick start with Docker Compose

You need Docker with the Compose plugin, a Telegram Bot Token from [BotFather](https://t.me/BotFather), and your numeric Telegram user ID for `MANAGER`.

```sh
git clone https://github.com/Jaaayden/rsstt-web.git
cd rsstt-web
```

Create a private `.env` next to `compose.console.yaml`, replacing the placeholders:

```dotenv
TOKEN=replace-with-your-botfather-token
MANAGER=123456789
WEB_PASSWORD=replace-with-a-private-random-password
WEB_ORIGIN=http://127.0.0.1:8730
```

`WEB_PASSWORD` must contain 16–512 characters. You can generate a random value with `openssl rand -hex 24`. `MANAGER` identifies a Telegram administrator; it is separate from the console login. Existing `API_ID` and `API_HASH` settings can also be supplied through `.env`.

```sh
chmod 600 .env
docker compose -f compose.console.yaml pull
docker compose -f compose.console.yaml up -d
docker compose -f compose.console.yaml logs -f --tail=100 rsstt
```

Open **http://127.0.0.1:8730** and sign in with your initial console password. The login form requires only the password. The production console account is named `admin`.

The supplied Compose file pulls the prebuilt image `ghcr.io/jaaayden/rsstt-web` (bot and console in one image, built by GitHub Actions — nothing is compiled on your server), enables the console, and persists `./config` at `/app/config`. Inside the container the console listens on `0.0.0.0`; the published host port is bound only to `127.0.0.1`.

For a remote server, a local SSH tunnel preserves this setup:

```sh
ssh -L 8730:127.0.0.1:8730 user@server
```

For a host-based HTTPS reverse proxy, set `WEB_ORIGIN` to the exact address used by the browser, such as `https://rss.example.org`, and proxy to the loopback port. Keep the console at the origin root. Use the environment section in `compose.console.yaml` for additional deployment settings; supported application settings can also be saved in the console.

**Upgrading an existing bot:** back up its data and stop the old process before replacing it with this build. Keep the existing Token, Telegram session, and data directory. Run one bot process per session/database; starting another copy next to the existing bot is not an upgrade. The upstream `docker-compose.yml.sample` is retained as an upstream reference, not the Web deployment entry point.

## Run from source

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

## Try the interface without a bot

The local demo uses sample data and offline RSS/Telegram substitutes. It binds to loopback, requires a private login password, and saves its independent databases in `.demo/`.

After creating the virtual environment:

```sh
export WEB_PASSWORD="$(.venv/bin/python -c 'import getpass; print(getpass.getpass("Initial console password: "))')"
.venv/bin/python -m src.management.demo
```

Open **http://127.0.0.1:8730**. Stop the demo with `Ctrl+C`. Use `WEB_PORT` and `WEB_DEMO_CONFIG` to choose a different port and an independent work directory. An existing demo keeps its stored password; entering a new environment value does not reset it.

For testing with an existing bot's SQLite data, the [offline snapshot workflow](docs/web-console.md#用线上真实数据做离线测试) creates an independent local working copy. It does not log in to Telegram or fetch RSS. Treat snapshots as private data and keep them out of Git, screenshots, and public artifacts.

## Data, login, and recovery

- Persist the whole `config` directory. It contains the original Bot data and Telegram session, the additive `console.sqlite3` management database, and saved `runtime-config.json` overrides when configured. The upstream Bot tables retain their existing schema and migration path.
- `WEB_PASSWORD` initializes an empty console account once (username `admin`). Later changes to the username and password belong in **Settings → Account**. Changing the environment variable does not replace the stored password. A restart or password change revokes browser sessions; Agent tokens remain subject to their own expiry and revocation.
- Runtime settings marked **Restart required** are saved for the next process start. Saving does not restart the bot or prove that external credentials and services work. Manager identity, database locations, listener configuration, and process options remain deployment settings.
- The Bot database can use SQLite or PostgreSQL. Web backup/export and automatic restore support **file-based SQLite**; automatic restore requires a POSIX host. PostgreSQL maintenance uses the separate documented database procedure.
- Backup exports exclude login credentials and Agent tokens unless explicitly selected. Restore preserves the destination's existing credentials by default. The main Bot Token, Telegram session, deployment environment, and browser sessions are never included in the logical backup.

Read [backup and restore](docs/pr-06-backups.md) before restoring data. A logical backup is not a substitute for protecting the deployment directory and Telegram session.

## Connect an Agent

In **Settings → API access**, create a named token with a permission preset or custom capabilities, choose its authorized chats and feeds, and set its expiry and optional reminder. Tokens can be edited, disabled, revoked or rotated. The complete secret is shown once at creation and rotation. Existing read/subscription read-write tokens keep their original contract.

The API uses `Authorization: Bearer <token>`. The authenticated OpenAPI document at `/api/openapi.json` advertises installed operations and their permission requirements; `/api/session` reports the current token's capabilities, scopes and expiry. Account security, token administration, privilege elevation and backup restore require a web console administrator's browser session.

The included CLI accepts a private token file, an environment variable, or standard input. For example, with a token stored in a file owned by you with mode `0600`:

```sh
.venv/bin/python -m src.management.agent_cli \
  --url http://127.0.0.1:8730 \
  --token-file /path/to/private/token-file \
  --permissions
```

Use `--openapi` to fetch the installed API contract. Writes print a redacted local plan unless `--apply` is supplied; deletion and recipient replacement/removal also require `--confirm-delete`, and delivery or other high-impact operations require `--confirm-risk`. See [API & agents](website/en/guide/api.md) for permission details, lifecycle management and examples.

## Development and verification

Use Python 3.12/3.13 and Node.js 22 for browser tests. Node.js is only a development dependency.

```sh
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
npm ci
npx playwright install --with-deps chromium
npm run test:e2e
```

Browser tests create their own demo database and password. The CI also checks Bot compatibility, legacy database migrations, installed-wheel resources and startup, Docker isolation, bounded-resource workloads, and Python/JavaScript CodeQL. See [CI coverage](docs/ci.md) for the matrix and its limits.

## Documentation

- [Web console and offline snapshots](docs/web-console.md)
- [Chat service control, membership status, and history](docs/chat-service-control.md)
- [User roles and runtime settings](docs/pr-02-users-settings.md)
- [Subscription filters, recipients, export, and per-feed UA](docs/pr-03-subscriptions.md)
- [Usage and hourly statistics](docs/pr-04-statistics.md)
- [Notifications](docs/pr-05-notifications.md)
- [Backup and restore](docs/pr-06-backups.md)
- [Upstream message formatting](docs/formatting-settings.md) · [Advanced Bot settings](docs/advanced-settings.md) · [Translation guide](docs/translation-guide.md)

## Upstream and license

RSStT Web builds on the work of **Rongrong and the RSS-to-Telegram-Bot contributors**. The upstream project originated as a fork of [BoKKeR/RSS-to-Telegram-Bot](https://github.com/BoKKeR/RSS-to-Telegram-Bot) in 2020 and subsequently developed a separate codebase. Upstream's [public bot](https://t.me/RSStT_Bot) and community are separate from this fork; they are not a hosted demo or support service for this console.

This project remains licensed under **[GNU AGPLv3 or later](LICENSE)**. Preserve the copyright and license notices, follow the license's source-availability requirements, and make a modified deployment's source link point to the corresponding code. The original notice is retained below.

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
