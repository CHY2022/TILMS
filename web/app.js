/* ==========================================================================
 * 检测机构检测台账管理系统 —— 前端逻辑
 * ========================================================================== */
'use strict';
(function () {

/* ------------------------- 基础工具 ------------------------- */
const $ = (sel, root) => (root || document).querySelector(sel);
const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

// 安全取字段值：字段名与 Object 原型属性同名（如 constructor）时，不会误取到原型上的函数
function pick(obj, key) {
  return obj && Object.prototype.hasOwnProperty.call(obj, key) ? obj[key] : '';
}

function esc(v) {
  if (v === null || v === undefined) return '';
  return String(v).replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
}

function todayStr() {
  const d = new Date();
  return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' +
    String(d.getDate()).padStart(2, '0');
}

function toast(msg, type) {
  const root = $('#toastRoot');
  const d = document.createElement('div');
  d.className = 'toast ' + (type || '');
  d.textContent = msg;
  root.appendChild(d);
  setTimeout(() => {
    d.style.transition = 'opacity .3s';
    d.style.opacity = '0';
    setTimeout(() => d.remove(), 320);
  }, 2800);
}

function downloadBase64(filename, b64, ctype) {
  const bin = atob(b64);
  const len = bin.length;
  const arr = new Uint8Array(len);
  for (let i = 0; i < len; i++) arr[i] = bin.charCodeAt(i);
  const blob = new Blob([arr], { type: ctype || 'application/octet-stream' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 3000);
}

function readFileBase64(file) {
  return new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onload = () => {
      const s = String(fr.result || '');
      resolve(s.indexOf(',') >= 0 ? s.split(',')[1] : s);
    };
    fr.onerror = reject;
    fr.readAsDataURL(file);
  });
}

/* ------------------------- 弹窗组件 ------------------------- */
function openModal(opts) {
  const root = $('#modalRoot');
  const mask = document.createElement('div');
  mask.className = 'modal-mask';
  mask.innerHTML =
    '<div class="modal" style="max-width:' + (opts.width || 620) + 'px">' +
      '<div class="modal-head"><h3>' + esc(opts.title || '') + '</h3>' +
      '<button class="modal-x" type="button">&times;</button></div>' +
      '<div class="modal-body">' + (opts.bodyHtml || '') + '</div>' +
      '<div class="modal-foot"></div>' +
    '</div>';
  root.appendChild(mask);
  const close = () => mask.remove();
  $('.modal-x', mask).onclick = close;
  mask.addEventListener('mousedown', e => { if (e.target === mask) close(); });
  const foot = $('.modal-foot', mask);
  (opts.buttons || []).forEach(b => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn ' + (b.cls || 'btn-outline') + (b.left ? ' left' : '');
    btn.textContent = b.text;
    btn.onclick = () => { if (b.onClick) b.onClick({ close, mask }); else close(); };
    foot.appendChild(btn);
  });
  return { mask, close, body: $('.modal-body', mask), foot };
}

function confirmBox(title, msg, okText, danger) {
  return new Promise(resolve => {
    const m = openModal({
      title: title, width: 440,
      bodyHtml: '<div class="hint-box">' + msg + '</div>',
      buttons: [
        { text: '取消', onClick: () => { resolve(false); m.close(); } },
        { text: okText || '确定', cls: danger ? 'btn-danger' : 'btn-primary',
          onClick: () => { resolve(true); m.close(); } }
      ]
    });
  });
}

function askPasscode(title, note) {
  return new Promise(resolve => {
    const m = openModal({
      title: title, width: 430,
      bodyHtml:
        '<div class="hint-box">' + (note ||
          '该操作需要口令确认。口令为<b>当天日期</b>，格式 YYYYMMDD（例如 2026年12月11日 → 20261211）。') +
        '</div><div class="fld2" style="margin-top:14px"><label>请输入口令</label>' +
        '<input id="pcInput" type="text" placeholder="YYYYMMDD" autocomplete="off"></div>',
      buttons: [
        { text: '取消', onClick: () => { resolve(null); m.close(); } },
        { text: '确定', cls: 'btn-primary', onClick: () => {
            resolve($('#pcInput', m.mask).value.trim()); m.close();
          } }
      ]
    });
    const inp = $('#pcInput', m.mask);
    setTimeout(() => inp.focus(), 40);
    inp.addEventListener('keydown', e => {
      if (e.key === 'Enter') { resolve(inp.value.trim()); m.close(); }
    });
  });
}

/* ------------------------- 全局状态 ------------------------- */
const Store = { token: localStorage.getItem('ledger_token') || '' };

function mkLedger() {
  return {
    year: null, category: '', filters: [], sort: '', order: 'asc', page: 1, size: null,
    selected: new Set(), rows: [], total: 0,
    ff: '', fv: '', fd1: '', fd2: '',   // 筛选条：项目 / 关键词 / 起止日期
    showFields: null                     // 台账表格当前显示的项目（null = 按默认显示）
  };
}

const state = {
  user: null,
  settings: {},
  license: {},
  syncLast: {},
  roleLabels: {},
  years: [],
  currentYear: null,
  categories: [],
  fields: {},
  tableLabels: {},
  brand: {},
  duties: [],
  dutyUsers: {},
  backupRemind: {},
  webdav: {},
  page: 'dashboard',
  ledger: {
    materials:      mkLedger(),
    reports:        mkLedger(),
    nonconforming:  mkLedger()
  }
};

function isAdmin() { return state.user && state.user.role === 'admin'; }
// 「员工（查询）」为只读角色：只能查看与导出台账，不能新增 / 修改 / 删除
function isViewer() { return state.user && state.user.role === 'viewer'; }
function canEdit() { return !isViewer(); }
const ROLE_SHORT = { admin: '管理员', staff: '员工', viewer: '员工（查询）' };
function roleShort(role) { return ROLE_SHORT[role] || '员工'; }
function roleLabel(role) { return (state.roleLabels || {})[role] || roleShort(role); }
function tblName(tk) { return state.tableLabels[tk] || tk; }
function enabledFields(tk) { return (state.fields[tk] || []).filter(f => f.enabled); }
function allFields(tk) { return state.fields[tk] || []; }
function getLedger(tk) { return state.ledger[tk]; }
function catNames() { return state.categories.map(c => c.name); }
// 台账每页条数：取「系统设置 → 台账默认每页条数」（默认 20 条）。
// 台账页内的「每页」下拉可临时调整，只影响本次会话，不改动系统设置。
function ledgerSizeDefault() {
  const v = Number((state.settings || {}).ledger_page_size);
  return (v >= 0) ? v : 20;
}
function ensureLedgerSize(st) {
  if (st.size === null || st.size === undefined) st.size = ledgerSizeDefault();
  return st.size;
}
// 设置保存后，把三类台账的每页条数重置为新的默认值（下次进入台账即生效）
function applyLedgerSizeDefault() {
  ['materials', 'reports', 'nonconforming'].forEach(tk => {
    const st = state.ledger[tk];
    st.size = null;
    st.page = 1;
  });
}
// 列表每页条数：取「系统设置 → 列表默认每页条数」（默认 50 条），用于操作日志等台账以外的列表
function listPageSize() {
  const v = Number((state.settings || {}).page_size);
  return (v > 0) ? v : 50;
}

/* ------------------------- API ------------------------- */
async function api(path, opt) {
  opt = opt || {};
  let url = path;
  if (opt.query) {
    const q = new URLSearchParams();
    Object.keys(opt.query).forEach(k => {
      const v = opt.query[k];
      if (v !== null && v !== undefined && v !== '') q.append(k, v);
    });
    const s = q.toString();
    if (s) url += (url.indexOf('?') >= 0 ? '&' : '?') + s;
  }
  const headers = { 'Content-Type': 'application/json' };
  if (Store.token) headers['X-Token'] = Store.token;
  const res = await fetch(url, {
    method: opt.method || 'GET',
    headers: headers,
    body: opt.body ? JSON.stringify(opt.body) : undefined
  });
  let data = {};
  try { data = await res.json(); } catch (e) { data = { ok: false, error: '服务器返回异常' }; }
  if (res.status === 401) {
    Store.token = '';
    localStorage.removeItem('ledger_token');
    if (!$('#mainView').classList.contains('hidden')) {
      showLogin();
      toast('登录已失效，请重新登录', 'warn');
    }
    throw new Error('unauthorized');
  }
  return data;
}

/* ------------------------- 登录 ------------------------- */
function showLogin() {
  $('#mainView').classList.add('hidden');
  $('#loginView').classList.remove('hidden');
  $('#loginPass').value = '';
  applyBrand();
}

// 未上传 LOGO 时使用的默认标签图标（蓝色圆角方块 + 「检」）
const DEFAULT_FAVICON = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='7' fill='%232563eb'/%3E%3Ctext x='16' y='23' font-size='18' text-anchor='middle' fill='%23ffffff' font-family='sans-serif'%3E%E6%A3%80%3C/text%3E%3C/svg%3E";

function applyBrand() {
  const s = state.settings || {};
  const b = state.brand || {};
  const org = b.org_name || s.org_name || '';
  const sysName = b.system_name || s.system_name || '';
  const logo = b.logo || s.logo || '';
  if (sysName) {
    const t1 = $('#loginTitle'); if (t1) t1.textContent = sysName;
    const t2 = $('#sideTitle'); if (t2) t2.textContent = sysName;
  }
  const orgEl = $('#loginOrg');
  if (orgEl) orgEl.textContent = org || '建设工程质量检测 · 台账数字化管理';
  // 浏览器标签：机构名称 + 系统名称
  document.title = [org, sysName].filter(Boolean).join(' ') || '检测机构检测台账管理系统';
  setLogo(logo, org || sysName);
}

// 将 LOGO 显示到登录页、左侧栏，并作为浏览器标签图标
function setLogo(url, name) {
  ['#loginLogo', '#sideLogo'].forEach(sel => {
    const el = $(sel);
    if (!el) return;
    if (url) {
      el.classList.add('has-img');
      el.innerHTML = '';
      const img = document.createElement('img');
      img.src = url;
      img.alt = name || 'LOGO';
      el.appendChild(img);
    } else {
      el.classList.remove('has-img');
      el.textContent = '检';
    }
  });
  const fav = $('#appFavicon');
  if (fav) fav.href = url || DEFAULT_FAVICON;
}

async function loadBrand() {
  try {
    const r = await api('/api/brand');
    if (r && r.ok) { state.brand = r; applyBrand(); }
  } catch (e) { /* 服务未启动或网络异常时忽略 */ }
}

function renderLogoPreview(url) {
  const box = $('#logoPreview');
  if (!box) return;
  box.innerHTML = '';
  if (url) {
    const img = document.createElement('img');
    img.src = url;
    img.alt = 'LOGO';
    box.appendChild(img);
  } else {
    box.innerHTML = '<span style="color:#94a3b8;font-size:12px">未设置</span>';
  }
}

function readFileDataUrl(file) {
  return new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onload = () => resolve(String(fr.result || ''));
    fr.onerror = reject;
    fr.readAsDataURL(file);
  });
}

// 左上角时间：日期 + 星期 + 时:分:秒，每秒刷新
let clockTimer = null;
function tickClock() {
  const el = $('#todayLabel');
  if (!el) return;
  const d = new Date();
  const p = n => String(n).padStart(2, '0');
  el.textContent = '今天 ' + d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) +
    ' 星期' + '日一二三四五六'[d.getDay()] + ' ' +
    p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
}
function startClock() {
  tickClock();
  if (clockTimer) clearInterval(clockTimer);
  clockTimer = setInterval(tickClock, 1000);
}

// 左侧栏展开 / 折叠（默认展开，偏好记在本地）
function applySidebarPref() {
  const layout = $('#mainView');
  if (!layout) return;
  let collapsed = false;
  try { collapsed = localStorage.getItem('ledger_sidebar_collapsed') === '1'; } catch (e) { collapsed = false; }
  layout.classList.toggle('collapsed', collapsed);
  const btn = $('#btnCollapse');
  if (btn) {
    btn.textContent = collapsed ? '⇥' : '⇤';
    btn.title = collapsed ? '展开侧栏' : '折叠侧栏';
  }
}

async function doLogin(e) {
  e.preventDefault();
  const btn = $('#loginBtn');
  const box = $('#loginError');
  box.classList.add('hidden');
  btn.disabled = true;
  btn.textContent = '登录中…';
  try {
    const r = await api('/api/login', {
      method: 'POST',
      body: { username: $('#loginUser').value.trim(), password: $('#loginPass').value }
    });
    if (!r.ok) {
      box.textContent = r.error || '登录失败';
      box.classList.remove('hidden');
      return;
    }
    Store.token = r.token;
    localStorage.setItem('ledger_token', r.token);
    const init = await api('/api/init');
    if (!init.ok) throw new Error(init.error);
    enterApp(init);
    toast('欢迎回来，' + (r.user.real_name || r.user.username), 'ok');
  } catch (ex) {
    if (ex.message !== 'unauthorized') {
      box.textContent = '无法连接服务，请确认启动窗口仍在运行。';
      box.classList.remove('hidden');
    }
  } finally {
    btn.disabled = false;
    btn.textContent = '登 录';
  }
}

async function doLogout(silent) {
  try { await api('/api/logout', { method: 'POST' }); } catch (e) { /* ignore */ }
  Store.token = '';
  localStorage.removeItem('ledger_token');
  state.user = null;
  if (!silent) toast('已安全退出', 'ok');
  showLogin();
}

/* ------------------------- 进入主界面 ------------------------- */
function enterApp(data) {
  state.user = data.user;
  state.settings = data.settings || {};
  state.years = data.years || [];
  state.currentYear = data.current_year;
  state.categories = data.categories || [];
  state.fields = data.fields || {};
  state.tableLabels = data.table_labels || {};
  state.duties = data.duties || [];
  state.dutyUsers = data.duty_users || {};
  state.backupRemind = data.backup_remind || {};
  state.webdav = data.webdav || {};
  state.license = data.license || {};
  state.syncLast = data.sync_last || {};
  state.roleLabels = data.role_labels || state.roleLabels;

  ['materials', 'reports', 'nonconforming'].forEach(tk => {
    if (!state.ledger[tk].year) state.ledger[tk].year = state.currentYear;
  });

  $('#loginView').classList.add('hidden');
  $('#mainView').classList.remove('hidden');
  applyBrand();

  $('#sideUser').innerHTML = '<b>' + esc(state.user.real_name || state.user.username) + '</b>' +
    esc(state.user.username) + '　·　' + esc(roleShort(state.user.role));
  $('#userChip').textContent = roleShort(state.user.role) + ' · ' + (state.user.real_name || state.user.username);
  startClock();
  applySidebarPref();

  buildNav();
  go('dashboard');
  applyLicenseUI();
  if (state.license && state.license.expired) {
    setTimeout(() => toast('系统试用期或注册有效期已结束，当前仅可查看与导出数据', 'warn'), 1200);
  }
  // 管理员登录后提醒备份数据库（一天一次，由服务端记录提醒日期）
  setTimeout(checkBackupRemind, 900);
}

async function refreshMeta() {
  const r = await api('/api/init');
  if (!r.ok) return;
  state.settings = r.settings;
  state.years = r.years;
  state.currentYear = r.current_year;
  state.categories = r.categories;
  state.fields = r.fields;
  state.tableLabels = r.table_labels;
  state.duties = r.duties || state.duties;
  state.dutyUsers = r.duty_users || state.dutyUsers;
  state.backupRemind = r.backup_remind || state.backupRemind;
  state.webdav = r.webdav || state.webdav;
  state.license = r.license || state.license;
  state.syncLast = r.sync_last || state.syncLast;
  state.roleLabels = r.role_labels || state.roleLabels;
  applyBrand();
  applyLicenseUI();
}

/* ------------------------- 菜单 ------------------------- */
const NAV_ADMIN = [
  { group: '概览' },
  { key: 'dashboard', icon: '▤', text: '工作台' },
  { group: '台账管理' },
  { key: 'materials', icon: '▦', text: '材料台账' },
  { key: 'reports', icon: '▥', text: '报告收费发放台账' },
  { key: 'nonconforming', icon: '▧', text: '不合格台账' },
  { key: 'entry', icon: '✎', text: '台账录入' },
  { group: '基础设置' },
  { key: 'years', icon: '🕗', text: '台账年份设置' },
  { key: 'categories', icon: '◈', text: '材料台账类别' },
  { key: 'fields', icon: '☰', text: '台账项目管理' },
  { group: '系统管理' },
  { key: 'users', icon: '👤', text: '用户管理' },
  { key: 'settings', icon: '⚙', text: '系统设置' },
  { key: 'logs', icon: '📄', text: '操作日志' }
];

