/*
 * 本地分析工作区的浏览器端控制器：管理歌曲卡片、当前难度的两个编辑器、
 * 后台任务进度以及录制设置。页面不使用组件框架，统一通过 state 保存状态，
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
  settings: null,
  // 在客户端分批展示，避免一次创建整个歌曲库的 DOM；并非服务端分页。
  visibleSongs: 120,
  // songRequest 选择最新歌曲请求；editorEpoch 区分编辑器所属歌曲/难度会话；
  // editorRevision 在输入时递增，用于发现等待网络期间产生的新修改。
  songRequest: 0,
  editorEpoch: 0,
  editorRevision: 0,
  // 编辑器未保存修改跟踪：saved 记录上次加载/保存的内容
  saved: {meter: "", sweep: ""},
  dirty: {meter: false, sweep: false},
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
  // 每次都与已保存文本比较，用户手动撤回修改后 dirty 也会自动恢复为 false。
  const editor = key === "meter" ? $("meterEditor") : $("sweepEditor");
  state.dirty[key] = editor.value !== state.saved[key];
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

/**
 * 对单行谱面做小节号所需的轻量扫描，不承担完整的 simai 语法校验。
 * 跳过 BPM、分拍和时值括号内容，避免其中的数字被当作按钮；区分 E 区
 * 触摸音符与独立的结束符 E，并记录结束符前是否已有逗号表示的网格。
 */
function scanSweepLine(line) {
  let hasPlayable = false;
  let hasTerminalE = false;
  let hasCommaBeforeTerminal = false;
  const closing = {"(": ")", "{": "}", "[": "]"};
  for (let index = 0; index < line.length;) {
    const token = line[index];
    if (token === ",") {
      hasCommaBeforeTerminal = true;
      index += 1;
      continue;
    }
    if (/\s/.test(token) || token === "/" || token === "`") {
      index += 1;
      continue;
    }
    if (closing[token]) {
      const end = line.indexOf(closing[token], index + 1);
      index = end < 0 ? line.length : end + 1;
      continue;
    }
    if (/[0-9]/.test(token)) {
      let end = index + 1;
      while (/[0-9]/.test(line[end] || "")) end += 1;
      const button = Number(line.slice(index, end));
      if (button >= 1 && button <= 8) hasPlayable = true;
      index = end;
      continue;
    }
    if (/[ABCD]/.test(token)) {
      hasPlayable = true;
      index += 1;
      continue;
    }
    if (token === "E") {
      if (/[0-9hf]/.test(line[index + 1] || "")) {
        hasPlayable = true;
        index += 1;
        continue;
      }
      hasTerminalE = true;
      break;
    }
    index += 1;
  }
  return {hasPlayable, hasTerminalE, hasCommaBeforeTerminal};
}

/**
 * 为每个文本行返回对应的小节号或空行，以保持侧栏与编辑器逐行对齐。
 * 输入通常已经由服务端按拍号分行；只给 &inote 段编号，包含无音符的网格行，
 * 跳过头字段、空行和纯结束符。遇到新的 &inote 字段时重新从第 1 小节计数。
 */
function sweepMeasureNumbers(content) {
  let inote = false;
  let measure = 0;
  return content.split("\n").map(line => {
    const field = line.match(/^\s*&inote_[1-7]=(.*)$/);
    const body = field ? field[1] : line;
    const scanned = scanSweepLine(body);
    if (field) {
      inote = true;
      measure = 0;
      if (!body.trim()) return "";
    } else if (/^\s*&/.test(line)) {
      inote = false;
      return "";
    }

    if (!inote || !line.trim()) return "";
    const pureEnd = (
      scanned.hasTerminalE
      && !scanned.hasPlayable
      && !scanned.hasCommaBeforeTerminal
    );
    if (pureEnd) {
      inote = false;
      return "";
    }
    measure += 1;
    if (scanned.hasTerminalE) inote = false;
    return String(measure);
  }).join("\n");
}

function syncSweepMeasureGutter() {
  // 侧栏本身不滚动，通过平移编号内容跟随 textarea 的垂直滚动距离。
  const editor = $("sweepEditor");
  $("sweepMeasureNumbers").style.transform = `translateY(${-editor.scrollTop}px)`;
}

function updateSweepMeasureGutter() {
  // 内容修改与程序赋值后都重算编号；滚动事件只需调用上面的平移函数。
  $("sweepMeasureNumbers").textContent = sweepMeasureNumbers($("sweepEditor").value);
  syncSweepMeasureGutter();
}

