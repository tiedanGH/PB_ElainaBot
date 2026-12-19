/* ──── 公共:鉴权 token、请求、转义、提示、弹窗、标签切换、主题 ──── */

/* iframe 的 src 带 ?token=...(框架面板鉴权),内部 fetch 要原样带上 */
const TOKEN_QS = (function () {
  const m = location.search.match(/[?&]token=([^&]+)/);
  return m ? ('token=' + m[1]) : '';
})();
const apiUrl = (path, qs) => {
  const parts = [qs || '', TOKEN_QS].filter(Boolean).join('&');
  return ROUTE + path + (parts ? '?' + parts : '');
};

async function getJSON(path, qs) {
  const r = await fetch(apiUrl(path, qs), {cache: 'no-store'});
  let data = {};
  try { data = await r.json(); } catch (e) {}
  if (!r.ok || data.error) throw new Error(data.error || ('HTTP ' + r.status));
  return data;
}

async function postJSON(path, body) {
  const r = await fetch(apiUrl(path), {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body || {}),
  });
  let data = {};
  try { data = await r.json(); } catch (e) {}
  if (!r.ok && !('ok' in data)) throw new Error(data.msg || data.message || ('HTTP ' + r.status));
  return data;
}

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c =>
    ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
}

function fmtNum(n) { return (n == null ? 0 : n).toLocaleString('zh-CN'); }

function fmtTime(ts) {
  if (!ts) return '';
  const d = new Date(ts * 1000);
  const p = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

let _toastTimer = null;
function toast(msg, isErr) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.className = 'toast show' + (isErr ? ' err' : '');
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => { el.className = 'toast'; }, 3200);
}

function badge(text, cls) { return `<span class="badge ${cls || ''}">${esc(text)}</span>`; }

function openModal(html) {
  document.getElementById('modal-body').innerHTML = html;
  document.getElementById('modal').hidden = false;
}
function closeModal() { document.getElementById('modal').hidden = true; }
document.getElementById('modal-close').addEventListener('click', closeModal);
document.getElementById('modal').addEventListener('click', e => { if (e.target.id === 'modal') closeModal(); });

/* 一组需要防重复点击的动作按钮 */
async function runPost(btn, path, body, after) {
  if (btn) btn.disabled = true;
  try {
    const res = await postJSON(path, body);
    toast(res.msg || (res.ok ? '完成' : '失败'), !res.ok);
    if (res.ok && after) await after(res);
    return res;
  } catch (e) {
    toast('操作失败：' + e.message, true);
    return {ok: false};
  } finally {
    if (btn) btn.disabled = false;
  }
}

/* ──── 标签 ──── */
const TABS = {};          /* name → {load: async fn} ,各标签脚本自行登记 */
let currentTab = 'overview';
const STORAGE_TAB = 'pb-bridge-tab';

async function loadTab(name) {
  const tab = TABS[name];
  if (!tab) return;
  try {
    await tab.load();
  } catch (e) {
    toast('加载失败：' + e.message, true);
  }
}

function revealTab(btn) {
  const bar = btn.parentElement;
  const pad = parseFloat(getComputedStyle(bar).paddingLeft) || 0;
  const b = btn.getBoundingClientRect(), r = bar.getBoundingClientRect();
  if (b.left < r.left + pad) bar.scrollLeft -= r.left + pad - b.left;
  else if (b.right > r.right - pad) bar.scrollLeft += b.right - (r.right - pad);
}

function activate(name) {
  if (!TABS[name]) name = 'overview';
  currentTab = name;
  document.querySelectorAll('.tab').forEach(b => {
    b.classList.toggle('active', b.dataset.tab === name);
    if (b.dataset.tab === name) revealTab(b);
  });
  document.querySelectorAll('.panel').forEach(p => p.classList.toggle('active', p.id === 'tab-' + name));
  try { localStorage.setItem(STORAGE_TAB, name); } catch (e) {}
  loadTab(name);
}

document.querySelectorAll('.tab').forEach(b => b.addEventListener('click', () => activate(b.dataset.tab)));
document.getElementById('btn-refresh').addEventListener('click', () => loadTab(currentTab));
document.getElementById('btn-full').addEventListener('click', () => window.open(location.href, '_blank'));

/* 概览与出站记录是看状态的页面,前台可见时每 10 秒自动刷新 */
setInterval(() => {
  if (!document.hidden && (currentTab === 'overview' || currentTab === 'outbox')) loadTab(currentTab);
}, 10000);

function setUpdateBadge(on) {
  const el = document.getElementById('update-badge');
  if (el) el.classList.toggle('on', !!on);
}
async function refreshUpdateBadge() {
  try {
    const d = await getJSON('/update');
    setUpdateBadge(d.check && d.check.ok && d.check.behind > 0);
  } catch (e) {}
}

/* ──── 主题:自动(跟随主框架夜间模式)→ 浅色 → 深色 ──── */
const THEME_KEY = 'pb-bridge-theme';
const THEME_TITLE = {auto: '主题：自动（跟随主面板）', light: '主题：浅色', dark: '主题：深色'};
const THEME_ICON = {auto: '#i-theme-auto', light: '#i-theme-light', dark: '#i-theme-dark'};
let themeMode = 'auto';

function applyTheme(mode) {
  themeMode = THEME_TITLE[mode] ? mode : 'auto';
  let dark = themeMode === 'dark';
  if (themeMode === 'auto') {
    try { dark = localStorage.getItem('elaina_dark') === '1'; } catch (e) { dark = false; }
  }
  document.documentElement.setAttribute('data-theme', dark ? 'dark' : 'light');
  const btn = document.getElementById('btn-theme');
  btn.title = THEME_TITLE[themeMode];
  const use = btn.querySelector('use');
  if (use) use.setAttribute('href', THEME_ICON[themeMode]);
  try { localStorage.setItem(THEME_KEY, themeMode); } catch (e) {}
}
document.getElementById('btn-theme').addEventListener('click', () => {
  const order = ['auto', 'light', 'dark'];
  applyTheme(order[(order.indexOf(themeMode) + 1) % order.length]);
});
window.addEventListener('storage', e => { if (e.key === 'elaina_dark' && themeMode === 'auto') applyTheme('auto'); });
document.addEventListener('visibilitychange', () => { if (!document.hidden && themeMode === 'auto') applyTheme('auto'); });

window.addEventListener('DOMContentLoaded', () => {
  let saved = 'auto';
  try { saved = localStorage.getItem(THEME_KEY) || 'auto'; } catch (e) {}
  applyTheme(saved);
  let tab = 'overview';
  try { tab = localStorage.getItem(STORAGE_TAB) || 'overview'; } catch (e) {}
  activate(tab);
  if (tab !== 'update') refreshUpdateBadge();
});