const NAV_STAFF = [
  { group: '概览' },
  { key: 'dashboard', icon: '▤', text: '工作台' },
  { group: '台账管理' },
  { key: 'materials', icon: '▦', text: '材料台账' },
  { key: 'reports', icon: '▥', text: '报告收费发放台账' },
  { key: 'nonconforming', icon: '▧', text: '不合格台账' },
  { key: 'entry', icon: '✎', text: '台账录入' },
  { group: '个人' },
  { key: 'settings', icon: '⚙', text: '账号设置' }
];

const NAV_VIEWER = [
  { group: '概览' },
  { key: 'dashboard', icon: '▤', text: '工作台' },
  { group: '台账查询' },
  { key: 'materials', icon: '▦', text: '材料台账' },
  { key: 'reports', icon: '▥', text: '报告收费发放台账' },
  { key: 'nonconforming', icon: '▧', text: '不合格台账' },
  { group: '个人' },
  { key: 'settings', icon: '⚙', text: '账号设置' }
];

let navBound = false;

function buildNav() {
  const list = isAdmin() ? NAV_ADMIN : (isViewer() ? NAV_VIEWER : NAV_STAFF);
  const nav = $('#sideNav');
  nav.innerHTML = list.map(it => {
    if (it.group) return '<div class="nav-group">' + esc(it.group) + '</div>';
    return '<button type="button" class="nav-item" data-page="' + it.key + '" title="' + esc(it.text) + '">' +
      '<span class="ico">' + it.icon + '</span><span class="txt">' + esc(it.text) + '</span></button>';
  }).join('');
  if (!navBound) {
    navBound = true;
    nav.addEventListener('click', e => {
      const item = e.target.closest('.nav-item');
      if (item) { go(item.dataset.page); $('#sidebar').classList.remove('open'); }
    });
  }
}

function setActiveNav(page) {
  $$('.nav-item').forEach(el => el.classList.toggle('active', el.dataset.page === page));
}

/* ------------------------- 路由 ------------------------- */
const PAGE_TITLE = {
  dashboard: '工作台',
  materials: '材料台账',
  reports: '报告收费发放台账',
  nonconforming: '不合格台账',
  entry: '台账录入',
  years: '台账年份设置',
  categories: '材料台账类别',
  fields: '台账项目管理',
  users: '用户管理',
  settings: '系统设置',
  logs: '操作日志'
};

function go(page) {
  state.page = page;
  setActiveNav(page);
  $('#pageTitle').textContent = PAGE_TITLE[page] || '';
  // 每次切页都换上一个全新的内容容器：旧页面尚未返回的异步结果只会写进已脱离文档的旧节点，
  // 不会覆盖当前页面（避免「切换过快时上一个页面把新页面冲掉」的问题）。
  const oldEl = $('#content');
  if (!oldEl || !oldEl.parentNode) return;
  const contentEl = oldEl.cloneNode(false);
  contentEl.innerHTML = '<div class="empty">加载中…</div>';
  oldEl.parentNode.replaceChild(contentEl, oldEl);
  window.scrollTo(0, 0);
  const fn = {
    dashboard: renderDashboard,
    materials: () => renderLedger('materials'),
    reports: () => renderLedger('reports'),
    nonconforming: () => renderLedger('nonconforming'),
    entry: renderEntry,
    years: renderYears,
    categories: renderCategories,
    fields: renderFields,
    users: renderUsers,
    settings: renderSettings,
    logs: renderLogs
  }[page];
  if (fn) fn();
}

/* ------------------------- 工作台 ------------------------- */
async function renderDashboard() {
  const contentEl = $('#content');
  const year = state.currentYear;
  const r = await api('/api/stats', { query: { year: year } });
  if (!r.ok) { contentEl.innerHTML = '<div class="empty">' + esc(r.error) + '</div>'; return; }

  const t = r.tables;
  const s = r.summary || { ledger_total: 0, ledger_year: 0, defect_total: 0,
    defect_year: 0, entrust_total: 0, entrust_year: 0 };
  const yr = state.currentYear;
  let html = '<div class="stat-grid">';
  html += statCard('台账总条数（全部年度）', s.ledger_total, '条', '');
  html += statCard(yr + ' 年度台账总条数', s.ledger_year, '条', 'a');
  html += statCard('不合格台账总条数（全部年度）', s.defect_total, '条', '');
  html += statCard(yr + ' 年度不合格台账条数', s.defect_year, '条', 'b');
  html += statCard('委托总数（全部年度）', s.entrust_total, '个', 'a');
  html += statCard(yr + ' 年度委托总数', s.entrust_year, '个', 'c');
  html += '</div>';
  html += '<div class="hint-box" style="margin:-4px 0 16px">' +
    '「台账总条数」与「委托总数」均针对<b>材料台账</b>：委托数按<b>委托编号</b>去重，' +
    '同一委托编号下的多条样品记录只记为一个委托；不合格台账条数独立统计。</div>';

  html += '<div class="grid2">';
  // 类别分布
  html += '<div class="card"><div class="card-head"><h2>材料台账 · 类别分布</h2>' +
    '<span class="sub">' + esc(String(year) + ' 年度') + '</span></div><div class="card-body">';
  if (!r.by_category.length) {
    html += '<div class="empty">暂无数据</div>';
  } else {
    const max = Math.max.apply(null, r.by_category.map(x => x.count)) || 1;
    r.by_category.forEach(x => {
      html += '<div class="bar-row"><span class="nm" title="' + esc(x.name) + '">' + esc(x.name) +
        '</span><span class="bar"><i style="width:' + Math.round(x.count / max * 100) + '%"></i></span>' +
        '<span class="num">' + x.count + '</span></div>';
    });
  }
  html += '</div></div>';

  // 月度分布
  html += '<div class="card"><div class="card-head"><h2>台账记录 · 月度分布</h2>' +
    '<span class="sub">按委托日期 / 上报日期统计</span></div><div class="card-body">';
  const mmax = Math.max.apply(null, r.by_month.map(x => x.count).concat([1]));
  html += '<div style="display:flex;align-items:flex-end;gap:8px;height:170px;padding-top:8px">';
  r.by_month.forEach(x => {
    const h = Math.round(x.count / mmax * 130);
    html += '<div style="flex:1;text-align:center">' +
      '<div style="font-size:11.5px;color:#2563eb;font-weight:700">' + (x.count || '') + '</div>' +
      '<div style="height:' + h + 'px;background:linear-gradient(180deg,#60a5fa,#2563eb);border-radius:5px 5px 0 0;min-height:2px;margin:3px 0"></div>' +
      '<div style="font-size:11px;color:#94a3b8">' + x.month + '</div></div>';
  });
  html += '</div></div></div>';
  html += '</div>';

  // 最近录入
  html += '<div class="card"><div class="card-head"><h2>最近录入</h2>' +
    '<span class="sub">最新 12 条操作记录</span></div><div class="card-body" style="padding:0">';
  if (!r.recent.length) {
    html += '<div class="empty">暂无数据</div>';
  } else {
    html += '<table class="mini-table"><thead><tr><th>台账类型</th><th>样品名称 / 工程名称</th>' +
      '<th>编号</th><th>录入人</th><th>录入时间</th></tr></thead><tbody>';
    r.recent.forEach(x => {
      html += '<tr><td>' + esc(x.table_label) + '</td><td>' + (esc(x.title) || '—') + '</td><td>' +
        (esc(x.no) || '—') + '</td><td>' + esc(x.created_by) + '</td><td>' + esc(x.created_at) + '</td></tr>';
    });
    html += '</tbody></table>';
  }
  html += '</div></div>';

  contentEl.innerHTML = html;
}

function statCard(k, v, u, cls) {
  return '<div class="stat ' + cls + '"><div class="k">' + esc(k) + '</div>' +
    '<div class="v">' + v + '<span class="u">' + esc(u || '') + '</span></div></div>';
}

/* ------------------------- 台账通用页 ------------------------- */
function yearOptions(sel) {
  return state.years.map(y => '<option value="' + y.year + '"' +
    (String(y.year) === String(sel) ? ' selected' : '') + '>' + y.year + ' 年' +
    (y.is_current ? '（当前）' : '') + '</option>').join('');
}

function catOptions(sel) {
  return '<option value="">全部类别</option>' + catNames().map(n =>
    '<option value="' + esc(n) + '"' + (n === sel ? ' selected' : '') + '>' + esc(n) + '</option>').join('');
}

function renderLedger(tk) {
  const st = getLedger(tk);
  if (!st.year) st.year = state.currentYear;
  const hasCat = (tk === 'materials' || tk === 'reports');
  const derived = (tk === 'reports');
  const readOnly = isViewer();
  const contentEl = $('#content');
  const tools = readOnly
    ? '<button class="btn btn-outline btn-sm" id="ldExport">导出</button>'
    : (derived
        ? '<button class="btn btn-outline btn-sm" id="ldExport">导出</button>' +
          '<button class="btn btn-primary btn-sm" id="ldSyncNow">立即同步</button>'
        : '<button class="btn btn-outline btn-sm" id="ldTpl">导入模板</button>' +
          '<button class="btn btn-outline btn-sm" id="ldImport">导入</button>' +
          '<button class="btn btn-outline btn-sm" id="ldExport">导出</button>' +
          '<button class="btn btn-primary btn-sm" id="ldAdd">+ 新增</button>');
  contentEl.innerHTML =
    '<div class="card">' +
      '<div class="card-head">' +
        '<h2>' + esc(tblName(tk)) + '</h2>' +
        '<span class="sub" id="ledCount"></span>' +
        '<span class="spacer"></span>' +
        '<div class="toolbar">' +
          '<select id="ldYear" style="height:32px;border:1px solid #cbd5e1;border-radius:6px;padding:0 8px">' + yearOptions(st.year) + '</select>' +
          (hasCat ? '<select id="ldCat" style="height:32px;border:1px solid #cbd5e1;border-radius:6px;padding:0 8px;max-width:180px">' + catOptions(st.category) + '</select>' : '') +
          '<button class="btn btn-outline btn-sm" id="ldCols">显示项目</button>' +
          '<button class="btn btn-outline btn-sm" id="ldSort">排序</button>' +
          tools +
        '</div>' +
      '</div>' +
      (readOnly ? '<div class="ledger-tip">当前账号为<b>员工（查询）</b>：只能查看与导出台账数据，不能新增、修改或删除记录。</div>' : '') +
      (derived
        ? (readOnly
            ? '<div class="ledger-tip">本台账与材料台账<b>自动同步</b>：材料台账新增、修改、删除记录后，本台账自动跟随更新，共有项目（委托日期、委托编号、样品编号、规格型号/分类、样品名称、点数/组数/构件件数等、委托单位、施工单位、工程名称）自动带入。</div>'
            : '<div class="ledger-tip">本台账与材料台账<b>自动同步</b>：材料台账新增、修改、删除记录后，本台账自动跟随更新，共有项目（委托日期、委托编号、样品编号、规格型号/分类、样品名称、点数/组数/构件件数等、委托单位、施工单位、工程名称）自动带入。双击任意一行可编辑检测报告领取人、领取日期、缴费单位、结算方式等项目；本台账不提供导入与手工新增。若发现数据未及时同步，可点右上角<b>「立即同步」</b>补同步。</div>')
        : '') +
      (derived ? '<div class="sync-panel" id="syncPanel"></div>' : '') +
      '<div id="filterPanel" class="filter-panel"></div>' +
      '<div id="selBar" class="sel-bar hidden"></div>' +
      '<div class="table-wrap" id="tableWrap"></div>' +
      '<div class="pager" id="pager"></div>' +
    '</div>';
  bindLedgerEvents(tk);
  renderFilterPanel(tk);
  if (derived) renderSyncPanel(tk);
  loadLedger(tk);
}

function bindLedgerEvents(tk) {
  const st = getLedger(tk);
  $('#ldYear').onchange = e => {
    st.year = parseInt(e.target.value, 10); st.page = 1; st.selected.clear(); updateSelBar(tk); loadLedger(tk);
  };
  const cat = $('#ldCat');
  if (cat) cat.onchange = e => {
    st.category = e.target.value; st.page = 1; st.selected.clear(); updateSelBar(tk); loadLedger(tk);
  };
  $('#ldCols').onclick = () => openColumnDialog(tk);
  $('#ldSort').onclick = () => openSortDialog(tk);
  $('#ldExport').onclick = () => openExportDialog(tk);
  const bTpl = $('#ldTpl'); if (bTpl) bTpl.onclick = () => downloadTemplate(tk);
  const bImp = $('#ldImport'); if (bImp) bImp.onclick = () => openImportDialog(tk);
  const bAdd = $('#ldAdd'); if (bAdd) bAdd.onclick = () => openRecordForm(tk, null);
  const bSyncNow = $('#ldSyncNow'); if (bSyncNow) bSyncNow.onclick = () => syncNow(tk);

  const wrap = $('#tableWrap');
  wrap.addEventListener('click', e => {
    const th = e.target.closest('th.sortable');
    if (th) {
      const k = th.dataset.sort;
      if (st.sort === k) st.order = (st.order === 'asc' ? 'desc' : 'asc');
      else { st.sort = k; st.order = 'asc'; }
      st.page = 1;
      loadLedger(tk);
      return;
    }
    if (!canEdit()) return;
    if (e.target.id === 'chkAll') {
      const on = e.target.checked;
      st.rows.forEach(r => { if (on) st.selected.add(r.id); else st.selected.delete(r.id); });
      $$('tr[data-id]', wrap).forEach(tr => {
        tr.classList.toggle('sel', on);
        const cb = $('.row-chk', tr); if (cb) cb.checked = on;
      });
      updateSelBar(tk);
      return;
    }
    if (e.target.classList.contains('row-chk')) {
      const tr = e.target.closest('tr[data-id]');
      const id = parseInt(tr.dataset.id, 10);
      if (e.target.checked) st.selected.add(id); else st.selected.delete(id);
      tr.classList.toggle('sel', e.target.checked);
      updateSelBar(tk);
      return;
    }
    const tr = e.target.closest('tr[data-id]');
    if (!tr) return;
    const id = parseInt(tr.dataset.id, 10);
    const act = e.target.dataset ? e.target.dataset.act : null;
    if (act === 'edit' || act === 'del') {
      if ($('#modalRoot .modal-mask')) return;   // 已有弹窗时忽略重复触发（如快速双击「编辑」）
      if (act === 'edit') openRecordForm(tk, id);
      else deleteRecord(tk, id);
    }
  });

  // 双击台账中任意一条记录，直接打开该记录的编辑窗口
  wrap.addEventListener('dblclick', e => {
    const tr = e.target.closest('tr[data-id]');
    if (!tr) return;
    if (e.target.closest('.col-chk') || e.target.closest('.col-act')) return;
    const id = parseInt(tr.dataset.id, 10);
    if (!id) return;
    if (!canEdit()) { toast('当前账号为「员工（查询）」，不能修改台账记录', 'warn'); return; }
    openRecordForm(tk, id);
  });
}

function openSortDialog(tk) {
  const st = getLedger(tk);
  const fields = enabledFields(tk);
  const m = openModal({
    title: '排序设置 · ' + tblName(tk), width: 460,
    bodyHtml:
      '<div class="fld2"><label>排序项目</label><select id="sortField">' +
      '<option value="">默认（录入顺序）</option>' +
      fields.map(f => '<option value="' + f.field_key + '"' + (st.sort === f.field_key ? ' selected' : '') + '>' + esc(f.label) + '</option>').join('') +
      '</select></div>' +
      '<div class="fld2" style="margin-top:12px"><label>排序方式</label><select id="sortOrder">' +
      '<option value="asc"' + (st.order === 'asc' ? ' selected' : '') + '>正序（由小到大）</option>' +
      '<option value="desc"' + (st.order === 'desc' ? ' selected' : '') + '>倒序（由大到小）</option>' +
      '</select></div>' +
      '<div class="hint-box" style="margin-top:12px">也可以直接点击表格中的项目名称，快速切换正序 / 倒序。</div>',
    buttons: [
      { text: '取消', onClick: () => m.close() },
      { text: '应用', cls: 'btn-primary', onClick: () => {
          st.sort = $('#sortField', m.mask).value;
          st.order = $('#sortOrder', m.mask).value;
          st.page = 1; m.close(); loadLedger(tk);
        } }
    ]
  });
}

