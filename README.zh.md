<p align="center">
  <img src="src/management/static/mark.svg" width="96" height="96" alt="RSStT Web 图标">
</p>

<h1 align="center">RSStT Web</h1>

<p align="center">
  自带网页管理台的自托管 Telegram RSS 机器人——订阅、会话与推送，一处管理。
</p>

<p align="center">
  <a href="https://github.com/Jaaayden/rsstt-web/releases"><img src="https://img.shields.io/github/v/release/Jaaayden/rsstt-web?label=release&color=f26a1b" alt="最新发布"></a>
  <a href="https://github.com/Jaaayden/rsstt-web/actions/workflows/console-test.yml"><img src="https://github.com/Jaaayden/rsstt-web/actions/workflows/console-test.yml/badge.svg" alt="Web 管理台测试"></a>
  <a href="https://github.com/Jaaayden/rsstt-web/actions/workflows/publish-ghcr.yml"><img src="https://github.com/Jaaayden/rsstt-web/actions/workflows/publish-ghcr.yml/badge.svg" alt="GHCR 镜像构建"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0--or--later-blue" alt="许可证：AGPL-3.0-or-later"></a>
  <a href="https://jaaayden.github.io/rsstt-web/"><img src="https://img.shields.io/badge/docs-GitHub%20Pages-0a7ea4" alt="在线文档"></a>
</p>

<p align="center">
  <a href="./README.md">English</a> | <strong>简体中文</strong>
</p>

<p align="center">
  <a href="#可以做什么">核心特性</a> ·
  <a href="#界面预览">界面预览</a> ·
  <a href="#交给-ai-agent-部署">交给 AI 部署</a> ·
  <a href="#使用-docker-compose-快速部署">快速部署</a> ·
  <a href="#数据隐私与恢复">数据与安全</a> ·
  <a href="#文档入口">文档</a> ·
  <a href="#参与贡献">参与贡献</a> ·
  <a href="#许可证">许可证</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/resources/console-overview-dark.zh.png">
    <img src="docs/resources/console-overview.zh.png" alt="RSStT Web 中文概览页，展示服务中的会话、订阅数量、累计推送、推送趋势与抓取异常（演示数据）">
  </picture>
  <br>
  <em>RSStT Web 概览页，使用合成演示数据（自动跟随 GitHub 浅色／深色主题）。</em>
</p>