function setSweepEditorContent(content) {
  // 集中处理程序写入，确保设置 textarea.value 时也刷新不会自动触发的行号。
  $("sweepEditor").value = content;
  updateSweepMeasureGutter();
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

/** 按曲名、谱面类型和艺术家过滤，只渲染当前页的卡片。 */
function renderSongs() {
  const query = $("searchInput").value.trim().toLowerCase();
  const songs = state.songs.filter(song =>
    `${song.title || ""} ${song.artist || ""}`.toLowerCase().includes(query) ||
    `${song.title || ""} ${song.chart_type || ""}`.toLowerCase().includes(query)
  );
  const visible = songs.slice(0, state.visibleSongs);
  $("songCount").textContent = visible.length < songs.length
    ? `已显示 ${visible.length} / ${songs.length} 首`
    : `${songs.length} 首`;
  $("loadMoreButton").classList.toggle("hidden", visible.length >= songs.length);
  if (!songs.length) {
    $("songGrid").innerHTML = `<div class="empty-state panel">${
      query ? `没有匹配「${escapeHtml($("searchInput").value.trim())}」的歌曲` : "歌曲库为空"
    }</div>`;
    return;
  }
  $("songGrid").innerHTML = visible.map(song => `
    <article class="song-card panel" data-song="${encodeURIComponent(song.id)}" tabindex="0" role="button">
      ${song.cover_url ? `<img class="song-cover" src="${song.cover_url}" loading="lazy" decoding="async" alt="">` : ""}
      <div class="song-content">
        <div class="song-heading">
          <h3 class="song-title">${escapeHtml(song.title)}</h3>
          ${song.chart_type ? `<span class="chart-type${song.chart_type === "DX" ? " dx" : ""}">${escapeHtml(song.chart_type)}</span>` : ""}
        </div>
        <p class="song-artist">${escapeHtml(song.artist || "未知艺术家")}</p>
        <p class="song-meta">BPM ${escapeHtml(String(song.bpm || "—"))}</p>
        <div class="badges">
          ${(song.difficulties || []).map(diff =>
            `<span class="badge badge-d${diff.id}">${escapeHtml(diff.name)} · ${escapeHtml(String(diff.level))}</span>`
          ).join("")}
        </div>
      </div>
    </article>
  `).join("");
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
    state.songs = data.songs;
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
    $("meterEditor").value = "";
    setSweepEditorContent("");
    markSaved("meter", "");
    markSaved("sweep", "");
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
 * 并发加载指定难度的拍号与扫键文本，两个响应都成功后才切换编辑器状态。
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
      api(`/api/songs/${songId}/sweep/${difficulty}`),
    ]);
    if (request !== state.editorEpoch || state.activeSong?.id !== activeSongId) return;
    if (state.editorRevision !== editorRevision && !confirmDiscardChanges()) {
      highlightTab(state.difficulty);
      return;
    }
    state.difficulty = difficulty;
    const meterText = JSON.stringify(meter.data, null, 2);
    $("meterEditor").value = meterText;
    setSweepEditorContent(sweep.content);
    markSaved("meter", meterText);
    markSaved("sweep", sweep.content);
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
 * 拍号会影响扫键分行，因此仅在扫键编辑器没有未保存修改时加载新的排版。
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
    if (state.dirty.sweep) {
      toast("拍号文件已保存；扫键谱面有未保存修改，将在保存时按新拍号分行", "success");
      return;
    }
    const sweep = await api(`/api/songs/${songId}/sweep/${difficulty}`);
    if (!ownsEditor(activeSongId, difficulty, epoch)) return;
    // 获取重排结果期间仍可能输入扫键文本，所以响应回来后必须再次检查 dirty。
    if (state.dirty.sweep) {
      toast("拍号文件已保存；扫键谱面有未保存修改，将在保存时按新拍号分行", "success");
      return;
    }
    setSweepEditorContent(sweep.content);
    markSaved("sweep", sweep.content);
    toast("拍号文件已保存，扫键谱面已按新拍号重新分行", "success");
  });
}

/**
 * 保存当前扫键文本，服务端校验只增删 /S 并返回最终按拍号分行的版本。
 * 若等待保存时用户又输入了内容，只更新保存基准，不用服务器响应覆盖新输入。
 */
async function saveSweep() {
  if (!state.activeSong || !state.difficulty) return;
  const activeSongId = state.activeSong.id;
  const difficulty = state.difficulty;
  const epoch = state.editorEpoch;
  const content = $("sweepEditor").value;
  await withBusy($("saveSweepButton"), async () => {
    const result = await api(
      `/api/songs/${encodeURIComponent(activeSongId)}/sweep/${difficulty}`,
      {
        method: "PUT", body: JSON.stringify({content}),
      },
    );
    if (!ownsEditor(activeSongId, difficulty, epoch)) return;
    if ($("sweepEditor").value !== content) {
      state.saved.sweep = result.content;
      updateDirty("sweep");
      toast(`扫键标记文件已保存，共 ${result.markers} 个 /S；编辑器中还有新的未保存修改`, "success");
      return;
    }
    setSweepEditorContent(result.content);
    markSaved("sweep", result.content);
    toast(`扫键标记文件已保存，共 ${result.markers} 个 /S`, "success");
  });
}