async function loadLedger(tk) {
  const st = getLedger(tk);
  ensureLedgerSize(st);
  const wrap = $('#tableWrap');
  if (!wrap) return;          // 页面已切换，本次渲染作废
  wrap.innerHTML = '<div class="empty">加载中…</div>';
  const q = {
    table_key: tk,
    year: st.year,
    category: st.category,
    sort: st.sort,
    order: st.order,
    page: st.page,
    size: st.size
  };
  if (st.filters.length) q.filters = JSON.stringify(st.filters);
  const r = await api('/api/records', { query: q });
  const wrap2 = $('#tableWrap');
  if (!wrap2) return;         // 请求返回时页面已切换，丢弃结果
  if (!r.ok) { wrap2.innerHTML = '<div class="empty">' + esc(r.error) + '</div>'; return; }
  st.rows = r.rows;
  st.total = r.total;
  const cnt = $('#ledCount');
  if (cnt) cnt.textContent = '共 ' + r.total + ' 条';
  renderLedgerTable(tk, r.rows);
  renderPager(tk);
}

function renderLedgerTable(tk, rows) {
  const st = getLedger(tk);
  const fields = effectiveShowFields(tk);
  const readOnly = isViewer();
  const wrap = $('#tableWrap');
  if (!wrap) return;          // 页面已切换
  let h = '<table class="grid"><thead><tr>' +
    (readOnly ? '' : '<th class="col-chk"><input type="checkbox" id="chkAll"></th>') +
    '<th class="col-idx">序号</th>';
  fields.forEach(f => {
    const arrow = st.sort === f.field_key ? (st.order === 'asc' ? ' ▲' : ' ▼') : '';
    h += '<th class="sortable" data-sort="' + f.field_key + '" style="min-width:' + (f.width || 120) + 'px">' +
      esc(f.label) + arrow + '</th>';
  });
  if (!readOnly) h += '<th class="col-act">操作</th>';
  h += '</tr></thead><tbody>';

  if (!rows.length) {
    const hint = (tk === 'reports')
      ? '当前条件下暂无台账记录；材料台账录入记录后会自动同步到这里'
      : '当前条件下暂无台账记录，可点击「+ 新增」手工录入或「导入」批量导入';
    h += '<tr><td colspan="' + (fields.length + (readOnly ? 1 : 3)) + '"><div class="empty">' +
      '<span class="big">📋</span>' + hint + '</div></td></tr>';
  } else {
    const base = st.size > 0 ? (st.page - 1) * st.size : 0;
    rows.forEach((row, i) => {
      const sel = st.selected.has(row.id) ? ' sel' : '';
      h += '<tr class="' + sel + '" data-id="' + row.id + '">';
      if (!readOnly) {
        h += '<td class="col-chk"><input type="checkbox" class="row-chk"' + (st.selected.has(row.id) ? ' checked' : '') + '></td>';
      }
      h += '<td class="col-idx">' + (base + i + 1) + '</td>';
      fields.forEach(f => {
        const v = pick(row.data, f.field_key);
        h += '<td title="' + esc(v) + '">' + cellHtml(f, v) + '</td>';
      });
      if (!readOnly) {
        h += '<td class="col-act"><span class="link" data-act="edit">编辑</span>' +
          '<span class="link danger" data-act="del">删除</span></td>';
      }
      h += '</tr>';
    });
  }
  h += '</tbody></table>';
  wrap.innerHTML = h;
  const chkAll = $('#chkAll');
  if (chkAll) chkAll.checked = rows.length > 0 && rows.every(r => st.selected.has(r.id));
  if (readOnly) {
    const bar = $('#selBar');
    if (bar) { bar.classList.add('hidden'); bar.innerHTML = ''; }
  }
}

function cellHtml(f, val) {
  const v = (val === null || val === undefined) ? '' : String(val);
  if (!v) return '<span style="color:#cbd5e1">—</span>';
  if (f.ftype === 'select') {
    if (v === '是') return '<span class="tag yes">是</span>';
    if (v === '否') return '<span class="tag no">否</span>';
    return '<span class="tag warn">' + esc(v) + '</span>';
  }
  return esc(v);
}

function renderPager(tk) {
  const st = getLedger(tk);
  ensureLedgerSize(st);
  const pages = st.size > 0 ? Math.max(1, Math.ceil((st.total || 0) / st.size)) : 1;
  const el = $('#pager');
  if (!el) return;            // 页面已切换
  el.innerHTML =
    '<span>共 <b>' + (st.total || 0) + '</b> 条</span>' +
    '<span class="spacer"></span>' +
    '<span>每页</span>' +
    '<select id="pgSize">' +
      [20, 50, 100, 200].map(n => '<option value="' + n + '"' + (st.size === n ? ' selected' : '') + '>' + n + ' 条</option>').join('') +
      '<option value="0"' + (st.size === 0 ? ' selected' : '') + '>全部</option>' +
    '</select>' +
    '<button class="btn btn-outline btn-sm" id="pgPrev"' + (st.page <= 1 ? ' disabled' : '') + '>上一页</button>' +
    '<span>第 <b>' + st.page + '</b> / ' + pages + ' 页</span>' +
    '<button class="btn btn-outline btn-sm" id="pgNext"' + (st.page >= pages ? ' disabled' : '') + '>下一页</button>' +
    '<span class="pg-jump">跳至<input id="pgJump" type="number" min="1" max="' + pages + '" value="' + st.page + '">页' +
    '<button class="btn btn-outline btn-sm" id="pgGo">跳转</button></span>';
  $('#pgSize').onchange = e => { st.size = parseInt(e.target.value, 10); st.page = 1; st.selected.clear(); updateSelBar(tk); loadLedger(tk); };
  $('#pgPrev').onclick = () => { if (st.page > 1) { st.page--; loadLedger(tk); } };
  $('#pgNext').onclick = () => { if (st.page < pages) { st.page++; loadLedger(tk); } };
  const goPage = () => {
    const v = parseInt(($('#pgJump') || {}).value, 10);
    if (!v || v < 1) { toast('请输入要跳转的页码', 'warn'); return; }
    const p = Math.min(v, pages);
    if (p === st.page) { toast('当前已是第 ' + p + ' 页', 'ok'); return; }
    st.page = p;
    loadLedger(tk);
  };
  if ($('#pgGo')) $('#pgGo').onclick = goPage;
  if ($('#pgJump')) $('#pgJump').onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); goPage(); } };
}

function updateSelBar(tk) {
  const st = getLedger(tk);
  const bar = $('#selBar');
  if (!bar) return;
  if (!canEdit() || !st.selected.size) { bar.classList.add('hidden'); bar.innerHTML = ''; return; }
  bar.classList.remove('hidden');
  bar.innerHTML =
    '已选中 <span class="badge">' + st.selected.size + '</span> 条记录' +
    '<span class="spacer"></span>' +
    '<button class="btn btn-outline btn-sm" id="selBatchEdit">批量修改</button>' +
    '<button class="btn btn-danger btn-sm" id="selBatchDel">批量删除</button>' +
    '<button class="btn btn-ghost btn-sm" id="selClear">取消选择</button>';
  $('#selBatchEdit').onclick = () => openBatchEdit(tk);
  $('#selBatchDel').onclick = () => batchDelete(tk);
  $('#selClear').onclick = () => {
    st.selected.clear();
    $$('tr[data-id]').forEach(tr => { tr.classList.remove('sel'); const cb = $('.row-chk', tr); if (cb) cb.checked = false; });
    const all = $('#chkAll'); if (all) all.checked = false;
    updateSelBar(tk);
  };
}

/* ------------------------- 筛选面板 ------------------------- */
const OPS = [
  { v: 'contains', t: '包含' },
  { v: 'notcontains', t: '不包含' },
  { v: 'eq', t: '等于' },
  { v: 'ne', t: '不等于' },
  { v: 'startswith', t: '开头是' },
  { v: 'endswith', t: '结尾是' },
  { v: 'gt', t: '大于' },
  { v: 'gte', t: '大于等于' },
  { v: 'lt', t: '小于' },
  { v: 'lte', t: '小于等于' },
  { v: 'between', t: '介于（区间）' },
  { v: 'empty', t: '为空' },
  { v: 'notempty', t: '不为空' }
];

// 常显筛选条：项目下拉 + 关键词（日期类为起止区间）+ 查询按钮
function renderFilterPanel(tk) {
  const st = getLedger(tk);
  const fields = enabledFields(tk);
  const panel = $('#filterPanel');
  if (!panel) return;
  panel.innerHTML =
    '<div class="filter-row">' +
      '<span class="filter-label">筛选项目</span>' +
      '<select class="f-field" id="flField">' +
        '<option value="__any__"' + (!st.ff ? ' selected' : '') + '>全部项目（模糊匹配）</option>' +
        fields.map(f => '<option value="' + f.field_key + '"' + (st.ff === f.field_key ? ' selected' : '') + '>' +
          esc(f.label) + '</option>').join('') +
      '</select>' +
      '<span id="flValWrap" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap"></span>' +
      '<button class="btn btn-primary btn-sm" id="flQuery">查询</button>' +
      '<button class="btn btn-ghost btn-sm" id="flReset">重置</button>' +
      '<span class="filter-hint">选择项目后输入关键词查询；日期类项目支持起止区间。点击表头可切换正序 / 倒序。</span>' +
    '</div>';
  drawFilterValue(tk);
  $('#flField').onchange = e => {
    st.ff = (e.target.value === '__any__') ? '' : e.target.value;
    drawFilterValue(tk);
  };
  $('#flQuery').onclick = () => applyFilterQuery(tk);
  $('#flReset').onclick = () => {
    st.ff = ''; st.fv = ''; st.fd1 = ''; st.fd2 = ''; st.filters = [];
    st.page = 1; st.selected.clear();
    updateSelBar(tk);
    renderFilterPanel(tk);
    loadLedger(tk);
  };
}

function currentFilterField(tk) {
  const st = getLedger(tk);
  if (!st.ff) return null;
  return enabledFields(tk).find(f => f.field_key === st.ff) || null;
}

function drawFilterValue(tk) {
  const st = getLedger(tk);
  const wrap = $('#flValWrap');
  if (!wrap) return;
  const f = currentFilterField(tk);
  if (f && f.ftype === 'date') {
    wrap.innerHTML =
      '<input type="date" id="flD1" class="f-val" value="' + esc(st.fd1 || '') + '" title="起始日期">' +
      '<span style="color:#94a3b8">至</span>' +
      '<input type="date" id="flD2" class="f-val" value="' + esc(st.fd2 || '') + '" title="结束日期">';
    $('#flD1').onchange = e => { st.fd1 = e.target.value; };
    $('#flD2').onchange = e => { st.fd2 = e.target.value; };
  } else if (f && f.ftype === 'select' && f.options && f.options.length) {
    wrap.innerHTML = '<select id="flSel" class="f-val"><option value="">请选择</option>' +
      f.options.map(o => '<option value="' + esc(o) + '"' + (o === st.fv ? ' selected' : '') + '>' + esc(o) + '</option>').join('') +
      '</select>';
    $('#flSel').onchange = e => { st.fv = e.target.value; };
  } else {
    wrap.innerHTML = '<input type="text" id="flKw" class="f-val" value="' + esc(st.fv || '') + '" placeholder="' +
      (f ? esc(f.label) + ' 关键词' : '编号、名称、单位等关键词') + '">';
    $('#flKw').oninput = e => { st.fv = e.target.value; };
    $('#flKw').onkeydown = e => { if (e.key === 'Enter') applyFilterQuery(tk); };
  }
}

function applyFilterQuery(tk) {
  const st = getLedger(tk);
  const f = currentFilterField(tk);
  if (f && f.ftype === 'date') {
    st.filters = (st.fd1 || st.fd2)
      ? [{ field: f.field_key, op: 'between', value: [st.fd1 || '', st.fd2 || ''] }]
      : [];
  } else if (String(st.fv || '') !== '') {
    st.filters = [{ field: st.ff || '__any__', op: (f && f.ftype === 'select') ? 'eq' : 'contains', value: st.fv }];
  } else {
    st.filters = [];
  }
  st.page = 1; st.selected.clear();
  updateSelBar(tk);
  loadLedger(tk);
}

// 台账表格显示哪些项目：默认按「台账项目管理」中每个项目的「默认显示」设置
function effectiveShowFields(tk) {
  const st = getLedger(tk);
  const all = enabledFields(tk);
  let out;
  if (Array.isArray(st.showFields)) {
    out = all.filter(f => st.showFields.indexOf(f.field_key) >= 0);
  } else {
    out = all.filter(f => Number(f.default_show) !== 0);
  }
  return out.length ? out : all;
}

function openColumnDialog(tk) {
  const st = getLedger(tk);
  const all = enabledFields(tk);
  const cur = effectiveShowFields(tk).map(f => f.field_key);
  const m = openModal({
    title: '显示项目设置 · ' + tblName(tk), width: 580,
    bodyHtml:
      '<div class="form-tip" style="margin-bottom:10px">勾选需要在台账表格中显示的项目；默认按「台账项目管理」中每个项目的「默认显示」设置。</div>' +
      '<div id="colBox" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:8px">' +
        all.map(f => '<label class="switch"><input type="checkbox" class="col-chk2" value="' + f.field_key + '"' +
          (cur.indexOf(f.field_key) >= 0 ? ' checked' : '') + '> ' + esc(f.label) + '</label>').join('') +
      '</div>',
    buttons: [
      { text: '全选', cls: 'btn-outline', onClick: () => $$('.col-chk2', m.mask).forEach(c => { c.checked = true; }) },
      { text: '取消', onClick: () => m.close() },
      { text: '应用', cls: 'btn-primary', onClick: () => {
          const sel = $$('.col-chk2', m.mask).filter(c => c.checked).map(c => c.value);
          if (!sel.length) return toast('请至少选择一个显示项目', 'warn');
          st.showFields = sel;
          m.close();
          renderLedgerTable(tk, st.rows);
        } }
    ]
  });
}

function defaultFilter(fields) {
  const f = fields[0] || { field_key: 'sample_name', ftype: 'text' };
  return { field: f.field_key, op: f.ftype === 'date' ? 'between' : (f.ftype === 'select' ? 'eq' : 'contains'), value: '' };
}

function drawFilterRows(tk) {
  const st = getLedger(tk);
  const fields = enabledFields(tk);
  const box = $('#filterRows');
  if (!box) return;
  if (!st.filters.length) {
    box.innerHTML = '<div class="filter-hint" style="margin-bottom:8px">未设置筛选条件，显示全部记录。</div>';
    return;
  }
  box.innerHTML = st.filters.map((flt, i) => {
    const f = fields.find(x => x.field_key === flt.field) || fields[0] || {};
    let valHtml;
    if (flt.op === 'empty' || flt.op === 'notempty') {
      valHtml = '<input class="f-val" disabled placeholder="无需填写" style="background:#f1f5f9">';
    } else if (flt.op === 'between') {
      const arr = Array.isArray(flt.value) ? flt.value : ['', ''];
      valHtml = '<input class="f-val" data-i="' + i + '" data-part="0" style="flex:0 1 140px" value="' + esc(arr[0] || '') + '" placeholder="起始值">' +
        '<span style="color:#94a3b8">至</span>' +
        '<input class="f-val" data-i="' + i + '" data-part="1" style="flex:0 1 140px" value="' + esc(arr[1] || '') + '" placeholder="结束值">';
    } else if (f.ftype === 'select' && f.options && f.options.length) {
      valHtml = '<select class="f-val" data-i="' + i + '"><option value="">请选择</option>' +
        f.options.map(o => '<option value="' + esc(o) + '"' + (o === flt.value ? ' selected' : '') + '>' + esc(o) + '</option>').join('') +
        '</select>';
    } else if (f.ftype === 'date') {
      valHtml = '<input type="date" class="f-val" data-i="' + i + '" value="' + esc(flt.value || '') + '">';
    } else {
      valHtml = '<input class="f-val" data-i="' + i + '" value="' + esc(flt.value || '') + '" placeholder="请输入筛选值">';
    }
    return '<div class="filter-row">' +
      '<select class="f-field" data-i="' + i + '" data-role="field">' +
        fields.map(x => '<option value="' + x.field_key + '"' + (x.field_key === flt.field ? ' selected' : '') + '>' + esc(x.label) + '</option>').join('') +
      '</select>' +
      '<select class="f-op" data-i="' + i + '" data-role="op">' +
        OPS.map(o => '<option value="' + o.v + '"' + (o.v === flt.op ? ' selected' : '') + '>' + o.t + '</option>').join('') +
      '</select>' +
      valHtml +
      '<button class="rm" data-i="' + i + '" title="删除该条件">×</button>' +
      '</div>';
  }).join('');

  $$('[data-role="field"]', box).forEach(el => {
    el.onchange = e => { st.filters[+e.target.dataset.i].field = e.target.value; drawFilterRows(tk); };
  });
  $$('[data-role="op"]', box).forEach(el => {
    el.onchange = e => {
      const i = +e.target.dataset.i;
      st.filters[i].op = e.target.value;
      st.filters[i].value = '';
      drawFilterRows(tk);
    };
  });
  $$('input.f-val:not([disabled]), select.f-val', box).forEach(el => {
    el.onchange = e => {
      const i = +el.dataset.i;
      const part = el.dataset.part;
      if (part === '0' || part === '1') {
        if (!Array.isArray(st.filters[i].value)) st.filters[i].value = ['', ''];
        st.filters[i].value[+part] = el.value;
      } else {
        st.filters[i].value = el.value;
      }
    };
  });
  $$('.rm', box).forEach(el => {
    el.onclick = e => { st.filters.splice(+e.target.dataset.i, 1); drawFilterRows(tk); };
  });
}

