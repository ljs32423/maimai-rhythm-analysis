/*
 * 本地分析工作区的浏览器端控制器：管理歌曲卡片、当前难度的两个编辑器、
 * 后台任务进度。页面不使用组件框架，统一通过 state 保存状态，
 * 再由小范围的渲染函数更新 index.html 中具有固定 ID 的节点。
 */
const state = {
  // 列表只含卡片摘要；打开歌曲后另取含产物状态的完整 activeSong。
  songs: [],
  activeSong: null,
  difficulty: null,
  // 页面只跟踪一个任务；EventSource 正常推送，jobTimer 用于断线后的重连。
  jobId: null,
  jobTimer: null,
  jobStream: null,
  jobRunning: false,
  // 在客户端分批展示，避免一次创建整个歌曲库的 DOM；并非服务端分页。
  visibleSongs: 120,
  descending: false,
  // songRequest 选择最新歌曲请求；editorEpoch 区分编辑器所属歌曲/难度会话；
  // editorRevision 在输入时递增，用于发现等待网络期间产生的新修改。
  songRequest: 0,
  editorEpoch: 0,
  editorRevision: 0,
  // 编辑器未保存修改跟踪：saved 记录上次加载/保存的内容
  saved: {meter: "", sweep: ""},
  dirty: {meter: false, sweep: false},
  sweeps: null,
};

// 所有固定页面节点统一按 ID 访问；动态卡片和难度按钮另用选择器定位。
const $ = id => document.getElementById(id);

// 统一错误兜底：任何异步操作失败都给出 toast，而不是静默的 unhandled rejection
function guard(fn) {
  return async (...args) => {
    try {
      await fn(...args);
    } catch (error) {
      toast(error.message || String(error), "error");
    }
  };
}

// 操作期间禁用按钮，防止重复点击/重复提交
async function withBusy(button, fn) {
  if (button.disabled) return;
  button.disabled = true;
  try {
    await fn();
  } finally {
    button.disabled = false;
  }
}

function updateDirty(key) {
  const value = key === "meter" ? $("meterEditor").value : JSON.stringify(state.sweeps.edits);
  state.dirty[key] = value !== state.saved[key];
}

function markSaved(key, content) {
  // 调用方确认本地文本与加载/保存结果一致时，才同时替换基准并清除脏标记。
  state.saved[key] = content;
  state.dirty[key] = false;
}

/** 保存响应必须仍属于同一歌曲、难度和编辑会话，才能更新当前页面。 */
function ownsEditor(songId, difficulty, epoch) {
  return (
    state.editorEpoch === epoch
    && state.activeSong?.id === songId
    && state.difficulty === difficulty
  );
}

// 节奏点由后端解析，分组和编辑互相独立。保留用户的编辑历史和焦点。
function loadSweepPoints(data) {
  state.sweeps = data && {...data, automatic: new Set(data.automatic), undo: [], redo: []};
  markSaved("sweep", data ? JSON.stringify(data.edits) : "");
  renderSweepPoints();
  $("sweepPoints").scrollTop = 0;
  if (data?.warnings.length) toast(data.warnings[0], "error");
}

function renderSweepPoints() {
  const rows = document.createDocumentFragment();
  let measure, keys;
  for (const point of state.sweeps?.points || []) {
    if (point.measure !== measure) {
      measure = point.measure;
      const row = document.createElement("div");
      row.className = "sweep-row";
      const label = document.createElement("span");
      label.textContent = "#" + measure;
      keys = document.createElement("div");
      row.append(label, keys);
      rows.append(row);
    }
    const button = document.createElement("button");
    button.className = "sweep-point";
    button.textContent = point.keys;
    button.dataset.beat = point.beat;
    const ms = Math.round(point.seconds * 1000);
    const time = Math.floor(ms / 60000) + ":" + (ms % 60000 / 1000).toFixed(3).padStart(6, "0");
    button.title = "第 " + point.measure + " 小节 · " + time + " · 键位 " + point.keys;
    button.setAttribute("aria-label", button.title);
    button.disabled = !state.sweeps.editable;
    keys.append(button);
  }
  $("sweepPoints").replaceChildren(rows);
  refreshSweeps();
}

