// 个人媒体库只在真实番剧详情页挂载。
export function mountMedia(root, {anime, request, apiBase, escape, onTrackUpdated}) {
  const base = "/media/animes/" + anime.id;
  const controller = new AbortController();
  const {signal} = controller;
  const view = {library:null, resources:null, scan:null, player:null};
  const read = (path, opts) => request("GET", path, opts);
  const write = (path, body, opts) => request("PUT", path, {body, ...opts});
  const $ = selector => root.querySelector(selector);
  const guard = callback => { if(!signal.aborted) callback(); };
  const message = (content, error = false) => guard(()=>{
    const status = $("[data-media-status]");
    status.textContent = content;
    status.classList.toggle("media-error", error);
  });

  function refreshLibrary() {
    return read(base).then(library=>{
      view.library = library;
      guard(renderEpisodes);
    });
  }

  function renderEpisodes() {
    const list = $("[data-media-episodes]");
    list.innerHTML = view.library.episodes.map(ep=>`
      <button class="btn btn-ghost btn-sm media-episode" type="button" data-media-episode="${ep.id}"
        aria-pressed="${ep.id === view.player?.episode.id}" ${ep.available ? "" : "disabled"}>
        第 ${ep.episode_no} 集${ep.available ? "" : " · 文件不可用"}
      </button>`).join("") || '<p class="hint">暂无可播放剧集。下载完成后可扫描并入库。</p>';
    const next = $("[data-media-next]");
    if(next) next.disabled = !nextEpisode();
    if(view.resources) renderResources();
  }

  function bytes(value) {
    if(value == null) return "";
    const unit = value >= 1024 ** 3 ? "GB" : "MB";
    return (value / 1024 ** (unit === "GB" ? 3 : 2)).toFixed(1) + " " + unit;
  }

  function renderResources() {
    const data = view.resources;
    const known = new Map();
    const collections = [], unnumbered = [];
    for(const release of data.items) {
      const episode = release.episode_no;
      if(release.collection) collections.push(release);
      else if(!episode) unnumbered.push(release);
      else {
        if(!known.has(episode)) known.set(episode, []);
        known.get(episode).push(release);
      }
    }
    const ready = new Set(view.library.episodes.filter(ep=>ep.available).map(ep=>ep.episode_no));
    const sections = [...known.keys()].sort((a,b)=>a-b).map(n=>[
      `第 ${n} 集 · ${ready.has(n) ? "已入库" : "尚未入库"}`, known.get(n)
    ]);
    if(collections.length) sections.push(["合集", collections]);
    if(unnumbered.length) sections.push(["集数待确认", unnumbered]);

    const labels = {
      unbound:"录入对应的蜜柑计划番剧页或公开 RSS 后可查看下载资源。",
      stale:"蜜柑计划暂时不可用，正在显示上次成功读取的资源。",
      unavailable:"暂时无法读取蜜柑计划。可打开来源页查看。",
      ready: data.items.length ? "" : "该订阅暂无可展示的资源。"
    };
    const groups = sections.map(([label, releases])=>`
      <section class="media-release-group">
        <h4>${escape(label)}</h4>
        <ul>${releases.map(r=>`<li>
          <div><strong>${escape(r.title)}</strong>
            <small>${escape([r.group,bytes(r.size_bytes),r.published_at &&
              new Date(r.published_at).toLocaleString("zh-CN")].filter(Boolean).join(" · "))}</small>
          </div>
          <a class="btn btn-ghost btn-sm" target="_blank" rel="noopener noreferrer"
            href="${escape(r.torrent_url)}">下载种子</a>
        </li>`).join("")}</ul>
      </section>`).join("");
    $("[data-media-resources]").innerHTML = `${labels[data.status] ? `<p class="hint">${escape(labels[data.status])}</p>` : ""}
      ${data.search_url || data.page_url ? `<a class="more-link" target="_blank" rel="noopener noreferrer"
        href="${escape(data.search_url || data.page_url)}">在蜜柑计划查看 ↗</a>` : ""}
      ${data.rss_url ? `<a class="more-link" target="_blank" rel="noopener noreferrer"
        href="${escape(data.rss_url)}">公开 RSS ↗</a>` : ""}${groups}`;
  }

  async function loadResources() {
    try {
      const data = await read(base + "/resources", {timeout:35000});
      guard(()=>{ view.resources = data; renderResources(); });
    } catch(e) {
      guard(()=>{ $("[data-media-resources]").textContent = e.message || "读取下载资源失败"; });
    }
  }

  async function bindSource(source) {
    await write(base + "/source", {source});
    await refreshLibrary();
    if(signal.aborted) return;
    $("[data-media-source] [name=source]").value = view.library.mikan_id ?? "";
    $("[data-media-search-results]").replaceChildren();
    message("蜜柑计划来源已绑定。");
    await loadResources();
  }

  async function findSource() {
    const button = $("[data-media-find]");
    const panel = $("[data-media-search-results]");
    if(button.disabled) return;
    button.disabled = true;
    panel.textContent = "正在蜜柑计划查找这部番…";
    try {
      const data = await request("POST", base + "/source/discover", {timeout:35000});
      if(signal.aborted) return;
      if(data.mikan_id) {
        await refreshLibrary();
        if(signal.aborted) return;
        $("[data-media-source] [name=source]").value = view.library.mikan_id ?? "";
        panel.textContent = data.status === "matched" ? "已自动绑定蜜柑计划来源。" : "已绑定蜜柑计划来源。";
        await loadResources();
      } else {
        const notes = {
          choose:"请选择正确的番剧或季度。",
          not_found:"没有找到这部番的来源，可前往蜜柑计划搜索或手动补录。",
          unavailable:"暂时无法查询蜜柑计划，可以重试或手动补录。"
        };
        panel.innerHTML = `<p class="hint">${escape(notes[data.status] || "")}</p>
          ${data.candidates.map(row=>`<div class="media-candidate">
            <a class="more-link" target="_blank" rel="noopener noreferrer"
              href="${escape(row.page_url)}">${escape(row.title)} ↗</a>
            <button type="button" class="btn btn-ghost btn-sm" data-media-use="${row.mikan_id}">使用这个来源</button>
          </div>`).join("")}
          <a class="more-link" target="_blank" rel="noopener noreferrer"
            href="${escape(data.search_url)}">在蜜柑计划搜索 ↗</a>`;
      }
    } catch(e) {
      if(!signal.aborted) panel.textContent = e.message || "查找失败，请重试。";
    } finally {
      button.disabled = false;
    }
  }

  async function scan(page = 1) {
    const button = $("[data-media-scan]");
    button.disabled = true;
    message("正在检查本地视频，首次扫描可能需要一些时间…");
    try {
      const data = await read(base + "/candidates", {query:{page}, timeout:180000});
      guard(()=>{
        view.scan = data;
        const maxEpisode = Math.min(anime.total || 100000, 100000);
        $("[data-media-candidates]").innerHTML = data.items.map((file, index)=>`
          <form class="media-candidate" data-media-candidate="${index}">
            <div><strong>${escape(file.file_name)}</strong><small>${escape([
              bytes(file.size_bytes), file.collection ? "疑似合集，请手动指定单集" :
              file.suggested_anime ? `建议关联：${file.suggested_anime}${file.suggested_episode ? " · 第 " + file.suggested_episode + " 集" : ""}`
                : "未识别番剧，请核对后确认",
              file.assigned_anime_id === anime.id ? `已关联第 ${file.assigned_episode} 集` :
              file.assigned_anime_id ? "已关联其他番剧" : ""
            ].filter(Boolean).join(" · "))}</small></div>
            <label>集数<input class="input" name="episode" type="number" required min="1" max="${maxEpisode}"
              value="${file.suggested_episode ?? (file.assigned_anime_id === anime.id ? file.assigned_episode : "")}"></label>
            <button type="submit" class="btn btn-primary btn-sm">确认入库</button>
          </form>`).join("") || '<p class="hint">该目录未发现已完成的 MP4 文件。</p>';
        if(data.total > data.page_size) {
          $("[data-media-candidates]").insertAdjacentHTML("beforeend", `<div class="media-pages">
            <button class="btn btn-ghost btn-sm" type="button" data-media-page="${data.page - 1}" ${data.page <= 1 ? "disabled" : ""}>上一页</button>
            <span>第 ${data.page} 页</span>
            <button class="btn btn-ghost btn-sm" type="button" data-media-page="${data.page + 1}" ${data.page * data.page_size >= data.total ? "disabled" : ""}>下一页</button>
          </div>`);
        }
        message(`扫描完成，共 ${data.total} 个候选。`);
      });
    } catch(e) {
      message(e.message || "扫描失败", true);
    } finally {
      button.disabled = false;
    }
  }

  async function savePosition(state) {
    if(!state.ready || state.saving || state.blocked || state.desired === state.saved) return;
    const position = state.desired;
    state.saving = true;
    try {
      const saved = await write("/media/episodes/" + state.episode.id + "/progress", {
        position_ms:position, revision:state.episode.revision
      }, {keepalive:true});
      Object.assign(state.episode, saved);
      state.saved = position;
      if(view.player === state && !signal.aborted) $("[data-media-save-status]").textContent = "";
    } catch(e) {
      state.blocked = e.code === 1003;
      if(view.player === state && !signal.aborted) {
        $("[data-media-save-status]").textContent = e.message || "续播位置保存失败";
      }
      return;
    } finally {
      state.saving = false;
    }
    if(state.desired !== state.saved) void savePosition(state);
  }

  function remember(state, periodic = false) {
    if(!state?.ready || !Number.isFinite(state.video.currentTime)) return;
    const position = Math.max(0, Math.round(state.video.currentTime * 1000));
    if(Math.abs(position - state.desired) < (periodic ? 5000 : 100)) return;
    state.desired = position;
    void savePosition(state);
  }

  function stopPlayer() {
    if(!view.player) return;
    remember(view.player);
    void savePosition(view.player);
    view.player.video.pause();
    view.player = null;
  }

  function nextEpisode() {
    return view.library.episodes.find(ep=>ep.available && ep.episode_no === view.player?.episode.episode_no + 1);
  }

  function openEpisode(episode) {
    if(!episode?.available) return;
    stopPlayer();
    const id = episode.id;
    const uri = apiBase + "/media/episodes/" + id;
    const box = $("[data-media-player]");
    box.hidden = false;
    box.innerHTML = `<h4>第 ${episode.episode_no} 集</h4>
      <video controls playsinline preload="metadata" crossorigin="use-credentials"
        src="${escape(uri + "/video")}" aria-label="第 ${episode.episode_no} 集">
        ${episode.subtitle ? `<track kind="subtitles" srclang="zh" label="中文字幕" src="${escape(uri + "/subtitle")}" default>` : ""}
      </video>
      <p role="status" class="hint" data-media-save-status></p>
      <div class="media-actions">
        <button type="button" class="btn btn-primary btn-sm" data-media-next>下一集</button>
        <button type="button" class="btn btn-ghost btn-sm" data-media-watched hidden>记为已看</button>
      </div>`;
    const video = box.querySelector("video");
    const state = {episode, video, ready:false, saved:episode.position_ms, desired:episode.position_ms};
    view.player = state;
    video.addEventListener("loadedmetadata", ()=>{
      if(episode.position_ms > 0 && episode.position_ms / 1000 < video.duration) {
        video.currentTime = episode.position_ms / 1000;
      }
      state.ready = true;
    }, {once:true});
    video.addEventListener("timeupdate", ()=>remember(state, true));
    for(const event of ["seeked","pause","ended"]) video.addEventListener(event, ()=>remember(state));
    video.addEventListener("error", async ()=>{
      const status = box.querySelector("[data-media-save-status]");
      if(!status || view.player !== state) return;
      try {
        const response = await fetch(uri + "/video", {method:"HEAD", credentials:"include", signal});
        if(view.player === state) status.textContent = response.ok ? "浏览器无法播放此视频，首版支持 H.264/AAC 的 MP4。" :
          "视频文件已移动、内容变化或会话过期。请检查文件后重新扫描。";
      } catch(e) {
        if(view.player === state && !signal.aborted) status.textContent = "视频读取失败，请检查连接。";
      }
    });
    renderEpisodes();
    updateWatchedButton();
  }

  function updateWatchedButton() {
    const button = $("[data-media-watched]");
    if(button) button.hidden = !anime.trackId || !["wanted","watching"].includes(anime.track) ||
      view.player?.episode.episode_no !== anime.watched + 1;
  }

  root.addEventListener("click", async event=>{
    const button = event.target.closest("button");
    if(!button) return;
    if(button.hasAttribute("data-media-find")) return findSource();
    if(button.dataset.mediaUse) {
      button.disabled = true;
      try { await bindSource(button.dataset.mediaUse); }
      catch(e) { message(e.message || "绑定来源失败", true); }
      finally { button.disabled = false; }
      return;
    }
    if(button.hasAttribute("data-media-scan")) return scan();
    if(button.dataset.mediaPage) return scan(Number(button.dataset.mediaPage));
    if(button.dataset.mediaEpisode) return openEpisode(
      view.library.episodes.find(ep=>String(ep.id) === button.dataset.mediaEpisode)
    );
    if(button.hasAttribute("data-media-next")) return openEpisode(nextEpisode());
    if(!button.hasAttribute("data-media-watched")) return;
    const episode = view.player.episode.episode_no;
    const trackId = anime.trackId;
    button.disabled = true;
    try {
      const track = await read("/tracks/" + trackId);
      if(!["wanted","watching"].includes(track.status) || track.watched_episodes + 1 !== episode) {
        onTrackUpdated(track);
        updateWatchedButton();
        return message("追番记录已更新，请按当前进度选择下一集。");
      }
      const updated = await request("PATCH", "/tracks/" + trackId, {
        body:{watched_episodes:episode, version:track.version}
      });
      onTrackUpdated(updated);
      updateWatchedButton();
      message(`已记为看到第 ${episode} 集。`);
    } catch(e) {
      message(e.message || "追番进度保存失败", true);
    } finally {
      button.disabled = false;
    }
  }, {signal});

  root.addEventListener("submit", async event=>{
    const form = event.target;
    if(!form.matches("[data-media-source], [data-media-candidate]")) return;
    event.preventDefault();
    const button = form.querySelector("[type=submit]");
    button.disabled = true;
    try {
      if(form.matches("[data-media-source]")) {
        await bindSource(form.elements.source.value.trim());
      } else {
        const file = view.scan.items[Number(form.dataset.mediaCandidate)];
        const episode = Number(form.elements.episode.value);
        const replaces = view.library.episodes.some(ep=>ep.episode_no === episode && ep.file_name !== file.file_name);
        const moves = file.assigned_anime_id &&
          (file.assigned_anime_id !== anime.id || file.assigned_episode !== episode);
        if((replaces || moves) && !window.confirm("确认调整剧集的文件关联？原视频文件会保留。")) return;
        await write(base + "/episodes/" + episode, {candidate_token:file.candidate_token});
        const playing = view.player?.episode;
        if(playing && (playing.episode_no === episode || playing.file_name === file.file_name)) {
          stopPlayer();
          $("[data-media-player]").hidden = true;
          $("[data-media-player]").replaceChildren();
        }
        await refreshLibrary();
        await scan(view.scan.page);
        message(`第 ${episode} 集已入库。`);
      }
    } catch(e) {
      message(e.message || "保存失败", true);
    } finally {
      button.disabled = false;
    }
  }, {signal});

  window.addEventListener("pagehide", ()=>{
    if(view.player){
      remember(view.player);
      void savePosition(view.player);
    }
  }, {signal});
  document.addEventListener("visibilitychange", ()=>{
    if(document.visibilityState === "hidden") remember(view.player);
  }, {signal});

  read(base).then(library=>{
    guard(()=>{
      view.library = library;
      root.hidden = false;
      root.innerHTML = `<h3>观看剧集</h3>
        <div class="media-actions" data-media-episodes></div>
        <div data-media-player hidden></div>
        <details class="media-details" open>
          <summary>下载资源</summary>
          <button type="button" class="btn btn-ghost btn-sm" data-media-find>自动查找来源</button>
          <div data-media-search-results role="status"></div>
          <details class="media-details">
            <summary>手动填写来源</summary>
            <form class="media-source" data-media-source>
              <label>蜜柑计划来源<input name="source" class="input" required value="${library.mikan_id ?? ""}"
                placeholder="番剧页地址、公开 RSS 或番剧编号"></label>
              <button type="submit" class="btn btn-ghost btn-sm">绑定来源</button>
            </form>
          </details>
          <div data-media-resources></div>
        </details>
        <details class="media-details">
          <summary>本地入库</summary>
          ${library.directory_ready ? "" : '<p class="hint">媒体目录不可用，请检查服务配置。</p>'}
          <button class="btn btn-ghost btn-sm" type="button" data-media-scan ${library.directory_ready ? "" : "disabled"}>扫描本地文件</button>
          <div data-media-candidates></div>
        </details>
        <p data-media-status role="status" class="hint"></p>`;
      renderEpisodes();
      if(library.mikan_id) void loadResources();
      else void findSource();
    });
  }).catch(e=>{
    if(e.code !== 1002 && e.code !== 1100) guard(()=>{
      root.hidden = false;
      root.textContent = e.message || "媒体库读取失败";
    });
  });

  return ()=>{
    stopPlayer();
    controller.abort();
  };
}
