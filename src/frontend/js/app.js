/* Aria2c 下载器前端逻辑
 * 通信方式：唯一通道 window.pywebview.api（pywebview js_api 桥），
 * 数据更新由后端推送线程调用 window.__push(payload) 驱动。
 */
'use strict';

/* ---------- 工具 ---------- */

const $ = (sel) => document.querySelector(sel);

function fmtBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0, v = bytes;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${v >= 100 || i === 0 ? Math.round(v) : v.toFixed(1)} ${units[i]}`;
}

const fmtSpeed = (n) => `${fmtBytes(n)}/s`;

function fmtPercent(progress) {
  if (!Number.isFinite(progress)) return '0%';
  const p = progress >= 99.95 ? 100 : progress;
  return `${p.toFixed(1)}%`;
}

function baseName(url) {
  try {
    const u = new URL(url);
    const seg = u.pathname.split('/').filter(Boolean).pop();
    return seg ? decodeURIComponent(seg) : u.hostname;
  } catch {
    return url.slice(0, 60);
  }
}

/* ---------- 状态 ---------- */

const state = {
  tasks: [],
  config: null,
  filter: 'all',
  aria2Ok: false,
  aria2Error: null,
  appVersion: '',
  submitting: false,
  torrentRevision: 0,
  torrentReady: false,
  aria2Info: null,
  torrentFile: null,   // 新建任务弹窗中已选择的 .torrent 文件路径
  torrentFiles: [],    // 所选种子的文件列表（多文件种子，供选择性下载）
  fileTaskGid: null,   // 正在修改文件选择的 BT 任务 gid
};

function statusText(status) {
  return I18N.t(`status.${status}`) === `status.${status}` ? status : I18N.t(`status.${status}`);
}

/* ---------- 后端桥接 ---------- */

async function callApi(method, ...args) {
  if (!window.pywebview || !window.pywebview.api) {
    throw new Error(I18N.t('err.backendNotReady'));
  }
  return await window.pywebview.api[method](...args);
}

async function callWithToast(method, ...args) {
  try {
    const result = await callApi(method, ...args);
    if (result?.message) {
      const key = method === 'resume_task' ? 'action.' + result.status : 'action.' + method;
      toast(I18N.t(key) === key ? result.message : I18N.t(key));
    }
    return result;
  } catch (e) {
    toast(cleanError(e), 'error');
    throw e;
  }
}

function cleanError(e) {
  let msg = e instanceof Error ? e.message : String(e);
  // pydantic 校验错误信息太长，只取第一行
  msg = msg.split('\n')[0];
  return msg.length > 200 ? msg.slice(0, 200) + '…' : msg;
}

/* ---------- 渲染 ---------- */

const taskCards = new Map(); // gid -> {card, refs}

function applyCardTitles(refs) {
  refs.pause.title = I18N.t('title.pause');
  refs.resume.title = I18N.t('title.resume');
  refs.files.title = I18N.t('title.files');
  refs.folder.title = I18N.t('title.folder');
  refs.del.title = I18N.t('title.delete');
}

/* 语言切换：刷新静态节点后，重建所有任务卡片（动态文案随语言变化） */
window.__onLanguageChanged = () => {
  for (const [gid, entry] of taskCards) {
    entry.card.remove();
    taskCards.delete(gid);
  }
  if (state.aria2Info) applyData({ aria2: state.aria2Info, app_version: state.appVersion });
  render();
};

function statusBadge(status) {
  const el = document.createElement('span');
  el.className = `status-badge status-${status}`;
  el.textContent = statusText(status);
  return el;
}

function createCard(task) {
  const card = document.createElement('div');
  card.className = 'task-card';
  card.innerHTML = `
    <div class="task-head">
      <div class="task-name"></div>
    </div>
    <div class="progress-wrap">
      <div class="progress"><div class="progress-bar"></div></div>
      <div class="progress-text"></div>
    </div>
    <div class="task-meta">
      <span class="meta-item size"></span>
      <span class="meta-item speed"></span>
      <span class="meta-item conn"></span>
      <div class="task-actions">
        <button class="icon-btn act-pause"></button>
        <button class="icon-btn act-resume"></button>
        <button class="icon-btn act-files"></button>
        <button class="icon-btn act-folder"></button>
        <button class="icon-btn danger act-delete"></button>
      </div>
    </div>
    <div class="task-error"></div>`;

  const refs = {
    head: card.querySelector('.task-head'),
    name: card.querySelector('.task-name'),
    bar: card.querySelector('.progress-bar'),
    progressText: card.querySelector('.progress-text'),
    size: card.querySelector('.size'),
    speed: card.querySelector('.meta-item.speed'),
    conn: card.querySelector('.meta-item.conn'),
    err: card.querySelector('.task-error'),
    pause: card.querySelector('.act-pause'),
    resume: card.querySelector('.act-resume'),
    files: card.querySelector('.act-files'),
    folder: card.querySelector('.act-folder'),
    del: card.querySelector('.act-delete'),
  };

  refs.pause.innerHTML = pauseSvg();
  refs.resume.innerHTML = playSvg();
  refs.files.innerHTML = filesSvg();
  refs.folder.innerHTML = folderSvg();
  refs.del.innerHTML = trashSvg();
  applyCardTitles(refs);

  refs.pause.addEventListener('click', () => callWithToast('pause_task', task.gid));
  refs.resume.addEventListener('click', () => callWithToast('resume_task', task.gid));
  refs.files.addEventListener('click', () => openTaskFiles(task));
  refs.del.addEventListener('click', async () => {
    const name = displayName(task);
    if (confirm(I18N.t('confirm.deleteTask', { name }))) {
      await callWithToast('remove_task', task.gid);
    }
  });
  refs.folder.addEventListener('click', () => {
    callWithToast('open_folder', task.save_dir).catch(() => {});
  });

  return { card, refs };
}

function displayName(task) {
  return task.filename || (task.urls && task.urls[0] ? baseName(task.urls[0]) : task.gid);
}

function updateCard(task) {
  let entry = taskCards.get(task.gid);
  if (!entry) {
    entry = createCard(task);
    taskCards.set(task.gid, entry);
    $('#taskList').appendChild(entry.card);
  }
  const { card, refs } = entry;

  refs.name.textContent = displayName(task);
  refs.name.title = task.urls ? task.urls.join('\n') : task.gid;

  // 状态徽章
  const badge = refs.head.querySelector('.status-badge');
  const badgeText = statusText(task.status);
  if (!badge || badge.textContent !== badgeText) {
    if (badge) badge.remove();
    refs.head.appendChild(statusBadge(task.status));
  }

  refs.bar.style.width = `${task.progress}%`;
  refs.bar.classList.toggle('error', task.status === 'error');
  refs.progressText.textContent = fmtPercent(task.progress);

  refs.size.textContent = `${fmtBytes(task.completed_length)} / ${fmtBytes(task.total_length)}`;
  refs.speed.textContent = task.status === 'active' ? fmtSpeed(task.download_speed) : '';
  refs.speed.hidden = task.status !== 'active';
  if (task.status === 'active' && !task.is_bittorrent) {
    const now = performance.now();
    const samples = entry.samples ??= [];
    while (samples.length && (now - samples[0].time > 16000 || samples[0].bytes > task.completed_length))
      samples.shift();
    if (!samples.length || now - samples[samples.length - 1].time >= 500)
      samples.push({time: now, bytes: task.completed_length});
    const seconds = (now - samples[0].time) / 1000;
    if (seconds >= 2) {
      const mean = (task.completed_length - samples[0].bytes) / seconds;
      refs.speed.textContent += ' · ' + I18N.t('speed.average', { s: Math.round(seconds), speed: fmtSpeed(mean) });
    }
  } else {
    entry.samples = [];
  }
  refs.conn.textContent = btMetaText(task);
  refs.err.textContent = task.error_message || '';
  refs.err.hidden = !task.error_message;

  // 按钮显隐
  refs.pause.hidden = !['active', 'waiting'].includes(task.status);
  refs.resume.hidden = task.status !== 'paused';
  // 多文件 BT 任务的「选择文件」按钮（下载中/等待/已暂停时可修改）
  refs.files.hidden = !(
    task.is_bittorrent && task.num_files > 1 &&
    ['active', 'waiting', 'paused'].includes(task.status)
  );
  refs.folder.hidden = !task.save_dir;
}

/* BT 任务元信息：做种中 / 做种人数 / 分享率 */
function btMetaText(task) {
  if (!task.is_bittorrent) {
    return task.connections ? I18N.t('conn.n', { n: task.connections }) : '';
  }
  // 元数据获取中：总大小未知
  if (!task.total_length && task.status === 'active') {
    return I18N.t('bt.metaFetching');
  }
  const parts = [];
  const done = task.status === 'complete' || task.progress >= 100;
  if (done && task.status === 'active') {
    parts.push(task.upload_speed > 0
      ? I18N.t('bt.seedingSpeed', { speed: fmtSpeed(task.upload_speed) })
      : I18N.t('bt.seedingWait'));
  }
  if (task.num_seeders != null && task.status === 'active') {
    parts.push(I18N.t('bt.seeders', { n: task.num_seeders }));
  }
  if (done && task.total_length > 0) {
    parts.push(I18N.t('bt.ratio', { r: task.upload_length != null && task.completed_length > 0 ? (task.upload_length / task.completed_length).toFixed(2) : '—' }));
  }
  if (task.num_files != null && task.num_files > 1) {
    parts.push(I18N.t('bt.nFiles', { n: task.num_files }));
  }
  return parts.join(' · ');
}

function render() {
  const counts = { all: state.tasks.length, active: 0, waiting: 0, paused: 0, complete: 0, error: 0 };
  for (const t of state.tasks) {
    if (counts[t.status] !== undefined) counts[t.status]++;
  }
  document.querySelectorAll('[data-count]').forEach((el) => {
    el.textContent = counts[el.dataset.count] ?? 0;
  });

  const visible = state.tasks.filter((t) => {
    if (state.filter === 'all') return true;
    if (state.filter === 'active') return t.status === 'active';
    if (state.filter === 'waiting') return t.status === 'waiting';
    if (state.filter === 'paused') return t.status === 'paused';
    if (state.filter === 'complete') return t.status === 'complete';
    if (state.filter === 'error') return t.status === 'error';
    return true;
  });

  // 键控更新：复用已有卡片，删除消失的任务
  const alive = new Set(visible.map((t) => t.gid));
  for (const [gid, entry] of taskCards) {
    if (!alive.has(gid)) {
      entry.card.remove();
      taskCards.delete(gid);
    }
  }
  for (const task of visible) updateCard(task);

  $('#emptyState').hidden = visible.length > 0;
  $('#taskList').hidden = visible.length === 0;
}

function applyData(payload) {
  if (payload.config) state.config = payload.config;
  if ('history_warning' in payload) {
    if (payload.history_warning && payload.history_warning !== state.historyWarning)
      toast(payload.history_warning, 'error');
    state.historyWarning = payload.history_warning;
  }
  if (payload.app_version) {
    state.appVersion = payload.app_version;
    $('#appVersion').textContent = I18N.t('version', { v: payload.app_version });
  }
  if (payload.tasks) {
    state.tasks = payload.tasks;
  }
  if (payload.aria2) {
    const info = payload.aria2;
    state.aria2Info = info;
    state.aria2Ok = !!info.ok;
    if (!info.ok) for (const {refs} of taskCards.values()) refs.speed.hidden = true;
    state.aria2Error = info.error;
    const starting = !!info.starting && !info.ok;
    const dot = $('#connDot');
    dot.className = `dot ${state.aria2Ok ? 'ok' : (starting ? 'warn' : '')}`;
    $('#connText').textContent = state.aria2Ok
      ? I18N.t('conn.ok')
      : (starting ? I18N.t('conn.starting') : I18N.t('conn.lost'));
    const banner = $('#offlineBanner');
    banner.hidden = state.aria2Ok;
    banner.classList.toggle('starting', starting);
    $('#offlineText').textContent = state.aria2Ok
      ? ''
      : (starting
        ? I18N.t('banner.starting')
        : I18N.t('banner.error', { err: info.error || I18N.t('err.unknown') }));
  }
  if (payload.stats) {
    $('#speedText').textContent = fmtSpeed(payload.stats.download_speed || 0);
  }
  if (payload.tasks) render();
}

/* 后端推送入口 */
window.__push = (payload) => {
  try { applyData(payload); } catch (e) { console.error('处理推送失败', e); }
};

/* ---------- 通知 ---------- */

function toast(message, type = 'ok') {
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  el.textContent = message;
  $('#toasts').appendChild(el);
  setTimeout(() => {
    el.style.opacity = '0';
    el.style.transition = 'opacity 0.25s';
    setTimeout(() => el.remove(), 250);
  }, type === 'error' ? 5000 : 2600);
}

/* ---------- 弹窗 ---------- */

function openModal(id) { document.getElementById(id).classList.remove('hidden'); }
function closeModal(id) { document.getElementById(id).classList.add('hidden'); }

document.querySelectorAll('[data-close]').forEach((btn) => {
  btn.addEventListener('click', () => closeModal(btn.dataset.close));
});
document.querySelectorAll('.modal-mask').forEach((mask) => {
  mask.addEventListener('click', (e) => { if (e.target === mask) mask.classList.add('hidden'); });
});

/* ---------- 新建任务 ---------- */

function openNewTask() {
  $('#taskUrls').value = '';
  setTorrentChip(null);
  $('#taskSaveDir').value = state.config?.default_download_dir || '';
  $('#taskConnections').value = state.config?.default_connections ?? 16;
  $('#taskSplits').value = state.config?.default_splits ?? 16;
  $('#taskMaxSpeed').value = '';
  $('#taskFilename').value = '';
  openModal('newTaskModal');
  $('#taskUrls').focus();
}

async function chooseTorrent() {
  try {
    const path = await callApi('select_torrent_file');
    if (!path) return;
    setTorrentChip(path);
    await loadTorrentFiles(path, state.torrentRevision);
  } catch (e) {
    toast(cleanError(e), 'error');
  }
}

/* 解析所选种子：多文件种子显示文件列表供勾选，单文件种子跳过 */
async function loadTorrentFiles(path, revision) {
  try {
    const meta = await callApi('parse_torrent_file', { path });
    if (revision !== state.torrentRevision) return;
    if (meta.is_multi && meta.files.length > 1) {
      state.torrentFiles = meta.files;
      buildFileList($('#newFileList'), meta.files, () => true);
      $('#torrentFiles').hidden = false;
    } else {
      state.torrentFiles = [];
      $('#torrentFiles').hidden = true;
    }
    state.torrentReady = true;
    $('#btnSubmitTask').disabled = false;
  } catch (e) {
    if (revision !== state.torrentRevision) return;
    state.torrentFiles = [];
    $('#torrentFiles').hidden = true;
    toast(`${I18N.t('err.torrentFiles', { err: cleanError(e) })}`, 'error');
  }
}

function setTorrentChip(path) {
  state.torrentRevision++;
  state.torrentFile = path;
  state.torrentFiles = [];
  state.torrentReady = false;
  $('#torrentFiles').hidden = true;
  $('#btnSubmitTask').disabled = !!path || state.submitting;
  $('#taskUrls').disabled = !!path;
  $('#hfOptions').hidden = !!path || !isHuggingFace();
  for (const id of ['taskConnections', 'taskSplits', 'taskMaxSpeed', 'taskFilename'])
    $('#' + id).disabled = !!path;
  const chip = $('#torrentChip');
  if (path) {
    const name = path.split(/[\\/]/).pop();
    chip.textContent = `✕ ${name}`;
    chip.title = `${path}\n${I18N.t('chip.clickCancel')}`;
    chip.hidden = false;
    // 种子任务不需要连接数/分片数等 HTTP 专属项
    $('#taskUrls').placeholder = I18N.t('newTask.torrentSelected');
  } else {
    state.torrentFiles = [];
    $('#torrentFiles').hidden = true;
    chip.hidden = true;
    chip.textContent = '';
    $('#taskUrls').placeholder = I18N.t('newTask.urlsPlaceholder');
  }
}

async function submitTask() {
  if (state.submitting || (state.torrentFile && !state.torrentReady)) return;
  state.submitting = true;
  $('#btnSubmitTask').disabled = true;
  try {
    await createTask();
  } finally {
    state.submitting = false;
    $('#btnSubmitTask').disabled = !!state.torrentFile && !state.torrentReady;
  }
}

async function createTask() {
  // 种子文件优先：选择了 .torrent 则忽略链接输入
  if (state.torrentFile) {
    const payload = {
      path: state.torrentFile,
      save_dir: $('#taskSaveDir').value || null,
    };
    // 多文件种子：仅下载勾选的文件（全部勾选时不传，等同全量）
    if (state.torrentFiles.length > 0) {
      const indices = selectedIndices($('#newFileList'));
      if (indices.length === 0) { toast(I18N.t('err.selectOneFile'), 'error'); return; }
      if (indices.length < state.torrentFiles.length) payload.files = indices;
    }
    try {
      await callWithToast('create_torrent_task', payload);
      closeModal('newTaskModal');
    } catch (_) { /* 错误已提示 */ }
    return;
  }

  const urlsText = $('#taskUrls').value.trim();
  const urls = urlsText.split('\n').map(u => u.trim()).filter(Boolean);
  if (urls.length === 0) { toast(I18N.t('err.needUrl'), 'error'); return; }

  const payload = {
    urls,
    save_dir: $('#taskSaveDir').value || null,
    connections: clampInt($('#taskConnections').value, 1, 16, 16),
    splits: clampInt($('#taskSplits').value, 1, 16, 16),
  };
  const filename = $('#taskFilename').value.trim();
  if (filename && urls.length === 1) payload.filename = filename;
  const maxSpeed = $('#taskMaxSpeed').value.trim();
  if (maxSpeed) payload.max_speed = maxSpeed;

  try {
    const result = await callApi('create_task', payload);
    const failed = result.failed || [];
    if (failed.length) {
      $('#taskUrls').value = failed.map(f => urls[f.index]).join('\n');
      toast(I18N.t('action.partial', { n: result.count, failed: failed.length, err: failed[0].error }), 'error');
      return;
    }
    toast(I18N.t('action.created', { n: result.count }));
    closeModal('newTaskModal');
  } catch (e) { toast(cleanError(e), 'error'); }
}

function clampInt(v, min, max, dflt) {
  const n = parseInt(v, 10);
  if (!Number.isFinite(n)) return dflt;
  return Math.min(max, Math.max(min, n));
}

/* ---------- BT 文件选择（新建种子任务 / 已有任务共用渲染） ---------- */

/* 拆分文件路径为目录前缀与文件名：
 * 多文件种子路径首段为种子目录名（弹窗标题已展示），跳过 */
function fileSplit(f) {
  const parts = (Array.isArray(f.path)
    ? f.path
    : String(f.path || '').replace(/\\/g, '/').split('/')
  ).filter(Boolean);
  const name = parts[parts.length - 1] || '?';
  const folder = parts.length > 2 ? parts.slice(1, -1).join('/') : '';
  return { folder, name };
}

function buildFileList(listEl, files, getSelected) {
  listEl.innerHTML = '';
  for (const f of files) {
    const { folder, name } = fileSplit(f);
    const row = document.createElement('div');
    row.className = 'file-row';
    row.dataset.index = f.index;
    row.dataset.length = f.length || 0;
    row.innerHTML = `
      <input type="checkbox" class="file-check">
      <div class="file-label"><span class="file-folder"></span><span class="file-name"></span></div>
      <span class="file-size"></span>`;
    const cb = row.querySelector('.file-check');
    cb.checked = getSelected ? !!getSelected(f) : true;
    if (folder) row.querySelector('.file-folder').textContent = `${folder}/`;
    row.querySelector('.file-name').textContent = name;
    row.querySelector('.file-label').title = folder ? `${folder}/${name}` : name;
    row.querySelector('.file-size').textContent = fmtBytes(f.length || 0);
    row.addEventListener('click', (e) => {
      if (e.target !== cb) cb.checked = !cb.checked;
      updateFileSummary(listEl.closest('.file-select'));
    });
    listEl.appendChild(row);
  }
  updateFileSummary(listEl.closest('.file-select'));
}

function updateFileSummary(scope) {
  if (!scope) return;
  const rows = scope.querySelectorAll('.file-row');
  let sel = 0, size = 0;
  rows.forEach((row) => {
    const checked = row.querySelector('.file-check').checked;
    row.classList.toggle('checked', checked);
    if (checked) { sel++; size += Number(row.dataset.length) || 0; }
  });
  const master = scope.querySelector('.file-master');
  if (master) {
    master.checked = rows.length > 0 && sel === rows.length;
    master.indeterminate = sel > 0 && sel < rows.length;
  }
  scope.querySelector('.file-summary').textContent =
    I18N.t('files.selected', { sel, total: rows.length, size: fmtBytes(size) });
}

function selectedIndices(listEl) {
  return [...listEl.querySelectorAll('.file-check:checked')]
    .map((cb) => Number(cb.closest('.file-row').dataset.index));
}

/* 已有 BT 任务：查看/修改文件选择 */
async function openTaskFiles(task) {
  try {
    const data = await callApi('get_task_files', task.gid);
    state.fileTaskGid = task.gid;
    $('#btFilesName').textContent = data.name || displayName(task);
    buildFileList($('#btFileList'), data.files, (f) => f.selected);
    openModal('btFilesModal');
  } catch (e) {
    toast(cleanError(e), 'error');
  }
}

async function saveTaskFiles() {
  if (!state.fileTaskGid) return;
  const indices = selectedIndices($('#btFileList'));
  if (indices.length === 0) { toast(I18N.t('err.selectOneFile'), 'error'); return; }
  try {
    await callWithToast('set_task_files', state.fileTaskGid, indices);
    closeModal('btFilesModal');
  } catch (_) { /* 错误已提示 */ }
}

/* ---------- 设置 ---------- */

// 三种做种分享模式 → aria2 启动参数（--seed-ratio / --seed-time，任一先到即停）
const SEED_PRESETS = {
  none:     { ratio: 0,    time: -1 }, // 引擎显式 seed-time=0
  standard: { ratio: 1.0,  time: 0 },  // 上传到下载量的 100% 后停止
  deep:     { ratio: 0,    time: 0 },  // 不限量永久做种，直到删除任务
};

function detectSeedPreset(ratio, time) {
  for (const [key, p] of Object.entries(SEED_PRESETS)) {
    if (Math.abs(p.ratio - ratio) < 1e-9 && p.time === time) return key;
  }
  return null; // 自定义
}

function setSeedPresetUI(preset) {
  document.querySelectorAll('#seedPresetGroup .preset-card').forEach((card) => {
    card.classList.toggle('active', card.dataset.preset === preset);
  });
  $('#seedAdv').classList.toggle('is-custom', preset === null);
  $('#seedAdv').hidden = preset === 'none';
}

function applySeedPreset(key) {
  const p = SEED_PRESETS[key];
  if (!p) return;
  $('#cfgSeedRatio').value = p.ratio;
  $('#cfgSeedTime').value = Math.max(0, p.time);
  setSeedPresetUI(key);
}

function syncPresetFromInputs() {
  const ratio = clampFloat($('#cfgSeedRatio').value, 0, 100, 1);
  const time = parseInt($('#cfgSeedTime').value, 10) || 0;
  setSeedPresetUI(detectSeedPreset(ratio, time));
}

function openSettings() {
  const c = state.config || {};
  $('#cfgLanguage').value = c.language || '';
  $('#cfgDownloadDir').value = c.default_download_dir || '';
  $('#cfgConnections').value = c.default_connections ?? 16;
  $('#cfgSplits').value = c.default_splits ?? 16;
  $('#cfgConcurrent').value = c.max_concurrent_downloads ?? 5;
  $('#cfgLimit').value = c.max_overall_download_limit || '';
  $('#cfgProxyMode').value = c.proxy_mode || 'none';
  $('#cfgProxyUrl').value = c.proxy_url || '';
  updateProxyUrlVisibility();
  // BT / 做种：按比率/时长反推分享模式
  const ratio = c.bt_seed_ratio ?? 1;
  const time = c.bt_seed_time ?? 0;
  $('#cfgSeedRatio').value = ratio;
  $('#cfgSeedTime').value = Math.max(0, time);
  setSeedPresetUI(detectSeedPreset(ratio, time));
  $('#cfgBtPort').value = c.bt_listen_port || '6881-6999';
  $('#cfgDht').checked = c.bt_enable_dht !== false;
  $('#cfgTrackers').value = c.bt_trackers || '';
  refreshBrowserStatus();
  openModal('settingsModal');
}

async function browseConfigDir() {
  try {
    const dir = await callApi('select_directory');
    if (dir) $('#cfgDownloadDir').value = dir;
  } catch (e) {
    toast(cleanError(e), 'error');
  }
}

async function saveConfig() {
  try {
    const result = await callApi('save_config', {
      language: $('#cfgLanguage').value || null,
      default_download_dir: $('#cfgDownloadDir').value,
      default_connections: clampInt($('#cfgConnections').value, 1, 16, 16),
      default_splits: clampInt($('#cfgSplits').value, 1, 16, 16),
      max_concurrent_downloads: clampInt($('#cfgConcurrent').value, 1, 20, 5),
      max_overall_download_limit: $('#cfgLimit').value.trim() || null,
      proxy_mode: $('#cfgProxyMode').value || 'none',
      proxy_url: $('#cfgProxyUrl').value.trim() || null,
      bt_seed_ratio: clampFloat($('#cfgSeedRatio').value, 0, 100, 1),
      bt_seed_time: $('#seedAdv').hidden ? -1 : clampInt($('#cfgSeedTime').value, 0, 10080, 0),
      bt_listen_port: $('#cfgBtPort').value.trim() || '6881-6999',
      bt_enable_dht: $('#cfgDht').checked,
      bt_trackers: $('#cfgTrackers').value.trim() || null,
    });
    state.config = result.config;
    I18N.setLanguage(state.config.language);
    if (result.warning) toast(result.warning, 'error');
    else toast(I18N.t(result.restart ? 'action.restart' : 'action.saved'));
    closeModal('settingsModal');
  } catch (e) { toast(cleanError(e), 'error'); }
}

function clampFloat(v, min, max, dflt) {
  const n = parseFloat(v);
  if (!Number.isFinite(n)) return dflt;
  return Math.min(max, Math.max(min, n));
}

function updateProxyUrlVisibility() {
  const manual = $('#cfgProxyMode').value === 'manual';
  const field = $('#proxyUrlField');
  if (field) field.style.display = manual ? '' : 'none';
}

/* ---------- 浏览器扩展集成 ---------- */

function setBrowserChip(sel, ok) {
  const dot = $(sel);
  if (!dot) return;
  dot.classList.toggle('ok', !!ok);
  const chip = dot.closest('.browser-chip');
  chip.classList.toggle('ok', !!ok);
  chip.title = ok ? I18N.t('browser.registered') : I18N.t('browser.notRegistered');
}

function renderBrowserStatus(status) {
  setBrowserChip('#browserChromeDot', status && status.chrome);
  setBrowserChip('#browserEdgeDot', status && status.edge);
  $('#browserExtPath').value = (status && status.extension_dir) || '';
}

async function refreshBrowserStatus() {
  try {
    renderBrowserStatus(await callApi('get_browser_integration_status'));
  } catch (_) { /* 静默：状态不可用不影响设置页 */ }
}

async function installBrowserIntegration() {
  const btn = $('#btnInstallBrowser');
  const original = btn.textContent;
  btn.disabled = true;
  btn.textContent = I18N.t('browser.installing');
  try {
    renderBrowserStatus(await callApi('install_browser_integration'));
    toast(I18N.t('browser.installOk'), 'ok');
  } catch (e) {
    toast(I18N.t('browser.installFailed', { err: cleanError(e) }), 'error');
  } finally {
    btn.disabled = false;
    btn.textContent = original;
  }
}

async function copyExtPath() {
  const path = $('#browserExtPath').value;
  if (!path) return;
  try {
    await navigator.clipboard.writeText(path);
    toast(I18N.t('browser.copied'), 'ok');
  } catch (_) { /* 剪贴板不可用时静默 */ }
}

/* ---------- 事件绑定 ---------- */

function isHuggingFace() {
  return /^https?:\/\/(?:www\.)?huggingface\.co\//im.test($('#taskUrls').value.trim());
}

function bindEvents() {
  $('#taskUrls').addEventListener('input', () => {
    $('#hfOptions').hidden = !isHuggingFace();
  });
  for (const btn of document.querySelectorAll('[data-hf-count]')) {
    btn.addEventListener('click', () => {
      $('#taskConnections').value = btn.dataset.hfCount;
      $('#taskSplits').value = btn.dataset.hfCount;
    });
  }
  $('#btnNewTask').addEventListener('click', openNewTask);
  $('#btnEmptyNew').addEventListener('click', openNewTask);
  $('#btnSubmitTask').addEventListener('click', submitTask);
  $('#btnChooseTorrent').addEventListener('click', chooseTorrent);
  $('#torrentChip').addEventListener('click', () => setTorrentChip(null)); // 点击取消选择
  $('#btnChooseDir').addEventListener('click', async () => {
    try {
      const dir = await callApi('select_directory');
      if (dir) $('#taskSaveDir').value = dir;
    } catch (e) { toast(cleanError(e), 'error'); }
  });

  $('#btnSettings').addEventListener('click', openSettings);
  $('#btnCfgBrowse').addEventListener('click', browseConfigDir);
  $('#btnSaveConfig').addEventListener('click', saveConfig);
  $('#btnInstallBrowser').addEventListener('click', installBrowserIntegration);
  $('#btnCopyExtPath').addEventListener('click', copyExtPath);

  // BT 文件选择：主控「全选」复选框 + 已有任务弹窗保存
  document.querySelectorAll('.file-master').forEach((master) => {
    master.addEventListener('change', () => {
      const scope = master.closest('.file-select');
      scope.querySelectorAll('.file-check').forEach((cb) => { cb.checked = master.checked; });
      updateFileSummary(scope);
    });
  });
  $('#btnSaveFiles').addEventListener('click', saveTaskFiles);

  // 做种分享模式：点击卡片套用预设；手动改高级输入后自动变为"自定义"
  $('#seedPresetGroup').addEventListener('click', (e) => {
    const card = e.target.closest('.preset-card');
    if (card) applySeedPreset(card.dataset.preset);
  });
  $('#seedPresetGroup').addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    const card = e.target.closest('.preset-card');
    if (card) { e.preventDefault(); applySeedPreset(card.dataset.preset); }
  });
  $('#cfgSeedRatio').addEventListener('input', syncPresetFromInputs);
  $('#cfgSeedTime').addEventListener('input', syncPresetFromInputs);
  $('#cfgProxyMode').addEventListener('change', updateProxyUrlVisibility);

  $('#btnPauseAll').addEventListener('click', () => callWithToast('pause_all'));
  $('#btnResumeAll').addEventListener('click', () => callWithToast('resume_all'));

  $('#filters').addEventListener('click', (e) => {
    const btn = e.target.closest('.filter');
    if (!btn) return;
    document.querySelectorAll('.filter').forEach((f) => f.classList.remove('active'));
    btn.classList.add('active');
    state.filter = btn.dataset.filter;
    render();
  });

  // 连接数/分片数步进器
  document.querySelectorAll('[data-step]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const input = document.getElementById(
        btn.dataset.step === 'connections' ? 'taskConnections' : 'taskSplits'
      );
      const current = parseInt(input.value, 10) || 16;
      const next = current + parseInt(btn.dataset.delta, 10);
      input.value = Math.min(16, Math.max(1, next));
    });
  });
}

/* ---------- 主题（跟随系统） ---------- */

function applyTheme() {
  const dark = window.matchMedia('(prefers-color-scheme: dark)').matches;
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
}

/* ---------- 启动 ---------- */

async function waitForPywebview(timeoutMs = 8000) {
  const start = Date.now();
  while (!(window.pywebview && window.pywebview.api)) {
    if (Date.now() - start > timeoutMs) throw new Error(I18N.t('err.initTimeout'));
    await new Promise((r) => setTimeout(r, 100));
  }
}

async function bootstrap() {
  applyTheme();
  I18N.setLanguage(null); // 先按系统语言渲染静态界面
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', applyTheme);
  bindEvents();

  try {
    await waitForPywebview();
    const payload = await window.pywebview.api.init();
    I18N.setLanguage(payload.config?.language || null);
    applyData(payload);
  } catch (e) {
    toast(cleanError(e), 'error');
  }
}

document.addEventListener('DOMContentLoaded', bootstrap);

/* ---------- SVG 图标 ---------- */
function pauseSvg() {
  return '<svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor"><rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/></svg>';
}
function playSvg() {
  return '<svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor"><polygon points="7 4 20 12 7 20 7 4"/></svg>';
}
function filesSvg() {
  return '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M9 13h6M9 17h6"/></svg>';
}
function folderSvg() {
  return '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z"/></svg>';
}
function trashSvg() {
  return '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 6h18M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2m3 0v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6h14z"/></svg>';
}
