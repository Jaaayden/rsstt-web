import {
    html, useState, useEffect, useAsync, Card, Icon, Button, Field, Input, Textarea, Select,
    Segmented, Spinner, Empty, Notice, Badge, Modal, ChatPicker, Pager, confirm,
} from "./ui.js";
import { L, api, qs, dateTime, toast, num } from "./core.js";

const MODULES = [
    ["subscriptions", "订阅管理", "Subscriptions"],
    ["targets", "会话管理", "Chats"],
    ["articles", "文章与推送记录", "Posts and deliveries"],
    ["logs", "运行日志", "Runtime logs"],
    ["statistics", "运行统计", "Statistics"],
    ["guard", "推送保护", "Delivery guard"],
    ["notifications", "通知管理", "Notifications"],
    ["settings", "全局订阅设置", "Global subscription settings"],
    ["runtime", "运行配置", "Runtime configuration"],
    ["backups", "备份信息", "Backup information"],
];
const ACTIONS = [
    ["subscriptions:delete", "删除订阅", "Delete subscriptions"],
    ["recipients:replace", "替换接收会话", "Replace recipients"],
    ["fetch:run", "手动抓取", "Fetch updates manually"],
    ["delivery:test", "发送测试消息", "Send test messages"],
    ["guard:replay", "补发被拦截的文章", "Replay blocked posts"],
    ["targets:ban", "封禁会话", "Block chats"],
    ["targets:leave", "退出会话", "Leave chats"],
    ["notifications:test", "发送测试通知", "Send test notifications"],
    ["system:restart", "重启服务", "Restart service"],
    ["backups:export", "导出备份", "Export backups"],
];
const PRESETS = [
    ["observer", "只读观察者", "Read-only observer"],
    ["subscriptions", "订阅管理", "Subscription manager"],
    ["assistant", "AI 助手", "AI assistant"],
    ["operations", "运维管理", "Operations"],
    ["full", "完全管理", "Full management"],
    ["custom", "自定义", "Custom"],
];
const LABELS = new Map([...MODULES, ...ACTIONS].map(([key, zh, en]) => [key, () => L(zh, en)]));
const LEGACY = {
    read: ["subscriptions:read"],
    write: ["subscriptions:read", "subscriptions:write", "subscriptions:delete", "recipients:replace"],
};
const NOW = () => Date.now() / 1000;
const MAX_SCOPE = 100;
const isLegacy = (token) => token.capabilities == null;
const effective = (token) => token.effective_capabilities || token.capabilities || LEGACY[token.permission] || [];
const sameScope = (a, b) => a === b || (a != null && b != null
    && a.length === b.length && a.every(value => b.includes(value)));
const scopeText = (values, all, unit) => values == null ? all : L(`${values.length} 个${unit[0]}`, `${values.length} ${unit[1]}`);
const capabilityName = (scope) => {
    if (LABELS.has(scope)) return LABELS.get(scope)();
    const [module, level] = scope.split(":");
    return LABELS.has(module) && ["read", "write"].includes(level)
        ? `${LABELS.get(module)()} · ${level === "write" ? L("读写", "Read & write") : L("只读", "Read only")}`
        : scope;
};
const statusOf = (token) => token.expires_at <= NOW() ? "expired" : token.enabled === false ? "disabled" : "active";
const statusLabel = (status) => ({active: L("启用中", "Active"), disabled: L("已停用", "Disabled"), expired: L("已过期", "Expired")})[status];
const localDate = (seconds) => {
    const date = new Date(seconds * 1000);
    return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
};