/** 将当前编辑内容保存后提交完整处理任务，并开始跟踪返回的任务 ID。 */
async function startJob() {
  if (!state.activeSong || !state.difficulty) return;
  if (state.jobRunning) {
    toast("已有任务在运行，请先等待完成或停止当前任务", "error");
    return;
  }
  await withBusy($("runButton"), async () => {
    // “开始完整处理”就是一次提交：先落盘编辑器中的修改，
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

/** 缓存完整配置并填入当前表单可编辑的录制/编码选项。 */
async function loadSettings() {
  state.settings = await api("/api/settings");
  $("encoderInput").value = state.settings.encoder;
  $("widthInput").value = state.settings.recording.width;
  $("heightInput").value = state.settings.recording.height;
  $("fpsInput").value = state.settings.recording.fps;
  $("qualityInput").value = state.settings.recording.quality;
}

/** 在完整配置的副本上修改表单字段，以保留界面未展示的其他配置项。 */
async function saveSettings() {
  if (!state.settings) return;
  const data = structuredClone(state.settings);
  data.encoder = $("encoderInput").value;
  data.recording.width = Number($("widthInput").value);
  data.recording.height = Number($("heightInput").value);
  data.recording.fps = Number($("fpsInput").value);
  data.recording.quality = $("qualityInput").value;
  await withBusy($("saveSettingsButton"), async () => {
    const result = await api("/api/settings", {
      method: "PUT", body: JSON.stringify({data}),
    });
    state.settings = result.data;
    toast("设置已保存；录制参数将在重启后生效", "success");
  });
}

/** 查询环境摘要和各编码器可用原因；手动重检测时传 refresh=true 绕过探测缓存。 */
async function loadSystem(refresh = false) {
  const data = await api(`/api/system${refresh ? "?refresh=true" : ""}`);
  const caps = data.capabilities;
  $("systemStatus").textContent = caps
    ? `FFmpeg ${caps.version} · ${caps.selected_name} · MajdataView ${data.majdata_available ? "就绪" : "缺失"}`
    : `FFmpeg ${data.ffmpeg ? "检测失败" : "缺失"} · MajdataView ${data.majdata_available ? "就绪" : "缺失"}`;
  $("encoderDetails").innerHTML = caps ? caps.encoders.map(item =>
    `<div>${item.available ? "●" : "○"} ${escapeHtml(item.name)}：${item.available ? "可用" : escapeHtml(item.reason || "不可用")}</div>`
  ).join("") : escapeHtml(data.capability_error || "未找到 FFmpeg");
}

/**
 * 启动时集中绑定一次事件：列表用委托，固定控件直接绑定；编辑输入维护版本号，
 * 页面关闭和工作区切换共用未保存状态，防止不经确认丢失人工编辑。
 */
function bind() {
  let searchTimer = null;
  // 输入停止 150 毫秒后再过滤，连续键入不会为每个字符重建整个卡片网格。
  $("searchInput").addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.visibleSongs = 120;
      renderSongs();
    }, 150);
  });
  $("loadMoreButton").addEventListener("click", () => {
    state.visibleSongs += 120;
    renderSongs();
  });
  // 事件委托：一次绑定，重渲染后无需重复挂监听
  $("songGrid").addEventListener("click", event => {
    const card = event.target.closest(".song-card");
    if (!card || card.classList.contains("skeleton")) return;
    const id = decodeURIComponent(card.dataset.song);
    // 再次点击当前打开的歌曲时保持已选难度
    const keep = state.activeSong && state.activeSong.id === id ? state.difficulty : null;
    guard(openSong)(id, keep);
  });
  // 键盘可达：Enter/空格 激活聚焦的卡片
  $("songGrid").addEventListener("keydown", event => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const card = event.target.closest(".song-card");
    if (!card || card.classList.contains("skeleton")) return;
    event.preventDefault();
    card.click();
  });
  $("refreshButton").addEventListener("click", guard(() => loadSongs(true)));
  $("settingsButton").addEventListener("click", () => $("settingsPanel").classList.toggle("hidden"));
  $("probeButton").addEventListener("click", () => guard(loadSystem)(true));
  $("saveSettingsButton").addEventListener("click", guard(saveSettings));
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
  $("sweepEditor").addEventListener("input", () => {
    state.editorRevision += 1;
    updateDirty("sweep");
    updateSweepMeasureGutter();
  });
  $("sweepEditor").addEventListener("scroll", syncSweepMeasureGutter);
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    // 优先关闭设置面板，其次关闭工作区（有未保存修改时先确认）
    if (!$("settingsPanel").classList.contains("hidden")) {
      $("settingsPanel").classList.add("hidden");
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

/** DOM 已由文末 script 前的 HTML 建立；绑定交互后并行加载三个独立数据源。 */
async function boot() {
  bind();
  try {
    await Promise.all([loadSongs(), loadSettings(), loadSystem()]);
  } catch (error) {
    toast(error.message);
  }
}
boot();
