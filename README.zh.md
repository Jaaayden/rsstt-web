<p align="center">
  <img src="src/management/static/mark.svg" width="88" height="88" alt="RSStT Web">
</p>

<h1 align="center">RSStT Web</h1>

<p align="center">订阅、会话与推送，一处管理。</p>

<p align="center">
  <a href="README.md">English</a> · 简体中文 · <a href="https://jaaayden.github.io/rsstt-web/">文档</a> · <a href="https://jaaayden.github.io/rsstt-web/deploy.md">交给 AI 部署</a> · <a href="LICENSE">AGPLv3+</a>
</p>

![RSStT Web 概览页，使用演示数据](docs/resources/console-overview.zh.png)

RSStT Web 是带网页管理台的自托管 Telegram RSS 机器人。它基于 [RSS-to-Telegram-Bot](https://github.com/Rongronggg9/RSS-to-Telegram-Bot)，保留上游的全部 Telegram 命令、RSS 抓取、排版与推送流程——机器人里能做的事照常可用，网页是额外的管理入口。

管理台与机器人运行在同一个 Python 进程中，前端是无需构建的静态文件（Preact + htm，约 13 KB），不需要 Node.js 服务，适合低配服务器。

> 本仓库是 Web 二开版本。上游公共机器人、`rongronggg9/rss-to-telegram` 镜像和上游 PyPI 包都不含这个管理台，请用下方 Compose 配置从本仓库构建。

## 可以做什么

| 页面     | 功能                                                                                                                                         |
| -------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| 概览     | 正在服务的私聊／群组／频道数量、启用与暂停的订阅、累计推送和新文章、按小时／天的推送趋势、连续抓取失败最多的订阅源。                         |
| 会话     | 搜索和筛选使用机器人的会话；设置角色（管理员／用户／访客／已封禁）、封禁陌生人、让机器人退出群组或频道；修改推送默认值；查看操作记录。       |
| 订阅     | 按会话、状态筛选，批量暂停／恢复／取消，添加订阅，导入导出 OPML。每个订阅的详情里可以改格式、增减接收会话、看最近文章和推送结果、立即抓取。 |
| 运行日志 | 每次抓取失败、推送异常、通知发送和系统事件，直接写明原因（如“HTTP 403：网站拒绝访问”“连接超时”）。                                            |
| 设置     | 全局订阅规则、通知（可直接用本机器人私聊通知你，也支持 Telegram／Bark／ntfy／Webhook）、运行配置、备份与恢复、API 令牌、账户安全。           |

**推送保护**默认关闭。在「设置 → 通知」开启通知、配置并启用 Bark 后，再打开推送保护。在「订阅 → 推送保护」中可为单个源选择继承、关闭或自定义，对该源的所有接收会话生效。

- 定时检查与手动抓取更新按源统计去重后的新增文章。默认仅统计发布超过 72 小时的旧文。单次超过 20 篇，或最近 60 分钟内累计超过 30 篇时，拦截当批全部旧文。新文与发布时间不明的文章始终放行，已发送的文章不会撤回。
- 触发后进入 6 小时保护期，期间继续抓取并拦截该源的旧文，不延长倒计时。以上五项均可调整。保护结束后重新计数。首次拦截立即向 Bark 告警，接下来 15 分钟内如有更多拦截，再汇总通知一次（包含首批）。
- 「设置 → 保护记录」可提前解除保护、按原接收会话勾选补发或忽略本批剩余文章。补发前重新检查权限，未确认送达的文章不自动重发。文章快照在本机管理数据库保留 7 天，过期后每小时清理。逻辑备份包含单源规则，不包含保护期、窗口计数及补发记录。全局策略随通知配置备份。

<p align="center">
  <img src="docs/resources/console-chats.zh.png" width="49%" alt="会话管理">
  <img src="docs/resources/console-subscription.zh.png" width="49%" alt="订阅的接收会话（深色）">
</p>

一个 RSS 源被多个会话订阅时只抓取一次，再分别推送；在订阅详情的“接收会话”里增减会话，就不用在机器人里先 `/unsub` 再 `/sub`。统计、运行日志、最近文章和操作记录都从启用管理台后开始积累，旧版未记录的历史无法补回。

## 使用 Docker Compose 快速部署

需要 Docker 及 Compose 插件、从 [BotFather](https://t.me/BotFather) 获取的 Telegram Bot Token，以及用作 `MANAGER` 的个人 Telegram 数字 ID。

```sh
git clone https://github.com/Jaaayden/rsstt-web.git
cd rsstt-web
```

在 `compose.console.yaml` 同级目录创建私有的 `.env`，替换其中的占位值：

```dotenv
TOKEN=replace-with-your-botfather-token
MANAGER=123456789
WEB_PASSWORD=replace-with-a-private-random-password
WEB_ORIGIN=http://127.0.0.1:8730
```

`WEB_PASSWORD` 必须为 16–512 个字符，可以用 `openssl rand -hex 24` 生成随机值。`MANAGER` 是 Telegram 管理者身份，与网页登录账号独立。已有的 `API_ID`、`API_HASH` 也可放在 `.env` 中。

```sh
chmod 600 .env
docker compose -f compose.console.yaml pull
docker compose -f compose.console.yaml up -d
docker compose -f compose.console.yaml logs -f --tail=100 rsstt
```

打开 **http://127.0.0.1:8730**，使用刚设置的初始密码登录。登录表单只需填写密码，生产管理台账号名称为 `admin`。

这份 Compose 配置直接拉取预构建镜像 `ghcr.io/jaaayden/rsstt-web`（机器人与管理台在同一个镜像里，由 GitHub Actions 构建，服务器上不需要编译），开启管理台，并将 `./config` 持久化到容器内的 `/app/config`。管理台在容器内监听 `0.0.0.0`，宿主机端口仅绑定 `127.0.0.1`。

如果部署在远程服务器，可以使用 SSH 隧道访问：

```sh
ssh -L 8730:127.0.0.1:8730 user@server
```

通过 IP、`localhost` 或域名访问都可以直接登录。使用 HTTPS 反向代理时，建议把 `WEB_ORIGIN` 设为浏览器实际访问的源站地址，例如 `https://rss.example.org`，并转发到回环端口。管理台应位于该源站的根路径。其他部署设置放在 `compose.console.yaml` 的环境变量部分；受支持的应用设置也可通过网页保存。

**升级已有机器人：**先备份数据、停止旧进程，再用本仓库构建替换。保留已有 Token、Telegram session 和数据目录。同一个 session／数据库只运行一个机器人进程；在旧机器人旁启动相同实例不是升级。仓库中的 `docker-compose.yml.sample` 保留作上游参考，Web 部署请使用 `compose.console.yaml`。

## 从源码运行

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

## 不接机器人，先体验界面

本地演示使用示例数据和离线 RSS／Telegram 替身，监听回环地址并要求私有密码。独立数据库保存在 `.demo/` 中。

创建虚拟环境并安装依赖后运行：

```sh
export WEB_PASSWORD="$(.venv/bin/python -c 'import getpass; print(getpass.getpass("Initial console password: "))')"
.venv/bin/python -m src.management.demo
```

打开 **http://127.0.0.1:8730**，按 `Ctrl+C` 停止演示。可用 `WEB_PORT` 和 `WEB_DEMO_CONFIG` 指定其他端口及独立工作目录。已有演示库会保留存储的密码，修改环境变量不会重置它。

如果需要使用已有机器人的 SQLite 数据测试，[离线快照流程](docs/web-console.md#用线上真实数据做离线测试)可以创建独立的本地工作副本，不登录 Telegram、不抓取 RSS。快照属于私有数据，应与 Git、截图和公开产物隔离。

## 数据、登录与恢复

- 持久化整个 `config` 目录。这里包含原有 Bot 数据与 Telegram session、新增的 `console.sqlite3` 管理库，以及配置后生成的 `runtime-config.json` 网页覆盖值。上游 Bot 数据表继续沿用原有结构和迁移流程。
- `WEB_PASSWORD` 仅用于首次初始化空的管理台账号（账号名 `admin`）。之后请在 **设置 → 账户与安全** 修改账号和密码，修改环境变量不会覆盖已有密码。重启或改密会撤销网页登录会话；Agent 令牌按各自的有效期和撤销状态控制。
- 标记为“待重启”的运行配置在下次进程启动时应用。保存不会重启机器人，也不表示外部凭据或服务已经验证可用。管理者身份、数据库地址、监听配置和进程选项仍由部署配置管理。
- Bot 主库可使用 SQLite 或 PostgreSQL。网页备份导出及自动恢复支持**文件 SQLite**，自动恢复需要 POSIX 主机。PostgreSQL 使用文档中的独立数据库维护流程。
- 备份默认不包含网页登录凭据或 Agent 令牌，需显式勾选才导出；恢复时默认保留目标实例现有凭据。主机器人 Token、Telegram session、部署环境和网页登录会话始终不进入逻辑备份。

恢复数据前请阅读[备份与恢复说明](docs/pr-06-backups.md)。逻辑备份不能替代对部署目录和 Telegram session 的保护。

## 接入 Agent

在 **设置 → API 访问** 创建有名称的令牌，选择权限预设或自定义权限、允许管理的会话和订阅源、有效期与到期提醒。令牌可以编辑、停用、撤销或轮换，完整密钥仅在创建和轮换时显示一次。已有只读、订阅读写令牌保留原有接口契约。

API 使用 `Authorization: Bearer <token>`。`/api/openapi.json` 提供实际安装的 Agent API 及各项权限要求，`/api/session` 可查询当前令牌的能力、范围和到期时间。账户安全、令牌管理、角色提权及备份恢复均由网页登录管理员操作。

内置 CLI 支持私有令牌文件、环境变量和标准输入。例如，将令牌保存在当前用户拥有且权限为 `0600` 的文件后：

```sh
.venv/bin/python -m src.management.agent_cli \
  --url http://127.0.0.1:8730 \
  --token-file /path/to/private/token-file \
  --permissions
```

使用 `--openapi` 获取当前接口契约。写操作默认只打印脱敏的本地计划，添加 `--apply` 才会执行。删除、替换和移除接收者还需 `--confirm-delete`，推送等高风险操作还需 `--confirm-risk`。权限详情、令牌管理和示例见 [API 与 Agent](website/guide/api.md)。

## 开发与验证

后端和管理台使用 Python 3.12／3.13 验证，浏览器测试使用 Node.js 22。Node.js 仅为开发依赖。

```sh
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
npm ci
npx playwright install --with-deps chromium
npm run test:e2e
```

浏览器测试会创建独立的演示数据库和密码。CI 还覆盖 Bot 兼容、旧数据库迁移、wheel 资源与安装后启动、Docker 隔离、资源限额负载，以及 Python／JavaScript CodeQL。测试矩阵和边界见 [CI 说明](docs/ci.md)。

## 文档入口

- [管理台与离线快照](docs/web-console.md)
- [会话服务控制、成员状态与操作记录](docs/chat-service-control.md)
- [用户角色与运行设置](docs/pr-02-users-settings.md)
- [订阅筛选、接收会话、导出与独立 UA](docs/pr-03-subscriptions.md)
- [使用量与小时统计](docs/pr-04-statistics.md)
- [通知](docs/pr-05-notifications.md)
- [备份与恢复](docs/pr-06-backups.md)
- [上游推送格式](docs/formatting-settings.md) · [Bot 高级设置](docs/advanced-settings.md) · [翻译指南](docs/translation-guide.md)

## 上游与许可

RSStT Web 基于 **Rongrong 和 RSS-to-Telegram-Bot 贡献者**的工作。上游项目于 2020 年从 [BoKKeR/RSS-to-Telegram-Bot](https://github.com/BoKKeR/RSS-to-Telegram-Bot) 分叉，之后逐步形成独立代码库。上游的[公共机器人](https://t.me/RSStT_Bot)及社区与本 fork 分别维护，不是这个管理台的在线演示或支持服务。

本项目继续采用 **[GNU AGPLv3 或更新版本](LICENSE)**。请保留版权和许可声明，遵守许可证中的源码提供要求，并让修改后部署所展示的源码链接指向对应代码。以下保留上游原始声明。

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
