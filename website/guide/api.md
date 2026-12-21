# API 与 Agent

## 创建与管理令牌

在 **设置 → API 访问** 中创建具名令牌，选择权限预设或自定义权限、允许访问的会话与订阅源、有效期和到期提醒。预设包括只读观察者、订阅管理、AI 助手、运维管理和完全管理。也可以从预设出发逐项调整授权。选择写权限时会自动获得相同模块的读权限；删除、补发、重启等操作需要独立权限。

完整密钥仅在创建和轮换时显示一次。令牌可立即停用、撤销，也可编辑权限和范围。轮换时可为旧密钥设置 0 秒、1 小时或 24 小时的宽限期，用于平滑更新客户端。变更权限、范围或停用令牌时，剩余宽限期立即结束。调用记录可按令牌查看，包含请求时间、路由、状态码及 IP 等元数据。

会话和订阅源范围同时生效。指定订阅源后，添加新源、导入 OPML 及直接管理会话的操作会受到限制。修改共享源的规则、执行共享抓取时，必须具备该源所有受影响会话的访问范围。明确授予的全局权限适用于整个实例，整库备份导出另需全部会话和全部订阅源范围。

已有只读、订阅读写令牌继续按原契约与范围工作，新增能力须显式授予。

## 权限发现

API 使用 `Authorization: Bearer <token>`，Telegram 会话 ID 在 JSON 中使用字符串，订阅源 ID 使用整数。

| 方法与路径 | 用途 |
| --- | --- |
| `GET /api/session` | 当前令牌的 `permission`、`capabilities`、`targets`、`feeds`、`expires_at`（Unix 秒）及实例版本。细粒度令牌的 `permission` 为 `custom`，`targets` 或 `feeds` 为 `null` 表示对应范围内的全部对象 |
| `GET /api/openapi.json` | 当前安装的 Agent API 的 OpenAPI 3.1 定义，包括请求与响应 schema、`x-required-capability`，以及可选权限和请求体条件下的额外权限 |

任一有效令牌均可调用上述两项。OpenAPI 列出当前安装的可授权操作，实际授权请对照 `/api/session`。`x-capabilities` 和 `x-global-capabilities` 分别列出细粒度权限及全局权限。`x-required-capability` 为空时仅需认证；若有 `x-alternative-capabilities`，可用其中一项作为路由权限；`x-conditional-capabilities` 会根据请求体追加权限或范围要求。旧令牌获得其原有接口定义。

## 可授权操作

| 权限 | 主要操作及路径 |
| --- | --- |
| `subscriptions:read` | `GET /api/subscriptions`、`/api/subscriptions/{id}`、`/api/subscriptions/opml`、`/api/targets/{id}/opml`、`/api/feeds/{id}/recipients` |
| `subscriptions:write` | `POST /api/subscriptions`、`/api/targets/{id}/opml`、`PATCH /api/subscriptions/{id}`、`POST /api/subscriptions/batch`、`PUT /api/feeds/{id}/recipients`（追加） |
| `targets:read` | `GET /api/targets`、`/api/targets/{id}/activity`（会话操作记录需要会话级访问） |
| `targets:write` | `POST /api/targets`、`/api/targets/{id}/refresh`、`PATCH /api/targets/{id}` |
| `articles:read` | `GET /api/subscriptions/{id}/articles` |
| `logs:read` | `GET /api/diagnostics`、`/api/fetch-runs`、`/api/feeds/{id}/diagnostics`、`/api/feeds/{id}/fetch-runs` |
| `statistics:read` | `GET /api/status`、`/api/dashboard`、`/api/statistics` |
| `fetch:run` | `GET/POST /api/subscriptions/{id}/fetch-now`（`mode: updates`）、`POST /api/subscriptions/fetch-now/batch`、`GET /api/fetch-jobs/{id}`、`/api/fetch-batches/{id}` |
| `delivery:test` | `GET/POST /api/subscriptions/{id}/fetch-now`（`mode: test_latest`）、`GET /api/fetch-jobs/{id}`（测试任务） |
| `guard:read` | `GET /api/guard`、`/api/guard/feeds/{id}`、`/api/guard/runs/{id}` |
| `guard:write` | `PATCH /api/guard/feeds/{id}`、`POST /api/guard/runs/{id}`（`action: ignore`） |
| `guard:replay` | `POST /api/guard/runs/{id}`（`action: replay`） |
| `settings:read` / `settings:write` | `GET` / `PATCH /api/settings`（全局订阅规则） |
| `notifications:read` / `notifications:write` | `GET` / `PATCH /api/notifications`、`GET /api/notifications/history`。修改全局推送保护策略还需 `guard:write` 和全部会话/订阅源范围 |
| `notifications:test` | `POST /api/notifications/test` |
| `runtime:read` / `runtime:write` | `GET` / `PATCH /api/runtime-config`（OpenAPI 中列出的非敏感运行参数） |
| `subscriptions:delete` | `DELETE /api/subscriptions/{id}`、批量删除（另需 `subscriptions:write`） |
| `recipients:replace` | `PUT /api/feeds/{id}/recipients`（`mode: replace`，另需 `subscriptions:write`）。批量移除接收会话还需 `subscriptions:delete` |
| `targets:ban` / `targets:leave` | `PATCH /api/targets/{id}/role`（封禁）、`POST /api/targets/{id}/leave` |
| `system:restart` | `POST /api/system/restart` |
| `backups:read` / `backups:export` | `GET /api/backups`、`POST /api/backups/export`（整库导出，排除选配的敏感组件） |

