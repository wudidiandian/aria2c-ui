/* Aria2c 下载器 i18n 模块（零依赖）
 * 用法：
 *   t('key', {name: 'x'})          — 取翻译，支持 {name} 占位符
 *   setLanguage('zh-CN' | 'en' | null)  — null = 跟随系统
 *   applyI18n()                    — 应用到所有 data-i18n* 属性的静态节点
 * 静态文案约定：
 *   data-i18n="key"                — textContent
 *   data-i18n-title="key"          — title 属性
 *   data-i18n-placeholder="key"    — placeholder 属性
 */
'use strict';

(function () {
  const MESSAGES = {
    'zh-CN': {
      'app.title': '下载器',
      'app.docTitle': 'Aria2c 下载器',
      'conn.connecting': '连接中…',
      'conn.ok': '已连接',
      'conn.starting': '启动中',
      'hf.hint': 'Hugging Face 大文件可先试单连接。若速度不理想，可试 4 路。下方按钮会调整本次所有链接的连接数与分片数。',
      'speed.average': '{s} 秒平均 {speed}',
      'hf.single': '单连接',
      'hf.four': '4 路下载',
      'action.saved': '配置已保存',
      'action.restart': '已保存，部分 BT 设置需重启后生效',
      'action.created': '已创建 {n} 个任务',
      'action.partial': '已创建 {n} 个，未确认或失败 {failed} 个。请核对列表后重试。{err}',
      'action.active': '下载已继续',
      'action.waiting': '已进入队列',
      'action.complete': '任务已完成',
      'action.pause_task': '任务已暂停',
      'action.pause_all': '已请求暂停全部',
      'action.resume_all': '已请求继续全部',
      'action.remove_task': '任务已删除',
      'action.create_torrent_task': 'BT 任务已创建',
      'action.set_task_files': '已更新文件选择',
      'action.open_folder': '已打开目录',
      'conn.lost': '未连接',
      'app.speedTitle': '总下载速度',
      'btn.resumeAll': '全部继续',
      'btn.pauseAll': '全部暂停',
      'btn.settings': '设置',
      'btn.newTask': '新建任务',
      'banner.offline': 'aria2c 未连接，正在重试…',
      'banner.starting': 'aria2c 启动中，请稍候…',
      'banner.error': 'aria2c 连接异常：{err}',
      'filter.all': '全部',
      'filter.active': '下载中',
      'filter.waiting': '等待中',
      'filter.paused': '已暂停',
      'filter.complete': '已完成',
      'filter.error': '出错',
      'empty.desc': '暂无下载任务',
      'empty.new': '新建下载任务',

      /* 新建任务弹窗 */
      'newTask.title': '新建下载任务',
      'newTask.torrent': '添加种子文件（.torrent）',
      'newTask.selectAll': '全选',
      'newTask.hintFiles': '仅下载勾选的文件，未勾选的文件不会占用磁盘空间',
      'newTask.orPaste': '或粘贴链接',
      'newTask.urlsLabel': '下载链接（每行一个，每个链接创建一个独立任务）',
      'newTask.urlsPlaceholder': '每行一个链接，每行将创建为独立任务\nhttps://example.com/file.zip\nmagnet:?xt=urn:btih:...（支持磁力/BT）',
      'newTask.saveDir': '保存目录',
      'newTask.defaultDir': '使用默认目录',
      'btn.choose': '选择',
      'newTask.connections': '连接数',
      'newTask.splits': '分片数',
      'newTask.maxSpeed': '单任务限速（可选，如 10M / 500K）',
      'newTask.maxSpeedPh': '不限速',
      'newTask.filename': '文件名（仅单链接时可指定）',
      'newTask.filenamePh': '自动识别',
      'btn.cancel': '取消',
      'btn.create': '创建任务',
      'newTask.torrentSelected': '已选择种子文件，链接输入框将被忽略',
      'chip.clickCancel': '（点击取消选择）',
      'err.selectOneFile': '请至少勾选一个要下载的文件',
      'err.needUrl': '请至少输入一个下载链接，或选择种子文件',
      'err.torrentFiles': '读取种子文件列表失败：{err}',

      /* 设置弹窗 */
      'settings.title': '设置',
      'settings.downloadDir': '默认下载目录',
      'btn.browse': '浏览',
      'settings.connections': '默认连接数 (1-16)',
      'settings.splits': '默认分片数 (1-16)',
      'settings.concurrent': '同时下载任务数 (1-20)',
      'settings.limit': '全局限速（如 10M，留空不限）',
      'settings.limitPh': '不限速',
      'settings.proxyMode': '下载代理（下载海外资源需要）',
      'settings.proxyNone': '不使用代理',
      'settings.proxySystem': '跟随系统代理',
      'settings.proxyManual': '手动指定代理',
      'settings.proxyUrl': '代理服务器地址',
      'settings.proxyUrlPh': 'http://127.0.0.1:7890',
      'settings.sectionBT': 'BT / 做种',
      'settings.shareMode': '分享模式（下载完成后如何回馈社区）',
      'seed.none.name': '不分享资源',
      'seed.none.tag': '几乎不上传',
      'seed.none.desc': '下载完成即停止上传。不回馈社区：冷门资源可能因此无人供给，部分站点会限制这类"只下不上"的用户。',
      'seed.standard.name': '标准分享资源',
      'seed.standard.tag': '推荐',
      'seed.standard.desc': '上传量达到下载量的 100% 后自动停止（分享率 1.0）。下载多少回馈多少，是维持社区资源健康的基本线。',
      'seed.deep.name': '深度分享资源',
      'seed.deep.tag': '回馈最多',
      'seed.deep.desc': '不限量持续做种，直到你删除任务。冷门资源因此保活，私有 PT 站点最欢迎这种用户。',
      'seed.adv': '高级：手动指定做种比率与时长',
      'seed.ratio': '做种比率（0 = 不限）',
      'seed.time': '做种时长（分钟，0 = 按比率）',
      'seed.hint': '比率 = 上传量 ÷ 下载量；两者任一先到达即停止做种。一般无需修改。',
      'settings.btPort': 'BT 监听端口（如 6881-6999，重启生效）',
      'settings.dht': 'DHT（公网节点发现）',
      'settings.dhtLabel': '启用 DHT（关闭后仅依赖 tracker）',
      'settings.trackers': '附加 Tracker（每行一个，可留空）',
      'settings.hint': '提示：RPC 端口等高级配置请编辑 %APPDATA%\\Aria2cUI\\config.json（重启后生效）',
      'settings.language': '语言',
      'settings.langAuto': '跟随系统',
      'btn.save': '保存',
      'version': '版本 v{v}',

      /* 浏览器扩展 */
      'settings.browser.title': '浏览器扩展',
      'browser.status.chrome': 'Chrome',
      'browser.status.edge': 'Edge',
      'browser.registered': '已注册',
      'browser.notRegistered': '未注册',
      'browser.install': '安装 / 修复浏览器集成',
      'browser.installing': '安装中…',
      'browser.guide': '手动加载扩展：打开 chrome://extensions → 开启「开发者模式」→「加载已解压的扩展程序」→ 选择下方路径：',
      'browser.copyPath': '复制路径',
      'browser.copied': '路径已复制',
      'browser.installOk': '浏览器集成已安装，请重启浏览器后加载扩展',
      'browser.installFailed': '浏览器集成安装失败：{err}',
      'browser.note': '提示：自动拦截无法携带网站登录 Cookie，需登录的站点请关闭接管并用浏览器下载。',

      /* BT 文件选择弹窗 */
      'btfiles.title': '选择下载文件',
      'btfiles.hint': '修改后任务会自动暂停并继续；未勾选的文件不会下载，已下载的部分会保留在磁盘上',

      /* 状态与动态文案 */
      'status.active': '下载中',
      'status.waiting': '等待中',
      'status.paused': '已暂停',
      'status.error': '出错',
      'status.complete': '已完成',
      'status.removed': '已移除',
      'conn.n': '连接 {n}',
      'bt.metaFetching': 'BT · 获取元数据中…',
      'bt.seedingSpeed': '做种中 ↑ {speed}',
      'bt.seedingWait': '做种中（等待 Peer）',
      'bt.seeders': '做种 {n}',
      'bt.ratio': '分享率 {r}',
      'bt.nFiles': '{n} 个文件',
      'files.selected': '已选 {sel}/{total} · {size}',
      'title.pause': '暂停',
      'title.resume': '继续',
      'title.files': '选择文件',
      'title.folder': '打开目录',
      'title.delete': '删除',
      'confirm.deleteTask': '确定删除任务「{name}」吗？',
      'err.backendNotReady': '后端尚未就绪',
      'err.initTimeout': '后端初始化超时',
      'err.unknown': '未知错误',
    },

    'en': {
      'app.title': 'Downloader',
      'app.docTitle': 'Aria2c Downloader',
      'conn.connecting': 'Connecting…',
      'conn.ok': 'Connected',
      'conn.starting': 'Starting',
      'hf.hint': 'For large Hugging Face files, try one connection first, then four if needed. These buttons change both settings for all links in this batch.',
      'speed.average': '{s}s avg {speed}',
      'hf.single': 'One connection',
      'hf.four': 'Four connections',
      'action.saved': 'Settings saved',
      'action.restart': 'Saved. Restart to apply all BT settings.',
      'action.created': 'Created {n} tasks',
      'action.partial': 'Created {n}. Failed or unconfirmed: {failed}. Check the list before retrying. {err}',
      'action.active': 'Download resumed',
      'action.waiting': 'Queued',
      'action.complete': 'Task complete',
      'action.pause_task': 'Task paused',
      'action.pause_all': 'Pause all requested',
      'action.resume_all': 'Resume all requested',
      'action.remove_task': 'Task removed',
      'action.create_torrent_task': 'BT task created',
      'action.set_task_files': 'File selection updated',
      'action.open_folder': 'Folder opened',
      'conn.lost': 'Offline',
      'app.speedTitle': 'Total download speed',
      'btn.resumeAll': 'Resume All',
      'btn.pauseAll': 'Pause All',
      'btn.settings': 'Settings',
      'btn.newTask': 'New Task',
      'banner.offline': 'aria2c not connected, retrying…',
      'banner.starting': 'aria2c is starting, please wait…',
      'banner.error': 'aria2c connection error: {err}',
      'filter.all': 'All',
      'filter.active': 'Active',
      'filter.waiting': 'Waiting',
      'filter.paused': 'Paused',
      'filter.complete': 'Done',
      'filter.error': 'Error',
      'empty.desc': 'No download tasks',
      'empty.new': 'New Download Task',

      'newTask.title': 'New Download Task',
      'newTask.torrent': 'Add torrent file (.torrent)',
      'newTask.selectAll': 'Select all',
      'newTask.hintFiles': 'Only checked files will be downloaded; unchecked files take no disk space',
      'newTask.orPaste': 'or paste links',
      'newTask.urlsLabel': 'Download links (one per line, each line becomes a separate task)',
      'newTask.urlsPlaceholder': 'One link per line, each line becomes a separate task\nhttps://example.com/file.zip\nmagnet:?xt=urn:btih:... (magnet/BT supported)',
      'newTask.saveDir': 'Save directory',
      'newTask.defaultDir': 'Use default directory',
      'btn.choose': 'Choose',
      'newTask.connections': 'Connections',
      'newTask.splits': 'Splits',
      'newTask.maxSpeed': 'Per-task speed limit (optional, e.g. 10M / 500K)',
      'newTask.maxSpeedPh': 'Unlimited',
      'newTask.filename': 'Filename (single link only)',
      'newTask.filenamePh': 'Auto detect',
      'btn.cancel': 'Cancel',
      'btn.create': 'Create Task',
      'newTask.torrentSelected': 'Torrent file selected; link input will be ignored',
      'chip.clickCancel': '(click to clear)',
      'err.selectOneFile': 'Select at least one file to download',
      'err.needUrl': 'Enter at least one link, or choose a torrent file',
      'err.torrentFiles': 'Failed to read torrent file list: {err}',

      'settings.title': 'Settings',
      'settings.downloadDir': 'Default download directory',
      'btn.browse': 'Browse',
      'settings.connections': 'Default connections (1-16)',
      'settings.splits': 'Default splits (1-16)',
      'settings.concurrent': 'Concurrent downloads (1-20)',
      'settings.limit': 'Global speed limit (e.g. 10M, empty = unlimited)',
      'settings.limitPh': 'Unlimited',
      'settings.proxyMode': 'Download proxy (required for overseas resources)',
      'settings.proxyNone': 'No proxy',
      'settings.proxySystem': 'Follow system proxy',
      'settings.proxyManual': 'Manual proxy',
      'settings.proxyUrl': 'Proxy server address',
      'settings.proxyUrlPh': 'http://127.0.0.1:7890',
      'settings.sectionBT': 'BT / Seeding',
      'settings.shareMode': 'Sharing mode (how to give back after finishing)',
      'seed.none.name': 'No sharing',
      'seed.none.tag': 'Minimal upload',
      'seed.none.desc': 'Stop uploading right after finishing. No give-back: rare torrents may lose their last seeds, and some trackers restrict leech-only users.',
      'seed.standard.name': 'Standard sharing',
      'seed.standard.tag': 'Recommended',
      'seed.standard.desc': 'Stop uploading once uploaded 100% of downloaded size (ratio 1.0). Giving back what you took keeps the community healthy.',
      'seed.deep.name': 'Deep sharing',
      'seed.deep.tag': 'Most give-back',
      'seed.deep.desc': 'Seed without limits until you remove the task. Keeps rare torrents alive — the favorite behavior on private PT sites.',
      'seed.adv': 'Advanced: set seed ratio & duration manually',
      'seed.ratio': 'Seed ratio (0 = unlimited)',
      'seed.time': 'Seed time (minutes, 0 = by ratio)',
      'seed.hint': 'Ratio = uploaded ÷ downloaded; seeding stops when either limit is reached first. Usually no need to change.',
      'settings.btPort': 'BT listen port (e.g. 6881-6999, restart required)',
      'settings.dht': 'DHT (public node discovery)',
      'settings.dhtLabel': 'Enable DHT (tracker-only if off)',
      'settings.trackers': 'Extra trackers (one per line, optional)',
      'settings.hint': 'Tip: edit %APPDATA%\\Aria2cUI\\config.json for advanced options like RPC port (restart required)',
      'settings.language': 'Language',
      'settings.langAuto': 'Follow system',
      'btn.save': 'Save',
      'version': 'Version v{v}',

      'settings.browser.title': 'Browser Extension',
      'browser.status.chrome': 'Chrome',
      'browser.status.edge': 'Edge',
      'browser.registered': 'Registered',
      'browser.notRegistered': 'Not registered',
      'browser.install': 'Install / Repair Browser Integration',
      'browser.installing': 'Installing…',
      'browser.guide': 'Load the extension manually: open chrome://extensions → enable "Developer mode" → "Load unpacked" → select the path below:',
      'browser.copyPath': 'Copy path',
      'browser.copied': 'Path copied',
      'browser.installOk': 'Browser integration installed. Restart your browser and load the extension.',
      'browser.installFailed': 'Browser integration installation failed: {err}',
      'browser.note': 'Note: auto-capture cannot carry site login cookies. Turn off capture and use your browser for sites that require login.',

      'btfiles.title': 'Select Files to Download',
      'btfiles.hint': 'The task pauses and resumes automatically after saving; unchecked files will not be downloaded, downloaded parts stay on disk.',

      'status.active': 'Active',
      'status.waiting': 'Waiting',
      'status.paused': 'Paused',
      'status.error': 'Error',
      'status.complete': 'Done',
      'status.removed': 'Removed',
      'conn.n': 'Connections {n}',
      'bt.metaFetching': 'BT · fetching metadata…',
      'bt.seedingSpeed': 'Seeding ↑ {speed}',
      'bt.seedingWait': 'Seeding (waiting for peers)',
      'bt.seeders': 'Seeds {n}',
      'bt.ratio': 'Ratio {r}',
      'bt.nFiles': '{n} files',
      'files.selected': 'Selected {sel}/{total} · {size}',
      'title.pause': 'Pause',
      'title.resume': 'Resume',
      'title.files': 'Select files',
      'title.folder': 'Open folder',
      'title.delete': 'Delete',
      'confirm.deleteTask': 'Delete task "{name}"?',
      'err.backendNotReady': 'Backend not ready',
      'err.initTimeout': 'Backend initialization timed out',
      'err.unknown': 'Unknown error',
    },
  };

  let current = null; // 'zh-CN' | 'en'

  function normalize(lang) {
    if (!lang) return null;
    lang = String(lang).toLowerCase();
    if (lang.startsWith('zh')) return 'zh-CN';
    if (lang.startsWith('en')) return 'en';
    return null;
  }

  function detectSystem() {
    const langs = navigator.languages && navigator.languages.length
      ? navigator.languages : [navigator.language];
    for (const l of langs) {
      const n = normalize(l);
      if (n) return n;
    }
    return 'zh-CN';
  }

  function t(key, params) {
    const dict = MESSAGES[current] || MESSAGES['zh-CN'];
    let text = dict[key];
    if (text === undefined) text = MESSAGES['zh-CN'][key];
    if (text === undefined) return key;
    if (params) {
      for (const [k, v] of Object.entries(params)) {
        text = text.split(`{${k}}`).join(String(v));
      }
    }
    return text;
  }

  function applyI18n() {
    document.title = t('app.docTitle');
    document.documentElement.lang = current === 'en' ? 'en' : 'zh-CN';
    document.querySelectorAll('[data-i18n]').forEach((el) => {
      const label = t(el.dataset.i18n);
      if (el.querySelector('svg')) {
        const text = [...el.childNodes].find(node => node.nodeType === 3 && node.textContent.trim());
        if (text) text.textContent = ' ' + label;
      } else el.textContent = label;
    });
    document.querySelectorAll('[data-i18n-title]').forEach((el) => {
      el.title = t(el.dataset.i18nTitle);
    });
    document.querySelectorAll('[data-i18n-placeholder]').forEach((el) => {
      el.placeholder = t(el.dataset.i18nPlaceholder);
    });
  }

  function setLanguage(lang) {
    const next = normalize(lang) || detectSystem();
    const changed = current !== null && next !== current;
    current = next;
    applyI18n();
    if (changed && typeof window.__onLanguageChanged === 'function') {
      window.__onLanguageChanged();
    }
  }

  function currentLang() { return current; }

  window.I18N = { t, setLanguage, applyI18n, currentLang };
})();
