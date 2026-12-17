// 在线看番：详情页「在线观看」区块。依赖同源 /api/v1 与本地 hls.js（按需加载）。
let hlsPromise = null;

function loadHls() {
  if(window.Hls) return Promise.resolve(window.Hls);
  if(!hlsPromise) {
    hlsPromise = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = new URL("./vendor/hls.min.js", import.meta.url).href;
      script.async = true;
      script.onload = () => {
        if(window.Hls) {
          resolve(window.Hls);
        } else {
          hlsPromise = null;
          reject(new Error("hls.js 加载失败"));
        }
      };
      script.onerror = () => {
        hlsPromise = null;
        reject(new Error("hls.js 加载失败"));
      };
      document.head.appendChild(script);
    });
  }
  return hlsPromise;
}

export function mountOnline(root, {anime, request, apiBase, escape, onTrackUpdated}) {
  const controller = new AbortController();
  const {signal} = controller;
  const view = {
    rules: [], ruleId: null, view: null, binding: null, roads: [], episodes: [], road: 0,
    searchResults: [], episode: null, player: null, shellBuilt: false, playRequest: 0
  };
  const $ = selector => root.querySelector(selector);
  const read = (path, opts) => request("GET", path, opts);
  const post = (path, body, opts) => request("POST", path, {body, ...opts});
  const put = (path, body, opts) => request("PUT", path, {body, ...opts});

  function status(text, error = false) {
    if(signal.aborted) return;
    const node = $("[data-online-status]");
    if(!node) return;
    node.textContent = text || "";
    node.classList.toggle("online-error", !!error);
  }

  function safeUrl(value) {
    const text = String(value || "").trim();
    return /^https?:\/\//i.test(text) ? text : "";
  }

  function absolutePlayUrl(value) {
    const url = String(value || "");
    if(/^https?:\/\//i.test(url)) return url;
    if(/^https?:\/\//i.test(apiBase)) return new URL(apiBase).origin + url;
    return url;
  }

  function showEmpty() {
    if(!$("[data-online-empty]")) return;
    $("[data-online-empty]").hidden = false;
    $("[data-online-content]").hidden = true;
  }

  function renderShell() {
    if(view.shellBuilt) return;
    view.shellBuilt = true;
    root.innerHTML = `
      <div class="online-panel__head">
        <div>
          <h3 class="online-panel__title">在线观看</h3>
          <p class="online-panel__sub">导入规则后在站内直接播放；不下载、不落盘。播放不会修改你的追番集数。</p>
        </div>
        <div class="online-panel__links">
          <span class="online-badge">本机自用</span>
          <a class="more-link" href="#/settings/online">看番规则 →</a>
        </div>
      </div>
      <div class="online-empty" data-online-empty hidden>
        <strong>还没有导入看番规则</strong>
        <p class="hint">仓库不内置任何站点规则。请先在「看番规则」导入一份 Kazumi 格式 JSON。</p>
        <div class="online-empty__actions">
          <a class="btn btn-primary btn-sm" href="#/settings/online">去导入规则</a>
        </div>
      </div>
      <div data-online-content>
        <div class="online-toolbar">
          <button class="btn btn-primary btn-sm" type="button" data-online-auto>自动找源</button>
          <label class="online-field">规则
            <select class="input" data-online-rule aria-label="规则"></select>
          </label>
          <button class="btn btn-ghost btn-sm" type="button" data-online-search>按此规则搜</button>
          <button class="btn btn-ghost btn-sm" type="button" data-online-rules-btn>规则管理</button>
          <span class="online-toolbar__hint">自动找源会同时搜全部站点，并依次试到能播为止</span>
        </div>
        <div class="online-search">
          <label class="online-field online-field--grow">搜索词
            <input class="input" data-online-keyword value="${escape(anime.title || "")}" maxlength="100" aria-label="搜索词">
          </label>
        </div>
        <div class="online-results" data-online-results hidden></div>
        <div class="online-bound" data-online-bound hidden></div>
        <div class="online-roads" data-online-roads></div>
        <div class="online-episodes" data-online-episodes></div>
        <div class="online-player" data-online-player hidden>
          <div class="online-player__screen">
            <video data-online-video controls playsinline preload="metadata" crossorigin="use-credentials"></video>
            <button class="online-player__play" type="button" data-online-play hidden>▶ 点击播放</button>
            <div class="online-player__placeholder" data-online-placeholder>选择一集开始播放</div>
            <div class="online-fail" data-online-fail hidden>
              <strong data-online-fail-title>未找到播放地址</strong>
              <p class="hint" data-online-fail-text></p>
              <div class="online-fail__actions">
                <button class="btn btn-primary btn-sm" type="button" data-online-retry>重试</button>
                <button class="btn btn-ghost btn-sm" type="button" data-online-manual-toggle>手动贴直链</button>
                <a class="btn btn-ghost btn-sm" data-online-source target="_blank" rel="noopener noreferrer" hidden>打开源站</a>
              </div>
              <div class="online-manual" data-online-manual hidden>
                <input class="input" data-online-manual-input maxlength="2048" placeholder="粘贴 m3u8 / mp4 地址" aria-label="手动直链">
                <button class="btn btn-primary btn-sm" type="button" data-online-manual-use>使用此地址</button>
              </div>
            </div>
          </div>
          <div class="online-actions">
            <button class="btn btn-ghost btn-sm" type="button" data-online-prev>上一集</button>
            <button class="btn btn-ghost btn-sm" type="button" data-online-next>下一集</button>
            <button class="btn btn-ghost btn-sm" type="button" data-online-reparse>重新解析</button>
            <a class="btn btn-ghost btn-sm" data-online-source2 target="_blank" rel="noopener noreferrer">打开源站</a>
            <button class="btn btn-primary btn-sm" type="button" data-online-watched hidden>记为已看</button>
          </div>
          <p class="hint" data-online-save></p>
        </div>
        <p class="hint" data-online-status role="status"></p>
      </div>`;
  }

  function renderRuleOptions(selectedId) {
    const select = $("[data-online-rule]");
    if(!select) return;
    const current = selectedId ?? view.ruleId ?? (view.rules[0]?.id ?? null);
    select.innerHTML = view.rules.map(rule => `
      <option value="${rule.id}" ${rule.id === current ? "selected" : ""}>
        ${escape(rule.name)} · ${escape(rule.version)} · ${escape(rule.compat)}${rule.enabled ? "" : "（已停用）"}
      </option>`).join("");
    view.ruleId = current;
  }

  function ruleName(id) {
    return view.rules.find(rule => rule.id === Number(id))?.name || "";
  }

  function setResultsCollapsed(collapsed) {
    const box = $("[data-online-results]");
    if(!box || box.hidden) return;
    box.classList.toggle("is-collapsed", !!collapsed);
    const toggle = $("[data-online-toggle-results]");
    if(toggle) toggle.textContent = collapsed ? "展开候选" : "收起";
  }

  const VERDICT_LABEL = {smooth: "流畅", ok: "一般", slow: "偏卡", unknown: "未测"};

  function probeText(item) {
    const probe = item.probe;
    if(!probe) return "";
    if(!probe.ok) return " · 测速失败";
    const parts = [`测速 ${probe.mbps} Mbps`];
    if(probe.bitrate_mbps) parts.push(`码率 ${probe.bitrate_mbps} Mbps`);
    parts.push(VERDICT_LABEL[probe.verdict] || "");
    return " · " + parts.filter(Boolean).join(" · ");
  }

  function renderResults(items, meta) {
    const box = $("[data-online-results]");
    if(!box) return;
    view.searchResults = items || [];
    box.hidden = false;
    box.classList.remove("is-collapsed");
    const title = meta?.title || "搜索结果";
    if(!view.searchResults.length) {
      box.innerHTML = `<div class="online-results__head"><span>${escape(title)}</span><span>0 条</span></div>` +
        `<p class="online-hint">${escape(meta?.empty || "该规则没搜到这部番，换个关键词或换条规则。")}</p>`;
      return;
    }
    box.innerHTML = `<div class="online-results__head"><span>${escape(title)}</span><span>${view.searchResults.length} 条</span>` +
      `<button class="btn btn-ghost btn-sm" type="button" data-online-toggle-results>收起</button></div>` +
      view.searchResults.map((item, index) => {
        const station = item.rule_name || ruleName(item.rule_id) || meta?.fallbackName || "";
        const score = item.score != null ? ` · 匹配 ${Math.round(item.score * 100)}%` : "";
        const note = item.note ? ` · ${item.note}` : "";
        const speed = probeText(item);
        const level = item.probe?.ok ? ` is-${item.probe.verdict}` : "";
        return `
        <div class="online-result${level}">
          <div><strong>${escape(item.title)}</strong><small>${escape(station)}${score}${escape(note)}${escape(speed)} · ${escape(item.url)}</small></div>
          <button class="btn btn-ghost btn-sm" type="button" data-online-pick="${index}">${item.rule_id ? "用这个" : "选择"}</button>
        </div>`;
      }).join("");
  }

  function episodesForSeason(data) {
    const episodes = data.episodes || [];
    const first = episodes[0]?.episode_no;
    // 有些续季按全系列连续编号。只对标题一致、已完结且整季集号完整连续的条目换算。
    // 保留源站 key 和标签，避免续播记录错位或把特别篇计入正片。
    if(anime.status !== "completed" || !/第[二三四五六七八九十2-9]+季/.test(anime.title) ||
       data.binding?.entry_title !== anime.title || !(first > 1) || episodes.length !== anime.total ||
       !episodes.every((ep, i) => ep.episode_no === first + i)) return episodes;
    return episodes.map((ep, i) => ({...ep, episode_no: i + 1, label: `第 ${i + 1} 集（源站 ${ep.label}）`}));
  }

  function renderEpisodes() {
    const box = $("[data-online-episodes]");
    if(!box) return;
    if(!view.episodes.length) {
      box.innerHTML = '<p class="online-hint">没有解析到分集，可能是规则过期或条目页结构变化。</p>';
      return;
    }
    box.innerHTML = view.episodes.map(episode => `
      <button class="online-episode ${episode.key === view.episode?.key ? "is-current" : ""}
        ${episode.watched ? "is-done" : episode.position_ms > 0 ? "is-progress" : ""}" type="button"
        data-online-episode="${escape(episode.key)}" title="${escape(episode.label)}">
        ${escape(episode.episode_no ?? episode.label)}
      </button>`).join("");
  }

  function updateSourceLinks(episode) {
    const page = safeUrl(episode?.source_page);
    const url = page || safeUrl(view.binding?.entry_url);
    root.querySelectorAll("[data-online-source],[data-online-source2]").forEach(link => {
      if(url) link.href = url;
      else link.removeAttribute("href");
      link.hidden = !url;
      link.textContent = page ? "在源站看本集 ↗" : "打开源站 ↗";
    });
  }

  function renderBound() {
    const binding = view.binding;
    const bound = $("[data-online-bound]");
    if(!bound) return;
    if(!binding) {
      bound.hidden = true;
      $("[data-online-roads]").innerHTML = "";
      $("[data-online-episodes]").innerHTML = "";
      $("[data-online-player]").hidden = true;
      return;
    }
    const sourceUrl = safeUrl(binding.entry_url);
    bound.hidden = false;
    bound.innerHTML = `
      <div class="online-bound__text">当前：<strong>${escape(binding.rule_name)}</strong> · <strong>${escape(binding.entry_title)}</strong></div>
      <div class="online-bound__actions">
        <button class="btn btn-ghost btn-sm" type="button" data-online-change>换源</button>
        <button class="btn btn-ghost btn-sm" type="button" data-online-refresh>刷新分集</button>
        ${sourceUrl ? `<a class="more-link" href="${escape(sourceUrl)}" target="_blank" rel="noopener noreferrer">打开源站 ↗</a>` : ""}
      </div>`;
    updateSourceLinks(view.episode);
    const roads = $("[data-online-roads]");
    roads.innerHTML = view.roads.length > 1 ? view.roads.map(road => `
      <button class="road ${road.index === view.road ? "is-active" : ""}" type="button"
        data-online-road="${road.index}" role="tab" aria-selected="${road.index === view.road}">${escape(road.name || `线路 ${road.index + 1}`)}</button>`).join("") : "";
    renderEpisodes();
  }

  function applyView(data) {
    stopPlayer();
    $("[data-online-player]").hidden = true;
    view.view = data;
    view.binding = data.binding;
    view.roads = data.roads || [];
    view.episodes = episodesForSeason(data);
    view.road = data.binding?.road_index ?? 0;
    view.episode = null;
    if(data.binding) renderRuleOptions(data.binding.rule_id);
    renderBound();
    if(data.status === "stale") status("源站暂时不可用，当前显示上次成功读取的分集。");
    else if(data.status === "unavailable") status("源站暂时不可用，且没有可用缓存。");
    else status("");
  }

  async function loadRules() {
    try {
      const data = await read("/online/rules", {query: {page: 1, page_size: 100}, timeout: 10000});
      if(signal.aborted) return false;
      view.rules = data.items || [];
      return true;
    } catch(error) {
      if(signal.aborted) return false;
      if(error.code === 2200 || error.code === 1002 || error.code === 1100) {
        root.hidden = true;
        return false;
      }
      root.hidden = false;
      renderShell();
      status(error.message || "在线看番暂不可用", true);
      return false;
    }
  }

  async function loadView() {
    try {
      const data = await read(`/online/animes/${anime.id}`, {timeout: 30000});
      if(signal.aborted) return;
      renderShell();
      root.hidden = false;
      renderRuleOptions(view.rules.find(rule => rule.enabled && rule.compat !== "L3")?.id);
      applyView(data);
    } catch(error) {
      if(signal.aborted) return;
      if(error.code === 2200 || error.code === 1002 || error.code === 1100) {
        root.hidden = true;
        return;
      }
      renderShell();
      root.hidden = false;
      status(error.message || "在线观看数据加载失败", true);
    }
  }

  async function doSearch() {
    const keyword = ($("[data-online-keyword]")?.value || "").trim();
    const select = $("[data-online-rule]");
    const ruleId = Number(select?.value || 0);
    if(!keyword) return status("请输入搜索词", true);
    if(!ruleId) return status("还没有可用的规则", true);
    const button = $("[data-online-search]");
    if(button.disabled) return;
    button.disabled = true;
    select.disabled = true;
    view.searchResults = [];
    $("[data-online-results]").hidden = true;
    status("正在搜索…");
    try {
      const data = await post(`/online/rules/${ruleId}/search`, {keyword}, {timeout: 30000});
      if(signal.aborted) return;
      view.ruleId = ruleId;
      renderResults(data.items || [], {fallbackName: ruleName(ruleId)});
      status(`搜索完成，共 ${data.items?.length || 0} 条。`);
    } catch(error) {
      if(signal.aborted) return;
      renderResults([]);
      status(error.message || "搜索失败", true);
    } finally {
      if(button.isConnected) button.disabled = false;
      if(select.isConnected) select.disabled = false;
    }
  }

  function probeFirstEpisode(episode) {
    return post(
      `/online/animes/${anime.id}/episodes/${encodeURIComponent(episode.key)}/resolve`,
      {}, {timeout: 60000}
    ).catch(() => null);
  }

  async function autoChain(candidates) {
    const tried = new Set();
    let attempt = 0;
    for(const item of candidates) {
      if(signal.aborted) return false;
      const key = `${item.rule_id}|${item.url}`;
      if(tried.has(key)) continue;
      tried.add(key);
      attempt += 1;
      if(attempt > 4) break;
      status(`正在试第 ${attempt} 个来源：${item.rule_name} · ${item.title}`);
      let data;
      try {
        data = await put(`/online/animes/${anime.id}/binding`, {
          rule_id: item.rule_id, entry_url: item.url, entry_title: item.title
        }, {timeout: 60000});
      } catch(error) {
        if(signal.aborted) return false;
        status(`第 ${attempt} 个来源绑定失败（${error.message || "未知错误"}），换下一个…`, true);
        continue;
      }
      if(signal.aborted) return false;
      view.ruleId = item.rule_id;
      renderRuleOptions(item.rule_id);
      applyView(data);
      if(!view.episodes.length) {
        status(`第 ${attempt} 个来源没读到分集，换下一个…`, true);
        continue;
      }
      const target = view.episodes[0];
      status(`正在检查 ${item.rule_name} 第 1 集能否播放…`);
      const probe = await probeFirstEpisode(target);
      if(signal.aborted) return false;
      if(!probe?.play_url) {
        status(`第 ${attempt} 个来源第 1 集取不到播放地址，换下一个…`, true);
        continue;
      }
      await resolveEpisode(target);
      setResultsCollapsed(true);
      status(`已自动选好：${item.rule_name} · ${item.title}`);
      return true;
    }
    status("自动试过的来源都没能播放，可以从下面的列表里手动挑一个，或换个搜索词。", true);
    return false;
  }

  async function probeCandidates(items) {
    const head = items.slice(0, 4);
    if(!head.length) return items;
    status(`正在测速 ${head.length} 个来源（约 10~20 秒），挑最流畅的…`);
    const probed = new Map();
    try {
      const data = await post("/online/probe", {
        anime_id: anime.id,
        items: head.map(item => ({rule_id: item.rule_id, url: item.url, title: item.title}))
      }, {timeout: 150000});
      if(signal.aborted) return items;
      for(const row of data.results || []) probed.set(`${row.rule_id}|${row.url}`, row);
    } catch(error) {
      if(signal.aborted) return items;
      status(`测速没跑通（${error.message || "请求失败"}），改按匹配度试播。`);
      return items;
    }
    const enriched = items.map(item => ({...item, probe: probed.get(`${item.rule_id}|${item.url}`) || null}));
    // 流畅的排前面，卡源垫底；同档内先看实测带宽，再看标题匹配度。
    const rank = {smooth: 0, ok: 1, unknown: 2, slow: 3};
    const level = item => (item.probe?.ok && rank[item.probe.verdict] != null ? rank[item.probe.verdict] : 2);
    const head_sorted = enriched.slice(0, head.length).sort((a, b) => {
      if(level(a) !== level(b)) return level(a) - level(b);
      const speedA = a.probe?.mbps || 0;
      const speedB = b.probe?.mbps || 0;
      if(speedA !== speedB) return speedB - speedA;
      return (b.score || 0) - (a.score || 0);
    });
    return [...head_sorted, ...enriched.slice(head.length)];
  }

  async function autoFind() {
    const input = $("[data-online-keyword]");
    const keyword = (input?.value || "").trim() || String(anime.title || "").trim();
    if(!keyword) return status("请输入搜索词", true);
    if(input && !input.value.trim()) input.value = keyword;
    const button = $("[data-online-auto]");
    const manual = $("[data-online-search]");
    const select = $("[data-online-rule]");
    if(!button || button.disabled) return;
    button.disabled = true;
    if(manual) manual.disabled = true;
    if(select) select.disabled = true;
    view.searchResults = [];
    const box = $("[data-online-results]");
    if(box) box.hidden = true;
    status(`正在同时搜索全部站点：「${keyword}」…`);
    try {
      const data = await post("/online/search-all", {keyword, limit: 6}, {timeout: 90000});
      if(signal.aborted) return;
      const usable = (data.items || []).filter(item => item.url);
      renderResults(usable, {title: "自动找源", empty: "所有站点都没搜到这部番，换个关键词试试。"});
      if(!usable.length) {
        const blocked = (data.groups || []).filter(group => !group.ok).length;
        status(blocked ? `所有站点都没搜到（其中 ${blocked} 个站点不可用）。` : "所有站点都没搜到这部番。", true);
        return;
      }
      const alive = (data.groups || []).filter(group => group.ok).length;
      status(`共 ${alive} 个站点有结果、${usable.length} 个候选，先测速再挑源…`);
      const ranked = await probeCandidates(usable);
      if(signal.aborted) return;
      renderResults(ranked, {title: "自动找源"});
      const smooth = ranked.filter(item => item.probe?.ok && item.probe.verdict === "smooth").length;
      status(smooth ? `测速完成，${smooth} 个来源标为流畅，正在试播…` : "测速完成，没有特别流畅的源，按顺序试播…");
      await autoChain(ranked);
    } catch(error) {
      if(signal.aborted) return;
      renderResults([]);
      status(error.message || "自动找源失败", true);
    } finally {
      if(button.isConnected) button.disabled = false;
      if(manual?.isConnected) manual.disabled = false;
      if(select?.isConnected) select.disabled = false;
    }
  }

  async function pick(index) {
    const item = view.searchResults[index];
    const ruleId = Number(item?.rule_id || $("[data-online-rule]")?.value || 0);
    if(!item || !ruleId) return;
    const controls = root.querySelectorAll("[data-online-pick],[data-online-rule],[data-online-search]");
    controls.forEach(control => { control.disabled = true; });
    stopPlayer();
    $("[data-online-player]").hidden = true;
    status("正在绑定条目并读取分集…");
    try {
      const data = await put(`/online/animes/${anime.id}/binding`, {
        rule_id: ruleId, entry_url: item.url, entry_title: item.title
      }, {timeout: 40000});
      if(signal.aborted) return;
      view.ruleId = ruleId;
      renderRuleOptions(ruleId);
      renderResults([]);
      $("[data-online-results]").hidden = true;
      applyView(data);
      if(data.status === "ready") status("已绑定，分集已加载。");
    } catch(error) {
      if(signal.aborted) return;
      if(error.code === 0) {
        // 超时/网络中断时后端的同步抓取可能仍在跑并最终绑定成功，回查一次：
        // 已生效就直接加载分集，避免用户重复点「选择」；没生效再报错。
        const latest = await read(`/online/animes/${anime.id}`, {timeout: 15000}).catch(() => null);
        if(!signal.aborted && latest?.binding?.rule_id === ruleId && latest.binding.entry_url === item.url) {
          view.ruleId = ruleId;
          renderRuleOptions(ruleId);
          renderResults([]);
          $("[data-online-results]").hidden = true;
          applyView(latest);
          status("绑定已在后台完成，已为你加载分集。");
          return;
        }
      }
      status(error.message || "绑定失败", true);
    } finally {
      controls.forEach(control => { control.disabled = false; });
    }
  }

  function showPlayOverlay() {
    const overlay = $("[data-online-play]");
    if(overlay) overlay.hidden = false;
  }

  function hidePlayOverlay() {
    const overlay = $("[data-online-play]");
    if(overlay) overlay.hidden = true;
  }

  function beginPlay(state) {
    const promise = state.video.play();
    if(!promise) return;
    promise.then(() => {
      if(view.player === state) hidePlayOverlay();
    }).catch(() => {
      if(view.player === state) showPlayOverlay();
    });
  }

  function showFail(error) {
    const player = $("[data-online-player]");
    if(!player) return;
    stopPlayer();
    player.hidden = false;
    hidePlayOverlay();
    $("[data-online-placeholder]").hidden = true;
    $("[data-online-fail]").hidden = false;
    const titles = {
      2201: "规则不可用", 2202: "源站暂时不可用", 2203: "源站拒绝了请求",
      2204: "未找到播放地址", 2205: "播放请求被拒绝", 2206: "播放清单格式异常"
    };
    $("[data-online-fail-title]").textContent = titles[error.code] || "播放地址解析失败";
    const backendText = (error.message || "").trim();
    $("[data-online-fail-text]").textContent = error.code === 2204
      ? (backendText && !backendText.includes("未找到播放地址") ? backendText + " " : "")
        + "部分线路需要使用源站播放器。可以打开源站、切换规则，或手动粘贴 m3u8/mp4 地址。"
      : (error.message || "请稍后重试，或打开源站查看。");
    $("[data-online-manual]").hidden = true;
    status("");
  }

  function stopPlayer() {
    view.playRequest++;
    const state = view.player;
    if(!state) return;
    view.player = null;
    remember(state);
    void savePosition(state);
    state.video.onloadedmetadata = state.video.ontimeupdate = state.video.onseeked = null;
    state.video.onplaying = state.video.onpause = state.video.onended = state.video.onerror = null;
    hidePlayOverlay();
    if(state.hls) {
      state.hls.destroy();
      state.hls = null;
    }
    state.video.pause();
    state.video.removeAttribute("src");
    state.video.load();
  }

  function remember(state, periodic = false) {
    if(!state?.ready || !Number.isFinite(state.video.currentTime)) return;
    const position = Math.max(0, Math.round(state.video.currentTime * 1000));
    if(Math.abs(position - state.desired) < (periodic ? 5000 : 100)) return;
    state.desired = position;
    void savePosition(state);
  }

  async function savePosition(state) {
    if(!state.ready || state.saving || state.blocked || state.desired === state.saved) return;
    state.saving = true;
    const duration = Number.isFinite(state.video.duration) ? Math.round(state.video.duration * 1000) : null;
    try {
      const saved = await put(
        `/online/animes/${anime.id}/episodes/${encodeURIComponent(state.episode.key)}/progress`,
        {rule_id: state.ruleId, position_ms: state.desired, duration_ms: duration, revision: state.episode.revision || 0},
        {timeout: 15000, keepalive: true}
      );
      Object.assign(state.episode, {
        position_ms: saved.position_ms, duration_ms: saved.duration_ms, revision: saved.revision,
        watched: !!(saved.duration_ms && saved.position_ms >= saved.duration_ms * 0.95)
      });
      state.saved = saved.position_ms;
      if(view.player === state && !signal.aborted) {
        $("[data-online-save]").textContent = "";
        renderEpisodes();
      }
    } catch(error) {
      state.blocked = error.code === 1003;
      if(view.player === state && !signal.aborted) {
        $("[data-online-save]").textContent = error.message || "进度保存失败";
      }
      return;
    } finally {
      state.saving = false;
    }
    if(state.desired !== state.saved) void savePosition(state);
  }

  async function startPlayer(data, episode, requestId, renewed) {
    const player = $("[data-online-player]");
    const video = $("[data-online-video]");
    const nativeHls = !!video.canPlayType("application/vnd.apple.mpegurl")
      && /safari/i.test(navigator.userAgent) && !/chrome|chromium|edg/i.test(navigator.userAgent);
    if(data.play_type === "hls" && !nativeHls && !(window.Hls && Hls.isSupported())) {
      try {
        await loadHls();
      } catch {
        if(requestId !== view.playRequest) return;
        showFail({code: 2206, message: "播放器加载失败，请刷新重试。"});
        return;
      }
    }
    if(requestId !== view.playRequest) return;
    player.hidden = false;
    showPlayOverlay();
    $("[data-online-placeholder]").hidden = true;
    $("[data-online-fail]").hidden = true;
    const playUrl = absolutePlayUrl(data.play_url);
    const state = {
      episode, video, ruleId: view.binding.rule_id, hls: null, ready: false, saving: false, blocked: false,
      saved: episode.position_ms || 0, desired: episode.position_ms || 0
    };
    view.player = state;
    function renewExpired(code) {
      if(renewed || data.resolved_by === "manual" || view.player !== state) return false;
      if(code !== 410 && !(Date.parse(data.expires_at) <= Date.now())) return false;
      void resolveEpisode(episode, null, true, true);
      return true;
    }
    if(data.play_type === "hls") {
      if(window.Hls && Hls.isSupported()) {
        const hls = new Hls({enableWorker: true, xhrSetup(xhr) { xhr.withCredentials = true; }});
        hls.on(Hls.Events.ERROR, (_event, detail) => {
          if(view.player !== state || renewExpired(detail.response?.code)) return;
          if(detail.fatal) showFail({code: 2206, message: "播放失败，请重新解析或切换线路。"});
        });
        hls.loadSource(playUrl);
        hls.attachMedia(video);
        state.hls = hls;
      } else if(nativeHls) {
        video.src = playUrl;
      } else {
        showFail({code: 2206, message: "当前浏览器不支持 HLS，请用 Chrome/Edge。"});
        return;
      }
    } else {
      video.src = playUrl;
    }
    video.onloadedmetadata = () => {
      if(view.player !== state || state.ready) return;
      const duration = Number.isFinite(video.duration) ? video.duration : episode.duration_ms / 1000;
      if(state.saved > 5000 && (!duration || state.saved / 1000 < duration - 10)) {
        video.currentTime = state.saved / 1000;
      }
      state.ready = true;
      beginPlay(state);
    };
    video.ontimeupdate = () => remember(state, true);
    video.onseeked = () => remember(state);
    video.onplaying = () => { if(view.player === state) hidePlayOverlay(); };
    video.onpause = () => {
      remember(state);
      if(view.player === state && state.ready && !video.ended) showPlayOverlay();
    };
    video.onended = () => remember(state);
    video.onerror = () => {
      if(view.player === state && !renewExpired()) showFail({code: 2204, message: "当前线路无法加载视频，请换一条线路。"});
    };
    updateWatchedButton();
  }

  async function resolveEpisode(episode, manualUrl, refresh = false, renewed = false) {
    if(!episode) return;
    stopPlayer();
    const requestId = view.playRequest;
    view.episode = episode;
    updateSourceLinks(episode);
    $("[data-online-manual-input]").value = "";
    $("[data-online-manual]").hidden = true;
    renderEpisodes();
    const player = $("[data-online-player]");
    player.hidden = false;
    hidePlayOverlay();
    $("[data-online-placeholder]").hidden = false;
    $("[data-online-placeholder]").textContent = "正在解析播放地址…";
    $("[data-online-fail]").hidden = true;
    $("[data-online-save]").textContent = "";
    status(renewed ? "播放地址已过期，正在重新获取…" : "正在解析播放地址…");
    updateWatchedButton();
    try {
      const data = await post(
        `/online/animes/${anime.id}/episodes/${encodeURIComponent(episode.key)}/resolve`,
        manualUrl ? {manual_url: manualUrl} : {refresh},
        {timeout: 60000}
      );
      if(signal.aborted || requestId !== view.playRequest) return;
      let target = episode;
      if(data.fallback) {
        // 后端在当前线路取不到地址时已自动换线，这里把界面切到实际生效的线路。
        const from = data.fallback.from_name || `线路 ${data.fallback.from + 1}`;
        const to = data.fallback.to_name || `线路 ${data.fallback.to + 1}`;
        const fresh = await read(`/online/animes/${anime.id}`, {query: {road: data.fallback.to}, timeout: 30000});
        if(signal.aborted || requestId !== view.playRequest) return;
        view.road = data.fallback.to;
        view.view = fresh;
        view.binding = fresh.binding;
        view.roads = fresh.roads || view.roads;
        view.episodes = episodesForSeason(fresh);
        renderBound();
        target = view.episodes.find(item => String(item.key) === String(episode.key)) || episode;
        view.episode = target;
        updateSourceLinks(target);
        renderEpisodes();
        status(`${from} 取不到播放地址，已自动切到 ${to}。`);
      }
      $("[data-online-placeholder]").hidden = true;
      if(!data.fallback) status("");
      await startPlayer(data, target, requestId, renewed);
    } catch(error) {
      if(signal.aborted || requestId !== view.playRequest) return;
      showFail(error);
    }
  }

  function episodeIndex() {
    return view.episodes.findIndex(episode => episode.key === view.episode?.key);
  }

  function updateWatchedButton() {
    const button = $("[data-online-watched]");
    if(!button) return;
    const eligible = !!anime.trackId && ["wanted", "watching"].includes(anime.track) &&
      view.episode?.episode_no != null && view.episode.episode_no === anime.watched + 1;
    button.hidden = !eligible;
  }

  async function markWatched() {
    if(!view.episode || !anime.trackId) return;
    const episode = view.episode.episode_no;
    const trackId = anime.trackId;
    const button = $("[data-online-watched]");
    button.disabled = true;
    try {
      const track = await read(`/tracks/${trackId}`);
      if(!["wanted", "watching"].includes(track.status) || track.watched_episodes + 1 !== episode) {
        onTrackUpdated(track);
        updateWatchedButton();
        return status("追番记录已更新，请按当前进度选择下一集。");
      }
      const updated = await request("PATCH", `/tracks/${trackId}`, {
        body: {watched_episodes: episode, version: track.version}
      });
      onTrackUpdated(updated);
      updateWatchedButton();
      status(`已记为看到第 ${episode} 集。`);
    } catch(error) {
      status(error.message || "追番进度保存失败", true);
    } finally {
      if(button.isConnected) button.disabled = false;
    }
  }

  async function refreshBinding() {
    try {
      const data = await read(`/online/animes/${anime.id}`, {query: {refresh: 1}, timeout: 40000});
      if(signal.aborted) return;
      stopPlayer();
      applyView(data);
      status(data.status === "ready" ? "分集已刷新。" : "源站暂时不可用，保留上次结果。");
    } catch(error) {
      if(!signal.aborted) status(error.message || "刷新分集失败", true);
    }
  }

  async function switchRoad(index) {
    stopPlayer();
    const requestId = view.playRequest;
    $("[data-online-player]").hidden = true;
    status("正在切换线路…");
    try {
      const data = await read(`/online/animes/${anime.id}`, {query: {road: index}, timeout: 30000});
      if(signal.aborted || requestId !== view.playRequest) return;
      applyView(data);
      updateWatchedButton();
    } catch(error) {
      if(!signal.aborted && requestId === view.playRequest) status(error.message || "切换线路失败", true);
    }
  }

  root.addEventListener("click", async event => {
    const button = event.target.closest("button, a");
    if(!button) return;
    if(button.matches("[data-online-rules-btn]")) {
      location.hash = "#/settings/online";
      return;
    }
    if(button.matches("[data-online-auto]")) return autoFind();
    if(button.matches("[data-online-toggle-results]")) {
      setResultsCollapsed(!$("[data-online-results]")?.classList.contains("is-collapsed"));
      return;
    }
    if(button.matches("[data-online-search]")) return doSearch();
    if(button.matches("[data-online-play]")) {
      if(view.player) beginPlay(view.player);
      return;
    }
    if(button.dataset.onlinePick != null) return pick(Number(button.dataset.onlinePick));
    if(button.dataset.onlineEpisode != null) {
      return resolveEpisode(view.episodes.find(episode => String(episode.key) === button.dataset.onlineEpisode));
    }
    if(button.dataset.onlineRoad != null) return switchRoad(Number(button.dataset.onlineRoad));
    if(button.matches("[data-online-change]")) {
      status("搜索并选择新的条目即可换源。");
      const input = $("[data-online-keyword]");
      if(input) input.focus();
      return;
    }
    if(button.matches("[data-online-refresh]")) return refreshBinding();
    if(button.matches("[data-online-retry], [data-online-reparse]")) {
      return resolveEpisode(view.episode, null, true);
    }
    if(button.matches("[data-online-manual-toggle]")) {
      const box = $("[data-online-manual]");
      box.hidden = !box.hidden;
      if(!box.hidden) $("[data-online-manual-input]").focus();
      return;
    }
    if(button.matches("[data-online-manual-use]")) {
      const value = ($("[data-online-manual-input]")?.value || "").trim();
      if(!value) return status("请先粘贴播放地址", true);
      return resolveEpisode(view.episode, value);
    }
    if(button.matches("[data-online-prev], [data-online-next]")) {
      const index = episodeIndex();
      const next = button.matches("[data-online-prev]") ? index - 1 : index + 1;
      if(index >= 0 && view.episodes[next]) return resolveEpisode(view.episodes[next]);
      return;
    }
    if(button.matches("[data-online-watched]")) return markWatched();
  }, {signal});

  root.addEventListener("change", event => {
    if(event.target.matches("[data-online-rule]")) {
      view.ruleId = Number(event.target.value);
      view.searchResults = [];
      $("[data-online-results]").hidden = true;
      status("");
    }
  }, {signal});

  root.addEventListener("keydown", event => {
    if(event.key === "Enter" && !event.isComposing && event.target.matches("[data-online-keyword]")) {
      event.preventDefault();
      void autoFind();
    }
  }, {signal});

  document.addEventListener("visibilitychange", () => {
    if(document.visibilityState === "hidden") remember(view.player);
  }, {signal});
  window.addEventListener("pagehide", () => {
    if(view.player) {
      remember(view.player);
      void savePosition(view.player);
    }
  }, {signal});

  (async () => {
    const ok = await loadRules();
    if(!ok) return;
    if(!view.rules.length) {
      renderShell();
      root.hidden = false;
      showEmpty();
      return;
    }
    await loadView();
  })();

  return () => {
    stopPlayer();
    controller.abort();
  };
}