`POST /api/subscriptions/batch` 每次最多处理 100 条订阅，可暂停、恢复、删除、修改间隔（`action: interval`）或用 `action: settings` 配合 `changes` 更改订阅及接收者。批量移除接收者同时需要删除和替换权限。`mode: replace` 仅替换授权范围中的可编辑关系，保留其他关系。

令牌管理、账户安全、提权、备份恢复和敏感凭据设置均在 Web 管理台由网页登录管理员操作。

## 命令行工具

仓库自带只依赖 Python 标准库的 CLI。将令牌保存在当前用户拥有、权限为 `0600` 的私有文件中，或者通过 `RSSTT_TOKEN` 环境变量、`--token-stdin` 标准输入提供。远程请求需要 HTTPS。

```sh
export RSSTT_URL=https://rss.example.com
python -m src.management.agent_cli --token-file ~/.rsstt-token --permissions
python -m src.management.agent_cli --token-file ~/.rsstt-token --openapi
python -m src.management.agent_cli --token-file ~/.rsstt-token '/api/subscriptions?size=20'
```

写操作默认返回脱敏的本地计划，无需连接服务器。添加 `--apply` 才会执行。删除、替换或移除接收者需再指定 `--confirm-delete`；手动抓取、测试推送、保护记录处理、封禁、退群、重启、备份导出和通知测试需 `--confirm-risk`。请求体仍须符合 OpenAPI 中的字段要求，例如 `confirm: true` 或退出会话时重复会话 ID。

```sh
printf '%s\n' '{"state":0}' > change.json
python -m src.management.agent_cli --token-file ~/.rsstt-token \
  --method PATCH --data change.json /api/subscriptions/1
# 核对本地计划后执行
python -m src.management.agent_cli --token-file ~/.rsstt-token \
  --method PATCH --data change.json --apply /api/subscriptions/1
```

CLI 的错误输出保留 HTTP 状态、错误码和缺失权限，并对自由文本做脱敏。`401 UNAUTHENTICATED` 表示认证无效，可检查令牌状态、有效期或轮换结果。`403 INSUFFICIENT_PERMISSION` 表示缺少 `required_permission`，`403 SCOPE_DENIED` 表示操作超出允许的范围。`404 NOT_FOUND` 也可能表示对象对当前令牌不可见。旧令牌仍使用 `403 FORBIDDEN` 表示权限拒绝。

成功请求返回实际 API 数据，可能包含私有 RSS 地址或备份内容，请妥善保管输出与请求文件。
