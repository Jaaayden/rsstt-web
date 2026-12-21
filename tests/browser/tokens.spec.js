// Token management against the offline demo's real API.
const { test, expect } = require("@playwright/test");

async function signIn(page, lang = "zh") {
    await page.addInitScript((value) => localStorage.setItem("rsstt.lang", value), lang);
    await page.goto("/#settings?section=tokens");
    await page.locator("input[name=username]").fill("preview-admin");
    await page.locator("input[name=password]").fill(process.env.WEB_PASSWORD);
    await page.getByRole("button", { name: lang === "zh" ? "登录" : "Sign in" }).click();
    await expect(page.getByRole("heading", { name: lang === "zh" ? "API 访问令牌" : "API tokens" })).toBeVisible();
}

const list = async (page) => (await (await page.request.get("/api/tokens")).json()).items;
const tokenRow = (page, id) => page.locator(`.token-item[data-token-id="${id}"]`);
const tokenRequest = (page, secret, path = "/api/session") => page.request.get(path, { headers: { Authorization: "Bearer " + secret } });
const refresh = (page) => page.locator(".token-toolbar").getByRole("button", { name: "刷新" }).click();
const waitForTokenWrite = (page, method, path) =>
    page.waitForResponse((response) => response.request().method() === method && new URL(response.url()).pathname === path);

test.beforeEach(async ({ page }) => {
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.scriptErrors = errors;
});

test.afterEach(async ({ page }) => {
    expect(page.scriptErrors).toEqual([]);
});