/* ------------------------- 记录表单 ------------------------- */
function inputHtml(f, val) {
  const v = (val === null || val === undefined) ? '' : String(val);
  const attr = ' data-field="' + f.field_key + '"';
  if (f.ftype === 'select') {
    return '<select' + attr + '><option value="">请选择</option>' +
      (f.options || []).map(o => '<option value="' + esc(o) + '"' + (o === v ? ' selected' : '') + '>' + esc(o) + '</option>').join('') +
      '</select>';
  }
  if (f.ftype === 'date') return '<input type="date"' + attr + ' value="' + esc(v) + '">';
  if (f.ftype === 'number') return '<input type="number" step="any"' + attr + ' value="' + esc(v) + '">';
  if (f.ftype === 'textarea') return '<textarea rows="2"' + attr + '>' + esc(v) + '</textarea>';
  return '<input type="text"' + attr + ' value="' + esc(v) + '" placeholder="请输入' + esc(f.label) + '">';
}

let dlSeq = 0;

// 材料台账中的人员类项目 → 对应的岗位角色
const DUTY_FIELDS = {
  receiver: '样品接收/受理人',
  tester: '样品领取/试验人',
  dispose_approver: '处置批准人',
  dispose_person: '已检样品处置人'
};

function fieldControlHtml(tk, f, val) {
  const v = (val === null || val === undefined) ? '' : String(val);
  // 材料台账的人员类项目：候选来自「用户管理」中设置了对应岗位角色的用户
  if (tk === 'materials' && DUTY_FIELDS[f.field_key]) {
    dlSeq += 1;
    const dlId = 'dutyList' + dlSeq;
    const names = (state.dutyUsers || {})[DUTY_FIELDS[f.field_key]] || [];
    return '<input type="text" data-field="' + f.field_key + '" list="' + dlId + '" autocomplete="off" value="' + esc(v) +
      '" placeholder="输入或选择' + esc(f.label) + '">' +
      '<datalist id="' + dlId + '">' +
      names.map(n => '<option value="' + esc(n) + '"></option>').join('') + '</datalist>';
  }
  // 不合格台账的「报告编号」：取值于材料台账的「委托编号」，选定后联动带出其余项目
  if (tk === 'nonconforming' && f.field_key === 'report_no') {
    dlSeq += 1;
    const dlId = 'reportNoList' + dlSeq;
    return '<input type="text" data-field="report_no" list="' + dlId + '" autocomplete="off" value="' + esc(v) +
      '" placeholder="输入或选择材料台账中的委托编号">' +
      '<datalist id="' + dlId + '"></datalist>' +
      '<div class="form-tip">填写材料台账中的「委托编号」后，将自动带出工程名称、样品名称、规格型号、工程部位、委托单位、检测类别、检测项目。</div>';
  }
  return inputHtml(f, val);
}

function formHtml(tk, data, catValue) {
  const fields = enabledFields(tk);
  let h = '<div class="form-grid">';
  if (tk === 'materials' || tk === 'reports') {
    h += '<div class="fld2"><label>材料类别</label><select id="recCat">' +
      '<option value="">未指定</option>' +
      catNames().map(n => '<option value="' + esc(n) + '"' + (n === catValue ? ' selected' : '') + '>' + esc(n) + '</option>').join('') +
      '</select></div>';
  }
  fields.forEach(f => {
    const val = data ? pick(data, f.field_key) : (f.ftype === 'date' && f.required ? todayStr() : '');
    h += '<div class="fld2 ' + (f.ftype === 'textarea' ? 'span2' : '') + '">' +
      '<label>' + esc(f.label) + (f.required ? '<span class="req">*</span>' : '') + '</label>' +
      fieldControlHtml(tk, f, val) + '</div>';
  });
  h += '</div>';
  return h;
}

// 不合格台账：报告编号（委托编号）→ 联动带出其余项目
async function setupReportNoAutofill(scope, year) {
  if (!scope) return;
  const input = scope.querySelector('[data-field="report_no"]');
  if (!input) return;
  const listEl = scope.querySelector('datalist');
  const r = await api('/api/records', { query: { table_key: 'materials', year: year, size: 0 } });
  if (!r.ok) return;
  const map = {};
  const nos = [];
  (r.rows || []).forEach(row => {
    const d = row.data || {};
    const no = String(d.entrust_no || '').trim();
    if (!no) return;
    if (!map[no]) { map[no] = d; nos.push(no); }
  });
  if (listEl) listEl.innerHTML = nos.map(n => '<option value="' + esc(n) + '"></option>').join('');
  input._srcMap = map;
  if (input._autofillBound) return;
  input._autofillBound = true;
  const FILL = ['project_name', 'sample_name', 'spec', 'project_part',
    'entrust_unit', 'test_category', 'test_item'];
  let last = null;
  const apply = () => {
    const v = input.value.trim();
    if (!v) { last = null; return; }
    if (v === last) return;
    const src = (input._srcMap || {})[v];
    if (!src) { last = null; return; }
    last = v;
    FILL.forEach(k => {
      const el = scope.querySelector('[data-field="' + k + '"]');
      if (el && src[k] !== undefined && src[k] !== null) el.value = src[k];
    });
  };
  input.addEventListener('change', apply);
  input.addEventListener('input', apply);
}

function collectForm(scope) {
  const data = {};
  $$('[data-field]', scope).forEach(el => { data[el.dataset.field] = el.value; });
  return data;
}

async function openRecordForm(tk, id) {
  let row = null;
  if (id) {
    row = getLedger(tk).rows.find(r => r.id === id);
    if (!row) { toast('未找到该记录，请刷新后重试', 'err'); return; }
  }
  const st = getLedger(tk);
  const m = openModal({
    title: (id ? '编辑' : '新增') + ' · ' + tblName(tk), width: 860,
    bodyHtml: '<div class="hint-box" style="margin-bottom:14px">年份：<b>' + (row ? row.year : st.year) +
      '</b> 年' + (tk === 'materials' || tk === 'reports' ? '　·　录入后自动按委托日期归属年份' : '') + '</div>' +
      formHtml(tk, row ? row.data : null, row ? row.category : st.category),
    buttons: [
      { text: '取消', onClick: () => m.close() },
      { text: '保存', cls: 'btn-primary', onClick: async () => {
          const data = collectForm(m.mask);
          const catEl = $('#recCat', m.mask);
          const body = { table_key: tk, data: data, category: catEl ? catEl.value : '', year: row ? row.year : st.year };
          let r;
          if (id) r = await api('/api/records/' + id, { method: 'PUT', body: body });
          else r = await api('/api/records', { method: 'POST', body: body });
          if (!r.ok) { toast(r.error, 'err'); return; }
          toast(id ? '记录已更新' : '记录已新增', 'ok');
          m.close();
          loadLedger(tk);
        } }
    ]
  });
  if (tk === 'nonconforming') setupReportNoAutofill(m.mask, row ? row.year : st.year);
}

async function deleteRecord(tk, id) {
  const pc = await askPasscode('删除确认 · ' + tblName(tk));
  if (pc === null) return;
  const r = await api('/api/records/' + id, { method: 'DELETE', query: { passcode: pc } });
  if (!r.ok) { toast(r.error, 'err'); return; }
  toast('已删除该记录', 'ok');
  const st = getLedger(tk);
  st.selected.delete(id);
  updateSelBar(tk);
  loadLedger(tk);
}

async function batchDelete(tk) {
  const st = getLedger(tk);
  if (!st.selected.size) return toast('请先勾选需要删除的记录', 'warn');
  const okGo = await confirmBox('批量删除确认',
    '即将删除 <b>' + st.selected.size + '</b> 条记录，删除后不可恢复。是否继续？', '继续删除', true);
  if (!okGo) return;
  const pc = await askPasscode('批量删除 · ' + tblName(tk));
  if (pc === null) return;
  const r = await api('/api/records/batch-delete', {
    method: 'POST', body: { table_key: tk, ids: Array.from(st.selected), passcode: pc }
  });
  if (!r.ok) { toast(r.error, 'err'); return; }
  toast('已删除 ' + r.deleted + ' 条记录', 'ok');
  st.selected.clear();
  updateSelBar(tk);
  loadLedger(tk);
}

function openBatchEdit(tk) {
  const st = getLedger(tk);
  if (!st.selected.size) return toast('请先勾选需要修改的记录', 'warn');
  const fields = enabledFields(tk);
  const m = openModal({
    title: '批量修改 · ' + tblName(tk), width: 520,
    bodyHtml:
      '<div class="hint-box">将把选中的 <b>' + st.selected.size + '</b> 条记录的指定项目统一修改为新值，留空的项目不会被改动。</div>' +
      '<div class="fld2" style="margin-top:14px"><label>修改项目</label><select id="beField">' +
        fields.filter(f => f.field_key !== 'entrust_no' && f.field_key !== 'sample_no')
          .map(f => '<option value="' + f.field_key + '">' + esc(f.label) + '</option>').join('') +
      '</select></div>' +
      '<div class="fld2" style="margin-top:12px"><label>新值</label><div id="beValBox"></div></div>',
    buttons: [
      { text: '取消', onClick: () => m.close() },
      { text: '确定修改', cls: 'btn-primary', onClick: async () => {
          const fk = $('#beField', m.mask).value;
          const el = $('[data-field="' + fk + '"]', m.mask);
          const val = el ? el.value : '';
          const pc = await askPasscode('批量修改 · ' + tblName(tk));
          if (pc === null) return;
          const r = await api('/api/records/batch-update', {
            method: 'POST',
            body: { table_key: tk, ids: Array.from(st.selected), values: { [fk]: val }, passcode: pc }
          });
          if (!r.ok) { toast(r.error, 'err'); return; }
          toast('已修改 ' + r.updated + ' 条记录', 'ok');
          m.close();
          st.selected.clear();
          updateSelBar(tk);
          loadLedger(tk);
        } }
    ]
  });
  const draw = () => {
    const fk = $('#beField', m.mask).value;
    const f = fields.find(x => x.field_key === fk);
    $('#beValBox', m.mask).innerHTML = f ? inputHtml(f, '') : '';
  };
  $('#beField', m.mask).onchange = draw;
  draw();
}

/* ------------------------- 导入 / 导出 ------------------------- */
function openImportDialog(tk) {
  const st = getLedger(tk);
  const hasCat = (tk === 'materials' || tk === 'reports');
  const m = openModal({
    title: '导入台账 · ' + tblName(tk), width: 620,
    bodyHtml:
      '<div class="fld2"><label>选择文件（支持 .xlsx / .csv）</label>' +
        '<input type="file" id="impFile" accept=".xlsx,.xlsm,.csv"></div>' +
      '<div class="form-grid" style="margin-top:14px">' +
        '<div class="fld2"><label>导入到年份</label><select id="impYear">' + yearOptions(st.year) + '</select></div>' +
        (hasCat ? '<div class="fld2"><label>材料类别</label><select id="impCat">' +
          '<option value="">未指定</option>' + catNames().map(n => '<option value="' + esc(n) + '">' + esc(n) + '</option>').join('') + '</select></div>' : '') +
      '</div>' +
      '<div class="fld2" style="margin-top:14px"><label>重复数据处理方式</label>' +
        '<select id="impMode">' +
          '<option value="append">全部追加（不做重复检查）</option>' +
          '<option value="skip_dup">跳过重复（按委托编号 + 样品编号）</option>' +
          '<option value="replace">覆盖：先清空所选年份（及类别）的原有数据</option>' +
        '</select></div>' +
      '<div class="hint-box" style="margin-top:14px">' +
        '1）Excel 首行必须是表头，表头名称需与「台账项目管理」中的项目名称一致；<br>' +
        '2）不确定格式时，请先点击工具栏的「导入模板」下载标准模板填写；<br>' +
        '3）未知的列会被自动忽略，必填项为空的整行会被跳过并列出原因。' +
      '</div>' +
      '<div id="impProgress" style="display:none;margin-top:14px">' +
        '<div class="imp-track"><i id="impBar" style="width:0%"></i></div>' +
        '<div class="imp-num" id="impNum"></div>' +
      '</div>' +
      '<div id="impResult" style="margin-top:14px"></div>',
    buttons: [
      { text: '取消', onClick: () => m.close() },
      { text: '开始导入', cls: 'btn-primary', onClick: () => startImport(tk, m) }
    ]
  });
}

async function startImport(tk, m) {
  const fileEl = $('#impFile', m.mask);
  if (!fileEl.files || !fileEl.files[0]) return toast('请先选择要导入的文件', 'warn');
  const file = fileEl.files[0];
  const mode = $('#impMode', m.mask).value;

  // 「全部追加」不做重复检查、「覆盖」会清空原有数据，两者都需二次确认
  if (mode === 'append' || mode === 'replace') {
    const msg = mode === 'append'
      ? '已选择「<b>全部追加</b>」：不做重复检查，本次导入的记录会与现有数据<b>同时保留</b>，可能产生重复记录。' +
        '<br><br>确定要开始导入吗？'
      : '已选择「<b>覆盖</b>」：导入前会<b>清空所选年份（及类别）的全部原有数据</b>，且<b>无法恢复</b>。' +
        '<br><br>确定要开始导入吗？';
    const yes = await confirmBox('请确认导入方式', msg,
      mode === 'replace' ? '确定覆盖导入' : '确定全部追加', mode === 'replace');
    if (!yes) return;
  }

  const btn = $$('.modal-foot .btn', m.mask).pop();
  const box = $('#impResult', m.mask);
  const pbox = $('#impProgress', m.mask);
  const barEl = $('#impBar', m.mask);
  const numEl = $('#impNum', m.mask);
  const idle = () => { btn.disabled = false; btn.textContent = '开始导入'; };
  btn.disabled = true;
  btn.textContent = '解析中…';
  box.innerHTML = '';
  let imported = 0;
  try {
    const content = await readFileBase64(file);
    const catEl = $('#impCat', m.mask);
    const pre = await api('/api/records/import/prepare', {
      method: 'POST',
      body: {
        table_key: tk,
        filename: file.name,
        content: content,
        year: $('#impYear', m.mask).value,
        category: catEl ? catEl.value : '',
        mode: mode
      }
    });
    if (!pre.ok) {
      box.innerHTML = '<div class="login-error">' + esc(pre.error) + '</div>';
      return idle();
    }

    const total = pre.total || 0;
    pbox.style.display = '';
    const paint = (n) => {
      const remain = Math.max(0, total - n);
      barEl.style.width = (total ? Math.round(n / total * 100) : 100) + '%';
      numEl.innerHTML = '导入剩余数量 <b>' + remain + '</b> / 总数 <b>' + total + '</b>' +
        '（已导入 ' + n + ' 条）';
      btn.textContent = '导入中… 剩余 ' + remain + ' / ' + total;
    };
    paint(0);

    let done = false;
    while (!done) {
      const r = await api('/api/records/import/commit', {
        method: 'POST', body: { job_id: pre.job_id, offset: imported }
      });
      if (!r.ok) {
        box.innerHTML = '<div class="login-error">' + esc(r.error) + '</div>';
        return idle();
      }
      imported = r.imported;
      paint(imported);
      done = r.done;
      await new Promise(res => setTimeout(res, 0));
    }

    let h = '<div class="hint-box" style="border-color:#bbf7d0;background:#f0fdf4;color:#166534">' +
      '导入完成：成功 <b>' + imported + '</b> 条，跳过 <b>' + (pre.skipped || 0) + '</b> 条，' +
      '文件共 ' + (pre.total_rows || 0) + ' 行数据。</div>';
    if (pre.errors && pre.errors.length) {
      h += '<div class="hint-box" style="margin-top:10px;border-color:#fecaca;background:#fef2f2;color:#b91c1c">' +
        pre.errors.map(esc).join('<br>') + '</div>';
    }
    box.innerHTML = h;
    toast('导入完成：新增 ' + imported + ' 条', 'ok');
    idle();
    loadLedger(tk);
  } catch (ex) {
    box.innerHTML = '<div class="login-error">导入失败：' + esc(ex.message) + '</div>';
    toast('导入失败：' + ex.message, 'err');
    idle();
  }
}