function refreshSweeps() {
  const s = state.sweeps;
  const editable = !!s?.editable;
  const added = new Set(s?.edits.added);
  const removed = new Set(s?.edits.removed);
  let count = 0;
  for (const button of $("sweepPoints").querySelectorAll("button")) {
    const beat = Number(button.dataset.beat);
    const active = added.has(beat) || (s.edits.base === "auto" && s.automatic.has(beat) && !removed.has(beat));
    if (active) count++;
    button.setAttribute("aria-pressed", String(active));
    button.classList.toggle("changed", active !== s.automatic.has(beat));
  }
  $("undoSweep").disabled = !editable || !s.undo.length;
  $("redoSweep").disabled = !editable || !s.redo.length;
  $("clearSweeps").disabled = !editable || !count;
  $("autoSweeps").disabled = !editable || (s.edits.base === "auto" && !added.size && !removed.size);
  $("saveSweepButton").disabled = !editable || s.saving || !state.dirty.sweep;
  $("sweepSummary").textContent = !s ? "" : "标记 " + count + " 个 · 自动识别 " + s.automatic.size + " 个"
    + (!editable ? " · 只读" : state.dirty.sweep ? " · 未保存" : "");
}

function changeSweeps(action, beat) {
  const s = state.sweeps;
  if (!s?.editable) return;
  const old = s.edits;
  if (action === "undo" || action === "redo") {
    if (!s[action].length) return;
    (action === "undo" ? s.redo : s.undo).push(old);
    s.edits = s[action].pop();
  } else {
    const next = {...old, added: [], removed: []};
    if (action === "toggle") {
      const automatic = old.base === "auto" && s.automatic.has(beat);
      const active = old.added.includes(beat) || (automatic && !old.removed.includes(beat));
      next.added = old.added.filter(value => value !== beat);
      next.removed = old.removed.filter(value => value !== beat);
      if (active === automatic) {
        const target = active ? next.removed : next.added;
        target.push(beat);
        target.sort((a, b) => a - b);
      }
    } else {
      next.base = action === "clear" ? "empty" : "auto";
    }
    s.undo.push(old);
    if (s.undo.length > 100) s.undo.shift();
    s.redo.length = 0;
    s.edits = next;
  }
  state.editorRevision += 1;
  updateDirty("sweep");
  refreshSweeps();
}

/** 返回是否允许替换编辑内容；仅在存在脏编辑器时询问，并列明受影响文件。 */
function confirmDiscardChanges() {
  const names = [
    state.dirty.meter && "拍号文件",
    state.dirty.sweep && "扫键标记",
  ].filter(Boolean);
  if (!names.length) return true;
  return window.confirm(`${names.join("、")}有未保存的修改，确定要放弃吗？`);
}

/**
 * 发送 JSON API 请求并返回解析结果；把 HTTP 失败统一转换成可展示的 Error。
 * options 沿用 fetch 参数约定；提交正文时默认声明 JSON，正文序列化由调用方完成。
 */
async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: options.body ? {"Content-Type": "application/json"} : {},
    ...options,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `请求失败：${response.status}`);
  return data;
}

/** 复用单个通知节点；新通知覆盖旧计时器，错误提示保留时间更长。 */
function toast(message, type = "info") {
  const el = $("toast");
  el.textContent = message;
  el.dataset.type = type;
  el.classList.remove("hidden");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => el.classList.add("hidden"), type === "error" ? 6000 : 3500);
}

const collator = new Intl.Collator("zh-CN", {numeric: true, sensitivity: "base"});
const normalize = text => text.normalize("NFKC").trim().toLowerCase();
const songFilters = ["versionFilter", "genreFilter", "typeFilter", "difficultyFilter"];
const shortNames = ["", "EAS", "BAS", "ADV", "EXP", "MAS", "Re:M", "UTO"];
const unknownVersion = "未标注版本", unknownGenre = "未分类";
// 统一不同转换器对这四个分类的写法，保留第三方曲包的自定义名称。
const genreTitles = new Map(["POPS＆アニメ", "niconico＆ボーカロイド", "ゲーム＆バラエティ", "オンゲキ＆CHUNITHM"]
  .map(name => [normalize(name).replace("&", ""), name]));

// 缺失项总放在最后，版本号 0 和歌曲编号 0 都有效。
function compareValues(a, b, descending) {
  if (a == null || b == null) return Number(a == null) - Number(b == null);
  const order = typeof a === "number" ? a - b : collator.compare(a, b);
  return descending ? -order : order;
}

function clearChoices(id) {
  for (const input of $(id).querySelectorAll("input:checked")) input.checked = false;
}

function setChoices(id, entries) {
  const group = $(id);
  const previous = new Set(Array.from(group.querySelectorAll("input:checked"), input => input.value));
  group.querySelector(".filter-options > div").replaceChildren(...entries.map(([value, name]) => {
    const label = document.createElement("label"), input = document.createElement("input");
    input.type = "checkbox";
    input.value = value;
    input.checked = previous.has(input.value);
    label.append(input, name);
    return label;
  }));
}

