/* Aria2cUI 浏览器扩展 - 后台 Service Worker (MV3)
 * 功能：
 *   1. 右键菜单「用 Aria2cUI 下载」→ Native Messaging 发送到桌面应用
 *   2. 自动拦截浏览器下载（可选，默认关闭）→ 确认接管后才取消原下载
 * 通信：chrome.runtime.sendNativeMessage('com.aria2cui.host')
 */
'use strict';

const HOST_NAME = 'com.aria2cui.host';
const MENU_ID = 'aria2cui-download';
const MENU_TITLE = '用 Aria2cUI 下载 / Download with Aria2cUI';

/* ---------- Native Messaging ---------- */

function sendToHost(message) {
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve({ ok: false, error: 'Host 响应超时' }), 9000);
    try {
      chrome.runtime.sendNativeMessage(HOST_NAME, message, (resp) => {
        clearTimeout(timer);
        const err = chrome.runtime.lastError;
        resolve(err ? { ok: false, error: err.message } : resp || { ok: false, error: '空响应' });
      });
    } catch (e) {
      clearTimeout(timer);
      resolve({ ok: false, error: String(e) });
    }
  });
}

async function addUrls(urls) {
  const resp = await sendToHost({ type: 'addUrls', urls });
  if (resp.ok) {
    notify(resp.added === 1
      ? `已发送到 Aria2cUI：${new URL(urls[0]).hostname || '下载任务'}`
      : `已发送 ${resp.added} 个任务到 Aria2cUI`);
  } else {
    notify(`Aria2cUI 连接失败：${resp.error || resp.failed?.[0]?.error || '未知的错误'}`, true);
  }
  return resp;
}

/* ---------- 通知 ---------- */

function notify(message, isError = false) {
  try {
    chrome.notifications.create({
      type: 'basic',
      iconUrl: 'icons/icon128.png',
      title: 'Aria2cUI',
      message,
      priority: isError ? 2 : 1,
    });
  } catch (_) { /* 通知失败不影响主流程 */ }
}

/* ---------- 右键菜单 ---------- */

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({
    id: MENU_ID,
    title: MENU_TITLE,
    contexts: ['link'],
  });
});

chrome.contextMenus.onClicked.addListener((info) => {
  if (info.menuItemId === MENU_ID && info.linkUrl) {
    addUrls([info.linkUrl]);
  }
});

/* ---------- 自动拦截浏览器下载（可选） ---------- */

function isInterceptable(url) {
  return /^https?:\/\//i.test(url); // 仅 http(s)；magnet/bt/ftp 不在浏览器下载范围内
}

chrome.downloads.onCreated.addListener(async (item) => {
  const { intercept } = await chrome.storage.local.get('intercept');
  if (!intercept || !item || !isInterceptable(item.url)) return;
  // 当前下载项本身由扩展发起时跳过（防止环）
  if (item.byExtensionId === chrome.runtime.id) return;
  if (item.state !== 'in_progress' || item.paused || item.incognito) return;
  const ping = await sendToHost({ type: 'ping' });
  if (!ping.ok || !ping.engine) {
    notify('保留浏览器下载，下载引擎未就绪。' + (ping.error || ''), true);
    return;
  }
  try {
    await chrome.downloads.pause(item.id);
  } catch (_) { return; } // 已经完成或不可暂停，原下载保持不变
  const gid = crypto.randomUUID().replaceAll('-', '').slice(0, 16);
  const restore = async (error) => {
    try {
      await chrome.downloads.resume(item.id);
      notify('接管失败，已恢复浏览器下载。' + (error || ''), true);
    } catch (_) {
      notify('接管失败，请在浏览器下载列表中手动继续。', true);
    }
  };
  // 先以暂停状态创建，准备阶段超时也不会有两个活跃下载。
  const prepared = await sendToHost({ type: 'prepare', gid, url: item.url });
  if (!prepared.ok || prepared.gid !== gid) return restore(prepared.error);
  let result = await sendToHost({ type: 'activate', gid });
  if (!result.status) result = await sendToHost({ type: 'check', gid });
  if (!result.status) {
    notify('无法确认接管结果。请检查 Aria2cUI 任务 ' + gid + '，原下载已暂停，可手动继续。', true);
    return;
  }
  if (!result.ok || result.gid !== gid) return restore(result.error);
  try {
    await chrome.downloads.cancel(item.id);
    notify('已接管下载：' + new URL(item.url).hostname);
  } catch (_) {
    notify('Aria2cUI 已接管，浏览器中仍有暂停的副本，请手动取消。', true);
  }
});

/* ---------- popup 消息通道 ---------- */

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg.type === 'ping') {
    sendToHost({ type: 'ping' }).then(sendResponse);
    return true; // 异步响应
  }
  if (msg.type === 'addUrls') {
    addUrls(msg.urls || []).then(sendResponse);
    return true;
  }
  if (msg.type === 'getIntercept') {
    chrome.storage.local.get('intercept').then((v) => sendResponse({ intercept: !!v.intercept }));
    return true;
  }
  if (msg.type === 'setIntercept') {
    chrome.storage.local.set({ intercept: !!msg.value }).then(() => sendResponse({ ok: true }));
    return true;
  }
  return false;
});