function openExportDialog(tk) {
  const st = getLedger(tk);
  const m = openModal({
    title: '导出台账 · ' + tblName(tk), width: 500,
    bodyHtml:
      '<div class="hint-box">将按当前的<b>年份、类别、筛选条件与排序方式</b>导出，共 <b>' +
      (st.total || 0) + '</b> 条记录。</div>' +
      '<div class="fld2" style="margin-top:14px"><label>导出格式</label>' +
        '<select id="expFmt">' +
          '<option value="xlsx">Excel 工作簿（.xlsx）</option>' +
          '<option value="csv">CSV 文本（.csv，UTF-8 带 BOM）</option>' +
        '</select></div>',
    buttons: [
      { text: '取消', onClick: () => m.close() },
      { text: '开始导出', cls: 'btn-primary', onClick: () => {
          const fmt = $('#expFmt', m.mask).value;
          m.close();
          exportLedger(tk, fmt);
        } }
    ]
  });
}

async function exportLedger(tk, fmt) {
  const st = getLedger(tk);
  const r = await api('/api/records/export', {
    method: 'POST',
    body: {
      table_key: tk, year: st.year, category: st.category,
      filters: st.filters, sort: st.sort, order: st.order, format: fmt
    }
  });
  if (!r.ok) return toast(r.error, 'err');
  downloadBase64(r.filename, r.content, r.content_type);
  toast('已导出 ' + r.count + ' 条记录', 'ok');
}

async function downloadTemplate(tk) {
  const r = await api('/api/records/template', { method: 'POST', body: { table_key: tk } });
  if (!r.ok) return toast(r.error, 'err');
  downloadBase64(r.filename, r.content, r.content_type);
  toast('导入模板已下载', 'ok');
}

/* ------------------------- 报告台账立即同步（带进度） ------------------------- */
let syncTimer = null;

function stopSyncPoll() {
  if (syncTimer) { clearInterval(syncTimer); syncTimer = null; }
}

// 台账页的同步面板：显示上次同步结果 + 正在同步时的进度条
function renderSyncPanel(tk) {
  const el = $('#syncPanel');
  if (!el) return;
  stopSyncPoll();
  el.innerHTML =
    '<div class="sync-last" id="syncLastLine"></div>' +
    '<div class="sync-prog hidden" id="syncProg"></div>';
  updateSyncLastLine();
  // 进入页面时先探一次：若后台已有同步任务在跑（例如另一台电脑点的），直接接着显示进度
  api('/api/records/sync-status').then(r => {
    if (!r || !r.ok) return;
    state.syncLast = r.last || state.syncLast;
    updateSyncLastLine();
    if (r.state && r.state.running) startSyncPoll(tk);
  }).catch(() => { /* 忽略 */ });
}

function updateSyncLastLine() {
  const el = $('#syncLastLine');
  if (!el) return;
  const l = state.syncLast || {};
  el.innerHTML = l.time
    ? '上次同步：<b>' + esc(l.time) + '</b> · ' + esc(l.result || '')
    : '上次同步：<span style="color:#94a3b8">尚无记录</span>';
}

function setSyncProg(st) {
  const el = $('#syncProg');
  if (!el) return;
  el.classList.remove('hidden');
  const total = st.total || 0;
  const done = st.done || 0;
  const remaining = (st.remaining === null || st.remaining === undefined)
    ? Math.max(0, total - done) : st.remaining;
  const pct = total > 0 ? Math.min(100, Math.round(done * 100 / total)) : (st.running ? 6 : 100);
  el.innerHTML =
    '<div class="sync-head">' + (st.running ? '正在同步材料台账 → 报告收费发放台账…' : '同步结束') + '</div>' +
    '<div class="sync-bar"><i style="width:' + pct + '%"></i></div>' +
    '<div class="sync-nums">已同步 <b>' + done + '</b> / 共 <b>' + total + '</b> 条，剩余 <b>' + remaining + '</b> 条' +
      ((st.added || st.updated || st.removed)
        ? '（新增 ' + (st.added || 0) + '、更新 ' + (st.updated || 0) + '、清除 ' + (st.removed || 0) + '）' : '') +
    '</div>' +
    '<div class="sync-msg">' + esc(st.message || '') + (st.error ? '：' + esc(st.error) : '') + '</div>';
}

function resetSyncBtn() {
  const btn = $('#ldSyncNow');
  if (btn) { btn.disabled = false; btn.textContent = '立即同步'; }
}

function startSyncPoll(tk) {
  stopSyncPoll();
  const tick = async () => {
    let r;
    try { r = await api('/api/records/sync-status'); } catch (e) { return; }
    if (!r || !r.ok) return;
    const st = r.state || {};
    if (r.last) state.syncLast = r.last;
    if (!$('#syncProg')) { stopSyncPoll(); return; }   // 已切换页面，停止轮询
    setSyncProg(st);
    if (st.running) return;
    stopSyncPoll();
    resetSyncBtn();
    updateSyncLastLine();
    if (st.error) toast('同步失败：' + st.error, 'err');
    else toast(st.message || '同步完成', 'ok');
    if (st.total) loadLedger(tk);      // 同步有变更时刷新列表
  };
  tick();
  syncTimer = setInterval(tick, 700);
}

async function syncNow(tk) {
  const btn = $('#ldSyncNow');
  if (btn) { btn.disabled = true; btn.textContent = '同步中…'; }
  setSyncProg({ running: true, total: 0, done: 0, remaining: 0, message: '正在统计需要同步的记录…' });
  const r = await api('/api/records/sync-start', { method: 'POST', body: {} });
  if (!r.ok) {
    toast(r.error, 'err');
    resetSyncBtn();
    const el = $('#syncProg');
    if (el) el.classList.add('hidden');
    return;
  }
  if (!r.started) toast('已有同步任务正在进行，正在显示其进度…', 'warn');
  startSyncPoll(tk);
}

/* ------------------------- 系统注册（授权） ------------------------- */

// 顶部提示条：试用即将到期 / 已到期
function applyLicenseUI() {
  const L = state.license || {};
  const bar = $('#licBanner');
  if (bar) {
    const soon = !L.registered && (L.trial_left || 0) <= 7;
    if (L.expired) {
      bar.className = 'lic-banner danger';
      bar.textContent = '⚠ ' + (L.message || '试用期已结束') +
        '，当前仅可查看与导出数据；请由管理员在「系统设置 → 系统注册」中输入注册码完成注册。';
    } else if (soon) {
      bar.className = 'lic-banner warn';
      bar.textContent = '提示：' + (L.message || '') + '，到期后将无法录入数据，请及时完成注册。';
    } else {
      bar.className = 'lic-banner hidden';
      bar.textContent = '';
    }
  }
  if (L.expired && !isViewer() && state.page === 'entry') go('dashboard');
}

function renderLicenseCard() {
  const el = $('#licBody');
  if (!el) return;
  const L = state.license || {};
  const badge = L.expired ? '<span class="tag no">已到期</span>'
    : (L.registered ? '<span class="tag yes">已注册</span>' : '<span class="tag warn">试用中</span>');
  let h = '<div class="lic-status">' + badge +
    '<span class="lic-msg">' + esc(L.message || '') + '</span></div>';
  if (!L.registered) {
    const left = L.trial_left || 0, all = L.trial_days || 30;
    const pct = all > 0 ? Math.max(0, Math.min(100, Math.round(left * 100 / all))) : 0;
    h += '<div class="sync-bar lic-bar"><i style="width:' + pct + '%"></i></div>' +
      '<div class="filter-hint">免费试用 ' + all + ' 天，自首次启动（' + esc(L.install_date || '') +
      '）起算，剩余 <b>' + left + '</b> 天。试用到期后仅可查看与导出，需完成注册后才能继续录入。</div>';
  } else {
    h += '<div class="form-grid" style="margin-top:12px">' +
      '<div class="fld2"><label>注册机构名称</label><input type="text" value="' + esc(L.org || '') + '" disabled></div>' +
      '<div class="fld2"><label>注册类型</label><input type="text" value="' + esc(L.kind_label || '') + '" disabled></div>' +
      '<div class="fld2"><label>有效期</label><input type="text" value="' +
        esc(L.kind === 'P' ? '永久有效' : ('至 ' + (L.expire || ''))) + '" disabled></div>' +
      '<div class="fld2"><label>注册时间</label><input type="text" value="' + esc(L.registered_at || '') + '" disabled></div>' +
    '</div>' +
    '<div class="filter-hint">机构名称已与注册码绑定，注册后不可修改；按年注册可在到期前输入新的年度注册码续期。</div>';
  }
  h += '<div class="form-grid" style="margin-top:16px">' +
    '<div class="fld2 span2"><label>机构名称（须与注册码中的机构名称完全一致）</label>' +
      '<input id="licOrg" type="text" value="' +
        esc(L.locked ? (L.org || '') : ((state.settings || {}).org_name || '')) + '"' +
        (L.locked ? ' disabled' : '') + '></div>' +
    '<div class="fld2 span2"><label>注册码</label>' +
      '<input id="licCode" type="text" placeholder="XXXXX-XXXXX-XXXXX-XXXXX-XXXXX-XX"></div>' +
  '</div>' +
  '<div style="margin-top:14px;display:flex;gap:10px;flex-wrap:wrap">' +
    '<button class="btn btn-primary" id="licActivate">' + (L.registered ? '续期注册' : '立即注册') + '</button>' +
    '<button class="btn btn-outline" id="licPaste">粘贴注册码</button>' +
    '<button class="btn btn-outline" id="licContact">联系注册</button>' +
  '</div>' +
  '<details style="margin-top:12px"><summary class="lic-sum">如何获得注册码？</summary>' +
    '<div class="hint-box" style="margin-top:8px">请联系系统提供方，告知<b>机构名称</b>与注册类型（按年注册 / 永久注册）；' +
    '提供方使用配套的<b>注册机</b>（注册机.bat，双击运行）生成注册码后发回。注册码与机构名称一一对应，' +
    '输入时机构名称须完全一致（文字、括号、空格均需相同），否则校验不通过。</div>' +
  '</details>';
  el.innerHTML = h;

  const btn = $('#licActivate');
  if (btn) btn.onclick = doActivateLicense;
  const contact = $('#licContact');
  if (contact) contact.onclick = openContactQr;
  const paste = $('#licPaste');
  if (paste) paste.onclick = async () => {
    try {
      const t = await navigator.clipboard.readText();
      if (t && $('#licCode')) { $('#licCode').value = t.trim(); toast('已粘贴注册码', 'ok'); }
    } catch (e) { toast('浏览器不允许自动读取剪贴板，请手动粘贴', 'warn'); }
  };
}

// 「联系注册」：弹出二维码，扫码联系系统提供方获取与该机构名称对应的注册码
function openContactQr() {
  openModal({
    title: '联系注册',
    width: 420,
    bodyHtml:
      '<div class="qr-box">' +
        '<img src="./assets/contact_qr.png" alt="联系注册二维码">' +
        '<div class="qr-cap">扫码联系系统提供方获取注册码</div>' +
      '</div>' +
      '<div class="hint-box" style="margin-top:6px">告知提供方<b>机构名称</b>与注册类型' +
      '（<b>按年注册</b> / <b>永久注册</b>），即可获得专属注册码；' +
      '提供方也可用配套的「注册机」现场生成。</div>' +
      '<div class="filter-hint" style="margin-top:8px">注册码与机构名称一一对应，' +
      '输入时须完全一致；注册完成后机构名称即锁定，不可再修改。</div>',
    buttons: [{ text: '关闭' }]
  });
}

async function doActivateLicense() {
  const orgEl = $('#licOrg'), codeEl = $('#licCode');
  const org = orgEl ? orgEl.value.trim() : '';
  const code = codeEl ? codeEl.value.trim() : '';
  if (!org) return toast('请填写机构名称', 'warn');
  if (!code) return toast('请填写注册码', 'warn');
  const btn = $('#licActivate');
  if (btn) { btn.disabled = true; btn.textContent = '校验中…'; }
  const r = await api('/api/license/activate', { method: 'POST', body: { org: org, code: code } });
  if (btn) { btn.disabled = false; btn.textContent = '立即注册'; }
  if (!r.ok) return toast(r.error, 'err');
  state.license = r.license || state.license;
  await refreshMeta();
  toast(r.message || '注册成功', 'ok');
  renderSettings();
}

/* ------------------------- 台账录入（员工界面） ------------------------- */
function renderEntry() {
  const contentEl = $('#content');
  if (!canEdit()) {
    contentEl.innerHTML = '<div class="card"><div class="empty">当前账号为「员工（查询）」，' +
      '仅可查看与导出台账，没有录入权限。</div></div>';
    return;
  }
  const st = getLedger('materials');
  contentEl.innerHTML =
    '<div class="card">' +
      '<div class="card-head"><h2>台账录入</h2>' +
      '<span class="sub">选择年份与台账类型后逐项填写，提交即入库</span></div>' +
      '<div class="card-body">' +
        '<div class="form-grid" style="margin-bottom:18px">' +
          '<div class="fld2"><label>台账年份</label><select id="enYear">' + yearOptions(state.currentYear) + '</select></div>' +
          '<div class="fld2"><label>台账类型</label><select id="enTable">' +
            '<option value="materials">材料台账</option>' +
            '<option value="nonconforming">不合格台账</option>' +
          '</select></div>' +
          '<div class="fld2" id="enCatBox"><label>材料类别</label><select id="enCat">' +
            '<option value="">未指定</option>' +
            catNames().map(n => '<option value="' + esc(n) + '"' + (n === st.category ? ' selected' : '') + '>' + esc(n) + '</option>').join('') +
          '</select></div>' +
        '</div>' +
        '<div id="enFormBox"></div>' +
      '</div>' +
    '</div>' +
    '<div class="card"><div class="card-head"><h2>本次录入情况</h2>' +
      '<span class="sub" id="enStat">尚未录入</span></div>' +
      '<div class="card-body" id="enRecent" style="padding:0"></div></div>';

  let recorded = [];

  const drawForm = () => {
    const tk = $('#enTable').value;
    $('#enCatBox').style.display = (tk === 'materials' || tk === 'reports') ? '' : 'none';
    $('#enFormBox').innerHTML =
      formHtml(tk, null, $('#enCat') ? $('#enCat').value : '') +
      '<div style="margin-top:18px;display:flex;gap:10px;flex-wrap:wrap">' +
        '<button class="btn btn-primary" id="enSave">保存并继续录入</button>' +
        '<button class="btn btn-outline" id="enReset">重置表单</button>' +
      '</div>';
    // 顶部已有「材料类别」选择并在提交时生效，表单内不再重复显示同一项，避免两个同名下拉互相干扰
    const innerCat = $('#recCat', $('#enFormBox'));
    if (innerCat && innerCat.closest('.fld2')) innerCat.closest('.fld2').style.display = 'none';
    $('#enSave').onclick = () => saveEntry();
    $('#enReset').onclick = drawForm;
    if (tk === 'nonconforming') setupReportNoAutofill($('#enFormBox'), $('#enYear').value);
  };

  const saveEntry = async () => {
    const tk = $('#enTable').value;
    const data = collectForm($('#enFormBox'));
    const catEl = $('#enCat');
    const r = await api('/api/records', {
      method: 'POST',
      body: { table_key: tk, data: data, category: catEl ? catEl.value : '', year: $('#enYear').value }
    });
    if (!r.ok) { toast(r.error, 'err'); return; }
    toast('录入成功，已保存到 ' + tblName(tk), 'ok');
    recorded.unshift({
      time: new Date().toLocaleTimeString(),
      table: tblName(tk),
      name: data.sample_name || data.project_name || '—',
      no: data.sample_no || data.entrust_no || '—'
    });
    $('#enStat').textContent = '本次已录入 ' + recorded.length + ' 条';
    $('#enRecent').innerHTML = '<table class="mini-table"><thead><tr><th>时间</th><th>台账类型</th>' +
      '<th>样品/工程名称</th><th>编号</th></tr></thead><tbody>' +
      recorded.slice(0, 10).map(x => '<tr><td>' + esc(x.time) + '</td><td>' + esc(x.table) + '</td><td>' +
        esc(x.name) + '</td><td>' + esc(x.no) + '</td></tr>').join('') + '</tbody></table>';
    drawForm();
  };

  $('#enTable').onchange = drawForm;
  $('#enCat').onchange = drawForm;
  $('#enYear').onchange = () => {
    if ($('#enTable').value === 'nonconforming') setupReportNoAutofill($('#enFormBox'), $('#enYear').value);
  };
  drawForm();
}