function selectedChoices(id) {
  const group = $(id), summary = group.querySelector("summary");
  const checked = Array.from(group.querySelectorAll("input:checked"));
  const names = checked.map(input => input.parentElement.textContent);
  const all = group.querySelector("button").textContent;
  summary.textContent = names.length > 1 && id !== "typeFilter"
    ? group.getAttribute("aria-label") + " · 已选 " + names.length
    : names.join("、") || all;
  summary.title = names.join("、") || all + "（可多选）";
  return new Set(checked.map(input => id === "difficultyFilter" ? Number(input.value) : input.value));
}

// 每档整数等级留出一个位置给 “+”，确保 13.9 < 13+ < 14，无需猜测实际定数。
function levelKey(text) {
  const level = normalize(text || "");
  if (!/^\d{1,2}(?:\.\d+|\+)?$/.test(level)) return null;
  const n = parseFloat(level);
  return n + Math.floor(n) + Number(level.endsWith("+"));
}

/** 选项取自整个曲库；筛选、分页不改变可选范围，刷新后保留还在的选项。 */
function setCatalog(songs) {
  const versions = new Map(), genres = new Set(), difficulties = new Map();
  for (const song of songs) {
    song.title ||= song.id;
    song.difficulties ||= [];
    song.version ||= song.version_id != null ? `版本 #${song.version_id}` : "";
    if (versions.get(song.version) == null) versions.set(song.version, song.version_id);
    song.genre = genreTitles.get(normalize(song.genre || "").replace("&", "")) || song.genre;
    genres.add(song.genre);
    song.search = normalize([song.title, song.artist, song.chart_type, song.version,
                             song.genre, song.genre?.replace("＆", "")].join(" "));
    for (const chart of song.difficulties) {
      if (song.chart_type !== "宴") difficulties.set(chart.id, chart.name);
      chart.levelKey = levelKey(chart.level);
    }
  }
  for (const song of songs) song.version_id = versions.get(song.version);
  const versionNames = Array.from(versions.keys()).sort((a, b) =>
    compareValues(versions.get(a), versions.get(b), true) || compareValues(a || null, b || null, true));
  setChoices("versionFilter", versionNames.map(name => [name || unknownVersion, name || unknownVersion]));
  setChoices("genreFilter", Array.from(genres)
    .sort((a, b) => compareValues(a || null, b || null)).map(name => [name || unknownGenre, name || unknownGenre]));
  setChoices("difficultyFilter", Array.from(difficulties).sort(([a], [b]) => a - b));
  state.songs = songs;
}

function sortSongs(songs, field, descending, matched) {
  if (!field) {
    if (descending) songs.reverse();
    return;
  }
  const value = song => {
    if (field === "level") return matched.get(song)?.levelKey;
    if (field === "count") return song.difficulties.length;
    if (field === "bpm") return Number.isFinite(song.bpm) && song.bpm > 0 ? song.bpm : null;
    return song[field] === "" ? null : song[field];
  };
  const keys = new Map(songs.map(song => [song, value(song)]));
  songs.sort((a, b) => {
    if (field === "version") {
      const order = compareValues(a.version_id, b.version_id, descending);
      if (order) return order;
    }
    return compareValues(keys.get(a), keys.get(b), descending);
  });
}

/** 与桌面版一致，默认优先 MASTER、Re:MASTER，按定数排序时选匹配谱面中的最高定数。 */
function matchingChart(song, difficulties, byLevel) {
  // 宴谱沿用 5/6 槽位，但不能当成 MASTER 或 Re:MASTER。
  if (difficulties.size && song.chart_type === "宴") return null;
  const charts = difficulties.size
    ? song.difficulties.filter(chart => difficulties.has(chart.id)) : song.difficulties;
  if (byLevel) {
    let highest = null;
    for (const chart of charts) {
      if (chart.levelKey != null && (!highest || chart.levelKey > highest.levelKey)) highest = chart;
    }
    if (highest) return highest;
  }
  if (!difficulties.size) return null;
  return charts.find(chart => chart.id === 5) || charts.find(chart => chart.id === 6) || charts[0];
}