function PermissionSummary({capabilities, globalCapabilities = [], restricted}) {
    const globals = capabilities.filter(scope => globalCapabilities.includes(scope) && scope !== "backups:export");
    return html`<div class="token-permission-summary">
        <div class="token-capabilities">${capabilities.length
            ? capabilities.map(scope => html`<span class="chip" key=${scope} title=${scope}>${capabilityName(scope)}</span>`)
            : html`<span class="muted">${L("未授予功能权限", "No feature permissions")}</span>`}</div>
        ${globals.length ? html`<${Notice} tone="warn">${L(
            "以下权限作用于整个实例，不受所选会话或订阅源限制。",
            "These permissions apply to the entire instance, regardless of the selected chats or feeds.",
        )}<div class="token-global-list">${globals.map(capabilityName).join(L("、", ", "))}</div><//>` : null}
        ${capabilities.includes("backups:export") ? html`<${Notice} tone="warn">${restricted ? L(
            "导出备份需要全部会话和全部订阅源的访问范围。当前令牌无法导出备份。",
            "Backup export requires access to all chats and feeds. The current token cannot export a backup.",
        ) : L(
            "导出备份权限作用于整个实例，仅允许导出非敏感备份组件。",
            "Backup export applies to the entire instance and allows exporting only non-sensitive backup components.",
        )}<//>` : null}
    </div>`;
}

function ScopeSummary({token}) {
    return html`<dl class="kv">
        <dt>${L("会话范围", "Chat scope")}</dt><dd>${token.targets == null
            ? L("全部会话，包含以后新增的会话", "All chats, including future chats")
            : token.targets.join(L("、", ", ")) || L("未选择", "None selected")}</dd>
        <dt>${L("订阅源范围", "Feed scope")}</dt><dd>${token.feeds == null
            ? L("全部订阅源，包含以后新增的源", "All feeds, including future feeds")
            : token.feeds.map(id => "#" + id).join(L("、", ", ")) || L("未选择", "None selected")}</dd>
        <dt>${L("创建时间", "Created at")}</dt><dd>${dateTime(token.created_at)}</dd>
        <dt>${L("到期时间", "Expires at")}</dt><dd>${dateTime(token.expires_at)}</dd>
        <dt>${L("到期提醒", "Expiry reminder")}</dt><dd>${token.remind_days
            ? L(`提前 ${token.remind_days} 天`, `${token.remind_days} days before`)
            : L("关闭", "Off")}</dd>
    </dl>`;
}

export function Tokens() {
    const {data, error, loading, reload} = useAsync(() => api("/tokens"), []);
    const [editor, setEditor] = useState(null);
    const [preview, setPreview] = useState(null);
    const [logs, setLogs] = useState(null);
    const [rotation, setRotation] = useState(null);
    const [secret, setSecret] = useState(null);
    const [busy, setBusy] = useState("");
    const [filter, setFilter] = useState("all");
    const [query, setQuery] = useState("");
    async function enabled(token) {
        if (busy) return;
        const next = token.enabled === false;
        if (!next && !(await confirm({title: L(`停用“${token.name}”？`, `Disable “${token.name}”?`),
            body: L("使用这个令牌的程序将暂停访问。以后可以恢复。", "Programs using this token will lose access until you enable it again."),
            ok: L("停用", "Disable")}))) return;
        setBusy(token.id);
        try {
            await api(`/tokens/${token.id}`, {method:"PATCH", body:{enabled:next}});
            toast(next ? L("令牌已恢复", "Token enabled") : L("令牌已停用", "Token disabled"));
            await reload(true);
        } catch (err) {toast(err.message, "error");} finally {setBusy("");}
    }
    async function revoke(token) {
        if (busy) return;
        if (!(await confirm({title:L(`撤销“${token.name}”？`, `Revoke “${token.name}”?`),
            body:L("使用这个令牌及其轮换宽限期内旧令牌的程序将立即失去访问权限。撤销后无法恢复。", "Programs using this token or its previous secret will immediately lose access. Revocation cannot be undone."),
            ok:L("撤销", "Revoke"), danger:true}))) return;
        setBusy(token.id);
        try {
            await api(`/tokens/${token.id}`, {method:"DELETE"});
            toast(L("已撤销", "Revoked"));
            await reload(true);
        } catch (err) {toast(err.message, "error");} finally {setBusy("");}
    }
    function saved(result) {
        setEditor(null);
        setRotation(null);
        if (result?.token) setSecret(result);
        reload(true);
    }
    const shown = (data?.items || []).filter(token => (filter === "all" || statusOf(token) === filter)
        && (!query || `${token.name} ${token.description || ""}`.toLowerCase().includes(query.toLowerCase())));
    return html`
        <${Card} title=${L("API 访问令牌", "API tokens")} description=${L(
            "为 Agent、脚本和其他应用选择可用功能与访问范围。已有令牌继续使用兼容权限，直到你主动调整功能权限。",
            "Choose features and resource scopes for agents, scripts and other apps. Existing legacy tokens keep their permissions until you change their feature permissions.",
        )}>
            <div class="row token-toolbar">
                <${Button} kind="primary" icon="plus" disabled=${!data || loading || !!busy} onClick=${() => setEditor({})}>${L("创建令牌", "Create token")}<//>
                <a class="btn btn-ghost" href="/api/openapi.json" target="_blank" rel="noopener">${L("API 文档（OpenAPI）", "API reference (OpenAPI)")}<${Icon} name="external" /></a>
                <${Button} icon="refresh" loading=${loading} disabled=${loading || !!busy} onClick=${() => reload()}>${L("刷新", "Refresh")}<//>
            </div>
            ${error ? html`<${Notice} tone="error">${error.message}<//>` : null}
            ${!data ? (loading ? html`<${Spinner} />` : null) : !data.items.length ? html`<${Empty} icon="key" title=${L("还没有令牌", "No tokens yet")} />` : html`
                <div class="form-grid token-filters">
                    <${Field} label=${L("搜索令牌", "Search tokens")}><${Input} type="search" value=${query} onInput=${setQuery} placeholder=${L("名称或用途描述", "Name or description")} /><//>
                    <${Field} label=${L("状态", "Status")}><${Select} value=${filter} onChange=${setFilter} options=${[["all",L("全部", "All")],["active",L("启用中", "Active")],["disabled",L("已停用", "Disabled")],["expired",L("已过期", "Expired")]]} /><//>
                </div>
                <div class="panel token-list">${shown.map(token => {
                    const status = statusOf(token);
                    return html`<article class="token-item" key=${token.id} data-token-id=${token.id}>
                        <div class="token-item-main">
                            <div class="title"><strong>${token.name}</strong> <${Badge} tone=${status === "active" ? "green" : status === "expired" ? "amber" : "neutral"}>${statusLabel(status)}<//>
                                ${isLegacy(token) ? html`<${Badge} tone="neutral">${L("兼容权限", "Legacy permissions")}<//>` : null}
                            </div>
                            ${token.description ? html`<p class="token-description">${token.description}</p>` : null}
                            <div class="meta">${scopeText(token.targets, L("全部会话", "All chats"), ["会话", "chats"])} · ${scopeText(token.feeds, L("全部订阅源", "All feeds"), ["源", "feeds"])} · ${L("到期", "Expires")} ${dateTime(token.expires_at)}</div>
                            <div class="meta">${L("最后使用", "Last used")} ${dateTime(token.last_used_at)} · ${token.last_ip || L("无 IP 记录", "No IP recorded")} · ${L("累计调用", "Requests")} ${num(token.request_count || 0)}</div>
                            ${token.rotating_until > NOW() ? html`<div class="meta">${L("旧令牌宽限至", "Previous secret valid until")} ${dateTime(token.rotating_until)}</div>` : null}
                        </div>
                        <div class="row token-actions">
                            <${Button} size="sm" onClick=${() => setPreview(token)}>${L("查看权限", "Permissions")}<//>
                            <${Button} size="sm" disabled=${!!busy || loading} onClick=${() => setEditor(token)}>${L("编辑", "Edit")}<//>
                            <${Button} size="sm" disabled=${!!busy || loading || status === "expired"} onClick=${() => enabled(token)}>${token.enabled === false ? L("恢复", "Enable") : L("停用", "Disable")}<//>
                            <${Button} size="sm" disabled=${!!busy || loading || status !== "active"} onClick=${() => setRotation(token)}>${L("轮换", "Rotate")}<//>
                            <${Button} size="sm" onClick=${() => setLogs(token)}>${L("调用日志", "Request logs")}<//>
                            <${Button} size="sm" kind="danger" disabled=${!!busy || loading} onClick=${() => revoke(token)}>${L("撤销", "Revoke")}<//>
                        </div>
                    </article>`;
                })}${!shown.length ? html`<p class="muted token-no-results">${L("没有匹配的令牌", "No matching tokens")}</p>` : null}</div>`}
        <//>
        <${Card} title=${L("如何调用", "How to call")} description=${L(
            "先查询当前令牌能力，再读取对应接口文档。权限不足的响应会指出所需权限。",
            "Check your token capabilities before calling an endpoint. Permission errors identify the capability required.",
        )}>
            <pre class="kv mono token-example">${`curl -H "Authorization: Bearer <token>" ${location.origin}/api/session\n\ncurl -H "Authorization: Bearer <token>" ${location.origin}/api/openapi.json`}</pre>
        <//>
        ${editor && data ? html`<${TokenEditor} token=${editor.id ? editor : null} catalog=${data} onClose=${() => setEditor(null)} onSaved=${saved} />` : null}
        ${preview ? html`<${Modal} title=${L(`“${preview.name}”的权限`, `Permissions for “${preview.name}”`)} size="lg" onClose=${() => setPreview(null)} footer=${html`<${Button} onClick=${() => setPreview(null)}>${L("关闭", "Close")}<//>`}>
            ${isLegacy(preview) ? html`<${Notice}>${L("此令牌仍使用兼容权限。只有明确编辑权限后，才会迁移到细粒度授权。", "This token still uses legacy permissions. It moves to fine-grained access only when you explicitly change its permissions.")}<//>` : null}
            <${ScopeSummary} token=${preview} />
            <${PermissionSummary} capabilities=${effective(preview)} globalCapabilities=${data?.global_capabilities} restricted=${preview.targets != null || preview.feeds != null} />
        <//>` : null}
        ${logs ? html`<${TokenLogs} token=${logs} onClose=${() => setLogs(null)} />` : null}
        ${rotation ? html`<${RotateToken} token=${rotation} onClose=${() => setRotation(null)} onSaved=${saved} />` : null}
        ${secret ? html`<${SecretToken} result=${secret} onClose=${() => setSecret(null)} />` : null}
    `;
}

function FeedPicker({value, onChange, disabled}) {
    const [query,setQuery] = useState("");
    const [page,setPage] = useState(1);
    const [total,setTotal] = useState(0);
    const [known,setKnown] = useState({});
    const [items,setItems] = useState([]);
    const [error,setError] = useState("");
    const [loading,setLoading] = useState(true);
    const [manualId,setManualId] = useState("");
    const [retry,setRetry] = useState(0);
    const size = 30;
    useEffect(() => {
        let alive = true;
        setLoading(true);
        setError("");
        const timer = setTimeout(() => api("/subscriptions" + qs({q:query, page, size}))
            .then(data => {
                if (!alive) return;
                const rows = [...new Map(data.items.map(row => [Number(row.feed_id), {id:Number(row.feed_id),title:row.title}])).values()];
                setItems(rows);
                setTotal(data.total);
                setKnown(current => ({...current, ...Object.fromEntries(rows.map(row => [row.id, row.title]))}));
            }).catch(err => {if (alive) setError(err.message);})
            .finally(() => {if (alive) setLoading(false);}), 180);
        return () => {alive = false; clearTimeout(timer);};
    }, [query, page, retry]);
    const atLimit = value.length >= MAX_SCOPE;
    const id = Number(manualId);
    const validId = /^\d+$/.test(manualId) && Number.isInteger(id) && id > 0 && id < 2**31;
    function search(next) {
        if (next === query && page === 1) return;
        setQuery(next);
        setPage(1);
        setLoading(true);
    }
    function toggle(id) {onChange(value.includes(id) ? value.filter(item => item !== id) : [...value,id]);}
    return html`<div class="token-feed-picker">
        <${Field} label=${L("选择订阅源", "Select feeds")} hint=${L("按名称或来源地址搜索现有订阅，同一源在本页合并显示。", "Search existing subscriptions by feed name or address. Matching subscriptions for the same feed on this page are grouped.")}>
            <${Input} type="search" value=${query} onInput=${search} disabled=${disabled} placeholder=${L("搜索订阅源名称", "Search feed names")} />
        <//>
        <div class="token-capabilities">${value.map(id => html`<span class="chip" key=${id}>${known[id] || "#"+id}<button type="button" disabled=${disabled} aria-label=${L(`移除订阅源 ${id}`, `Remove feed ${id}`)} onClick=${() => toggle(id)}><${Icon} name="close" size=${12} /></button></span>`)}</div>
        ${error ? html`<${Notice} tone="error" action=${html`<${Button} size="sm" onClick=${() => setRetry(retry+1)}>${L("重试", "Retry")}<//>`}>${error}<//>` : null}
        <div class="token-feed-options">${loading ? html`<${Spinner} label=${L("正在搜索…", "Searching…")} />`
            : error ? null : items.length ? items.map(row => html`<label class="list-row" key=${row.id}>
            <input type="checkbox" checked=${value.includes(row.id)} disabled=${disabled || (atLimit && !value.includes(row.id))} onChange=${() => toggle(row.id)} />
            <span class="grow">${row.title}<small class="muted"> #${row.id}</small></span>
        </label>`) : html`<p class="muted token-no-results">${L("没有匹配的订阅源", "No matching feeds")}</p>`}</div>
        ${!loading && !error ? html`<${Pager} page=${page} size=${size} total=${total} onPage=${next => {setLoading(true); setPage(next);}} />` : null}
        <div class="token-manual-feed">
            <${Field} label=${L("按订阅源 ID 添加", "Add by feed ID")} hint=${L("已知源 ID 时可直接添加，保存时会验证源是否存在。", "Add a known feed ID directly. The feed is verified on save.")}>
                <${Input} type="number" value=${manualId} min="1" max="2147483647" onInput=${setManualId} disabled=${disabled || atLimit} />
            <//>
            <${Button} disabled=${disabled || !validId || value.includes(id) || atLimit} onClick=${() => {toggle(id); setManualId("");}}>${L("添加", "Add")}<//>
        </div>
        <p class="muted">${L(`已选择 ${value.length} / ${MAX_SCOPE} 个源`, `${value.length} / ${MAX_SCOPE} feeds selected`)}</p>
    </div>`;
}

function TokenEditor({token, catalog, onClose, onSaved}) {
    const editing = !!token;
    const [name,setName] = useState(token?.name || "");
    const [description,setDescription] = useState(token?.description || "");
    const [preset,setPreset] = useState(token ? isLegacy(token) ? "legacy"
        : PRESETS.find(([key]) => sameScope(catalog.presets[key], token.capabilities))?.[0] || "custom"
        : "observer");
    const [capabilities,setCapabilities] = useState(token ? token.capabilities : catalog.presets.observer || []);
    const [chatScope,setChatScope] = useState(token ? token.targets == null ? "all" : "some" : "some");
    const [targets,setTargets] = useState(token?.targets || []);
    const [feedScope,setFeedScope] = useState(token?.feeds == null ? "all" : "some");
    const [feeds,setFeeds] = useState(token?.feeds || []);
    const [period,setPeriod] = useState(editing ? "keep" : "90");
    const [expires,setExpires] = useState(localDate(token?.expires_at > NOW() ? token.expires_at : NOW()+90*86400));
    const [remind,setRemind] = useState(token?.remind_days || 0);
    const [busy,setBusy] = useState(false);
    const [error,setError] = useState("");
    const selected = capabilities == null ? effective(token) : capabilities;
    const available = catalog.capabilities;
    function choosePreset(next) {
        setPreset(next);
        if (next === "legacy") setCapabilities(null);
        else if (next !== "custom") setCapabilities([...(catalog.presets[next] || [])]);
        else if (capabilities == null) setCapabilities([...selected]);
    }
    function changed(next) {
        const granted = new Set(next);
        for (const scope of granted) {
            if (scope.endsWith(":write") && available.includes(scope.replace(/:write$/, ":read"))) granted.add(scope.replace(/:write$/, ":read"));
        }
        setCapabilities([...granted]); setPreset("custom");
    }
    function setModule(module,level) {
        const next = selected.filter(scope => scope !== module+":read" && scope !== module+":write");
        if (level !== "none") next.push(module+":"+level);
        changed(next);
    }
    function setAction(scope,enabled) {changed(enabled ? [...selected,scope] : selected.filter(item => item !== scope));}
    const unknown = selected.filter(scope => !MODULES.some(([id]) => scope === id+":read" || scope === id+":write") && !ACTIONS.some(([id]) => scope === id));
    const expiresAt = new Date(expires).getTime() / 1000;
    const invalidDate = period === "custom" && (!Number.isFinite(expiresAt) || expiresAt <= NOW() || expiresAt > NOW()+365*86400);
    const chosenTargets = chatScope === "all" ? null : targets;
    const chosenFeeds = feedScope === "all" ? null : feeds;
    const body = {};
    if (!editing || name.trim() !== token.name) body.name = name.trim();
    if (!editing || description.trim() !== token.description) body.description = description.trim();
    if (!editing || !sameScope(chosenTargets, token.targets)) body.targets = chosenTargets;
    if (!editing || !sameScope(chosenFeeds, token.feeds)) body.feeds = chosenFeeds;
    if (!editing || remind !== token.remind_days) body.remind_days = remind;
    if (capabilities !== null && (!editing || !sameScope(capabilities, token.capabilities))) body.capabilities = capabilities;
    if (period === "custom") body.expires_at = expiresAt;
    else if (period !== "keep") body.days = Number(period);
    const invalidChats = "targets" in body && chosenTargets != null && (!targets.length || targets.length > MAX_SCOPE);
    const invalidFeeds = "feeds" in body && chosenFeeds != null && (!feeds.length || feeds.length > MAX_SCOPE);
    const legacyFeedScope = capabilities === null && chosenFeeds != null;
    const invalidName = !name.trim() || Array.from(name.trim()).length > 80;
    const invalidDescription = Array.from(description).length > 500;
    const disabled = busy || invalidName || invalidDescription || invalidChats || invalidFeeds
        || legacyFeedScope || invalidDate || !selected.length || !Object.keys(body).length;
    async function save() {
        if (disabled) return;
        setBusy(true); setError("");
        try {
            const result = await api(editing ? `/tokens/${token.id}` : "/tokens", {method:editing ? "PATCH" : "POST",body});
            toast(editing ? L("令牌设置已保存", "Token settings saved") : L("令牌已创建", "Token created"));
            onSaved(result);
        } catch (err) {setError(err.message);} finally {setBusy(false);}
    }
    return html`<${Modal} title=${editing ? L("编辑 API 令牌", "Edit API token") : L("创建 API 令牌", "Create API token")} size="lg" onClose=${busy ? () => {} : onClose}
        footer=${html`<div class="token-editor-footer">
            ${error ? html`<${Notice} tone="error">${error}<//>` : null}
            <div class="row"><${Button} disabled=${busy} onClick=${onClose}>${L("取消", "Cancel")}<//><${Button} kind="primary" disabled=${disabled} loading=${busy} onClick=${save}>${editing ? L("保存", "Save") : L("创建", "Create")}<//></div>
        </div>`}>
        <fieldset class="token-editor stack" disabled=${busy}>
            <section><h4>${L("基本信息", "Basic information")}</h4><div class="form-grid">
                <${Field} label=${L("名称", "Name")} hint=${L("1–80 个字符", "1–80 characters")} error=${name && invalidName ? L("请输入 1–80 个字符的令牌名称。", "Enter a name of 1–80 characters.") : null}><${Input} value=${name} onInput=${setName} disabled=${busy} autofocus /><//>
                <${Field} label=${L("权限预设", "Permission preset")}><${Select} value=${preset} onChange=${choosePreset} disabled=${busy}
                    options=${[...(editing && isLegacy(token) ? [["legacy",L("保留兼容权限", "Keep legacy permissions")]] : []), ...PRESETS.map(([key,zh,en]) => [key,L(zh,en)])]} /><//>
            </div><${Field} label=${L("用途描述（可选）", "Description (optional)")} error=${invalidDescription ? L("用途描述最多 500 个字符。", "Description must be at most 500 characters.") : null}><${Textarea} value=${description} onInput=${setDescription} rows="2" disabled=${busy} /><//></section>
            <section><h4>${L("功能权限", "Feature permissions")}</h4>
                ${capabilities == null ? html`<${Notice}>${L("当前保留此令牌的原有权限。选择预设或调整下方权限后，将改为细粒度授权。", "The original permissions are preserved. Selecting a preset or changing a permission switches this token to fine-grained access.")}<//>` : null}
                ${editing && isLegacy(token) && capabilities != null ? html`<${Notice} tone="warn">${L("保存后此令牌将迁移至细粒度授权。请核对功能权限与访问范围。", "Saving migrates this token to fine-grained access. Review the feature permissions and scopes.")}<//>` : null}
                <p class="muted">${L("令牌管理、账户安全等功能仍需要通过网页登录管理员操作。", "Token management, account security and other administrative features require a signed-in console administrator.")}</p>
                <div class="token-module-grid">${MODULES.filter(([id]) => available.includes(id+":read") || available.includes(id+":write")).map(([id,zh,en]) => html`<${Field} key=${id} label=${L(zh,en)}>
                    <${Select} disabled=${busy} value=${selected.includes(id+":write") ? "write" : selected.includes(id+":read") ? "read" : "none"} onChange=${level => setModule(id,level)}
                        options=${[["none",L("无权限", "No access")], ...(available.includes(id+":read") ? [["read",L("只读", "Read only")]] : []), ...(available.includes(id+":write") ? [["write",L("读写", "Read & write")]] : [])]} />
                <//>`)}</div>
                <h4>${L("独立操作权限", "Additional actions")}</h4>
                <p class="muted">${L("以下操作需要单独授权。某些组合接口还需要对应的模块权限。", "Grant these actions individually. Some combined endpoints also require the relevant module permission.")}</p>
                <div class="token-action-grid">${ACTIONS.filter(([scope]) => available.includes(scope)).map(([scope,zh,en]) => html`<label class="token-check" key=${scope}>
                    <input type="checkbox" checked=${selected.includes(scope)} disabled=${busy} onChange=${e => setAction(scope,e.currentTarget.checked)} /><span>${L(zh,en)}</span>
                </label>`)}</div>
                ${unknown.length ? html`<${Notice}>${L("此令牌还包含以下权限。它们会在保存时保留。", "This token also has the following permissions. Saving preserves them.")} ${unknown.join(", ")}<//>` : null}
            </section>
            <section><h4>${L("访问范围", "Resource scope")}</h4>
                <div class="field"><span class="field-label">${L("可访问的会话", "Allowed chats")}</span><${Segmented} label=${L("可访问的会话", "Allowed chats")} value=${chatScope} onChange=${setChatScope} options=${[["some",L("指定会话", "Selected chats")],["all",L("全部（含以后新增）", "All, including future")]]} /></div>
                ${chatScope === "some" ? html`<${ChatPicker} value=${targets} onChange=${setTargets} visibility="all" includeDeparted=${true} />
                    <p class=${invalidChats ? "field-error" : "muted"}>${invalidChats ? L("请选择 1–100 个会话。", "Select 1–100 chats.")
                        : L(`已选择 ${targets.length} / ${MAX_SCOPE} 个会话`, `${targets.length} / ${MAX_SCOPE} chats selected`)}</p>` : null}
                <div class="field"><span class="field-label">${L("可访问的订阅源", "Allowed feeds")}</span><${Segmented} label=${L("可访问的订阅源", "Allowed feeds")} value=${feedScope} onChange=${setFeedScope} options=${[["all",L("全部订阅源", "All feeds")],["some",L("指定订阅源", "Selected feeds")]]} /></div>
                ${feedScope === "some" ? html`<${FeedPicker} value=${feeds} onChange=${setFeeds} disabled=${busy} />` : null}
                ${legacyFeedScope ? html`<p class="field-error">${L("限制订阅源需要使用细粒度权限，请先调整功能权限。", "Choose fine-grained feature permissions to restrict the feed scope.")}</p>` : null}
                ${invalidFeeds ? html`<p class="field-error">${L("请选择 1–100 个订阅源。", "Select 1–100 feeds.")}</p>` : null}
                <p class="muted">${L("会话和订阅源范围同时生效。共享源的操作若会影响范围外的会话，会被拒绝。", "Both scopes apply. Shared-feed operations that affect out-of-scope chats are rejected.")}</p>
                ${feedScope === "some" ? html`<p class="muted">${L("指定订阅源后无法添加新源或执行会话级修改。", "A feed-restricted token cannot add new feeds or make chat-level changes.")}</p>` : null}
            </section>
            <section><h4>${L("有效期与提醒", "Expiry and reminders")}</h4><div class="form-grid">
                <${Field} label=${L("有效期", "Expires in")} hint=${period === "keep" ? L(`当前到期时间 ${dateTime(token.expires_at)}`, `Current expiry: ${dateTime(token.expires_at)}`) : null}><${Select} value=${period} onChange=${setPeriod} disabled=${busy} options=${[...(editing ? [["keep",L("保留原到期时间", "Keep current expiry")]] : []),["7",L("7 天", "7 days")],["30",L("30 天", "30 days")],["90",L("90 天", "90 days")],["365",L("1 年", "1 year")],["custom",L("自定义日期", "Custom date")]]} /><//>
                <${Field} label=${L("到期前 Bark 提醒", "Bark expiry reminder")} hint=${L("通过已启用的 Bark 渠道发送一次提醒。", "Sends one reminder through the enabled Bark channel.")}><${Select} value=${remind} onChange=${v => setRemind(Number(v))} disabled=${busy} options=${Array.from({length:31}, (_, days) => [days,days ? L(`提前 ${days} 天`, `${days} days before`) : L("不提醒", "Off")])} /><//>
                ${period === "custom" ? html`<${Field} label=${L("到期时间", "Expiry date and time")} error=${invalidDate ? L("请选择未来一年内的时间。", "Choose a future time within one year.") : null}><${Input} type="datetime-local" value=${expires} onInput=${setExpires} min=${localDate(NOW()+60)} max=${localDate(NOW()+365*86400)} disabled=${busy} /><//>` : null}
            </div></section>
            <section><h4>${L("权限预览", "Permission preview")}</h4>
                <p class="muted">${scopeText(chatScope === "all" ? null : targets,L("全部会话", "All chats"),["会话", "chats"])} · ${scopeText(feedScope === "all" ? null : feeds,L("全部订阅源", "All feeds"),["源", "feeds"])} · ${L("已授予", "Granted")} ${selected.length} ${L("项权限", "permissions")}</p>
                <${PermissionSummary} capabilities=${selected} globalCapabilities=${catalog.global_capabilities} restricted=${chosenTargets != null || chosenFeeds != null} />
                ${!selected.length ? html`<p class="field-error">${L("请至少选择一项功能权限。", "Select at least one feature permission.")}</p>` : null}
            </section>
        </fieldset>
    <//>`;
}

function SecretToken({result,onClose}) {
    async function copy() {
        try {
            await navigator.clipboard.writeText(result.token);
            toast(L("令牌已复制", "Token copied"));
        } catch {
            toast(L("无法访问剪贴板，请手动选中令牌并复制。", "Cannot access the clipboard. Select and copy the token manually."), "error");
        }
    }
    return html`<${Modal} title=${result.rotated ? L("令牌已轮换", "Token rotated") : L("令牌已创建", "Token created")} onClose=${onClose} dismissible=${false}
        footer=${html`<${Button} kind="primary" onClick=${onClose}>${L("我已保存", "I've saved it")}<//>`}>
        <${Notice} tone="warn">${L("完整令牌只显示这一次，关闭后无法再查看。请保存到你的凭据管理工具。", "The full token is shown only once. Save it in your credential manager before closing.")}<//>
        <div class="secret" data-testid="token-secret">${result.token}</div>
        <${Button} class="token-copy" icon="copy" onClick=${copy}>${L("复制令牌", "Copy token")}<//>
    <//>`;
}

function RotateToken({token,onClose,onSaved}) {
    const [grace,setGrace] = useState(3600);
    const [busy,setBusy] = useState(false);
    const [error,setError] = useState("");
    async function rotate() {
        if (busy) return;
        setBusy(true); setError("");
        try {
            const result = await api(`/tokens/${token.id}/rotate`, {method:"POST",body:{grace_seconds:grace}});
            onSaved({...result,rotated:true});
        } catch(err) {setError(err.message);} finally {setBusy(false);}
    }
    return html`<${Modal} title=${L(`轮换“${token.name}”`, `Rotate “${token.name}”`)} onClose=${busy ? () => {} : onClose}
        footer=${html`<${Button} disabled=${busy} onClick=${onClose}>${L("取消", "Cancel")}<//><${Button} kind="primary" loading=${busy} onClick=${rotate}>${L("生成新令牌", "Generate new token")}<//>`}>
        <p>${L("新令牌立即生效，权限和访问范围保持不变。请在宽限期结束前更新使用此令牌的程序。", "The new secret works immediately with the same permissions and scope. Update your integrations before the grace period ends.")}</p>
        <${Field} label=${L("旧令牌宽限期", "Previous secret grace period")} hint=${L("宽限期不会超过原令牌到期时间。", "The grace period cannot extend beyond this token's expiry.")}><${Select} disabled=${busy} value=${grace} onChange=${v => setGrace(Number(v))} options=${[[0,L("立即失效", "Expire immediately")],[3600,L("1 小时", "1 hour")],[86400,L("24 小时", "24 hours")]]} /><//>
        ${token.rotating_until > NOW() ? html`<${Notice} tone="warn">${L("已有旧令牌仍处于宽限期。再次轮换后，之前的旧令牌将立即失效。", "A previous secret is still in its grace period. Rotating again invalidates that older secret immediately.")}<//>` : null}
        ${error ? html`<${Notice} tone="error">${error}<//>` : null}
    <//>`;
}

function TokenLogs({token,onClose}) {
    const {data,error,loading,reload} = useAsync(() => api(`/tokens/${token.id}/logs`), [token.id]);
    return html`<${Modal} title=${L(`“${token.name}”的调用日志`, `Request logs for “${token.name}”`)} size="lg" onClose=${onClose}
        footer=${html`<${Button} icon="refresh" loading=${loading} onClick=${() => reload()}>${L("刷新", "Refresh")}<//><${Button} onClick=${onClose}>${L("关闭", "Close")}<//>`}>
        ${error ? html`<${Notice} tone="error">${error.message}<//>` : !data ? html`<${Spinner} />` : !data.items.length ? html`<${Empty} icon="logs" title=${L("还没有调用记录", "No requests recorded yet")} />` : html`
            <p class="muted">${L("最近 200 条请求的时间、接口、操作对象、状态和来源 IP。", "Time, endpoint, object, status and source IP for the most recent 200 requests.")}</p>
            <div class="token-log-list">${data.items.map((row,index) => html`<div class="token-log" key=${index}>
                <div class="row"><time>${dateTime(row.at,{seconds:true})}</time><${Badge} tone=${row.status >= 400 ? "red" : "green"}>${row.status}<//><code>${row.method} ${row.path}</code></div>
                <div class="meta">${L("对象", "Object")} ${row.object_id || "—"} · ${row.ip || L("无 IP 记录", "No IP recorded")}${row.code ? html` · <code>${row.code}</code>` : null}</div>
            </div>`)}</div>`}
    <//>`;
}