/* ------------------------- 台账年份设置 ------------------------- */
async function renderYears() {
  const contentEl = $('#content');
  const r = await api('/api/years');
  if (!r.ok) { contentEl.innerHTML = '<div class="empty">' + esc(r.error) + '</div>'; return; }
  state.years = r.years;
  let h = '<div class="card"><div class="card-head"><h2>台账年份设置</h2>' +
    '<span class="sub">台账按年份分账管理，可在此启用新年度</span>' +
    '<span class="spacer"></span><button class="btn btn-primary btn-sm" id="yAdd">+ 新增年度</button></div>' +
    '<div class="card-body" style="padding:0"><table class="mini-table"><thead><tr>' +
    '<th>年份</th><th>状态</th><th>备注</th><th style="width:220px">操作</th></tr></thead><tbody>';
  r.years.forEach(y => {
    h += '<tr><td><b>' + y.year + '</b> 年</td>' +
      '<td>' + (y.is_current ? '<span class="tag yes">当前年度</span>' : '<span class="pill">历史年度</span>') + '</td>' +
      '<td>' + (esc(y.remark) || '—') + '</td>' +
      '<td>' + (y.is_current ? '' : '<span class="link" data-set="' + y.id + '">设为当前</span>') +
        '<span class="link" data-remark="' + y.id + '">编辑备注</span>' +
        '<span class="link danger" data-del="' + y.id + '">删除</span></td></tr>';
  });
  h += '</tbody></table></div></div>';
  contentEl.innerHTML = h;

  $('#yAdd').onclick = () => {
    const m = openModal({
      title: '新增台账年度', width: 420,
      bodyHtml: '<div class="fld2"><label>年份</label><input id="nyYear" type="number" value="' +
        (new Date().getFullYear() + 1) + '"></div>' +
        '<div class="fld2" style="margin-top:12px"><label>备注（可空）</label><input id="nyRemark" type="text"></div>' +
        '<label class="switch" style="margin-top:14px"><input type="checkbox" id="nyCur"> 设为当前年度</label>',
      buttons: [
        { text: '取消', onClick: () => m.close() },
        { text: '保存', cls: 'btn-primary', onClick: async () => {
            const rr = await api('/api/years', { method: 'POST', body: {
              year: $('#nyYear', m.mask).value, remark: $('#nyRemark', m.mask).value,
              is_current: $('#nyCur', m.mask).checked } });
            if (!rr.ok) return toast(rr.error, 'err');
            toast('年度已新增', 'ok'); m.close();
            await refreshMeta(); renderYears();
          } }
      ]
    });
  };
  $$('[data-set]').forEach(el => el.onclick = async () => {
    const rr = await api('/api/years/' + el.dataset.set, { method: 'PUT', body: { is_current: 1 } });
    if (!rr.ok) return toast(rr.error, 'err');
    toast('已设为当前年度', 'ok'); await refreshMeta(); renderYears();
  });
  $$('[data-remark]').forEach(el => el.onclick = () => {
    const id = +el.dataset.remark;
    const y = state.years.find(x => x.id === id);
    const m = openModal({
      title: '编辑备注 · ' + y.year + ' 年', width: 420,
      bodyHtml: '<div class="fld2"><label>备注</label><input id="rmRemark" type="text" value="' + esc(y.remark || '') + '"></div>',
      buttons: [
        { text: '取消', onClick: () => m.close() },
        { text: '保存', cls: 'btn-primary', onClick: async () => {
            const rr = await api('/api/years/' + id, { method: 'PUT', body: { remark: $('#rmRemark', m.mask).value } });
            if (!rr.ok) return toast(rr.error, 'err');
            toast('已保存', 'ok'); m.close(); renderYears();
          } }
      ]
    });
  });
  $$('[data-del]').forEach(el => el.onclick = async () => {
    const okGo = await confirmBox('删除年度', '确定删除该年度设置吗？该年度下若已有台账记录将无法删除。', '删除', true);
    if (!okGo) return;
    const rr = await api('/api/years/' + el.dataset.del, { method: 'DELETE' });
    if (!rr.ok) return toast(rr.error, 'err');
    toast('已删除', 'ok'); await refreshMeta(); renderYears();
  });
}

/* ------------------------- 材料台账类别 ------------------------- */
async function renderCategories() {
  const contentEl = $('#content');
  const r = await api('/api/categories');
  if (!r.ok) { contentEl.innerHTML = '<div class="empty">' + esc(r.error) + '</div>'; return; }
  let h = '<div class="card"><div class="card-head"><h2>材料台账类别</h2>' +
    '<span class="sub">类别代码由您自定义；导入材料台账时未选择类别的，按委托编号中的类别代码自动归类</span>' +
    '<span class="spacer"></span><button class="btn btn-outline btn-sm" id="cReclassify">按委托编号重新归类</button>' +
    '<button class="btn btn-primary btn-sm" id="cAdd">+ 新增类别</button></div>' +
    '<div class="card-body" style="padding:0"><table class="mini-table"><thead><tr>' +
    '<th style="width:70px">序号</th><th>类别名称</th><th style="width:120px">类别代码</th><th style="width:110px">状态</th><th style="width:220px">操作</th></tr></thead><tbody>';
  r.categories.forEach((c, i) => {
    h += '<tr><td>' + (i + 1) + '</td><td>' + esc(c.name) + '</td>' +
      '<td>' + (c.code ? '<b>' + esc(c.code) + '</b>' : '<span style="color:#cbd5e1">—</span>') + '</td>' +
      '<td>' + (c.enabled ? '<span class="tag yes">启用</span>' : '<span class="pill">已停用</span>') + '</td>' +
      '<td><span class="link" data-edit="' + c.id + '">编辑</span>' +
        '<span class="link" data-toggle="' + c.id + '">' + (c.enabled ? '停用' : '启用') + '</span>' +
        '<span class="link danger" data-del="' + c.id + '">删除</span></td></tr>';
  });
  h += '</tbody></table></div></div>';
  contentEl.innerHTML = h;

  $('#cAdd').onclick = () => {
    const m = openModal({
      title: '新增材料类别', width: 420,
      bodyHtml: '<div class="fld2"><label>类别名称</label><input id="ncName" type="text" placeholder="如：水泥、钢筋、混凝土"></div>' +
        '<div class="fld2" style="margin-top:12px"><label>类别代码（自定义，大写字母 / 数字）</label><input id="ncCode" type="text" placeholder="按本单位编码规则填写，如水泥填 SN"></div>' +
        '<div class="form-tip" style="margin-top:10px">类别代码由您自定义，可留空；导入材料台账时若未选择类别，将按「委托编号」中出现的类别代码自动归入对应类别。</div>',
      buttons: [
        { text: '取消', onClick: () => m.close() },
        { text: '保存', cls: 'btn-primary', onClick: async () => {
            const rr = await api('/api/categories', { method: 'POST', body: {
              name: $('#ncName', m.mask).value.trim(),
              code: $('#ncCode', m.mask).value.trim().toUpperCase() } });
            if (!rr.ok) return toast(rr.error, 'err');
            const n = rr.reclassified || 0;
            toast(n ? ('类别已新增，并按委托编号自动归类 ' + n + ' 条历史记录') : '类别已新增', 'ok');
            m.close(); await refreshMeta(); renderCategories();
          } }
      ]
    });
  };
  const btnRe = $('#cReclassify');
  if (btnRe) btnRe.onclick = () => {
    const m = openModal({
      title: '按委托编号重新归类', width: 480,
      bodyHtml:
        '<div class="hint-box" style="margin-bottom:12px">补改类别代码后，可把已导入、但类别为空（或归类有误）的材料台账记录，按委托编号中的类别代码重新归入正确类别；报告收费发放台账的类别会同步更新。</div>' +
        '<label style="display:flex;gap:8px;align-items:flex-start;cursor:pointer;margin-bottom:10px">' +
          '<input type="radio" name="reScope" value="missing" checked style="margin-top:3px">' +
          '<span><b>仅补未归类（推荐）</b><br><span style="color:#64748b;font-size:13px">只处理当前类别为空、且能从委托编号识别出类别的记录，不改动已归类记录。</span></span></label>' +
        '<label style="display:flex;gap:8px;align-items:flex-start;cursor:pointer">' +
          '<input type="radio" name="reScope" value="all" style="margin-top:3px">' +
          '<span><b>全部重新计算</b><br><span style="color:#64748b;font-size:13px">对全部材料记录按委托编号重算类别，会覆盖原有类别；识别不出的记录类别保持不变。</span></span></label>',
      buttons: [
        { text: '取消', onClick: () => m.close() },
        { text: '开始重新归类', cls: 'btn-primary', onClick: async () => {
            const scope = (m.mask.querySelector('input[name="reScope"]:checked') || {}).value || 'missing';
            const rr = await api('/api/categories/reclassify', { method: 'POST', body: { scope: scope } });
            if (!rr.ok) return toast(rr.error, 'err');
            m.close();
            toast('重新归类完成：扫描 ' + (rr.scanned || 0) + ' 条，归类 ' + (rr.updated || 0) + ' 条' +
              (rr.still_missing ? '，' + rr.still_missing + ' 条仍无法识别类别' : ''), 'ok');
            await refreshMeta(); renderCategories();
          } }
      ]
    });
  };
  $$('[data-edit]').forEach(el => el.onclick = () => {
    const c = r.categories.find(x => x.id === +el.dataset.edit);
    const m = openModal({
      title: '编辑类别', width: 420,
      bodyHtml: '<div class="fld2"><label>类别名称</label><input id="ecName" type="text" value="' + esc(c.name) + '"></div>' +
        '<div class="fld2" style="margin-top:12px"><label>类别代码（自定义，大写字母 / 数字）</label><input id="ecCode" type="text" value="' + esc(c.code || '') + '" placeholder="按本单位编码规则填写，留空表示不使用自动归类"></div>' +
        '<div class="form-tip">修改名称后，已有台账记录中的类别名称会同步更新；类别代码留空表示不按委托编号自动归类。</div>',
      buttons: [
        { text: '取消', onClick: () => m.close() },
        { text: '保存', cls: 'btn-primary', onClick: async () => {
            const rr = await api('/api/categories/' + c.id, { method: 'PUT', body: {
              name: $('#ecName', m.mask).value.trim(),
              code: $('#ecCode', m.mask).value.trim().toUpperCase() } });
            if (!rr.ok) return toast(rr.error, 'err');
            const n = rr.reclassified || 0;
            toast(n ? ('已保存，并按委托编号自动归类 ' + n + ' 条历史记录') : '已保存', 'ok');
            m.close(); await refreshMeta(); renderCategories();
          } }
      ]
    });
  });
  $$('[data-toggle]').forEach(el => el.onclick = async () => {
    const c = r.categories.find(x => x.id === +el.dataset.toggle);
    const rr = await api('/api/categories/' + c.id, { method: 'PUT', body: { enabled: c.enabled ? 0 : 1 } });
    if (!rr.ok) return toast(rr.error, 'err');
    toast('状态已更新', 'ok'); await refreshMeta(); renderCategories();
  });
  $$('[data-del]').forEach(el => el.onclick = async () => {
    const okGo = await confirmBox('删除类别', '确定删除该材料类别吗？该类别下若已有台账记录将无法删除。', '删除', true);
    if (!okGo) return;
    const rr = await api('/api/categories/' + el.dataset.del, { method: 'DELETE' });
    if (!rr.ok) return toast(rr.error, 'err');
    toast('已删除', 'ok'); await refreshMeta(); renderCategories();
  });
}

/* ------------------------- 台账项目管理 ------------------------- */
let fieldTableKey = 'materials';

async function renderFields() {
  const contentEl = $('#content');
  const r = await api('/api/fields', { query: { table_key: fieldTableKey } });
  if (!r.ok) { contentEl.innerHTML = '<div class="empty">' + esc(r.error) + '</div>'; return; }
  state.fields[fieldTableKey] = r.fields;

  let h = '<div class="card"><div class="card-head">' +
    '<h2>台账项目管理</h2>' +
    '<span class="sub">字段名称、类型、必填、默认显示与显示顺序均可自定义</span>' +
    '<span class="spacer"></span>' +
    '<select id="fTable" style="height:32px;border:1px solid #cbd5e1;border-radius:6px;padding:0 8px">' +
      ['materials', 'reports', 'nonconforming'].map(t => '<option value="' + t + '"' +
        (t === fieldTableKey ? ' selected' : '') + '>' + esc(tblName(t)) + '</option>').join('') +
    '</select>' +
    '<button class="btn btn-primary btn-sm" id="fAdd">+ 新增项目</button>' +
    '</div><div class="card-body" style="padding:0"><table class="mini-table"><thead><tr>' +
    '<th style="width:60px">序号</th><th>项目名称</th><th style="width:110px">类型</th>' +
    '<th style="width:80px">必填</th><th style="width:90px">状态</th><th style="width:100px">默认显示</th>' +
    '<th style="width:110px">来源</th><th style="width:300px">操作</th></tr></thead><tbody>';
  const TYPE_NAME = { text: '文本', date: '日期', number: '数字', select: '下拉选择', textarea: '多行文本' };
  r.fields.forEach((f, i) => {
    h += '<tr><td>' + (i + 1) + '</td><td><b>' + esc(f.label) + '</b>' +
      (f.ftype === 'select' && f.options.length ? '<div style="font-size:12px;color:#94a3b8">选项：' + esc(f.options.join('、')) + '</div>' : '') +
      '</td>' +
      '<td>' + (TYPE_NAME[f.ftype] || f.ftype) + '</td>' +
      '<td>' + (f.required ? '<span class="tag warn">必填</span>' : '—') + '</td>' +
      '<td>' + (f.enabled ? '<span class="tag yes">启用</span>' : '<span class="pill">停用</span>') + '</td>' +
      '<td>' + (Number(f.default_show) !== 0 ? '<span class="tag yes">显示</span>' : '<span class="pill">默认隐藏</span>') + '</td>' +
      '<td>' + (f.is_system ? '<span class="pill sys">系统预置</span>' : '<span class="pill">自定义</span>') + '</td>' +
      '<td>' +
        '<span class="link" data-up="' + i + '">上移</span>' +
        '<span class="link" data-down="' + i + '">下移</span>' +
        '<span class="link" data-edit="' + f.id + '">编辑</span>' +
        '<span class="link" data-toggle="' + f.id + '">' + (f.enabled ? '停用' : '启用') + '</span>' +
        '<span class="link" data-defshow="' + f.id + '">' + (Number(f.default_show) !== 0 ? '取消默认显示' : '设为默认显示') + '</span>' +
        (f.is_system ? '' : '<span class="link danger" data-del="' + f.id + '">删除</span>') +
      '</td></tr>';
  });
  h += '</tbody></table></div></div>';
  contentEl.innerHTML = h;

  $('#fTable').onchange = e => { fieldTableKey = e.target.value; renderFields(); };
  $('#fAdd').onclick = () => openFieldForm(null);
  $$('[data-edit]').forEach(el => el.onclick = () => openFieldForm(r.fields.find(x => x.id === +el.dataset.edit)));
  $$('[data-toggle]').forEach(el => el.onclick = async () => {
    const f = r.fields.find(x => x.id === +el.dataset.toggle);
    const rr = await api('/api/fields/' + f.id, { method: 'PUT', body: { enabled: f.enabled ? 0 : 1 } });
    if (!rr.ok) return toast(rr.error, 'err');
    toast('状态已更新', 'ok'); await refreshMeta(); renderFields();
  });
  $$('[data-defshow]').forEach(el => el.onclick = async () => {
    const f = r.fields.find(x => x.id === +el.dataset.defshow);
    const rr = await api('/api/fields/' + f.id, { method: 'PUT', body: { default_show: Number(f.default_show) !== 0 ? 0 : 1 } });
    if (!rr.ok) return toast(rr.error, 'err');
    toast('默认显示设置已更新', 'ok'); await refreshMeta(); renderFields();
  });
  $$('[data-del]').forEach(el => el.onclick = async () => {
    const okGo = await confirmBox('删除项目', '确定删除该自定义项目吗？已有记录中该项目的取值将不再显示。', '删除', true);
    if (!okGo) return;
    const rr = await api('/api/fields/' + el.dataset.del, { method: 'DELETE' });
    if (!rr.ok) return toast(rr.error, 'err');
    toast('已删除', 'ok'); await refreshMeta(); renderFields();
  });

  const move = async (from, to) => {
    if (to < 0 || to >= r.fields.length) return;
    const arr = r.fields.slice();
    const tmp = arr[from]; arr[from] = arr[to]; arr[to] = tmp;
    const rr = await api('/api/fields/reorder', { method: 'POST', body: {
      table_key: fieldTableKey, order: arr.map(x => x.id) } });
    if (!rr.ok) return toast(rr.error, 'err');
    await refreshMeta();
    renderFields();
  };
  $$('[data-up]').forEach(el => el.onclick = () => move(+el.dataset.up, +el.dataset.up - 1));
  $$('[data-down]').forEach(el => el.onclick = () => move(+el.dataset.down, +el.dataset.down + 1));
}

