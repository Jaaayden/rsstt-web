import { html, useState, useAsync, Button, Select, Field, Spinner, Notice, confirm } from "./ui.js";
import { api, dateTime, L, toast } from "./core.js";

export function GuardFields({ values, busy, change }) {
    const fields = [
        [
            "guard_hours",
            L("旧文发布时间", "Old post age"),
            [24, 48, 72, 168, 720],
            L("小时", "h"),
            L("仅统计发布超过该时长的文章。日期不明时放行。", "Only older posts count. Undated posts pass."),
        ],
        ["guard_limit", L("单次新增旧文上限", "Old posts per fetch"), [5, 10, 20, 30, 50, 100, 200], L("篇", "posts")],
        ["guard_window", L("滚动统计窗口", "Rolling window"), [15, 30, 60, 120, 360, 720, 1440], L("分钟", "min")],
        ["guard_count", L("窗口内旧文累计上限", "Old posts per window"), [10, 20, 30, 50, 100, 200, 500], L("篇", "posts")],
        [
            "guard_hold",
            L("保护时长", "Hold duration"),
            [1, 3, 6, 12, 24, 48, 72],
            L("小时", "h"),
            L("保护期间仅拦截旧文，不延长倒计时。", "Only older posts are held. More blocks do not extend the timer."),
        ],
    ];
    return html`<div class="form-grid" style="margin-top:12px">
        ${fields.map(
            ([key, label, choices, unit, hint]) =>
                html`<${Field} key=${key} label=${label} hint=${hint}>
                    <${Select}
                        value=${values[key]}
                        disabled=${busy}
                        options=${Array.from(new Set([...choices, values[key]])).map((n) => [n, n + " " + unit])}
                        onChange=${(v) => change({ [key]: Number(v) })}
                    />
                <//>`,
        )}
    </div>`;
}

function Release({ feed, reload }) {
    async function release() {
        if (
            !(await confirm({
                title: L("解除保护", "Release hold"),
                body: L(
                    "立即结束保护并清空该源的滚动计数。不会自动补发。",
                    "End this hold and clear the rolling count. No automatic replay.",
                ),
            }))
        )
            return;
        try {
            await api("/guard/feeds/" + feed, { method: "PATCH", body: { action: "release" } });
            await reload();
        } catch (e) {
            toast(e.message, "error");
        }
    }
    return html`<${Button} size="sm" onClick=${release}>${L("解除保护", "Release hold")}<//>`;
}

export function FeedGuard({ feed }) {
    const path = "/guard/feeds/" + feed;
    const { data, error, reload, setData } = useAsync(() => api(path), [feed]);
    const [busy, setBusy] = useState(false);
    if (error) return html`<${Notice} tone="error">${error.message}<//>`;
    if (!data) return html`<${Spinner} />`;
    async function save(body) {
        setBusy(true);
        try {
            setData(await api(path, { method: "PATCH", body }));
            toast(L("已保存", "Saved"));
        } catch (e) {
            toast(e.message, "error");
        } finally {
            setBusy(false);
        }
    }
    return html`<div class="stack">
        <p class="muted">
            ${L(
                "设置对当前源的所有接收会话生效。超过单次或累计上限时，仅拦截当批旧文。",
                "Applies to all recipients of this feed. Exceeding either limit blocks only old posts in that batch.",
            )}
        </p>
        ${!data.enabled &&
        html`<${Notice} tone="warn"
            >${L("全局推送保护尚未开启，以下规则暂不生效。", "Global protection is off. These rules are inactive.")}<//
        >`}
        <${Field} label=${L("当前源的推送保护", "Feed protection")}>
            <${Select}
                disabled=${busy}
                value=${data.mode}
                options=${[
                    ["inherit", L("继承全局", "Inherit")],
                    ["off", L("关闭", "Off")],
                    ["custom", L("自定义", "Custom")],
                ]}
                onChange=${(mode) => save(mode === "custom" ? { mode, ...data.values } : { mode })}
        /><//>
        ${data.mode !== "off" &&
        html`<${GuardFields}
            busy=${busy || data.mode !== "custom"}
            values=${data.values}
            change=${(patch) => save({ mode: "custom", ...data.values, ...patch })}
        />`}
        ${data.until > Date.now() / 1000 &&
        html`<div>${L("保护至 ", "Protected until ")}${dateTime(data.until)} <${Release} feed=${feed} reload=${reload} /></div>`}
        <a class="link-btn" href="#settings?section=guard">${L("查看保护记录", "Review blocked posts")}</a>
    </div>`;
}

