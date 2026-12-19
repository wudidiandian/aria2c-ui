/* Aria2cUI 扩展 popup：显示桌面应用连接状态 + 自动拦截开关 */
'use strict';

const $ = (sel) => document.querySelector(sel);

function setStatus(ok, errorText) {
  const dot = $('#dot');
  dot.classList.toggle('ok', !!ok);
  $('#statusText').textContent = ok
    ? '已连接 Aria2cUI'
    : `未连接：${errorText || '请先启动 Aria2cUI 并安装浏览器集成'}`;
}

chrome.runtime.sendMessage({ type: 'ping' }, (resp) => {
  if (chrome.runtime.lastError) {
    setStatus(false, chrome.runtime.lastError.message);
    return;
  }
  setStatus(!!(resp && resp.ok && resp.engine), resp && resp.error);
});

chrome.runtime.sendMessage({ type: 'getIntercept' }, (resp) => {
  if (resp) $('#intercept').checked = !!resp.intercept;
});

$('#intercept').addEventListener('change', (e) => {
  chrome.runtime.sendMessage({ type: 'setIntercept', value: e.target.checked });
});