test("create, scope, inspect, edit, disable, rotate and revoke a fine-grained token", async ({ page, context, baseURL }) => {
    page.setDefaultTimeout(5000);
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await signIn(page);
    const candidate = (await (await page.request.get("/api/subscriptions?size=100&q=A%20List%20Apart")).json()).items[0];
    expect(candidate).toBeTruthy();

    const name = "E2E scoped token";
    const editor = page.getByRole("dialog", { name: "创建 API 令牌" });
    const create = editor.getByRole("button", { name: "创建", exact: true });
    let id;
    try {
        await page.getByRole("button", { name: "创建令牌" }).click();
        await editor.getByLabel(/^名称/).fill(name);
        await editor.getByLabel(/用途描述/).fill("Local automation");
        await editor.getByLabel("权限预设").selectOption("full");
        await expect(editor).toContainText("以下权限作用于整个实例");
        await expect(editor).toContainText("当前令牌无法导出备份");
        await editor.getByLabel("权限预设").selectOption("subscriptions");
        const access = editor.locator(".token-module-grid").getByLabel("订阅管理");
        await access.selectOption("read");
        await access.selectOption("write");
        await expect(editor.getByLabel("权限预设")).toHaveValue("custom");
        await editor.getByRole("checkbox", { name: "删除订阅" }).check();
        await expect(editor.getByRole("checkbox", { name: "替换接收会话" })).not.toBeChecked();

        await expect(create).toBeDisabled();
        const chat = editor.getByPlaceholder("搜索会话名称、用户名或 ID");
        await chat.fill(candidate.target);
        await editor.locator(".picker-option", { hasText: candidate.target_title }).click();
        await editor.getByRole("radio", { name: "指定订阅源" }).click();
        await expect(create).toBeDisabled();
        await editor.getByPlaceholder("搜索订阅源名称").fill("A List Apart");
        await editor.getByRole("checkbox", { name: new RegExp("#" + candidate.feed_id + "$") }).check();
        await editor.getByLabel(/^有效期/).selectOption("30");
        await editor.getByLabel(/到期前 Bark 提醒/).selectOption("5");
        await expect(create).toBeEnabled();

        const issued = waitForTokenWrite(page, "POST", "/api/tokens");
        await create.click();
        const response = await issued;
        expect(response.status()).toBe(201);
        id = (await response.json()).id;
        const firstSecret = await page.getByTestId("token-secret").innerText();
        expect(firstSecret.startsWith("rst_")).toBe(true);
        await page.getByRole("button", { name: "复制令牌" }).click();
        await expect(page.locator(".toast", { hasText: "令牌已复制" })).toBeVisible();
        expect((await page.evaluate(() => navigator.clipboard.readText())) === firstSecret).toBe(true);
        // A stray Escape key must not dismiss the one-time secret.
        await page.keyboard.press("Escape");
        await expect(page.getByTestId("token-secret")).toBeVisible();
        await page.getByRole("button", { name: "我已保存" }).click();
        await expect(page.getByTestId("token-secret")).toHaveCount(0);

        const row = tokenRow(page, id);
        await expect(row).toBeVisible();
        const token = (await list(page)).find((item) => item.id === id);
        expect(token).toMatchObject({
            name, description: "Local automation", targets: [candidate.target], feeds: [candidate.feed_id],
            capabilities: ["subscriptions:delete", "subscriptions:read", "subscriptions:write", "targets:read"],
            enabled: true, remind_days: 5,
        });
        expect("token" in token || "hash" in token).toBe(false);

        await row.getByRole("button", { name: "查看权限" }).click();
        const preview = page.getByRole("dialog");
        await expect(preview).toContainText(candidate.target);
        await expect(preview).toContainText("#" + candidate.feed_id);
        await expect(preview.locator('[title="subscriptions:write"]')).toBeVisible();
        await preview.locator(".modal-foot").getByRole("button", { name: "关闭" }).click();

        const session = await tokenRequest(page, firstSecret);
        expect(session.status()).toBe(200);
        expect(await session.json()).toMatchObject({ targets: token.targets, feeds: token.feeds });
        const denied = await tokenRequest(page, firstSecret, "/api/settings");
        expect(denied.status()).toBe(403);
        expect(await denied.json()).toMatchObject({ code: "INSUFFICIENT_PERMISSION", required_permission: "settings:read" });
        await refresh(page);
        await expect(row).toContainText("累计调用 2");
        await row.getByRole("button", { name: "调用日志" }).click();
        const logs = page.getByRole("dialog");
        await expect(logs).toContainText("GET /api/session");
        await expect(logs).toContainText("GET /api/settings");
        await expect(logs).toContainText("INSUFFICIENT_PERMISSION");
        await logs.locator(".modal-foot").getByRole("button", { name: "关闭" }).click();

        await row.getByRole("button", { name: "编辑" }).click();
        const edit = page.getByRole("dialog", { name: "编辑 API 令牌" });
        await expect(edit.getByLabel(/^有效期/)).toHaveValue("keep");
        await expect(edit.getByLabel(/到期前 Bark 提醒/)).toHaveValue("5");
        await edit.getByLabel(/用途描述/).fill("Updated purpose");
        const updated = waitForTokenWrite(page, "PATCH", `/api/tokens/${id}`);
        await edit.getByRole("button", { name: "保存" }).click();
        const saved = await updated;
        expect(saved.ok()).toBe(true);
        expect(saved.request().postDataJSON()).toEqual({ description: "Updated purpose" });
        await expect(row).toContainText("Updated purpose");
        expect((await list(page)).find((item) => item.id === id).expires_at).toBe(token.expires_at);

        await row.getByRole("button", { name: "停用" }).click();
        await page.getByRole("dialog").getByRole("button", { name: "取消" }).click();
        await expect(row).toContainText("启用中");
        await row.getByRole("button", { name: "停用" }).click();
        await page.getByRole("dialog").getByRole("button", { name: "停用" }).click();
        await expect(row).toContainText("已停用");
        await expect(row.getByRole("button", { name: "轮换" })).toBeDisabled();
        expect((await tokenRequest(page, firstSecret)).status()).toBe(401);
        await page.getByRole("combobox", { name: "状态", exact: true }).selectOption("disabled");
        await page.getByLabel("搜索令牌").fill("no-matching-token");
        await expect(page.getByText("没有匹配的令牌")).toBeVisible();
        await page.getByLabel("搜索令牌").fill(name);
        await expect(row).toBeVisible();
        await row.getByRole("button", { name: "恢复" }).click();
        await page.getByRole("combobox", { name: "状态", exact: true }).selectOption("all");
        await expect(row).toContainText("启用中");

        await row.getByRole("button", { name: "轮换" }).click();
        await page.getByLabel(/旧令牌宽限期/).selectOption("3600");
        await page.getByRole("button", { name: "生成新令牌" }).click();
        const secondSecret = await page.getByTestId("token-secret").innerText();
        expect(secondSecret !== firstSecret).toBe(true);
        await page.getByRole("button", { name: "我已保存" }).click();
        await expect(row).toContainText("旧令牌宽限至");
        expect((await tokenRequest(page, firstSecret)).status()).toBe(200);
        expect((await tokenRequest(page, secondSecret)).status()).toBe(200);

        await row.getByRole("button", { name: "撤销" }).click();
        await page.getByRole("dialog").getByRole("button", { name: "撤销" }).click();
        await expect(row).toHaveCount(0);
        expect((await tokenRequest(page, firstSecret)).status()).toBe(401);
        expect((await tokenRequest(page, secondSecret)).status()).toBe(401);
    } finally {
        if (id) await page.request.delete(`/api/tokens/${id}`, { headers: { Origin: baseURL } });
    }
});