function openFieldForm(f) {
  const isNew = !f;
  const m = openModal({
    title: (isNew ? '新增台账项目' : '编辑台账项目') + ' · ' + tblName(fieldTableKey), width: 520,
    bodyHtml:
      '<div class="fld2"><label>项目名称</label><input id="fdLabel" type="text" value="' + esc(f ? f.label : '') + '" placeholder="如：见证人"></div>' +
      '<div class="fld2" style="margin-top:12px"><label>项目类型</label><select id="fdType"' + (!isNew && f.is_system ? ' disabled' : '') + '>' +
        [['text', '文本'], ['date', '日期'], ['number', '数字'], ['select', '下拉选择'], ['textarea', '多行文本']].map(t =>
          '<option value="' + t[0] + '"' + (f && f.ftype === t[0] ? ' selected' : '') + '>' + t[1] + '</option>').join('') +
      '</select></div>' +
      '<div class="fld2" style="margin-top:12px" id="fdOptBox"><label>下拉选项（每行一个，仅下拉选择类型需要）</label>' +
        '<textarea id="fdOptions" rows="3">' + esc(f && f.options ? f.options.join('\n') : '') + '</textarea></div>' +
      '<div class="form-grid" style="margin-top:12px">' +
        '<div class="fld2"><label>列宽（像素）</label><input id="fdWidth" type="number" value="' + (f ? f.width : 130) + '"></div>' +
      '</div>' +
      '<div style="margin-top:14px;display:flex;gap:18px">' +
        '<label class="switch"><input type="checkbox" id="fdReq"' + (f && f.required ? ' checked' : '') + '> 必填</label>' +
        '<label class="switch"><input type="checkbox" id="fdEnabled"' + (!f || f.enabled ? ' checked' : '') + '> 启用</label>' +
        '<label class="switch"><input type="checkbox" id="fdShow"' + (!f || Number(f.default_show) !== 0 ? ' checked' : '') + '> 默认显示</label>' +
      '</div>' +
      (f && f.is_system ? '<div class="form-tip" style="margin-top:10px">系统预置项目的类型不可更改，可修改名称、列宽与启用状态。</div>' : ''),
    buttons: [
      { text: '取消', onClick: () => m.close() },
      { text: '保存', cls: 'btn-primary', onClick: async () => {
          const options = $('#fdOptions', m.mask).value.split('\n').map(s => s.trim()).filter(Boolean);
          const body = {
            table_key: fieldTableKey,
            label: $('#fdLabel', m.mask).value.trim(),
            ftype: $('#fdType', m.mask).value,
            options: options,
            required: $('#fdReq', m.mask).checked ? 1 : 0,
            enabled: $('#fdEnabled', m.mask).checked ? 1 : 0,
            default_show: $('#fdShow', m.mask).checked ? 1 : 0,
            width: parseInt($('#fdWidth', m.mask).value, 10) || 130
          };
          if (!body.label) return toast('请填写项目名称', 'warn');
          const rr = isNew
            ? await api('/api/fields', { method: 'POST', body: body })
            : await api('/api/fields/' + f.id, { method: 'PUT', body: body });
          if (!rr.ok) return toast(rr.error, 'err');
          toast('已保存', 'ok'); m.close();
          await refreshMeta(); renderFields();
        } }
    ]
  });
}

/* ------------------------- 用户管理 ------------------------- */
async function renderUsers() {
  const contentEl = $('#content');
  const r = await api('/api/users');
  if (!r.ok) { contentEl.innerHTML = '<div class="empty">' + esc(r.error) + '</div>'; return; }
  let h = '<div class="card"><div class="card-head"><h2>用户管理</h2>' +
    '<span class="sub">分配管理员与员工账号</span>' +
    '<span class="spacer"></span><button class="btn btn-primary btn-sm" id="uAdd">+ 新增用户</button></div>' +
    '<div class="card-body" style="padding:0"><table class="mini-table"><thead><tr>' +
    '<th style="width:60px">ID</th><th>用户名</th><th>姓名</th><th style="width:110px">角色</th>' +
    '<th style="width:150px">岗位角色</th>' +
    '<th>联系电话</th><th style="width:90px">状态</th><th>最后登录</th><th style="width:230px">操作</th>' +
    '</tr></thead><tbody>';
  r.users.forEach(u => {
    h += '<tr><td>' + u.id + '</td><td><b>' + esc(u.username) + '</b></td><td>' + (esc(u.real_name) || '—') + '</td>' +
      '<td>' + (u.role === 'admin' ? '<span class="tag warn">管理员</span>'
                : (u.role === 'viewer' ? '<span class="tag no">员工（查询）</span>'
                                       : '<span class="pill">员工</span>')) + '</td>' +
      '<td>' + (esc(u.duty) || '—') + '</td>' +
      '<td>' + (esc(u.phone) || '—') + '</td>' +
      '<td>' + (u.enabled ? '<span class="tag yes">启用</span>' : '<span class="pill">停用</span>') + '</td>' +
      '<td style="font-size:12.5px;color:#64748b">' + (esc(u.last_login) || '从未登录') + '</td>' +
      '<td><span class="link" data-edit="' + u.id + '">编辑</span>' +
        '<span class="link" data-pwd="' + u.id + '">重置密码</span>' +
        '<span class="link danger" data-del="' + u.id + '">删除</span></td></tr>';
  });
  h += '</tbody></table></div></div>';
  contentEl.innerHTML = h;

  const openUser = (u) => {
    const isNew = !u;
    const m = openModal({
      title: isNew ? '新增用户' : ('编辑用户 · ' + u.username), width: 500,
      bodyHtml:
        (isNew ? '<div class="fld2"><label>用户名（登录账号）</label><input id="uuName" type="text" placeholder="字母/数字，2-32 位"></div>' : '') +
        '<div class="fld2" style="margin-top:' + (isNew ? '12px' : '0') + '"><label>姓名</label><input id="uuReal" type="text" value="' + esc(u ? u.real_name : '') + '"></div>' +
        '<div class="fld2" style="margin-top:12px"><label>联系电话</label><input id="uuPhone" type="text" value="' + esc(u ? u.phone : '') + '"></div>' +
        '<div class="fld2" style="margin-top:12px"><label>登录角色</label><select id="uuRole">' +
          '<option value="staff"' + (u && u.role === 'staff' ? ' selected' : '') + '>员工（录入与查询）</option>' +
          '<option value="viewer"' + (u && u.role === 'viewer' ? ' selected' : '') + '>员工（查询，只能查看与导出）</option>' +
          '<option value="admin"' + (u && u.role === 'admin' ? ' selected' : '') + '>管理员（全部权限）</option>' +
        '</select>' +
        '<div class="filter-hint">「员工（查询）」为只读账号：可查看、筛选、导出台账，不能新增、修改、删除，也不能执行同步。</div></div>' +
        '<div class="fld2" style="margin-top:12px"><label>岗位角色（用于材料台账人员项目下拉）</label><select id="uuDuty">' +
          '<option value="">未指定</option>' +
          (state.duties || []).map(d => '<option value="' + esc(d) + '"' +
            (u && u.duty === d ? ' selected' : '') + '>' + esc(d) + '</option>').join('') +
        '</select></div>' +
        '<div class="fld2" style="margin-top:12px"><label>' + (isNew ? '初始密码' : '新密码（留空不修改）') + '</label>' +
          '<input id="uuPwd" type="text" placeholder="' + (isNew ? '默认 123456' : '留空则不修改') + '"></div>' +
        '<label class="switch" style="margin-top:14px"><input type="checkbox" id="uuEnabled"' + (!u || u.enabled ? ' checked' : '') + '> 启用该账号</label>',
      buttons: [
        { text: '取消', onClick: () => m.close() },
        { text: '保存', cls: 'btn-primary', onClick: async () => {
            const body = {
              real_name: $('#uuReal', m.mask).value.trim(),
              phone: $('#uuPhone', m.mask).value.trim(),
              role: $('#uuRole', m.mask).value,
              duty: $('#uuDuty', m.mask).value,
              enabled: $('#uuEnabled', m.mask).checked ? 1 : 0,
              password: $('#uuPwd', m.mask).value.trim()
            };
            let rr;
            if (isNew) {
              body.username = $('#uuName', m.mask).value.trim();
              rr = await api('/api/users', { method: 'POST', body: body });
            } else {
              rr = await api('/api/users/' + u.id, { method: 'PUT', body: body });
            }
            if (!rr.ok) return toast(rr.error, 'err');
            toast('已保存', 'ok'); m.close(); renderUsers();
          } }
      ]
    });
  };

  $('#uAdd').onclick = () => openUser(null);
  $$('[data-edit]').forEach(el => el.onclick = () => openUser(r.users.find(x => x.id === +el.dataset.edit)));
  $$('[data-pwd]').forEach(el => el.onclick = async () => {
    const u = r.users.find(x => x.id === +el.dataset.pwd);
    const m = openModal({
      title: '重置密码 · ' + u.username, width: 430,
      bodyHtml: '<div class="fld2"><label>新密码（不少于 6 位）</label><input id="rpPwd" type="text" value="123456"></div>',
      buttons: [
        { text: '取消', onClick: () => m.close() },
        { text: '确定重置', cls: 'btn-primary', onClick: async () => {
            const rr = await api('/api/users/' + u.id, { method: 'PUT', body: { password: $('#rpPwd', m.mask).value.trim() } });
            if (!rr.ok) return toast(rr.error, 'err');
            toast('密码已重置', 'ok'); m.close();
          } }
      ]
    });
  });
  $$('[data-del]').forEach(el => el.onclick = async () => {
    const okGo = await confirmBox('删除用户', '确定删除该用户吗？删除后该账号将无法登录。', '删除', true);
    if (!okGo) return;
    const rr = await api('/api/users/' + el.dataset.del, { method: 'DELETE' });
    if (!rr.ok) return toast(rr.error, 'err');
    toast('已删除', 'ok'); renderUsers();
  });
}

/* ------------------------- 系统设置 ------------------------- */
async function renderSettings() {
  const contentEl = $('#content');
  const s = state.settings;
  if (!isAdmin()) {
    contentEl.innerHTML =
      '<div class="card"><div class="card-head"><h2>账号设置</h2><span class="sub">' +
        esc(state.user.real_name || state.user.username) + '</span></div>' +
        '<div class="card-body">' +
          '<div class="form-grid">' +
            '<div class="fld2"><label>用户名</label><input type="text" value="' + esc(state.user.username) + '" disabled></div>' +
            '<div class="fld2"><label>修改密码</label><button class="btn btn-outline" id="chPwd">修改我的密码</button></div>' +
          '</div>' +
        '</div></div>';
    $('#chPwd').onclick = openChangePwd;
    return;
  }
  const licRes = await api('/api/license');
  if (licRes && licRes.ok) state.license = licRes.license;
  const lic = state.license || {};
  const wd = state.webdav || {};
  contentEl.innerHTML =
    '<div class="card"><div class="card-head"><h2>系统设置</h2>' +
      '<span class="sub">机构信息与系统运行参数</span></div>' +
      '<div class="card-body">' +
        '<div class="form-grid">' +
          '<div class="fld2 span2"><label>机构名称（浏览器标签显示为「机构名称 + 系统名称」）</label>' +
            '<input id="stOrg" type="text" value="' + esc(s.org_name || '') + '"' + (lic.locked ? ' disabled' : '') + '>' +
            (lic.locked ? '<div class="filter-hint">已完成系统注册，机构名称与注册码绑定，注册后不可修改。</div>' : '') + '</div>' +
          '<div class="fld2"><label>系统名称</label><input id="stName" type="text" value="' + esc(s.system_name || '') + '"></div>' +
          '<div class="fld2 span2"><label>公司 LOGO / 图标（建议正方形，PNG / JPG / SVG，512KB 以内）</label>' +
            '<div class="logo-box">' +
              '<div class="logo-preview" id="logoPreview"></div>' +
              '<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">' +
                '<button class="btn btn-outline btn-sm" id="stLogoPick">选择图片</button>' +
                '<button class="btn btn-outline btn-sm" id="stLogoDel">移除</button>' +
                '<span class="filter-hint">设置后显示在登录页、左侧栏与浏览器标签图标上</span>' +
              '</div>' +
            '</div>' +
          '</div>' +
          '<div class="fld2"><label>列表默认每页条数（操作日志等台账以外的列表）</label><select id="stPageSize">' +
            [20, 50, 100, 200].map(n => '<option value="' + n + '"' + (String(s.page_size) === String(n) ? ' selected' : '') + '>' + n + ' 条</option>').join('') +
          '</select></div>' +
          '<div class="fld2"><label>台账默认每页条数（材料 / 报告 / 不合格台账）</label><select id="stLedgerSize">' +
            [20, 50, 100, 200].map(n => '<option value="' + n + '"' + (String(s.ledger_page_size) === String(n) ? ' selected' : '') + '>' + n + ' 条</option>').join('') +
          '</select></div>' +
          '<div class="fld2 span2"><label>页脚 / 使用提示</label><textarea id="stFooter">' + esc(s.footer_text || '') + '</textarea></div>' +
        '</div>' +
        '<div style="margin-top:16px;display:flex;flex-direction:column;gap:12px">' +
          '<label class="switch"><input type="checkbox" id="stPcBatch"' + (s.passcode_for_batch_update !== '0' ? ' checked' : '') + '> 批量修改台账时也需要口令确认</label>' +
          '<label class="switch"><input type="checkbox" id="stStaffDel"' + (s.allow_staff_delete === '1' ? ' checked' : '') + '> 允许员工删除本人录入的台账记录（仍需口令）</label>' +
        '</div>' +
        '<div style="margin-top:20px;display:flex;gap:10px;flex-wrap:wrap">' +
          '<button class="btn btn-primary" id="stSave">保存设置</button>' +
          '<button class="btn btn-outline" id="chPwd">修改我的密码</button>' +
          '<button class="btn btn-outline" id="stBackup">备份数据库</button>' +
          '<button class="btn btn-danger" id="stClear">清空数据库</button>' +
        '</div>' +
        '<div style="margin-top:14px">' +
          '<label class="switch"><input type="checkbox" id="stBackupRemind"' + (s.backup_remind !== '0' ? ' checked' : '') + '> 管理员登录后提醒备份数据库（一天一次）</label>' +
        '</div>' +
      '</div></div>' +
    '<div class="card"><div class="card-head"><h2>关于口令</h2></div><div class="card-body">' +
      '<div class="hint-box">台账记录的执行删除、批量删除（以及开启开关后的批量修改）需要输入口令确认。' +
      '口令为<b>操作当天的日期</b>，格式为 <b>YYYYMMDD</b>：例如今天是 ' + todayStr() + '，口令即为 <b>' +
      todayStr().replace(/-/g, '') + '</b>。口令每天自动变化，无需另行设置。</div>' +
    '</div></div>' +
    '<div class="card"><div class="card-head"><h2>系统注册</h2>' +
      '<span class="sub">授权状态、免费试用与注册码</span></div>' +
      '<div class="card-body" id="licBody"></div></div>' +
    '<div class="card"><div class="card-head"><h2>WebDAV 自动备份</h2>' +
      '<span class="sub">定时把数据库备份上传到网盘 / NAS（坚果云、群晖、威联通、Nextcloud 等）</span></div>' +
      '<div class="card-body">' +
        '<div class="form-grid">' +
          '<div class="fld2 span2"><label>WebDAV 地址（建议以 / 结尾，如 https://dav.jianguoyun.com/dav/）</label>' +
            '<input id="wdUrl" type="text" value="' + esc(wd.url || '') + '" placeholder="https://dav.jianguoyun.com/dav/"></div>' +
          '<div class="fld2"><label>用户名（多数网盘填登录账号 / 邮箱）</label>' +
            '<input id="wdUser" type="text" value="' + esc(wd.user || '') + '"></div>' +
          '<div class="fld2"><label>密码 / 应用密码</label>' +
            '<input id="wdPass" type="password" autocomplete="off" placeholder="' + (wd.has_pass ? '已设置，留空表示不修改' : '未设置') + '"></div>' +
          '<div class="fld2"><label>远程目录（可留空 = 用根目录，如 ledger-backup）</label>' +
            '<input id="wdDir" type="text" value="' + esc(wd.dir || '') + '"></div>' +
          '<div class="fld2"><label>自动备份间隔（小时）</label>' +
            '<input id="wdInterval" type="number" min="1" max="720" value="' + esc(wd.interval_hours || '24') + '"></div>' +
          '<div class="fld2"><label>远程保留份数（超出自动删除最旧的）</label>' +
            '<input id="wdKeep" type="number" min="1" max="100" value="' + esc(wd.keep || '10') + '"></div>' +
        '</div>' +
        '<div style="margin-top:16px;display:flex;flex-direction:column;gap:12px">' +
          '<label class="switch"><input type="checkbox" id="wdEnabled"' + (wd.enabled ? ' checked' : '') + '> 开启定时自动备份</label>' +
          '<label class="switch"><input type="checkbox" id="wdInsecure"' + (wd.insecure ? ' checked' : '') + '> 忽略 SSL 证书校验（自签名证书的自建 NAS 需要）</label>' +
        '</div>' +
        '<div class="hint-box" style="margin-top:14px">上次 WebDAV 备份：' + (wd.last_result ? esc(wd.last_result) : '尚无记录') + '</div>' +
        '<div style="margin-top:16px;display:flex;gap:10px;flex-wrap:wrap">' +
          '<button class="btn btn-primary" id="wdSave">保存 WebDAV 设置</button>' +
          '<button class="btn btn-outline" id="wdTest">测试连接</button>' +
          '<button class="btn btn-outline" id="wdNow">立即备份到 WebDAV</button>' +
          '<button class="btn btn-outline" id="wdClearPass">清除已存密码</button>' +
        '</div>' +
        '<div class="filter-hint" style="margin-top:10px">自动备份由系统后台按间隔执行，需保持本窗口（黑色启动窗口）开着；建议先点「测试连接」确认能连通。</div>' +
      '</div></div>';

  renderLicenseCard();
  $('#stSave').onclick = async () => {
    const r = await api('/api/settings', { method: 'POST', body: { settings: {
      org_name: $('#stOrg').value,
      system_name: $('#stName').value,
      page_size: $('#stPageSize').value,
      ledger_page_size: $('#stLedgerSize').value,
      footer_text: $('#stFooter').value,
      passcode_for_batch_update: $('#stPcBatch').checked ? '1' : '0',
      allow_staff_delete: $('#stStaffDel').checked ? '1' : '0',
      backup_remind: $('#stBackupRemind').checked ? '1' : '0'
    } } });
    if (!r.ok) return toast(r.error, 'err');
    toast('设置已保存', 'ok');
    await refreshMeta();
    applyLedgerSizeDefault();
  };
  $('#chPwd').onclick = openChangePwd;
  renderLogoPreview(s.logo);
  $('#stLogoPick').onclick = () => {
    const inp = document.createElement('input');
    inp.type = 'file';
    inp.accept = 'image/*';
    inp.onchange = () => {
      const file = inp.files && inp.files[0];
      if (!file) return;
      if (file.size > 512 * 1024) { toast('图片过大，请选择 512KB 以内的图片', 'warn'); return; }
      readFileDataUrl(file).then(async dataUrl => {
        const rr = await api('/api/settings', { method: 'POST', body: { settings: { logo: dataUrl } } });
        if (!rr.ok) return toast(rr.error, 'err');
        await refreshMeta();
        renderLogoPreview(dataUrl);
        toast('图标已更新', 'ok');
      }).catch(() => toast('图片读取失败', 'err'));
    };
    inp.click();
  };
  $('#stLogoDel').onclick = async () => {
    const rr = await api('/api/settings', { method: 'POST', body: { settings: { logo: '' } } });
    if (!rr.ok) return toast(rr.error, 'err');
    await refreshMeta();
    renderLogoPreview('');
    toast('图标已移除', 'ok');
  };
  $('#stBackup').onclick = doQuickBackup;
  $('#stClear').onclick = openClearDialog;

  // ---- WebDAV 自动备份 ----
  const saveWebdav = async () => {
    const st = {
      webdav_enabled: $('#wdEnabled').checked ? '1' : '0',
      webdav_url: $('#wdUrl').value.trim(),
      webdav_user: $('#wdUser').value.trim(),
      webdav_dir: $('#wdDir').value.trim(),
      webdav_interval_hours: $('#wdInterval').value || '24',
      webdav_keep: $('#wdKeep').value || '10',
      webdav_insecure: $('#wdInsecure').checked ? '1' : '0'
    };
    const pass = $('#wdPass').value;
    if (pass) st.webdav_pass = pass;          // 留空 = 保持已存密码
    const r = await api('/api/settings', { method: 'POST', body: { settings: st } });
    if (!r.ok) { toast(r.error, 'err'); return false; }
    await refreshMeta();
    return true;
  };
  $('#wdSave').onclick = async () => {
    if (!(await saveWebdav())) return;
    toast('WebDAV 设置已保存', 'ok');
    renderSettings();
  };
  $('#wdTest').onclick = async () => {
    const r = await api('/api/webdav/test', { method: 'POST', body: {
      url: $('#wdUrl').value.trim(),
      user: $('#wdUser').value.trim(),
      pass: $('#wdPass').value,
      dir: $('#wdDir').value.trim(),
      insecure: $('#wdInsecure').checked ? '1' : '0'
    } });
    toast(r.ok ? (r.message || '连接成功') : r.error, r.ok ? 'ok' : 'err');
  };
  $('#wdNow').onclick = async () => {
    if (!(await saveWebdav())) return;
    const r = await api('/api/webdav/backup', { method: 'POST', body: {} });
    if (!r.ok) return toast(r.error, 'err');
    toast(r.message || '已上传到 WebDAV', 'ok');
    renderSettings();
  };
  $('#wdClearPass').onclick = async () => {
    const okGo = await confirmBox('清除 WebDAV 密码', '确定要清除已保存的 WebDAV 密码吗？', '清除', true);
    if (!okGo) return;
    const r = await api('/api/settings', { method: 'POST', body: { settings: { webdav_pass: '__CLEAR__' } } });
    if (!r.ok) return toast(r.error, 'err');
    toast('已清除 WebDAV 密码', 'ok');
    await refreshMeta();
    renderSettings();
  };
}