/** 整库筛选排序后再分页，卡片高亮、打开和排序使用同一张匹配谱面。 */
function renderSongs() {
  const query = normalize($("searchInput").value);
  const words = query.split(/\s+/);
  const versions = selectedChoices("versionFilter"), genres = selectedChoices("genreFilter");
  const types = selectedChoices("typeFilter");
  const onlyUtage = types.size === 1 && types.has("宴");
  $("difficultyFilter").inert = onlyUtage;
  if (onlyUtage) clearChoices("difficultyFilter");
  const difficulties = selectedChoices("difficultyFilter");
  const field = $("sortBy").value;
  $("levelOrder").textContent = difficulties.size ? "所选定数" : "最高定数";
  $("sortDirection").disabled = !state.songs.length;
  $("sortDirection").textContent = state.descending ? "↓ 降序" : "↑ 升序";
  $("sortDirection").title = state.descending ? "切换为升序" : "切换为降序";
  $("clearFilters").disabled = !query && !versions.size && !genres.size && !types.size && !difficulties.size;
  const matched = new Map();
  const songs = state.songs.filter(song => {
    if ((versions.size && !versions.has(song.version || unknownVersion)) ||
        (genres.size && !genres.has(song.genre || unknownGenre)) ||
        (types.size && !types.has(song.chart_type))) return false;
    if (!words.every(word => song.search.includes(word) ||
        (song.short_id != null && word.replace(/^#/, "") === String(song.short_id)))) return false;
    if (difficulties.size || field === "level") {
      const chart = matchingChart(song, difficulties, field === "level");
      if (!chart && difficulties.size) return false;
      if (chart) matched.set(song, chart);
    }
    return true;
  });
  sortSongs(songs, field, state.descending, matched);
  const visible = songs.slice(0, state.visibleSongs);
  $("songCount").textContent = visible.length < songs.length
    ? `${songs.length} 首 · 已显示 ${visible.length} 首`
    : `${songs.length} 首`;
  $("loadMoreButton").classList.toggle("hidden", visible.length >= songs.length);
  if (!songs.length) {
    $("songGrid").innerHTML = `<div class="empty-state panel">${
      state.songs.length ? "没有符合条件的歌曲，请修改搜索或清空筛选。" : "歌曲库为空"
    }</div>`;
    return;
  }
  $("songGrid").innerHTML = visible.map(song => songCard(song, matched.get(song)?.id)).join("");
}

function songCard(song, selected) {
  if (song.error) {
    return `<article class="song-card panel song-error">
      <h3 class="song-title">${escapeHtml(song.title)}</h3>
      <p>谱面读取失败，请检查文件后刷新歌曲。</p>
      <p class="song-artist" title="${escapeHtml(song.error)}">${escapeHtml(song.error)}</p>
    </article>`;
  }
  return `
    <article class="song-card panel" data-song="${encodeURIComponent(song.id)}" data-chart="${selected || ""}">
      ${song.cover_url ? `<img class="song-cover" src="${escapeHtml(song.cover_url)}" loading="lazy" decoding="async" alt="">`
        : '<div class="song-cover" aria-hidden="true">♫</div>'}
      <div class="song-content" tabindex="0" role="button">
        <h3 class="song-title" title="${escapeHtml(song.title)}">${escapeHtml(song.title)}</h3>
        <p class="song-artist" title="${escapeHtml(song.artist || "")}">${escapeHtml(song.artist || "未知艺术家")}</p>
        <p class="song-meta">
          ${song.chart_type ? `<span class="chart-type" data-type="${escapeHtml(song.chart_type)}">${escapeHtml(song.chart_type)}</span>` : ""}
          <span>BPM ${escapeHtml(song.bpm || "—")}</span>
          ${song.short_id == null ? "" : `<span class="song-id">#${song.short_id}</span>`}
        </p>
      </div>
      <p class="song-release">
        <span>${escapeHtml(song.version || unknownVersion)}</span>
        <span>${escapeHtml(song.genre || unknownGenre)}</span>
      </p>
      <div class="badges">
        ${song.difficulties.map(diff =>
          `<button type="button" class="badge badge-d${diff.id}${diff.id === selected ? " selected" : ""}"
                   data-difficulty="${diff.id}" title="打开 ${escapeHtml(diff.name)}"
                   aria-label="打开 ${escapeHtml(diff.name)} ${escapeHtml(diff.level || "")}">
            <span>${song.difficulties.length > 4 ? shortNames[diff.id] : escapeHtml(diff.name)}</span>
            <b>${escapeHtml(diff.level || "—")}</b>
          </button>`
        ).join("")}
      </div>
    </article>
  `;
}

/** 加载期间保持歌曲网格的占位结构；骨架卡片不会响应点击或键盘激活。 */
function renderSongSkeletons() {
  $("songCount").textContent = "正在加载歌曲…";
  $("loadMoreButton").classList.add("hidden");
  $("songGrid").innerHTML = Array.from({length: 12}, () =>
    `<article class="song-card panel skeleton" aria-hidden="true"></article>`
  ).join("");
}

/** 以可重试的错误面板替换网格，新建的重试按钮需要在此重新绑定事件。 */
function renderSongError(message) {
  $("songCount").textContent = "加载失败";
  $("songGrid").innerHTML = `<div class="empty-state panel">
    <p>歌曲库加载失败：${escapeHtml(message)}</p>
    <button id="retryLoadButton" class="secondary">重试</button>
  </div>`;
  $("retryLoadButton").addEventListener("click", guard(() => loadSongs(true)));
}

/** 转义插入 HTML 模板的文本；用户歌曲标题等内容不能被解释为 HTML 标签。 */
function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;"
  }[c]));
}

/** 加载卡片专用摘要；refresh=true 要求后端跳过目录缓存重新扫描歌曲库。 */
async function loadSongs(refresh = false) {
  renderSongSkeletons();
  try {
    const data = await api(`/api/songs?catalog=true${refresh ? "&refresh=true" : ""}`);
    setCatalog(data.songs);
    renderSongs();
  } catch (error) {
    renderSongError(error.message);
    throw error;
  }
}

/** 只改变选中样式，不触发请求，也不修改当前编辑器所属难度。 */
function highlightTab(difficulty) {
  document.querySelectorAll("#difficultyTabs button").forEach(button => {
    button.classList.toggle("active", Number(button.dataset.difficulty) === difficulty);
  });
}

// 根据当前歌曲与难度刷新“打开分析页面”链接；任务完成重新加载后走早退分支时也必须调用
function updateAnalysisLink() {
  if (!state.activeSong || !state.difficulty) return;
  const diff = state.activeSong.difficulties.find(item => item.id === state.difficulty);
  const songId = encodeURIComponent(state.activeSong.id);
  if (diff && diff.outputs.analysis) {
    // 产物目录使用文件名安全前缀：难度 6 的显示名 Re:MASTER 含冒号，不能作 Windows
    // 目录名，后端固定写作 ReMASTER，因此 URL 对 6 单独映射，其余难度直接用显示名。
    $("analysisLink").href = `/library/${songId}/outputs/${state.difficulty === 6 ? "ReMASTER" :
      diff.name}/html/analysis.html`;
    $("analysisLink").classList.remove("disabled");
  } else {
    $("analysisLink").removeAttribute("href");
    $("analysisLink").classList.add("disabled");
  }
}

/**
 * 获取歌曲详情并打开工作区。preferredDifficulty 表示优先选中的难度；
 * forceReload 用于任务完成后的产物刷新，即便仍是同一首歌也重载编辑器。
 * 请求编号和编辑会话编号共同阻止迟到响应覆盖用户后来选中的歌曲或难度。
 */
async function openSong(songId, preferredDifficulty = null, forceReload = false) {
  const previousSongId = state.activeSong?.id || null;
  const songChanged = previousSongId !== songId;
  const reloadEditors = songChanged || forceReload;
  if (state.activeSong && reloadEditors) {
    if (!confirmDiscardChanges()) return;
  }
  const request = ++state.songRequest;
  const editorEpoch = state.editorEpoch;
  const editorRevision = state.editorRevision;
  let song;
  try {
    song = await api(`/api/songs/${encodeURIComponent(songId)}`);
  } catch (error) {
    if (request === state.songRequest) throw error;
    return;
  }
  if (request !== state.songRequest) return;
  // 任何会重载编辑器的迟到响应，都不能盖掉随后发起的难度切换。
  if (reloadEditors && state.editorEpoch !== editorEpoch) return;
  if (reloadEditors && state.editorRevision !== editorRevision
      && !confirmDiscardChanges()) return;
  if (reloadEditors) {
    // 新歌曲或任务完成后，即使难度编号相同也必须重新加载两个编辑器。
    state.editorEpoch += 1;
    state.difficulty = null;
    $("runButton").disabled = true;
    $("analysisLink").removeAttribute("href");
    $("analysisLink").classList.add("disabled");
    $("meterEditor").value = "";
    loadSweepPoints(null);
    markSaved("meter", "");
  }
  state.activeSong = song;
  $("workspaceTitle").textContent = `${state.activeSong.title} · ${state.activeSong.artist || ""}`;
  $("workspace").classList.remove("hidden");
  $("difficultyTabs").innerHTML = state.activeSong.difficulties.map(diff => {
    const status = diff.outputs.analysis ? "ready" : (diff.outputs.directory ? "partial" : "none");
    const tip = diff.outputs.analysis ? "已有分析页面"
      : diff.outputs.directory ? "已有部分产物，未生成分析页面"
      : "尚未生成产物";
    return `<button data-difficulty="${diff.id}" title="${tip}">` +
      `<span class="dot dot-${status}" aria-hidden="true"></span>${diff.name} · Lv.${escapeHtml(diff.level)}</button>`;
  }).join("");
  document.querySelectorAll("#difficultyTabs button").forEach(button => {
    button.addEventListener("click", () => selectDifficulty(Number(button.dataset.difficulty)));
  });
  // 优先保持用户当前选中的难度，其次 MASTER，最后第一个可用难度
  const preferred =
    state.activeSong.difficulties.find(d => d.id === preferredDifficulty) ||
    state.activeSong.difficulties.find(d => d.id === 5) ||
    state.activeSong.difficulties[0];
  if (preferred) await selectDifficulty(preferred.id);
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  $("workspace").scrollIntoView({behavior: reduceMotion ? "auto" : "smooth", block: "start"});
}

/**
 * 并发加载指定难度的拍号与扫键点，两个响应都成功后才切换编辑器状态。
 * 等待期间若用户继续输入，则再确认一次是否丢弃修改；切换失败保留原内容。
 */
async function selectDifficulty(difficulty) {
  if (!state.activeSong) return;
  if (state.difficulty === difficulty) {
    // openSong 重建 Tab 后会走到这里：恢复高亮，同时刷新分析链接状态
    highlightTab(difficulty);
    updateAnalysisLink();
    return;
  }
  if (!confirmDiscardChanges()) return;
  const activeSongId = state.activeSong.id;
  const songId = encodeURIComponent(activeSongId);
  const request = ++state.editorEpoch;
  const editorRevision = state.editorRevision;
  try {
    const [meter, sweep] = await Promise.all([
      api(`/api/songs/${songId}/meter/${difficulty}`),
      api(`/api/songs/${songId}/sweep-points/${difficulty}`),
    ]);
    if (request !== state.editorEpoch || state.activeSong?.id !== activeSongId) return;
    if (state.editorRevision !== editorRevision && !confirmDiscardChanges()) {
      highlightTab(state.difficulty);
      return;
    }
    state.difficulty = difficulty;
    const meterText = JSON.stringify(meter.data, null, 2);
    $("meterEditor").value = meterText;
    loadSweepPoints(sweep);
    markSaved("meter", meterText);
    $("runButton").disabled = false;
    highlightTab(difficulty);
    updateAnalysisLink();
  } catch (error) {
    if (request !== state.editorEpoch || state.activeSong?.id !== activeSongId) return;
    // 失败时回退 Tab 高亮，保持界面与编辑器内容一致
    highlightTab(state.difficulty);
    toast(error.message, "error");
  }
}

/**
 * 保存点击时捕获的拍号文本；成功后重新计算 dirty，以保留请求期间的新输入。
 * 拍号只影响分组，变更后保留扫键编辑和撤销历史。
 */
async function saveMeter() {
  if (!state.activeSong || !state.difficulty) return;
  const activeSongId = state.activeSong.id;
  const difficulty = state.difficulty;
  const epoch = state.editorEpoch;
  const meterContent = $("meterEditor").value;
  let data;
  try { data = JSON.parse(meterContent); }
  catch (error) { toast(`JSON 格式错误：${error.message}`, "error"); return; }
  await withBusy($("saveMeterButton"), async () => {
    const songId = encodeURIComponent(activeSongId);
    await api(`/api/songs/${songId}/meter/${difficulty}`, {
      method: "PUT", body: JSON.stringify({data}),
    });
    if (!ownsEditor(activeSongId, difficulty, epoch)) return;
    markSaved("meter", meterContent);
    updateDirty("meter");
    const sweep = await api("/api/songs/" + songId + "/sweep-points/" + difficulty);
    if (!ownsEditor(activeSongId, difficulty, epoch)) return;
    if (sweep.revision === state.sweeps.revision) {
      state.sweeps.points = sweep.points;
      renderSweepPoints();
    } else if (!state.dirty.sweep) {
      loadSweepPoints(sweep);
    } else {
      toast("拍号已保存，扫键标记在其他窗口有修改，请重新加载", "error");
      return;
    }
    toast("拍号已保存，扫键标记已按新拍号分组", "success");
  });
}

async function saveSweep() {
  const s = state.sweeps;
  if (!state.activeSong || !state.difficulty || !s?.editable || s.saving || !state.dirty.sweep) return;
  const songId = encodeURIComponent(state.activeSong.id);
  const difficulty = state.difficulty;
  const data = {edits: s.edits, revision: s.revision};
  s.saving = true;
  refreshSweeps();
  try {
    const result = await api("/api/songs/" + songId + "/sweep-points/" + difficulty, {
      method: "PUT", body: JSON.stringify({data}),
    });
    if (s !== state.sweeps) return;
    s.revision = result.revision;
    state.saved.sweep = JSON.stringify(data.edits);
    updateDirty("sweep");
    toast("已保存 " + result.markers + " 个扫键标记" + (state.dirty.sweep ? "，还有新修改未保存" : ""), "success");
  } finally {
    s.saving = false;
    if (s === state.sweeps) refreshSweeps();
  }
}

/** 将当前编辑内容保存后提交分析任务，并开始跟踪返回的任务 ID。 */
async function startJob() {
  if (!state.activeSong || !state.difficulty) return;
  if (state.jobRunning) {
    toast("已有任务在运行，请先等待完成或停止当前任务", "error");
    return;
  }
  await withBusy($("runButton"), async () => {
    // “开始分析”就是一次提交：先落盘编辑器中的修改，
    // 避免后端任务读到上一版拍号/扫键标记。校验失败时 dirty
    // 仍保持 true，不会误启动生成。
    if (state.dirty.meter) {
      await saveMeter();
      if (state.dirty.meter) return;
    }
    if (state.dirty.sweep) {
      await saveSweep();
      if (state.dirty.sweep) return;
    }
    const job = await api("/api/jobs", {
      method: "POST",
      body: JSON.stringify({
        song_id: state.activeSong.id,
        difficulty: state.difficulty,
        force: $("forceInput").checked,
      }),
    });
    state.jobId = job.id;
    state.jobRunning = true;
    $("cancelButton").classList.remove("hidden");
    watchJob();
  });
}

/** 将任务快照映射为进度百分比、步骤耗时和日志，并把日志视图滚动到底部。 */
function renderJob(job) {
  $("progressBar").style.width = `${Math.round(job.progress * 100)}%`;
  $("jobStatus").textContent = `${job.status} · ${job.step || "等待"}`;
  const timings = Object.entries(job.timings || {});
  const timingNode = $("jobTimings");
  timingNode.textContent = timings.length
    ? `步骤耗时：${timings.map(([name, seconds]) => `${name} ${Number(seconds).toFixed(3)}s`).join(" · ")}`
    : "";
  timingNode.classList.toggle("hidden", timings.length === 0);
  $("jobLog").textContent = job.logs.join("\n");
  $("jobLog").scrollTop = $("jobLog").scrollHeight;
}

/**
 * 幂等地处理当前任务的终态，清除重连计时器和运行标记。
 * 成功后刷新产物状态；仅在用户仍查看该歌曲时重载工作区，且保留脏内容确认。
 */
async function handleTerminalJob(job) {
  if (job.id !== state.jobId || !state.jobRunning) return;
  state.jobRunning = false;
  $("cancelButton").classList.add("hidden");
  if (state.jobTimer) {
    clearTimeout(state.jobTimer);
    state.jobTimer = null;
  }
  if (job.status === "completed") {
    toast("处理完成", "success");
    await loadSongs();
    // 用户已切到别的歌曲时，只刷新歌曲列表，不触碰当前编辑器。
    if (state.activeSong?.id === job.song) {
      await openSong(job.song, state.difficulty, true);
    }
  } else if (job.error) {
    toast(job.error, "error");
  }
}

/**
 * 优先用 SSE 监听任务。断线后主动查询一次快照，已结束则收尾，否则一秒后重连。
 * 每个回调捕获自己的 watchedJobId，旧连接不得更改后来创建任务的界面。
 */
function watchJob() {
  if (!state.jobId) return;
  if (state.jobStream) state.jobStream.close();
  const watchedJobId = state.jobId;
  state.jobTimer = null;
  const source = new EventSource(`/api/jobs/${watchedJobId}/events`);
  state.jobStream = source;
  source.onmessage = async event => {
    if (state.jobId !== watchedJobId) return;
    const job = JSON.parse(event.data);
    renderJob(job);
    if (["completed", "failed", "cancelled"].includes(job.status)) {
      source.close();
      if (state.jobStream === source) state.jobStream = null;
      await guard(handleTerminalJob)(job);
    }
  };
  source.onerror = async () => {
    source.close();
    if (state.jobStream === source) state.jobStream = null;
    if (state.jobId !== watchedJobId || !state.jobRunning) return;
    try {
      const job = await api(`/api/jobs/${watchedJobId}`);
      if (state.jobId !== watchedJobId) return;
      renderJob(job);
      if (["completed", "failed", "cancelled"].includes(job.status)) {
        await handleTerminalJob(job);
      } else {
        // SSE 断线后浏览器自动重连的时机不可控；这里先主动查询一次快照，若任务
        // 仍在运行，则固定一秒后由 watchJob 重建 SSE 连接继续跟进进度。
        state.jobTimer = setTimeout(watchJob, 1000);
      }
    } catch (error) {
      state.jobRunning = false;
      toast(error.message, "error");
    }
  };
}

/** 只提交取消意图；实际终态继续由 SSE/状态查询确认，不立即假设进程已退出。 */
async function cancelJob() {
  if (!state.jobId) return;
  await api(`/api/jobs/${state.jobId}/cancel`, {method: "POST"});
  toast("已请求停止任务");
}

/**
 * 启动时集中绑定一次事件：列表用委托，固定控件直接绑定；编辑输入维护版本号，
 * 页面关闭和工作区切换共用未保存状态，防止不经确认丢失人工编辑。
 */
function bind() {
  let searchTimer = null;
  function updateSongs() {
    clearTimeout(searchTimer);
    state.visibleSongs = 120;
    renderSongs();
  }
  // 输入停止 150 毫秒后再过滤，连续键入不会为每个字符重建整个卡片网格。
  $("searchInput").addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(updateSongs, 150);
  });
  setChoices("typeFilter", ["标准", "DX", "宴"].map(name => [name, name]));
  for (const id of songFilters) {
    const group = $(id);
    group.addEventListener("change", updateSongs);
    group.querySelector("button").addEventListener("click", () => {
      clearChoices(id);
      updateSongs();
    });
    group.addEventListener("focusout", event => {
      if (event.relatedTarget && !group.contains(event.relatedTarget)) group.open = false;
    });
  }
  document.addEventListener("click", event => {
    for (const id of songFilters) {
      if (!$(id).contains(event.target)) $(id).open = false;
    }
  });
  $("clearFilters").addEventListener("click", () => {
    $("searchInput").value = "";
    for (const id of songFilters) clearChoices(id);
    updateSongs();
  });
  $("sortBy").addEventListener("change", () => {
    state.descending = ["version", "bpm", "level", "count"].includes($("sortBy").value);
    updateSongs();
  });
  $("sortDirection").addEventListener("click", () => {
    state.descending = !state.descending;
    updateSongs();
  });
  $("loadMoreButton").addEventListener("click", () => {
    state.visibleSongs += 120;
    renderSongs();
  });
  // 事件委托：一次绑定，重渲染后无需重复挂监听
  $("songGrid").addEventListener("click", event => {
    const card = event.target.closest(".song-card[data-song]");
    if (!card) return;
    const id = decodeURIComponent(card.dataset.song);
    // 直接点难度优先，其次是筛选或定数排序匹配的谱面，最后保留当前歌曲已选难度。
    const chosen = event.target.closest(".badge")?.dataset.difficulty;
    const keep = state.activeSong && state.activeSong.id === id ? state.difficulty : null;
    guard(openSong)(id, Number(chosen || card.dataset.chart) || keep);
  });
  // 键盘可达：Enter/空格 激活聚焦的卡片
  $("songGrid").addEventListener("keydown", event => {
    if (event.key !== "Enter" && event.key !== " ") return;
    if (!event.target.matches(".song-content")) return;
    event.preventDefault();
    event.target.click();
  });
  $("refreshButton").addEventListener("click", guard(() => loadSongs(true)));
  $("closeWorkspace").addEventListener("click", () => {
    if (confirmDiscardChanges()) $("workspace").classList.add("hidden");
  });
  $("saveMeterButton").addEventListener("click", guard(saveMeter));
  $("saveSweepButton").addEventListener("click", guard(saveSweep));
  $("runButton").addEventListener("click", guard(startJob));
  $("cancelButton").addEventListener("click", guard(cancelJob));
  $("meterEditor").addEventListener("input", () => {
    state.editorRevision += 1;
    updateDirty("meter");
  });
  $("sweepPoints").addEventListener("click", event => {
    const button = event.target.closest("button[data-beat]");
    if (button) changeSweeps("toggle", Number(button.dataset.beat));
  });
  $("undoSweep").addEventListener("click", () => changeSweeps("undo"));
  $("redoSweep").addEventListener("click", () => changeSweeps("redo"));
  $("clearSweeps").addEventListener("click", () => changeSweeps("clear"));
  $("autoSweeps").addEventListener("click", () => changeSweeps("auto"));
  $("sweepPanel").addEventListener("keydown", event => {
    if (!(event.ctrlKey || event.metaKey) || event.altKey) return;
    const key = event.key.toLowerCase();
    if (key !== "z" && key !== "y") return;
    event.preventDefault();
    changeSweeps(key === "y" || event.shiftKey ? "redo" : "undo");
  });
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    const filter = document.querySelector(".song-filter[open]");
    if (filter) {
      filter.open = false;
      filter.querySelector("summary").focus();
      return;
    }
    if ($("workspace").classList.contains("hidden")) return;
    if (confirmDiscardChanges()) $("workspace").classList.add("hidden");
  });
  window.addEventListener("beforeunload", event => {
    if (state.dirty.meter || state.dirty.sweep) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
}

/** DOM 已由文末 script 前的 HTML 建立；绑定交互后加载数据。 */
async function boot() {
  bind();
  try {
    await loadSongs();
  } catch (error) {
    toast(error.message);
  }
}
boot();
