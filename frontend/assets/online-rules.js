// 看番规则页：导入、启停、测试、查看、删除。仅部署者可写；后端负责权限。
export function mountOnlineRules(root, {request, escape}) {
  const controller = new AbortController();
  const {signal} = controller;
  const state = {rules: [], modal: null};

  const read = (path, opts) => request("GET", path, opts);
  const post = (path, body, opts) => request("POST", path, {body, ...opts});
  const patch = (path, body, opts) => request("PATCH", path, {body, ...opts});
  const del = (path, opts) => request("DELETE", path, opts);

  function status(text, error = false) {
    if(signal.aborted) return;
    const node = root.querySelector("[data-rule-status]");
    if(!node) return;
    node.textContent = text || "";
    node.classList.toggle("online-error", !!error);
  }

  function policyError(error) {
    if(error.code === 1002 || error.code === 1100) {
      root.hidden = false;
      root.innerHTML = `<div class="empty" style="margin-top:60px">
        <h4>页面不存在</h4><p>看番规则仅部署者可见。</p>
        <a class="btn btn-primary" href="#/me">返回个人中心</a></div>`;
      return true;
    }
    if(error.code === 2200) {
      root.hidden = false;
      root.innerHTML = `<div class="empty" style="margin-top:60px">
        <h4>在线看番未启用</h4><p>请在服务端配置 <code>ONLINE_ENABLED</code> 后重启。</p>
        <a class="btn btn-primary" href="#/">返回首页</a></div>`;
      return true;
    }
    return false;
  }

  function levelBadge(level) {
    const text = {
      L2: "L2 可播放", L1: "L1 需手动直链", L3: "L3 不支持"
    }[level] || level || "L3";
    const cls = level === "L2" ? "level--l2" : level === "L1" ? "level--l1" : "level--l3";
    return `<span class="level ${cls}">${escape(text)}</span>`;
  }

  function renderList() {
    const enabled = state.rules.filter(rule => rule.enabled).length;
    const unsupported = state.rules.filter(rule => rule.compat === "L3").length;
    const summary = root.querySelector("[data-rule-summary]");
    if(summary) {
      summary.innerHTML = `<span>共 <strong>${state.rules.length}</strong> 条</span>
        <span>启用 <strong>${enabled}</strong> 条</span>
        <span>不支持 <strong>${unsupported}</strong> 条</span>`;
    }
    const list = root.querySelector("[data-rule-list]");
    if(!list) return;
    if(!state.rules.length) {
      list.innerHTML = `<div class="online-empty"><strong>还没有导入规则</strong>
        <p class="hint">仓库不内置任何站点规则。导入一份 Kazumi 格式 JSON 后即可使用。</p>
        <div class="online-empty__actions"><button class="btn btn-primary btn-sm" type="button" data-rule-import>导入规则</button></div></div>`;
      return;
    }
    list.innerHTML = state.rules.map(rule => {
      const lastTest = rule.last_test;
      const testText = lastTest
        ? (lastTest.ok
          ? `最近测试成功${lastTest.at ? " · " + new Date(lastTest.at).toLocaleString("zh-CN") : ""}`
          : `最近测试失败：${lastTest.message || "源站不可用"}`)
        : "未测试";
      return `
      <article class="rule-card">
        <div class="rule-card__main">
          <div class="rule-card__name">${escape(rule.name)} ${levelBadge(rule.compat)}</div>
          <div class="rule-card__meta">
            <span>${escape(rule.version)}</span>
            <span>${escape(rule.domain || "未知域名")}</span>
            <span>${rule.enabled ? "已启用" : "已停用"}</span>
            <span>${escape(testText)}</span>
          </div>
        </div>
        <label class="switch" aria-label="启用 ${escape(rule.name)}">
          <input type="checkbox" data-rule-enabled="${rule.id}" ${rule.enabled ? "checked" : ""}>
          <span></span>
        </label>
        <div class="rule-card__actions">
          <button class="btn btn-ghost btn-sm" type="button" data-rule-test="${rule.id}" ${rule.compat === "L3" ? "disabled" : ""}>测试</button>
          <button class="btn btn-ghost btn-sm" type="button" data-rule-view="${rule.id}">查看</button>
          <button class="btn btn-ghost btn-sm" type="button" data-rule-delete="${rule.id}">删除</button>
        </div>
      </article>`;
    }).join("");
  }

  function shell() {
    root.innerHTML = `
      <div class="rules-head">
        <div>
          <h1>看番规则</h1>
          <p class="hint">仅部署者可见。仓库不内置任何站点规则；规则由你导入、启用与维护，失效时请更新或删除。</p>
        </div>
        <button class="btn btn-primary" type="button" data-rule-import>导入规则</button>
      </div>
      <div class="rules-summary" data-rule-summary></div>
      <div class="rule-list" data-rule-list></div>
      <p class="hint" data-rule-status role="status"></p>
      <div class="rules-note">
        <p><strong>规则从哪来：</strong>自己编写或从你信任的来源获取 Kazumi 规则 JSON，导入后只在本机使用。</p>
        <p><strong>本期兼容：</strong>Kazumi XPath 模式（搜索 + 分集）；视频地址靠扩展字段 <code>videoURL</code>、整页嗅探或手动直链三层兜底。API 模式与需要 WebView 的站点本期不支持。</p>
        <p><strong>合规提示：</strong>仅用于个人学习与自用；不要导入或传播侵权内容；不要将本站公开部署为在线影视站。</p>
      </div>
      <div class="online-modal" data-rule-modal hidden>
        <div class="online-modal__backdrop" data-rule-modal-close></div>
        <div class="online-modal__panel" role="dialog" aria-modal="true" aria-labelledby="ruleModalTitle">
          <div class="online-modal__head">
            <h3 id="ruleModalTitle" data-rule-modal-title></h3>
            <button class="online-modal__close" type="button" data-rule-modal-close aria-label="关闭">✕</button>
          </div>
          <div data-rule-modal-body></div>
          <div class="online-modal__foot" data-rule-modal-foot></div>
        </div>
      </div>`;
  }

  function openModal(title, body, foot) {
    const modal = root.querySelector("[data-rule-modal]");
    if(!modal) return;
    root.querySelector("[data-rule-modal-title]").textContent = title;
    root.querySelector("[data-rule-modal-body]").innerHTML = body;
    root.querySelector("[data-rule-modal-foot]").innerHTML = foot;
    modal.hidden = false;
  }

  function closeModal() {
    const modal = root.querySelector("[data-rule-modal]");
    if(modal) modal.hidden = true;
    state.modal = null;
  }

  function openImport() {
    state.modal = "import";
    openModal(
      "导入规则",
      `<p class="hint">粘贴 Kazumi 规则 JSON（单条或数组），或上传 <code>.json</code> 文件。单条 ≤ 256 KB。</p>
       <textarea class="input rule-editor" data-rule-json aria-label="规则 JSON" placeholder="在此粘贴 Kazumi 规则 JSON（单条或数组）"></textarea>
       <div class="online-modal__row">
         <input type="file" accept=".json,application/json" data-rule-file aria-label="选择规则文件">
         <span class="hint">也可以直接粘贴</span>
       </div>
       <div class="import-report" data-rule-report>等待校验…</div>`,
      `<button class="btn btn-ghost" type="button" data-rule-modal-close>取消</button>
       <button class="btn btn-primary" type="button" data-rule-import-confirm>校验并导入</button>`
    );
  }

  async function confirmImport() {
    const text = (root.querySelector("[data-rule-json]")?.value || "").trim();
    const report = root.querySelector("[data-rule-report]");
    if(!text) {
      report.innerHTML = '<div><span class="bad">失败</span> 请先粘贴规则 JSON 或选择 .json 文件</div>';
      return;
    }
    let parsed;
    try {
      parsed = JSON.parse(text);
    } catch(error) {
      report.innerHTML = `<div><span class="bad">失败</span> JSON 不合法：${escape(error.message)}</div>`;
      return;
    }
    const rules = Array.isArray(parsed) ? parsed : [parsed];
    report.innerHTML = '<div>正在校验并导入…</div>';
    try {
      const result = await post("/online/rules/import", {rules}, {timeout: 30000});
      const failures = (result.failed || []).map(item =>
        `<div><span class="bad">失败</span> 第 ${item.index + 1} 条 ${escape(item.name || "")}：${escape(item.message)}</div>`
      ).join("");
      report.innerHTML = `<div><span class="ok">成功</span> 新增 ${result.imported} 条，更新 ${result.updated} 条</div>${failures}`;
      await loadList(true);
    } catch(error) {
      report.innerHTML = `<div><span class="bad">失败</span> ${escape(error.message || "导入失败")}</div>`;
    }
  }

  function openTest(rule) {
    state.modal = "test";
    openModal(
      `测试规则 · ${rule.name}`,
      `<div class="online-field"><label>关键词</label>
         <input class="input" data-rule-test-keyword value="测试" maxlength="100" aria-label="测试关键词"></div>
       <div data-rule-test-result></div>`,
      `<button class="btn btn-ghost" type="button" data-rule-modal-close>取消</button>
       <button class="btn btn-primary" type="button" data-rule-test-confirm="${rule.id}">测试</button>`
    );
  }

  async function confirmTest(ruleId) {
    const keyword = (root.querySelector("[data-rule-test-keyword]")?.value || "").trim();
    const box = root.querySelector("[data-rule-test-result]");
    if(!keyword) { box.innerHTML = '<p class="hint">请输入关键词</p>'; return; }
    box.innerHTML = '<p class="hint">正在测试…</p>';
    try {
      const data = await post(`/online/rules/${ruleId}/test`, {keyword}, {timeout: 30000});
      const items = data.items || [];
      box.innerHTML = `<p class="hint">耗时 ${data.elapsed_ms} ms，共 ${items.length} 条</p>` +
        (items.length ? `<ul class="rule-test-list">${items.map(item =>
          `<li><strong>${escape(item.title)}</strong><br><span class="hint">${escape(item.url)}</span></li>`
        ).join("")}</ul>` : '<p class="hint">没有搜到结果。</p>');
    } catch(error) {
      box.innerHTML = `<p class="online-error">${escape(error.message || "测试失败")}</p>`;
    }
  }

  async function openView(rule) {
    state.modal = "view";
    openModal(`查看规则 · ${rule.name}`, '<p class="hint">正在读取…</p>', '<button class="btn btn-ghost" type="button" data-rule-modal-close>关闭</button>');
    try {
      const data = await read(`/online/rules/${rule.id}`, {timeout: 10000});
      const body = root.querySelector("[data-rule-modal-body]");
      if(body) body.innerHTML = `<pre class="rule-preview">${escape(data.config || "")}</pre>`;
    } catch(error) {
      const body = root.querySelector("[data-rule-modal-body]");
      if(body) body.innerHTML = `<p class="online-error">${escape(error.message || "读取失败")}</p>`;
    }
  }

  async function toggleRule(ruleId, enabled, input) {
    try {
      await patch(`/online/rules/${ruleId}`, {enabled}, {timeout: 10000});
      const rule = state.rules.find(item => item.id === ruleId);
      if(rule) rule.enabled = enabled;
      renderList();
      status(enabled ? "规则已启用。" : "规则已停用；已绑定番剧仍可查看缓存分集。");
    } catch(error) {
      if(input) input.checked = !enabled;
      status(error.message || "操作失败", true);
    }
  }

  async function deleteRule(rule) {
    if(!window.confirm(`确认删除规则「${rule.name}」？该规则下的绑定与进度会一起清理。`)) return;
    try {
      await del(`/online/rules/${rule.id}`, {timeout: 10000});
      await loadList(true);
      status("规则已删除。");
    } catch(error) {
      status(error.message || "删除失败", true);
    }
  }

  async function loadList(silent = false) {
    try {
      const data = await read("/online/rules", {query: {page: 1, page_size: 100}, timeout: 10000});
      if(signal.aborted) return;
      state.rules = data.items || [];
      if(!root.querySelector("[data-rule-list]")) shell();
      root.hidden = false;
      renderList();
      if(!silent) status("");
    } catch(error) {
      if(signal.aborted) return;
      if(policyError(error)) return;
      if(!root.querySelector("[data-rule-list]")) shell();
      root.hidden = false;
      renderList();
      status(error.message || "加载规则失败", true);
    }
  }

  root.addEventListener("click", async event => {
    if(event.target.closest("[data-rule-modal-close]")) return closeModal();
    const button = event.target.closest("button, a");
    if(!button) return;
    if(button.matches("[data-rule-import]")) return openImport();
    if(button.matches("[data-rule-import-confirm]")) return confirmImport();
    if(button.dataset.ruleTest != null) {
      const rule = state.rules.find(item => item.id === Number(button.dataset.ruleTest));
      return rule && openTest(rule);
    }
    if(button.dataset.ruleTestConfirm != null) return confirmTest(Number(button.dataset.ruleTestConfirm));
    if(button.dataset.ruleView != null) {
      const rule = state.rules.find(item => item.id === Number(button.dataset.ruleView));
      return rule && openView(rule);
    }
    if(button.dataset.ruleDelete != null) {
      const rule = state.rules.find(item => item.id === Number(button.dataset.ruleDelete));
      return rule && deleteRule(rule);
    }
    if(button.matches("[data-rule-retry]")) return loadList();
  }, {signal});

  root.addEventListener("change", async event => {
    const input = event.target;
    if(input.matches("[data-rule-enabled]")) {
      return toggleRule(Number(input.dataset.ruleEnabled), input.checked, input);
    }
    if(input.matches("[data-rule-file]")) {
      const file = input.files && input.files[0];
      if(!file) return;
      if(file.size > 1024 * 1024) {
        const report = root.querySelector("[data-rule-report]");
        if(report) report.innerHTML = '<div><span class="bad">失败</span> 文件超过 1 MB</div>';
        return;
      }
      const reader = new FileReader();
      reader.onload = () => {
        const target = root.querySelector("[data-rule-json]");
        if(target) target.value = String(reader.result || "");
      };
      reader.readAsText(file, "utf-8");
    }
  }, {signal});

  document.addEventListener("keydown", event => {
    if(event.key === "Escape") closeModal();
  }, {signal});

  (async () => {
    shell();
    // shell() 后 data-rule-import 才存在；loadList 失败时保留重试入口。
    try {
      const data = await read("/online/rules", {query: {page: 1, page_size: 100}, timeout: 10000});
      if(signal.aborted) return;
      state.rules = data.items || [];
      root.hidden = false;
      renderList();
    } catch(error) {
      if(signal.aborted) return;
      if(policyError(error)) return;
      root.hidden = false;
      renderList();
      status(error.message || "加载规则失败", true);
      const list = root.querySelector("[data-rule-list]");
      if(list) list.insertAdjacentHTML("beforeend", '<div class="online-empty"><strong>加载失败</strong><div class="online-empty__actions"><button class="btn btn-primary btn-sm" type="button" data-rule-retry>重试</button></div></div>');
    }
  })();

  return () => controller.abort();
}