test("editing a legacy token preserves its grant until explicitly migrated", async ({ page, baseURL }) => {
    await signIn(page);
    const name = "E2E legacy token";
    const response = await page.request.post("/api/tokens", {
        headers: { Origin: baseURL },
        data: { name, permission: "write", all_targets: true, days: 7 },
    });
    expect(response.status()).toBe(201);
    const { id, token: secret } = await response.json();
    try {
        await refresh(page);
        const row = tokenRow(page, id);
        await expect(row).toContainText("兼容权限");
        const before = (await list(page)).find((item) => item.id === id);
        await row.getByRole("button", { name: "编辑" }).click();
        const edit = page.getByRole("dialog", { name: "编辑 API 令牌" });
        await expect(edit.getByLabel("权限预设")).toHaveValue("legacy");
        await edit.getByRole("radio", { name: "指定订阅源" }).click();
        await expect(edit).toContainText("限制订阅源需要使用细粒度权限");
        await expect(edit.getByRole("button", { name: "保存" })).toBeDisabled();
        await edit.getByRole("radio", { name: "全部订阅源" }).click();
        await edit.getByLabel(/用途描述/).fill("Metadata only");
        const edited = waitForTokenWrite(page, "PATCH", `/api/tokens/${id}`);
        await edit.getByRole("button", { name: "保存" }).click();
        const result = await edited;
        expect(result.ok()).toBe(true);
        expect(result.request().postDataJSON()).toEqual({ description: "Metadata only" });
        await expect(row).toContainText("Metadata only");
        const after = (await list(page)).find((item) => item.id === id);
        expect(after).toMatchObject({ permission: "write", capabilities: null, targets: before.targets, expires_at: before.expires_at });

        await row.getByRole("button", { name: "编辑" }).click();
        await edit.getByLabel("权限预设").selectOption("observer");
        await expect(edit).toContainText("保存后此令牌将迁移至细粒度授权");
        await edit.getByRole("button", { name: "保存" }).click();
        await expect(row).not.toContainText("兼容权限");
        const session = await tokenRequest(page, secret);
        expect(session.status()).toBe(200);
        expect((await session.json()).capabilities).toEqual(expect.arrayContaining(["subscriptions:read", "targets:read"]));
    } finally {
        await page.request.delete(`/api/tokens/${id}`, { headers: { Origin: baseURL } });
    }
});

test("mobile English editor validates custom expiry and reports an unknown feed ID", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await signIn(page, "en");
    await page.getByRole("button", { name: "Create token" }).click();
    const editor = page.getByRole("dialog", { name: "Create API token" });
    await editor.getByLabel(/^Name/).fill("E2E invalid feed");
    await editor.getByRole("radio", { name: "All, including future" }).click();
    await editor.getByRole("radio", { name: "Selected feeds" }).click();
    await editor.getByLabel(/Add by feed ID/).fill("2147483647");
    await editor.getByRole("button", { name: "Add", exact: true }).click();
    await editor.getByLabel(/^Expires in/).selectOption("custom");
    const date = editor.locator('input[type="datetime-local"]');
    await date.fill("2000-01-01T12:00");
    const create = editor.getByRole("button", { name: "Create", exact: true });
    await expect(create).toBeDisabled();
    await expect(editor).toContainText("Choose a future time within one year.");
    const tomorrow = await page.evaluate(() => {
        const d = new Date(Date.now() + 86400000);
        return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
    });
    await date.fill(tomorrow);
    await expect(create).toBeEnabled();
    const overflow = await page.evaluate(() => ({
        page: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        modal: document.querySelector(".modal-body").scrollWidth - document.querySelector(".modal-body").clientWidth,
    }));
    expect(overflow.page).toBeLessThanOrEqual(0);
    expect(overflow.modal).toBeLessThanOrEqual(0);
    await create.click();
    await expect(editor.locator(".notice-error")).toContainText("The selected feed was not found");
    await editor.getByRole("button", { name: "Cancel" }).click();
});