RSStT Web 是带网页管理台的自托管 Telegram RSS 机器人。它基于 [RSS-to-Telegram-Bot](https://github.com/Rongronggg9/RSS-to-Telegram-Bot)，保留上游的全部 Telegram 命令、RSS 抓取、排版与推送流程——机器人里能做的事照常可用，网页是额外的管理入口。

管理台与机器人运行在同一个 Python 进程中，前端是无需构建的静态文件（**Preact 10 + htm 3.1.1**：核心约 13 KB / gzip 5.4 KB；全部 18 个静态资源合计约 483 KiB / gzip 137 KiB），生产环境不需要 Node.js 服务，适合低配服务器。

> [!IMPORTANT]
> 本仓库是 Web 二开版本。上游公共机器人、`rongronggg9/rss-to-telegram` 镜像和上游 PyPI 包都不含这个管理台。请使用预构建镜像 `ghcr.io/jaaayden/rsstt-web` 与下方的 [`compose.console.yaml`](compose.console.yaml) 部署。

## 可以做什么

| 页面     | 功能                                                                                                                                             |
| -------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| 概览     | 正在服务的私聊／群组／频道数量、启用与暂停的订阅、累计推送和新文章、按小时／天的推送趋势、连续抓取失败最多的订阅源。                             |
| 会话     | 搜索和筛选使用机器人的会话；设置角色（管理员／用户／访客／已封禁）、封禁陌生人、让机器人退出群组或频道；修改推送默认值；查看操作记录。           |
| 订阅     | 按会话、状态筛选，批量暂停／恢复／取消，添加订阅，导入导出 OPML。详情里可改格式、增减接收会话、看最近文章、立即抓取与配置单源推送保护。         |
| 运行日志 | 每次抓取失败、推送异常、通知发送和系统事件，直接写明原因（如“HTTP 403：网站拒绝访问”“连接超时”）。                                                |
| 设置     | 全局订阅规则、通知（可直接用本机器人私聊通知你，也支持 Telegram／Bark／ntfy／Webhook）、运行配置、备份与恢复、API 令牌、账户安全。               |

- **同源共享抓取**：一个 RSS 源被多个会话订阅时只抓取一次，再分别推送；在订阅详情的“接收会话”里增减会话，就不用在机器人里先 `/unsub` 再 `/sub`。
- **统计不回溯旧历史**：统计、运行日志、最近文章和操作记录都从启用管理台后开始积累，旧版未记录的历史无法补回。
- **推送保护（可选，默认关闭）**：在「设置 → 通知」开启并配置 Bark 后可启用，避免旧文突发涌入导致刷屏。

<details>
<summary><strong>推送保护规则与保护期说明</strong></summary>

- 在「设置 → 通知」开启通知、配置并启用 Bark 后，再打开推送保护。在「订阅 → 推送保护」中可为单个源选择继承、关闭或自定义，对该源的所有接收会话生效。
- 定时检查与手动抓取更新按源统计去重后的新增文章。默认仅统计发布超过 **72 小时**的旧文。单次超过 **20 篇**，或最近 **60 分钟**内累计超过 **30 篇**时，拦截当批全部旧文。新文与发布时间不明的文章始终放行，已发送的文章不会撤回。
- 触发后进入 **6 小时**保护期，期间继续抓取并拦截该源的旧文，不延长倒计时。以上五项均可调整。保护结束后重新计数。首次拦截立即向 Bark 告警，接下来 **15 分钟**内如有更多拦截，再汇总通知一次（包含首批）。
- 「设置 → 保护记录」可提前解除保护、按原接收会话勾选补发或忽略本批剩余文章。补发前重新检查权限，未确认送达的文章不自动重发。文章快照在本机管理数据库保留 **7 天**，过期后每小时清理。逻辑备份包含单源规则，不包含保护期、窗口计数及补发记录。全局策略随通知配置备份。

</details>

## 界面预览

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/resources/console-chats.zh.png" width="100%" alt="会话管理抽屉，展示角色设置、状态同步与让机器人退出操作">
      <br>
      <em>会话管理与服务控制（浅色）</em>
    </td>
    <td width="50%" align="center">
      <img src="docs/resources/console-subscription.zh.png" width="100%" alt="订阅接收会话管理面板，深色模式展示同源多会话共享抓取">
      <br>
      <em>同源订阅的接收会话（深色）</em>
    </td>
  </tr>
</table>

## 交给 AI Agent 部署

新装或从原版 RSStT 无重复迁移时，最省心的方式是把部署剧本 [`deploy.md`](https://jaaayden.github.io/rsstt-web/deploy.md)（仓库源路径：[`website/public/deploy.md`](website/public/deploy.md)）直接交给你的 AI 编程助手（Antigravity、Codex、Cursor 等）。

复制以下提示词发给 AI：

```text
请阅读 https://jaaayden.github.io/rsstt-web/deploy.md 并按步骤在我的服务器上部署（或迁移）RSStT Web。每一步 Check 失败立即停下说明，绝不要打印任何密钥；完成后汇报管理台访问地址、登录用户名、服务器上查看 WEB_PASSWORD 的命令、备份路径和回滚命令。
```

该文档涵盖环境检查（`x86_64`、Docker Engine 24+、Compose v2）、全新安装、从上游原版无重复推送迁移、状态验证、可选 Caddy／nginx HTTPS 反代、回滚与后续升级。

## 使用 Docker Compose 快速部署

需要 Docker 及 Compose 插件、从 [BotFather](https://t.me/BotFather) 获取的 Telegram Bot Token，以及用作 `MANAGER` 的个人 Telegram 数字 ID。

1. 克隆仓库：

   ```sh
   git clone https://github.com/Jaaayden/rsstt-web.git
   cd rsstt-web
   ```

2. 在 `compose.console.yaml` 同级目录创建私有的 `.env`，替换占位值（`WEB_PASSWORD` 必须为 16–512 个字符，可用 `openssl rand -hex 24` 生成）：

   ```dotenv
   TOKEN=replace-with-your-botfather-token
   MANAGER=123456789
   WEB_PASSWORD=replace-with-a-private-random-password
   WEB_ORIGIN=http://127.0.0.1:8730
   ```

   `MANAGER` 是 Telegram 管理者身份，与网页登录账号独立。已有的 `API_ID`、`API_HASH`、`TELEGRAPH_TOKEN`、`MULTIUSER` 和代理变量也可放在 `.env` 中。

3. 收紧权限、拉取预构建镜像并启动：

   ```sh
   chmod 600 .env
   docker compose -f compose.console.yaml pull
   docker compose -f compose.console.yaml up -d
   docker compose -f compose.console.yaml logs -f --tail=100 rsstt
   ```

4. 打开 **http://127.0.0.1:8730**，使用初始用户名 **`admin`** 与刚才设置的 `WEB_PASSWORD` 登录。登录后可在 **设置 → 账户与安全** 中修改账号和密码。

这份 Compose 配置直接拉取预构建镜像 `ghcr.io/jaaayden/rsstt-web`（`linux/amd64`，机器人与管理台合在一个镜像里，由 GitHub Actions 构建，服务器上无需编译），开启管理台，并将 `./config` 持久化到容器内的 `/app/config`。容器内监听 `0.0.0.0:8730`，宿主机端口仅绑定 `127.0.0.1`。

- **无域名远程访问**：保持回环监听，通过 SSH 隧道打开：

  ```sh
  ssh -N -L 8730:127.0.0.1:8730 user@server
  ```

- **HTTPS 反向代理**：把 `WEB_ORIGIN` 设为浏览器实际访问的源站地址（如 `https://rss.example.org`），反代到 `127.0.0.1:8730`，并保持管理台位于源站根路径。
- **升级已有机器人**：先备份数据、停止旧进程，再用本镜像替换。保留已有 Token、Telegram session 和数据目录；同一个 session／数据库只运行一个机器人进程。仓库中的 `docker-compose.yml.sample` 仅保留作上游参考。

<details>
<summary><strong>从源码运行</strong></summary>

管理台建议使用 Python 3.12 或 3.13，Dockerfile 使用 Python 3.13。

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

准备好上面的 `.env` 和实际需要的上游网络设置后，通过原有入口启动并开启管理台：

```sh
WEB_ENABLED=1 WEB_HOST=127.0.0.1 WEB_PORT=8730 \
  .venv/bin/python telegramRSSbot.py -c ./config
```

`WEB_ENABLED` 默认关闭。源码运行、认证、反向代理与快照预览详见[管理台文档](docs/web-console.md)；Bot 依赖和 Telegram 配置可参考[上游部署指南](docs/deployment-guide.md)。

</details>

<details>
<summary><strong>不接机器人，先体验界面（Demo）</strong></summary>

本地演示使用合成示例数据和离线 RSS／Telegram 替身，监听回环地址并要求私有密码，独立数据库保存在 `.demo/` 中。

```sh
export WEB_PASSWORD="$(.venv/bin/python -c 'import getpass; print(getpass.getpass("Initial console password: "))')"
.venv/bin/python -m src.management.demo
```

打开 **http://127.0.0.1:8730**，使用用户名 **`preview-admin`** 与刚输入的密码登录。按 `Ctrl+C` 停止演示。可用 `WEB_PORT` 和 `WEB_DEMO_CONFIG` 指定其他端口及独立工作目录。已有演示库会保留存储的密码，修改环境变量不会重置它。

如果需要使用已有机器人的 SQLite 数据测试，[离线快照流程](docs/web-console.md#用线上真实数据做离线测试)可以创建独立的本地工作副本，不登录 Telegram、不抓取 RSS。快照属于私有数据，应与 Git、截图和公开产物隔离。

</details>

## 数据、隐私与恢复

| 维度           | 说明                                                                                                                                                                                                |
| -------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **数据落盘**   | 持久化整个 `./config` 目录（容器内 `/app/config`），含原 Bot 主库（SQLite 或 PostgreSQL）、Telegram session、新增的 `console.sqlite3` 以及配置后生成的 `runtime-config.json`。                        |
| **凭据与认证** | `.env` 建议设为 `0600`。`WEB_PASSWORD` 仅首次初始化空的 `admin` 账号；改名／改密请在 **设置 → 账户与安全** 操作（重启或改密会撤销网页会话）。Cookie 为 `HttpOnly`、`SameSite=Strict`、8 小时有效期（HTTPS 下自动标记 `Secure`）；不开放 CORS，仅信任本机／内网代理传来的 `X-Real-IP`。 |
| **日志与备份** | 诊断日志不保存聊天正文、响应体、Cookie、令牌或 URL 路径／查询参数。逻辑备份（SQLite，上限 32 MiB；自动恢复需 POSIX）默认不含登录凭据、Agent 令牌与通知密钥，且永远不包含 Bot Token 与 Telegram session。 |
| **联网与遥测** | 无内置统计或遥测上报。外连仅限配置的 RSS 源、Telegram API、自行启用的通知渠道，以及部署时手动配置的代理。                                                                                            |

- 标记为“待重启”的运行配置保存在 `runtime-config.json`，下次进程启动时生效。管理者身份、数据库地址、监听配置和进程选项仍由部署环境变量控制。
- 网页备份导出及自动恢复支持**文件 SQLite**；PostgreSQL 使用文档中的独立数据库维护流程。恢复前请阅读[备份与恢复说明](docs/pr-06-backups.md)——逻辑备份不能替代对 `./config` 和 Telegram session 的保护。

## 接入 Agent

在 **设置 → API 访问** 创建有名称的令牌，选择权限预设或自定义权限、允许管理的会话和订阅源、有效期与到期提醒。令牌可以编辑、停用、撤销或轮换，完整密钥仅在创建和轮换时显示一次。已有只读、订阅读写令牌保留原有接口契约。

API 使用 `Authorization: Bearer <token>`。`/api/openapi.json` 提供实际安装的 Agent API 及各项权限要求，`/api/session` 可查询当前令牌的能力、范围和到期时间。账户安全、令牌管理、角色提权及备份恢复均需管理员网页登录会话。

```sh
.venv/bin/python -m src.management.agent_cli \
  --url http://127.0.0.1:8730 \
  --token-file /path/to/private/token-file \
  --permissions
```

令牌文件应属当前用户并设为 `0600`（也支持环境变量或标准输入）。使用 `--openapi` 获取当前接口契约。写操作默认只打印脱敏的本地计划，添加 `--apply` 才会执行；删除、替换和移除接收者还需 `--confirm-delete`，推送等高风险操作还需 `--confirm-risk`。详见 [API 与 Agent](website/guide/api.md) 和[认证与接入设计](docs/pr-01-auth-agent.md)。

## 文档入口

- **在线站点**：[jaaayden.github.io/rsstt-web](https://jaaayden.github.io/rsstt-web/) · [RSStT Web 更新日志](website/changelog.md) · [AI 部署剧本](website/public/deploy.md)
- **管理台与运维**：[管理台与离线快照](docs/web-console.md) · [会话服务控制与操作记录](docs/chat-service-control.md) · [用户角色与运行设置](docs/pr-02-users-settings.md)
- **特性与维护**：[订阅与独立 UA](docs/pr-03-subscriptions.md) · [使用量统计](docs/pr-04-statistics.md) · [通知](docs/pr-05-notifications.md) · [备份与恢复](docs/pr-06-backups.md) · [CI 说明](docs/ci.md)
- **上游参考**：[推送格式](docs/formatting-settings.md) · [Bot 高级设置](docs/advanced-settings.md) · [翻译指南](docs/translation-guide.md) · [常见问题](docs/FAQ.zh.md)

<details>
<summary><strong>开发与验证</strong></summary>

后端和管理台使用 Python 3.12／3.13 验证，浏览器测试使用 Node.js 22。Node.js 仅为开发依赖。

```sh
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
npm ci
npx playwright install --with-deps chromium
npm run test:e2e
```

浏览器测试会创建独立的演示数据库和密码。CI 还覆盖 Bot 兼容（Python 3.9–3.13）、旧数据库迁移（SQLite 与 PostgreSQL 16）、wheel 资源与安装后启动、Docker 隔离、资源限额负载，以及 Python／JavaScript CodeQL。测试矩阵和边界见 [CI 说明](docs/ci.md)。

</details>

## 参与贡献

欢迎提交 Issue 反馈 Bug 或提出建议；也欢迎 PR，涉及较大改动时建议先开 Issue 讨论方案与边界。

提交 PR 前，建议运行以下本地检查：

```sh
.venv/bin/python -m pytest -q
npm run test:e2e
```

> [!WARNING]
> **安全问题私密披露**：请勿在公开 Issue 中贴出安全漏洞细节、Bot Token、Telegram session、管理台密码、Cookie 或私有订阅地址。如发现安全风险，请私下联系维护者沟通（例如通过仓库启用的 GitHub Private Vulnerability Reporting，若已开启）。

## 上游、致谢与许可

RSStT Web 基于 **Rongrong 和 RSS-to-Telegram-Bot 贡献者**的工作。上游项目于 2020 年从 [BoKKeR/RSS-to-Telegram-Bot](https://github.com/BoKKeR/RSS-to-Telegram-Bot) 分叉，之后逐步形成独立代码库。上游的[公共机器人](https://t.me/RSStT_Bot)及社区与本 fork 分别维护，不是这个管理台的在线演示或支持服务。

前端免构建管理台内嵌了 **[Preact 10 与 htm 3.1.1](https://github.com/developit/htm)**（MIT License，© Jason Miller and Preact contributors）。[`requirements.txt`](requirements.txt) 中的核心 Python 运行依赖包括 Telethon、aiohttp、Tortoise ORM、Aerich、feedparser、BeautifulSoup4、lxml、APScheduler、Pillow 与 matplotlib 等。

### 许可证

本项目继续采用 **[GNU AGPLv3 或更新版本](LICENSE)**。白话来说，你可以自由使用、修改和二次分发（含商用），前提是保留版权与许可声明，并在分发修改版或基于修改版对外提供网络服务时提供对应源码、确保部署处源码链接指向匹配的代码。以下原样保留上游原始声明。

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