/* ------------------------- 清空数据 / 备份提醒 ------------------------- */
const CLEAR_TYPES = [
  { v: 'materials_year', t: '某年度材料台账', needYear: true,
    note: '仅删除所选年度的材料台账记录；报告收费发放台账会随之自动更新。' },
  { v: 'nonconforming_year', t: '某年度不合格台账', needYear: true,
    note: '仅删除所选年度的不合格台账记录。' },
  { v: 'all_ledgers', t: '清空全部台账',
    note: '删除材料台账、报告收费发放台账、不合格台账的全部记录（含所有年度）。' },
  { v: 'categories', t: '清空台账类别',
    note: '删除全部材料台账类别（含类别代码）；台账记录本身保留。' },
  { v: 'settings', t: '清空系统设置',
    note: '把系统设置恢复为初始默认值（含机构名称、LOGO、口令与备份参数）；台账数据保留。' },
  { v: 'all_data', t: '清空全部数据（恢复出厂）',
    note: '删除全部台账、类别、项目设置、年份、账号与操作日志，并恢复出厂状态；完成后需重新登录（管理员 admin / admin123）。' }
];

function openClearDialog() {
  const m = openModal({
    title: '清空数据（危险操作 · 共需 3 次确认）', width: 540,
    bodyHtml:
      '<div class="hint-box">清空会永久删除数据，<b>无法恢复</b>。建议先点「备份数据库」另存一份。<br>' +
      '本操作需要确认 3 次：选择内容 → 二次确认 → 输入口令。</div>' +
      '<div class="fld2" style="margin-top:14px"><label>① 选择要清空的内容</label>' +
        '<select id="clrScope">' + CLEAR_TYPES.map(x => '<option value="' + x.v + '">' + x.t + '</option>').join('') + '</select></div>' +
      '<div class="fld2 hidden" id="clrYearWrap" style="margin-top:12px"><label>选择要清空的年度</label>' +
        '<select id="clrYear">' + state.years.map(y => '<option value="' + y.year + '">' + y.year + ' 年</option>').join('') + '</select></div>' +
      '<div class="hint-box" id="clrNote" style="margin-top:14px"></div>',
    buttons: [
      { text: '取消', onClick: () => m.close() },
      { text: '继续（第 1 步完成）', cls: 'btn-danger', onClick: () => {
          const scope = $('#clrScope', m.mask).value;
          const item = CLEAR_TYPES.filter(x => x.v === scope)[0] || {};
          const year = item.needYear ? $('#clrYear', m.mask).value : '';
          m.close();
          clearConfirm(scope, item, year);
        } }
    ]
  });
  const sync = () => {
    const scope = $('#clrScope', m.mask).value;
    const item = CLEAR_TYPES.filter(x => x.v === scope)[0] || {};
    $('#clrYearWrap', m.mask).classList.toggle('hidden', !item.needYear);
    $('#clrNote', m.mask).innerHTML = item.note || '';
  };
  $('#clrScope', m.mask).onchange = sync;
  sync();
}

async function clearConfirm(scope, item, year) {
  const label = item.t || scope;
  const ok2 = await confirmBox('第 2 次确认：' + label,
    '即将执行「' + label + '」。<br>删除的数据<b>无法恢复</b>，请确认已做好备份。',
    '我已确认，继续', true);
  if (!ok2) return toast('已取消，未执行任何操作', 'warn');
  const pc = await askPasscode('第 3 次确认 · 输入口令',
    '请输入<b>当天日期</b>作为口令（格式 YYYYMMDD，例如 ' + todayStr().replace(/-/g, '') + '）。');
  if (pc === null || pc === '') return toast('已取消，未执行任何操作', 'warn');
  const r = await api('/api/clear', { method: 'POST',
    body: { scope: scope, year: year, passcode: pc } });
  if (!r.ok) return toast(r.error, 'err');
  toast('已执行：' + (r.label || label), 'ok');
  if (scope === 'all_data') {
    toast('全部数据已恢复出厂设置，请重新登录', 'warn');
    setTimeout(() => { Store.token = ''; localStorage.removeItem('ledger_token'); showLogin(); }, 1600);
    return;
  }
  await refreshMeta();
  go(state.page);
}

async function doQuickBackup() {
  const r = await api('/api/backup');
  if (!r.ok) return toast(r.error, 'err');
  downloadBase64(r.filename, r.content, r.content_type);
  toast('数据库备份已下载', 'ok');
}

async function checkBackupRemind() {
  const br = state.backupRemind || {};
  if (!br.due) return;
  try { await api('/api/backup/remind-ack', { method: 'POST', body: {} }); } catch (e) { /* 忽略 */ }
  state.backupRemind.due = false;
  const m = openModal({
    title: '备份提醒', width: 470,
    bodyHtml:
      '<div class="hint-box">检测到今天的数据库还没有备份。<br>台账数据只保存在本机 <b>data/ledger.db</b> 一个文件里，' +
      '建议每天点一次「备份数据库」下载留档；也可以在「系统设置 → WebDAV 自动备份」里开启自动备份。</div>',
    buttons: [
      { text: '知道了', onClick: () => m.close() },
      { text: '立即备份数据库', cls: 'btn-primary', onClick: () => { doQuickBackup().then(() => m.close()); } }
    ]
  });
}

function openChangePwd() {
  const m = openModal({
    title: '修改密码', width: 430,
    bodyHtml:
      '<div class="fld2"><label>原密码</label><input id="cpOld" type="password"></div>' +
      '<div class="fld2" style="margin-top:12px"><label>新密码（不少于 6 位）</label><input id="cpNew" type="password"></div>' +
      '<div class="fld2" style="margin-top:12px"><label>确认新密码</label><input id="cpNew2" type="password"></div>',
    buttons: [
      { text: '取消', onClick: () => m.close() },
      { text: '确定修改', cls: 'btn-primary', onClick: async () => {
          const n1 = $('#cpNew', m.mask).value, n2 = $('#cpNew2', m.mask).value;
          if (n1 !== n2) return toast('两次输入的新密码不一致', 'warn');
          const r = await api('/api/change-password', { method: 'POST', body: {
            old_password: $('#cpOld', m.mask).value, new_password: n1 } });
          if (!r.ok) return toast(r.error, 'err');
          toast('密码已修改', 'ok'); m.close();
        } }
    ]
  });
}

/* ------------------------- 操作日志 ------------------------- */
let LOG_PAGE = 1;
let LOG_ROWS = [];

async function renderLogs() {
  const contentEl = $('#content');
  const r = await api('/api/logs', { query: { limit: 300 } });
  if (!r.ok) { contentEl.innerHTML = '<div class="empty">' + esc(r.error) + '</div>'; return; }
  LOG_ROWS = r.logs || [];
  LOG_PAGE = 1;
  drawLogs();
}

function drawLogs() {
  const contentEl = $('#content');
  if (!contentEl) return;                  // 页面已切换
  const size = listPageSize();
  const total = LOG_ROWS.length;
  const pages = Math.max(1, Math.ceil(total / size));
  if (LOG_PAGE > pages) LOG_PAGE = pages;
  const base = (LOG_PAGE - 1) * size;
  const rows = LOG_ROWS.slice(base, base + size);
  let h = '<div class="card"><div class="card-head"><h2>操作日志</h2>' +
    '<span class="sub">按时间倒序，最多保留最近 300 条</span></div><div class="card-body" style="padding:0">' +
    '<table class="mini-table"><thead><tr><th style="width:70px">ID</th><th style="width:140px">操作人</th>' +
    '<th style="width:200px">操作类型</th><th>详情</th><th style="width:180px">时间</th></tr></thead><tbody>';
  if (!rows.length) {
    h += '<tr><td colspan="5"><div class="empty">暂无日志</div></td></tr>';
  } else {
    rows.forEach(l => {
      h += '<tr><td>' + l.id + '</td><td>' + esc(l.username) + '</td><td>' + esc(l.action) + '</td>' +
        '<td style="color:#64748b">' + (esc(l.detail) || '—') + '</td><td style="font-size:12.5px">' + esc(l.created_at) + '</td></tr>';
    });
  }
  h += '</tbody></table></div>' +
    '<div class="pager">共 <b>' + total + '</b> 条<span class="spacer"></span>' +
    '<span>每页 <b>' + size + '</b> 条（在「系统设置 → 列表默认每页条数」中修改）</span>' +
    '<button class="btn btn-outline btn-sm" id="lgPrev"' + (LOG_PAGE <= 1 ? ' disabled' : '') + '>上一页</button>' +
    '<span>第 <b>' + LOG_PAGE + '</b> / ' + pages + ' 页</span>' +
    '<button class="btn btn-outline btn-sm" id="lgNext"' + (LOG_PAGE >= pages ? ' disabled' : '') + '>下一页</button>' +
    '<span class="pg-jump">跳至<input id="lgJump" type="number" min="1" max="' + pages + '" value="' + LOG_PAGE + '">页' +
    '<button class="btn btn-outline btn-sm" id="lgGo">跳转</button></span>' +
    '</div></div>';
  contentEl.innerHTML = h;
  const prev = $('#lgPrev');
  if (prev) prev.onclick = () => { if (LOG_PAGE > 1) { LOG_PAGE--; drawLogs(); } };
  const next = $('#lgNext');
  if (next) next.onclick = () => { if (LOG_PAGE < pages) { LOG_PAGE++; drawLogs(); } };
  const go = () => {
    const v = parseInt(($('#lgJump') || {}).value, 10);
    if (!v || v < 1) { toast('请输入要跳转的页码', 'warn'); return; }
    const p = Math.min(v, pages);
    if (p === LOG_PAGE) { toast('当前已是第 ' + p + ' 页', 'ok'); return; }
    LOG_PAGE = p;
    drawLogs();
  };
  const goBtn = $('#lgGo');
  if (goBtn) goBtn.onclick = go;
  const jumpInp = $('#lgJump');
  if (jumpInp) jumpInp.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); go(); } };
}

/* ------------------------- 启动 ------------------------- */
function bindGlobal() {
  $('#loginForm').addEventListener('submit', doLogin);
  $('#btnLogout').onclick = async () => {
    const okGo = await confirmBox('退出登录', '确定要退出当前账号吗？', '退出', false);
    if (okGo) doLogout();
  };
  $('#btnMenu').onclick = () => $('#sidebar').classList.toggle('open');
  const bc = $('#btnCollapse');
  if (bc) bc.onclick = () => {
    const layout = $('#mainView');
    const next = !layout.classList.contains('collapsed');
    layout.classList.toggle('collapsed', next);
    try { localStorage.setItem('ledger_sidebar_collapsed', next ? '1' : '0'); } catch (e) { /* 忽略 */ }
    applySidebarPref();
  };
}

async function boot() {
  bindGlobal();
  await loadBrand();
  applySidebarPref();
  if (Store.token) {
    try {
      const r = await api('/api/init');
      if (r.ok) { enterApp(r); return; }
    } catch (e) { /* 未登录或服务未启动 */ }
  }
  showLogin();
}

document.addEventListener('DOMContentLoaded', boot);
})();