function Review({ run }) {
    const path = "/guard/runs/" + run;
    const { data, error, reload } = useAsync(() => api(path), [run]);
    const [sub, setSub] = useState("");
    const [selected, setSelected] = useState([]);
    const [busy, setBusy] = useState(false);
    if (error) return html`<${Notice} tone="error">${error.message}<//>`;
    if (!data) return html`<${Spinner} />`;
    const chats = new Map(data.items.map((r) => [String(r.sub), r.chat + " (" + r.target + ")"]));
    const current = sub || [...chats.keys()][0];
    const rows = data.items.filter((r) => String(r.sub) === current);
    const pending = rows.filter((r) => r.status === "pending");
    const labels = {
        pending: L("待处理", "Pending"),
        sent: L("已补发", "Sent"),
        ignored: L("已忽略", "Ignored"),
        sending: L("发送中", "Sending"),
        unconfirmed: L("送达未确认，请核对会话", "Unconfirmed. Check chat."),
    };
    async function act(action) {
        const replay = action === "replay";
        const ids = pending.filter((r) => selected.includes(r.id)).map((r) => r.id);
        const title = replay
            ? L("补发所选文章", "Replay selected posts")
            : L("忽略本批全部待处理文章", "Ignore all pending posts in this batch");
        if (
            !(await confirm({
                title,
                body: chats.get(current) + " · " + (replay ? ids.length : pending.length) + L(" 篇", " posts"),
                danger: true,
            }))
        )
            return;
        setBusy(true);
        try {
            for (const post of replay ? ids : [null])
                await api(path, { method: "POST", body: { confirm: true, action, post, sub: current } });
            toast(L("操作完成", "Done"));
        } catch (e) {
            toast(e.message, "error");
        } finally {
            setSelected([]);
            await reload(true);
            setBusy(false);
        }
    }
    return html`<div class="stack">
        <${Field} label=${L("接收会话", "Recipient")}
            ><${Select}
                disabled=${busy}
                options=${[...chats]}
                value=${current}
                onChange=${(v) => {
                    setSub(v);
                    setSelected([]);
                }}
        /><//>
        <div class="row">
            <${Button} disabled=${busy || data.offline || !selected.length} onClick=${() => act("replay")}
                >${L("补发所选", "Replay selected")} (${selected.length})<//
            >
            <${Button} disabled=${busy || !pending.length} onClick=${() => act("ignore")}>${L("全部忽略", "Ignore all")}<//>
        </div>
        <div style="max-height:50vh;overflow:auto">
            ${rows.map(
                (r) =>
                    html`<label class="list-row" key=${r.id}>
                        <input
                            type="checkbox"
                            disabled=${busy || r.status !== "pending"}
                            checked=${selected.includes(r.id)}
                            onChange=${(e) => setSelected(e.target.checked ? [...selected, r.id] : selected.filter((id) => id !== r.id))}
                        />
                        <span class="grow"
                            ><span class="title" style="overflow-wrap:anywhere">${r.title}</span
                            ><span class="meta">${dateTime(r.published)} · ${labels[r.status]}</span></span
                        >
                    </label>`,
            )}
        </div>
    </div>`;
}

export function GuardHistory() {
    const [page, setPage] = useState(1);
    const [open, setOpen] = useState(null);
    const { data, error, reload } = useAsync(() => api("/guard?page=" + page), [page]);
    if (error) return html`<${Notice} tone="error">${error.message}<//>`;
    if (!data) return html`<${Spinner} />`;
    const reasons = { batch: L("单批超限", "Batch limit"), window: L("累计超限", "Rolling limit"), hold: L("保护期内", "Active hold") };
    return html`<section class="card">
        <div class="card-head">
            <div>
                <h2>${L("推送保护记录", "Delivery guard history")}</h2>
                <div class="sub">
                    ${L(
                        "记录保留 7 天。展开批次，选择原接收会话后补发或忽略。",
                        "Kept for 7 days. Open a batch to replay or ignore posts for the original chat.",
                    )}
                </div>
            </div>
            <${Button} onClick=${() => reload()}>${L("刷新", "Refresh")}<//>
        </div>
        <div class="card-body">
            ${data.active.map(
                (r) =>
                    html`<div class="list-row">
                        <span class="grow">${r.name} · ${L("保护至 ", "Protected until ")}${dateTime(r.until_at)}</span
                        ><${Release} feed=${r.feed} reload=${reload} />
                    </div>`,
            )}
            ${!data.items.length && html`<p class="muted">${L("暂无拦截记录", "No blocked posts")}</p>`}
            ${data.items.map(
                (r) =>
                    html`<div key=${r.id}>
                        <div class="list-row">
                            <span class="grow"
                                ><span class="title">${r.name}</span>
                                <span class="meta"
                                    >${dateTime(r.at)} · ${reasons[r.reason]} · ${L("拦截 ", "Blocked ")}${r.blocked}/${r.total}</span
                                ></span
                            >
                            <${Button} size="sm" onClick=${() => setOpen(open === r.id ? null : r.id)}
                                >${open === r.id ? L("收起", "Close") : L("查看", "Review")}<//
                            >
                        </div>
                        ${open === r.id && html`<${Review} run=${r.id} key=${r.id} />`}
                    </div>`,
            )}
            <div class="row">
                <${Button} disabled=${page === 1} onClick=${() => setPage(page - 1)}>${L("上一页", "Previous")}<//> ${page}<${Button}
                    disabled=${!data.more}
                    onClick=${() => setPage(page + 1)}
                    >${L("下一页", "Next")}<//
                >
            </div>
        </div>
    </section>`;
}
