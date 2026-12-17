/* hwbox 图形界面
   全部数据来自本地 /api/*，与终端版共用同一份采集层 */

const S = {
  page: "overview",
  meta: null,
  disk: null,
  jobs: {},
  timer: null,
};

/* ============================================================
   基础工具
   ============================================================ */
const $ = (s, r) => (r || document).querySelector(s);
const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));

/* ---------- 剪贴板 ----------
   http://192.168.x.x:27182 不是「安全上下文」，navigator.clipboard 直接是
   undefined；GTK 的 WebKit 里也常常没有。所以必须留一条 textarea +
   execCommand 的旧路，否则点「复制」就是彻底没反应。 */
async function copyToClipboard(text) {
  if (!text) return false;
  if (navigator.clipboard && navigator.clipboard.writeText) {
    try {
      // 有些环境里 writeText 会一直挂着等权限，等不到就永远没反馈 —— 400ms 后走兜底
      const r = await Promise.race([
        navigator.clipboard.writeText(text).then(() => "ok"),
        new Promise(done => setTimeout(() => done("slow"), 400)),
      ]);
      if (r === "ok") return true;
    } catch (e) { /* 落到下面的兜底 */ }
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.cssText = "position:fixed;left:-9999px;top:0;opacity:0";
    document.body.appendChild(ta);
    ta.select();
    ta.setSelectionRange(0, ta.value.length);
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    return ok;
  } catch (e) {
    return false;
  }
}

/* ---------- 轻提示：任何动作都要有看得见的反馈 ---------- */
function toast(msg, kind, ms) {
  let box = $("#toastBox");
  if (!box) {
    box = document.createElement("div");
    box.id = "toastBox";
    document.body.appendChild(box);
  }
  const el = document.createElement("div");
  el.className = "toast" + (kind ? " " + kind : "");
  el.textContent = msg;
  box.appendChild(el);
  const life = ms || 2400;
  setTimeout(() => el.classList.add("out"), life);
  setTimeout(() => el.remove(), life + 500);
}

/* ---------- 页内确认框 ----------
   WebKit 里 window.confirm 没有宿主处理时可能一直挂着，整个页面就没反应了，
   所以自己画一个，顺带比系统弹窗好看。 */
function ask(title, text, okText) {
  return new Promise(resolve => {
    const mask = document.createElement("div");
    mask.className = "modal-mask";
    mask.innerHTML = `<div class="modal">
      <h3>${esc(title)}</h3>
      <p>${esc(text)}</p>
      <div class="modal-act">
        <button class="btn ghost" data-no>取消</button>
        <button class="btn primary" data-yes>${esc(okText || "继续")}</button>
      </div></div>`;
    document.body.appendChild(mask);
    const done = v => { mask.remove(); resolve(v); };
    mask.querySelector("[data-yes]").onclick = () => done(true);
    mask.querySelector("[data-no]").onclick = () => done(false);
    mask.onclick = ev => { if (ev.target === mask) done(false); };
    document.addEventListener("keydown", function onKey(ev) {
      if (ev.key === "Escape") { document.removeEventListener("keydown", onKey); done(false); }
    });
  });
}


/* ---------- 授权框：读内存条 / SMART 要 root，输一次密码就行 ---------- */
function askPassword(title, text, opt) {
  opt = opt || {};
  return new Promise(resolve => {
    const mask = document.createElement("div");
    mask.className = "modal-mask";
    mask.innerHTML = `<div class="modal">
      <h3>${esc(title)}</h3>
      <p>${esc(text)}</p>
      <input class="modal-input" type="password" spellcheck="false"
             autocomplete="current-password" placeholder="sudo 密码">
      <div class="modal-hint">${esc(opt.hint ||
        "密码只用于这一次提权，不保存、不写日志。")}</div>
      <div class="modal-act">
        <button class="btn ghost" data-no>取消</button>
        ${opt.pkexec ? `<button class="btn ghost" data-pk>系统授权框</button>` : ""}
        <button class="btn primary" data-yes>授权</button>
      </div></div>`;
    document.body.appendChild(mask);
    const inp = $("input", mask);
    setTimeout(() => { try { inp.focus(); } catch (e) {} }, 30);
    const done = v => { mask.remove(); resolve(v); };
    const submit = () => {
      if (!inp.value) { inp.focus(); return; }
      done({ password: inp.value });
    };
    mask.querySelector("[data-yes]").onclick = submit;
    mask.querySelector("[data-no]").onclick = () => done(null);
    const pk = mask.querySelector("[data-pk]");
    if (pk) pk.onclick = () => done({ pkexec: true });
    inp.onkeydown = ev => {
      if (ev.key === "Enter") { ev.preventDefault(); submit(); }
      if (ev.key === "Escape") { ev.preventDefault(); done(null); }
    };
    mask.onclick = ev => { if (ev.target === mask) done(null); };
  });
}

function isRemoteAccess() {
  return !!(S.meta && S.meta.serve && S.meta.serve.remote);
}

/* ---------- 一次性授权：拿到内存条 / SMART 后写缓存 ----------
   普通用户本来读不到 dmidecode 和 smartctl 的数据。这里让用户输一次密码，
   后台读一次存进 ~/.cache/hwbox/，之后再怎么启动 hwbox 都直接有数据。 */
async function authorizePriv(target, opts) {
  opts = opts || {};
  let meta = S.meta;
  if (!meta || !meta.priv) {
    try { meta = await api("/api/meta"); S.meta = meta; } catch (e) { /* 下面按没有处理 */ }
  }
  const pv = (meta && meta.priv) || {};
  if (!pv.can_authorize) {
    toast("这台机器上没有 sudo / pkexec，无法授权；改用 sudo hwbox 启动即可", "bad", 5200);
    return false;
  }
  const what = target === "memory" ? "内存条明细"
    : target === "disks" ? "硬盘 SMART 健康" : "内存条和硬盘健康";
  let r;
  if (isRemoteAccess()) {
    // 局域网远程页面不发 sudo 密码（HTTP 明文），服务端也会拒绝；只允许系统授权框
    if (!pv.pkexec) {
      toast("局域网远程访问禁用密码授权：请在主机终端运行 hwbox --authorize，"
            + "或以 root 启动 hwbox", "bad", 6500);
      return false;
    }
    r = { pkexec: true };
  } else {
    let why = `读取${what}需要 root 权限。输入一次 sudo 密码即可，读到后会缓存，`
      + "以后普通用户启动也能直接看到。";
    r = await askPassword("授权读取" + what, why, { pkexec: !!pv.pkexec });
    if (!r) return false;
  }

  const body = { target };
  if (r.pkexec) body.pkexec = true; else body.password = r.password;

  toast("正在授权读取…", "", 4000);
  try {
    const resp = await fetch("/api/priv/auth", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const j = await resp.json();
    if (j.error) { toast("授权失败：" + j.error, "bad", 5000); return false; }
    const okMem = (j.memory || {}).ok, okDisk = (j.disks || {}).ok;
    if (okMem || okDisk) {
      toast("授权成功，已缓存到本机", "");
      if (typeof opts.after === "function") opts.after(j);
      return true;
    }
    const err = (j.memory || {}).error || (j.disks || {}).error || "没读到数据";
    toast("授权失败：" + err, "bad", 6000);
    return false;
  } catch (e) {
    toast("授权失败：" + e.message, "bad", 6000);
    return false;
  }
}

/* 缓存里读到的时间，用「几分钟前」表示，避免用户以为是实时值 */
function fmtAgo(ts) {
  if (!ts) return "未知时间";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 90) return "刚刚";
  if (s < 3600) return Math.round(s / 60) + " 分钟前";
  if (s < 86400) return Math.round(s / 3600) + " 小时前";
  return Math.round(s / 86400) + " 天前";
}


/* ---------- sudo 密码：本次页面内记住，只用于装包 / 跑要 root 的工具 ---------- */
let sudoPw = "";

async function ensureSudo(why) {
  if (sudoPw) return sudoPw;
  let meta = S.meta;
  if (!meta || !meta.priv) {
    try { meta = await api("/api/meta"); S.meta = meta; } catch (e) { /* 忽略 */ }
  }
  const pv = (meta && meta.priv) || {};
  if (pv.root || pv.sudo_n) return "";          // 本来就是 root 或已配 NOPASSWD
  if (isRemoteAccess()) {
    if (pv.pkexec) return "";                   // 远程只走系统授权框，不发 sudo 密码
    toast("局域网远程访问禁用密码授权：请在主机终端运行 hwbox --authorize，"
          + "或以 root 启动 hwbox", "bad", 6500);
    return null;
  }
  let hint = "密码只在这台机器本地使用，不保存、不写日志；刷新页面即失效。";
  const r = await askPassword("需要 sudo 权限",
    why || "装包和部分工具要 root 权限。输入一次 sudo 密码即可，本次页面内有效。",
    { pkexec: !!pv.pkexec, hint });
  if (!r) return null;
  if (r.pkexec) return "";                      // 走系统授权框
  sudoPw = r.password;
  return sudoPw;
}

/* 带密码重试的 POST：服务端说 need_password 就弹框，再发一次 */
async function postJob(path, body) {
  const send = b => api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(b),
  });
  let r = await send(body || {});
  if (r && r.need_password) {
    const pw = await ensureSudo(r.why);
    if (pw === null) throw new Error("已取消：这一步需要 sudo 密码");
    const b2 = Object.assign({}, body || {});
    if (pw) b2.password = pw; else b2.pkexec = true;
    r = await send(b2);
  }
  return r;
}

/* ---------- 任务执行窗口里的实时指标（压测时 1 秒刷新） ---------- */
let liveTimer = null, liveHist = [];

function liveStart() {
  if (liveTimer) return;
  liveHist = [];
  liveTick();
  liveTimer = setInterval(liveTick, 1000);
}

function liveStop() {
  if (liveTimer) { clearInterval(liveTimer); liveTimer = null; }
}

async function liveTick() {
  const box = $("#jcLive");
  if (!box) { liveStop(); return; }
  if (document.hidden) return;
  let d;
  try { d = await api("/api/live"); } catch (e) { return; }
  if (!d || !d.ok) return;
  liveHist.push(d.cpu == null ? 0 : d.cpu);
  if (liveHist.length > 70) liveHist.shift();

  // 标签全部压到 2~4 个字：一条横排能放下，换行的话折线会被挤到第二行
  const chip = (k, v, tip) =>
    `<span class="lc"${tip ? ` title="${esc(tip)}"` : ""}>${k}<b>${v}</b></span>`;
  let h = chip("CPU", d.cpu == null ? "…" : d.cpu + "%");
  if (d.freq_mhz) h += chip("频率", (d.freq_mhz / 1000).toFixed(1) + "G");
  if (d.temp) h += chip("温度", Math.round(d.temp) + "℃");
  if (d.temp_max && d.temp_max != d.temp) {
    h += chip("最热", Math.round(d.temp_max) + "℃", d.temp_max_where || "");
  }
  if (d.mem != null) h += chip("内存", d.mem + "%");
  if (d.load != null) h += chip("负载", d.load);
  (d.gpu || []).slice(0, 2).forEach(g => {
    const bits = [];
    if (g.util != null) bits.push(g.util + "%");
    if (g.temp != null) bits.push(Math.round(g.temp) + "℃");
    h += chip("GPU", bits.join(" ") || "—");
  });

  // 每核占用：一排小竖条，压测时一眼就能看出是不是所有核都上去了
  const cores = d.cores || [];
  if (cores.length > 1) {
    const cap = cores.slice(0, 64);
    h += `<span class="lc-cores" title="每核占用：${cores.map(c => c.pct).join(" / ")}">`
      + cap.map(c => {
        const v = Math.max(0, Math.min(100, c.pct || 0));
        return `<i style="opacity:${(0.14 + 0.86 * v / 100).toFixed(2)}"></i>`;
      }).join("")
      + "</span>";
  }
  box.innerHTML = h + `<canvas id="jcSpark" width="104" height="24"></canvas>`;
  spark($("#jcSpark"), liveHist);
}

function spark(cv, data) {
  if (!cv || !cv.getContext) return;
  const c = cv.getContext("2d");
  const W = cv.width, H = cv.height;
  c.clearRect(0, 0, W, H);
  if (data.length < 2) return;
  const css = getComputedStyle(document.documentElement);
  const line = (css.getPropertyValue("--accent") || "#6ea8fe").trim() || "#6ea8fe";
  c.strokeStyle = line;
  c.lineWidth = 1.4;
  c.beginPath();
  data.forEach((v, i) => {
    const x = (i / (data.length - 1)) * (W - 2) + 1;
    const y = H - 2 - (Math.max(0, Math.min(100, v)) / 100) * (H - 4);
    i ? c.lineTo(x, y) : c.moveTo(x, y);
  });
  c.stroke();
}

function esc(s) {
  if (s === null || s === undefined) return "";
  return String(s).replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

function fmtBytes(n) {
  if (n === null || n === undefined || isNaN(n)) return "—";
  n = Number(n);
  if (n <= 0) return "0 B";
  const u = ["B", "KB", "MB", "GB", "TB", "PB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return (n < 10 ? n.toFixed(2) : n < 100 ? n.toFixed(1) : Math.round(n)) + " " + u[i];
}

function fmtNum(n) {
  if (n === null || n === undefined) return "—";
  return Number(n).toLocaleString("zh-CN");
}

function fmtDur(sec) {
  if (sec === null || sec === undefined) return "—";
  sec = Math.floor(Number(sec));
  const d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600);
  const m = Math.floor(sec % 3600 / 60);
  if (d) return `${d} 天 ${h} 小时`;
  if (h) return `${h} 小时 ${m} 分`;
  return `${m} 分`;
}

function fmtHz(hz) {
  if (!hz) return "—";
  if (hz >= 1e9) return (hz / 1e9).toFixed(2) + " GHz";
  return Math.round(hz / 1e6) + " MHz";
}

async function api(path, opt) {
  const r = await fetch(path, opt);
  const t = await r.text();
  let j;
  try { j = JSON.parse(t); } catch (e) { throw new Error("返回异常：" + t.slice(0, 120)); }
  if (j && j.error) throw new Error(j.error);
  return j;
}

/* ============================================================
   组件
   ============================================================ */
function card(title, body, opt) {
  opt = opt || {};
  return `<div class="card${opt.cls ? " " + opt.cls : ""}"${opt.style ? ` style="${opt.style}"` : ""}>
    ${title ? `<div class="card-head"><span class="card-title">${esc(title)}</span>
      ${opt.right ? `<span class="right">${opt.right}</span>` : ""}</div>` : ""}
    <div class="card-body${opt.flush ? " flush" : ""}${opt.tight ? " tight" : ""}">${body}</div>
  </div>`;
}

function stat(label, value, unit, sub, color, title) {
  // 型号名普遍偏长，按字数降一档字号，避免被卡片宽度硬截断
  const plain = String(value === null || value === undefined ? "" : value)
    .replace(/<[^>]*>/g, "");
  const cls = plain.length > 28 ? " xs" : plain.length > 18 ? " sm" : "";
  return `<div class="stat">
    <div class="label">${esc(label)}</div>
    <div class="value${cls}"${color ? ` style="color:${color}"` : ""}${
      title ? ` title="${esc(title)}"` : ""}>${value}${
      unit ? `<span class="unit">${esc(unit)}</span>` : ""}</div>
    ${sub ? `<div class="sub">${sub}</div>` : ""}
  </div>`;
}

function kvRows(rows) {
  return `<div class="kv-rows">` + rows.map(r => {
    const k = r[0], v = r[1], cls = r[2] || "";
    return `<div class="kv-row"><span class="k">${esc(k)}</span>
      <span class="v ${cls}">${v === null || v === undefined || v === "" ? "—" : v}</span></div>`;
  }).join("") + `</div>`;
}

function tag(text, kind) {
  return `<span class="tag ${kind || ""}">${esc(text)}</span>`;
}

function table(cols, rows) {
  if (!rows || !rows.length) return `<div class="empty">暂无数据</div>`;
  return `<table class="tbl"><thead><tr>` +
    cols.map(c => `<th${c.num ? ' class="num"' : ""}>${esc(c.t)}</th>`).join("") +
    `</tr></thead><tbody>` +
    rows.map(r => `<tr>` + r.map((cell, i) => {
      const c = cols[i] || {};
      const cls = [c.name ? "name" : "", c.num ? "num" : "", c.plain ? "plain" : ""].join(" ").trim();
      return `<td${cls ? ` class="${cls}"` : ""}>${cell === null || cell === undefined ? "—" : cell}</td>`;
    }).join("") + `</tr>`).join("") +
    `</tbody></table>`;
}

function bar(pct, kind) {
  pct = Math.max(0, Math.min(100, Number(pct) || 0));
  return `<div class="bar ${kind || ""}"><i style="width:${pct}%"></i></div>`;
}

function barRow(label, pct, text, kind) {
  return `<div class="bar-row"><span class="bl">${esc(label)}</span>${bar(pct, kind)}
    <span class="bv">${esc(text)}</span></div>`;
}

function loading(msg) {
  return `<div class="loading"><span class="spin"></span>${esc(msg || "读取中…")}</div>`;
}

function empty(msg) { return `<div class="empty">${esc(msg || "暂无数据")}</div>`; }

/* 需要 root 才有数据时的占位：说清为什么、给一个「授权一次」的按钮。
   授权后会写缓存，之后普通用户启动直接就能看到，不用再输密码。 */
function authPanel(what, why, btnId, canAuth) {
  return `<div class="auth-panel">
    <div class="ap-title">读不到${esc(what)}，需要一次授权</div>
    <p class="ap-why">${esc(why)}</p>
    ${canAuth
      ? `<button class="btn primary" id="${esc(btnId)}">授权读取一次</button>
         <p class="ap-hint">输入一次 sudo 密码即可；读到后缓存在本机，之后普通用户启动也能直接看。</p>`
      : `<p class="ap-hint">这台机器上没有 sudo / pkexec，无法在当前窗口提权。
         用 <code>sudo hwbox</code> 启动，或先装好 sudo。</p>`}
  </div>`;
}

function note(html, kind) {
  const ic = kind === "bad" ? "✕" : kind === "warn" ? "!" : "i";
  return `<div class="note ${kind || ""}"><span class="ic">${ic}</span><div>${html}</div></div>`;
}

function ring(score, color, size) {
  size = size || 112;
  const r = size / 2 - 9, c = 2 * Math.PI * r;
  // 分数可能是 5/6 这种除不尽的值（健康分按通过项占比算），不取整会渲染成
  // 一长串 83.33333333333333，把环里的数字撑爆
  const ok = typeof score === "number" && isFinite(score);
  const num = ok ? Math.round(score) : null;
  const pct = Math.max(0, Math.min(100, (ok ? score : 0) / 26));
  return `<div class="ring" style="width:${size}px;height:${size}px">
    <svg width="${size}" height="${size}">
      <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none"
        stroke="#1b2431" stroke-width="9"/>
      <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none"
        stroke-width="9" stroke-linecap="round"
        stroke-dasharray="${c}" stroke-dashoffset="${c * (1 - pct / 100)}"
        style="stroke:${color};transition:stroke-dashoffset .6s ease"/>
    </svg>
    <div class="mid"><div class="n" style="color:${color}">${num === null ? "—" : num}</div>
      <div class="t">SCORE</div></div>
  </div>`;
}

function usageKind(pct) {
  return pct >= 90 ? "bad" : pct >= 75 ? "warn" : "ok";
}
function tempKind(t) {
  return t >= 85 ? "bad" : t >= 70 ? "warn" : "ok";
}
function tone(kind) {
  // 走 CSS 变量，切换高对比主题时状态色跟着一起变
  const m = { ok: "--ok", warn: "--warn", bad: "--bad", blue: "--blue",
              cyan: "--cyan", mute: "--fg-mute" };
  return m[kind] ? `var(${m[kind]})` : "var(--fg)";
}

/* ============================================================
   导航
   ============================================================ */
const ICON = {
  overview: '<path d="M2 2h5v5H2zM8 2h5v5H8zM2 8h5v5H2zM8 8h5v5H8z"/>',
  cpu: '<rect x="3.5" y="3.5" width="8" height="8" rx="1"/><path d="M1.5 5.5h2M1.5 9.5h2M11.5 5.5h2M11.5 9.5h2M5.5 1.5v2M9.5 1.5v2M5.5 11.5v2M9.5 11.5v2"/>',
  memory: '<rect x="1.5" y="4.5" width="12" height="6" rx="1"/><path d="M4 10.5v2M7.5 10.5v2M11 10.5v2"/>',
  storage: '<ellipse cx="7.5" cy="4" rx="5" ry="2"/><path d="M2.5 4v7c0 1.1 2.2 2 5 2s5-.9 5-2V4"/><path d="M2.5 7.5c0 1.1 2.2 2 5 2s5-.9 5-2"/>',
  gpu: '<rect x="1.5" y="4" width="9" height="7" rx="1"/><path d="M10.5 6.5h2.5v2h-2.5"/><circle cx="5" cy="7.5" r="1.6"/>',
  sensors: '<path d="M9.5 8.6V3a2 2 0 0 0-4 0v5.6a3 3 0 1 0 4 0z"/><circle cx="7.5" cy="10.5" r="1"/>',
  net: '<circle cx="3" cy="4" r="1.6"/><circle cx="12" cy="4" r="1.6"/><circle cx="7.5" cy="11.5" r="1.6"/><path d="M4.2 5.2 6.6 10M10.8 5.2 8.4 10M4.6 4h5.8"/>',
  pcie: '<rect x="1.5" y="4.5" width="13" height="7" rx="1"/><path d="M4 4.5V2.5M7.5 4.5V2.5M11 4.5V2.5M4 11.5v2M7.5 11.5v2M11 11.5v2"/>',
  acceptance: '<path d="M3.5 1.5h6l3 3v9h-9z"/><path d="M9.5 1.5v3h3"/><path d="M5.2 8.2 7 10l3.4-3.4"/>',
  alerts: '<path d="M8 1.5a4.5 4.5 0 0 0-4.5 4.5v3L2 11.5h12l-1.5-2.5V6A4.5 4.5 0 0 0 8 1.5z"/><path d="M6.2 13a1.8 1.8 0 0 0 3.6 0"/>',
  bench: '<path d="M2 13V7M6 13V3M10 13V6M14 13V9"/>',
  stress: '<path d="M8 1.5 2 12.5h12L8 1.5z"/><path d="M8 6v3.5"/>',
  screen: '<rect x="1.2" y="2.5" width="12.6" height="9" rx="1.4"/><path d="M5.2 14h4.6M7.5 11.5V14"/>',
  modeltest: '<circle cx="3.4" cy="8" r="1.4"/><circle cx="8.4" cy="3.4" r="1.4"/><circle cx="8.4" cy="12.6" r="1.4"/><circle cx="12.8" cy="8" r="1.4"/><path d="M4.6 7.3 7.2 4.5M4.6 8.7l2.6 2.8M9.6 4.5l2.1 2.7M9.6 11.5l2.1-2.7"/>',
  tools: '<rect x="2" y="5.5" width="12" height="8.5" rx="1.6"/><path d="M6 5.5V4a1.5 1.5 0 0 1 1.5-1.5h1A1.5 1.5 0 0 1 10 4v1.5"/><path d="M2 9h12"/>',
  report: '<path d="M3.5 1.5h6l3 3v9h-9z"/><path d="M9.5 1.5v3h3"/><path d="M5.5 7.5h4M5.5 10h4"/>',
};

const NAV = [
  { sec: "检测" },
  { id: "overview", name: "概览" },
  { id: "cpu", name: "处理器" },
  { id: "memory", name: "内存" },
  { id: "storage", name: "磁盘" },
  { id: "gpu", name: "显卡" },
  { id: "sensors", name: "传感器" },
  { id: "net", name: "网络" },
  { id: "pcie", name: "PCIe 拓扑" },
  { sec: "测试" },
  { id: "acceptance", name: "一键验收" },
  { id: "bench", name: "综合跑分" },
  { id: "stress", name: "压力测试" },
  { id: "screen", name: "屏幕测试" },
  { id: "modeltest", name: "模型测试" },
  { id: "suite", name: "综合测试" },
  { sec: "输出" },
  { id: "report", name: "检测报告" },
  { id: "alerts", name: "告警与审计" },
];

function renderNav() {
  $("#nav").innerHTML = NAV.map(n => {
    if (n.sec) return `<div class="nav-sec">${esc(n.sec)}</div>`;
    return `<div class="nav-item${n.id === S.page ? " on" : ""}" data-page="${n.id}">
      <span class="dot"></span>${esc(n.name)}</div>`;
  }).join("");
  $$(".nav-item").forEach(el => {
    el.onclick = () => go(el.dataset.page);
  });
}

function go(page, force) {
  if (!page) return;
  if (page === S.page && !force) return;
  S.page = page;
  location.hash = "#" + page;
  renderNav();
  render();
}

/* ============================================================
   顶栏与侧栏底部
   ============================================================ */
async function refreshTop() {
  try {
    const m = await api("/api/meta");
    S.meta = m;
    $("#topHost").textContent = m.hostname || "—";
    $("#topOs").textContent = m.os || "—";
    $("#verText").textContent = "v" + m.version;

    const chips = [];
    if (m.demo) chips.push(`<span class="chip demo"><span class="d"></span>示例数据</span>`);
    const canAuth = !!(m.priv && m.priv.can_authorize);
    chips.push(`<span class="chip${(!m.root && !canAuth) ? " warn" : ""}"><span class="d"></span>${
      m.root ? "root" : "普通用户"}</span>`);
    // 装了 smartmontools 不等于读得到：普通用户还得授权一次
    const smartMap = {
      ok: ["", "SMART 可用", "已能读到硬盘健康"],
      cache: ["", "SMART 缓存", "数据来自上次授权"],
      auth: [" warn", "SMART 待授权", "点磁盘页的授权按钮"],
      missing: [" bad", "SMART 缺失", "未安装 smartmontools"],
    };
    const sm = smartMap[m.smart_state || (m.smartctl ? "ok" : "missing")] || smartMap.missing;
    chips.push(`<span class="chip${sm[0]}" title="${esc(sm[2])}"><span class="d"></span>${sm[1]}</span>`);
    $("#topChips").innerHTML = chips.join("");

    $("#sideFoot").innerHTML = `<div><b>${esc(m.user || "—")}</b> @ ${esc(m.hostname || "—")}</div>
      <div>Python ${esc(m.python)} · ${esc(m.kernel || "")}</div>`;
  } catch (e) {
    /* 首屏失败时静默，页面内容会报具体错误 */
  }
}

/* ============================================================
   页面：概览
   ============================================================ */
async function pageOverview(main, force) {
  main.innerHTML = loading("正在读取硬件信息…");
  const o = await api("/api/overview");
  const sys = o.system, cpu = o.cpu, mem = o.mem;
  const memPct = mem.total ? mem.used * 100 / mem.total : 0;
  const cpuName = cpu.model || "未知处理器";
  const sockets = cpu.sockets || 1;
  // 统计卡放不下「CPU @ 2.40GHz」这一截，频率在核心配置里已经有了
  const shortCpu = cpuName.replace(/\s*CPU\s*@.*$/i, "").replace(/\s+/g, " ").trim();
  const cpuTitle = sockets > 1 ? `${sockets} × ${shortCpu}` : shortCpu;
  const gpus = o.gpu || [];
  const nvs = o.gpu_nvidia || [];
  const gpuCount = gpus.length || nvs.length;
  const pciShort = s => {
    const p = String(s || "").split(":").filter(Boolean);
    return p.length >= 2 ? p.slice(-2).join(":") : String(s || "");
  };
  const nvByPci = {};
  nvs.forEach(n => { if (n.pci) nvByPci[pciShort(n.pci)] = n; });
  const disks = o.disks || [];
  // 显卡名动辄 30+ 字符（NVIDIA Corporation GA102GL [RTX A6000]），
  // 厂商名在副标题和详情里都有，卡面上先去掉再截，别被硬切在半个型号上
  const gpuFull = gpus.length ? (gpus[0].name || "—")
    : (nvs.length ? (nvs[0].name || "—") : "未检测到");
  const gpuShort = gpuFull
    .replace(/^(NVIDIA|AMD|ATI|Intel)\s+(Corporation|Inc\.?|Advanced Micro Devices.*?)\s*/i, "")
    .replace(/\s+/g, " ").trim();
  const gpuName = gpuShort.length > 24 ? gpuShort.slice(0, 23) + "…" : gpuShort;

  const diskTotal = disks.reduce((a, d) => a + (d.size || 0), 0);
  const hs = o.health.items || [];
  const hl = o.health.level;
  // 品牌：整机厂 + 整机型号。组装机的 DMI 常是占位符，collect 那边已经用
  // 主板型号顶上了，这里只负责别渲染出空壳
  const bd = sys.board || {};
  const brandVendor = String(bd.vendor || "").trim();
  const brandModel = String(bd.product || "").trim();
  const brand = brandModel || brandVendor || "机型未知";

  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">系统概览<span class="brand" title="${
          esc(brandVendor ? "厂商 " + brandVendor : "未读到厂商信息")}">${
          brandVendor ? `<i>${esc(brandVendor)}</i>` : ""}${esc(brand)}</span></h1>
        <p class="page-desc">${esc(sys.hostname)} · ${esc(sys.os)} · 内核 ${esc(sys.kernel)}</p></div>
      <div class="actions"><button class="btn" id="btnRefresh">重新检测</button></div>
    </div>

    <section class="sec">
      ${secHead(1, "实时状态", "只读 · 每秒刷新",
                `<span class="ro-tag"><i class="live-dot"></i>1 s</span>`)}
      <div class="live-strip" id="ovLive"></div>
    </section>

    <div class="grid g4 mb12">
      ${stat("处理器", esc(cpuTitle.length > 34 ? cpuTitle.slice(0, 34) + "…" : cpuTitle), "",
             `${sockets > 1 ? sockets + " 路 · " : ""}${cpu.cores || "?"} 核 / ${cpu.threads || "?"} 线程`,
             "", cpuName)}
      ${stat("内存", fmtBytes(mem.total), "",
             `已用 ${memPct.toFixed(0)}% · 可用 ${fmtBytes(mem.available)}`)}
      ${stat("存储", fmtBytes(diskTotal), "", `${disks.length} 块物理设备`)}
      ${stat("显卡", esc(gpuName), "",
             gpuCount > 1 ? `共 ${gpuCount} 个适配器` : (gpuCount ? "单适配器" : "未检测到"),
             "", gpuFull)}
    </div>

    <div class="grid g23 mb12">
      ${card("核心配置", kvRows([
        ["处理器", esc(cpuTitle), "plain"],
        ["主频", `${fmtHz(cpu.freq)}${cpu.freq_max ? " / 最高 " + fmtHz(cpu.freq_max) : ""}`],
        ["路数", sockets > 1
          ? `${sockets} 路${cpu.cores_per_socket ? " · 每路 " + cpu.cores_per_socket + " 核" : ""}`
          : "单路"],
        ["核心", `${cpu.cores || "?"} 核 / ${cpu.threads || "?"} 线程`],
        ["三级缓存", cpu.cache || "—"],
        ["内存", `${fmtBytes(mem.total)} · 已用 ${fmtBytes(mem.used)}`],
        ["交换分区", mem.swap_total ? `${fmtBytes(mem.swap_used)} / ${fmtBytes(mem.swap_total)}` : "未启用"],
        ["运行时间", fmtDur(sys.uptime)],
        ["平均负载", sys.load ? `${sys.load["1"]}  ${sys.load["5"]}  ${sys.load["15"]}` : "—"],
      ]))}

      <div class="card">
        <div class="card-head"><span class="card-title">健康评估</span>
          <span class="right">${tag(hl === "ok" ? "正常" : hl === "warn" ? "需关注" : "异常",
            hl === "ok" ? "ok" : hl === "warn" ? "warn" : "bad")}</span></div>
        <div class="card-body">
          <div class="row" style="margin-bottom:12px">
            ${ring(hs.filter(x => x.level === "ok").length * 100 / Math.max(1, hs.length),
                   tone(hl), 76)}
            <div style="min-width:0">
              <div style="font-size:13px;font-weight:600;color:${tone(hl)}">${esc(o.health.text)}</div>
              <div style="font-size:11px;color:var(--fg-mute);margin-top:4px">
                共 ${hs.length} 项检查 · ${hs.filter(x => x.level !== "ok").length} 项待处理</div>
            </div>
          </div>
          ${hs.map(h => `<div class="row" style="padding:5px 0;border-top:1px solid #161d27;align-items:flex-start">
              <span style="color:${tone(h.level)};font-family:var(--mono);font-size:11px;flex:0 0 auto">
                ${h.level === "ok" ? "✓" : h.level === "warn" ? "!" : "✕"}</span>
              <span style="font-size:11.5px;color:var(--fg-dim);line-height:1.55">${esc(h.text)}</span>
            </div>`).join("")}
        </div>
      </div>
    </div>

    ${card("磁盘与容量", disks.length ? table(
      [{ t: "设备", name: true }, { t: "型号" }, { t: "介质" }, { t: "容量", num: true },
       { t: "挂载点" }, { t: "占用" }, { t: "健康" }],
      disks.map(d => [
        d.node, esc(d.model), d.media, fmtBytes(d.size),
        d.mount || tag("未挂载", "warn"),
        d.usage ? `<span class="row" style="gap:6px">${bar(d.usage.pct, usageKind(d.usage.pct))}
          <span class="mono" style="font-size:10.5px;color:var(--fg-mute);flex:0 0 34px">
          ${d.usage.pct.toFixed(0)}%</span></span>` : "—",
        d.health ? `<span title="${esc(d.health.text)}">${tag(
          { ok: "正常", warn: "关注", bad: "故障" }[d.health.level] || "未知",
          d.health.level)}</span>` : "—",
      ])) : empty("未检测到物理磁盘"), { flush: true })}

    <div class="grid g2 mt12">
      ${card("系统详情", kvRows([
        ["主板", `${esc((sys.board || {}).vendor || "—")} ${esc((sys.board || {}).product || "")}`, "plain"],
        ["芯片组", esc((sys.board || {}).board || "—")],
        ["BIOS", `${esc((sys.board || {}).bios || "")} ${esc((sys.board || {}).bios_date || "")}`, "plain"],
        ["架构", esc(sys.arch)],
        ["虚拟化", sys.virtual && sys.virtual[0] ? esc(sys.virtual[1] || "是") : "物理机", "plain"],
        ["登录用户", esc(sys.user)],
      ]))}
      ${card("网络接口", (o.net || []).length ? (o.net || []).map(n => `
        <div class="kv-row"><span class="k">${esc(n.name)}</span>
          <span class="v">${(n.ipv4 || []).join(", ") || "无地址"}
          ${n.state === "up" ? tag("UP", "ok") : tag("DOWN", "warn")}</span></div>`).join("")
        : empty("未检测到网络接口"))}
    </div>

    ${card("显示适配器", gpuCount ? table(
      [{ t: "设备", name: true }, { t: "PCI 插槽" }, { t: "驱动" }, { t: "显存", num: true }],
      (gpus.length ? gpus : nvs.map(n => ({ name: n.name, slot: n.pci }))).map((c, i) => {
        const nv = nvByPci[pciShort(c.slot)] || nvs[i] || {};
        const nm = String(c.name || nv.name || "—")
          .replace(/^(NVIDIA|AMD|ATI|Intel)\s+(Corporation|Inc\.?|Advanced Micro Devices.*?)\s*/i, "");
        return [esc(nm), c.slot || nv.pci || "—",
                nv.driver || "—", nv.mem ? nv.mem + " MB" : "—"];
      })) : empty("未检测到显示适配器"), { flush: true, style: "margin-top:12px" })}

    ${note(`外部工具已经跟着部件走：<b>处理器 / 内存 / 磁盘 / 显卡 / 网络</b>各页的末尾就是
      该部件的专业工具，看硬件的同时就能装、能跑；整套基准与系统级剖析在
      <a href="#suite">综合测试</a>页。`, "")}
  `;
  $("#btnRefresh").onclick = () => render(true);
  mountLive("ovLive");
}

/* ============================================================
   页面：处理器
   ============================================================ */
/* 4 张识别卡：核心/线程、频率、使用率、温度 —— 后三个每秒会变 */
function cpuStatCards(c) {
  const sockets = c.sockets || 1;
  return [
    stat("核心 / 线程", `${c.cores || "?"} / ${c.threads || "?"}`, "",
         sockets > 1 ? `${sockets} 路 · 每路 ${c.cores_per_socket || "?"} 核` : "单路",
         "", c.vendor || ""),
    stat("当前频率", fmtHz(c.freq), "",
         c.freq_max ? "最高 " + fmtHz(c.freq_max) : "无 cpufreq"),
    stat("使用率", (c.usage || 0).toFixed(0), "%", "总体负载",
         tone(usageKind(c.usage || 0))),
    stat("温度", c.temp ? c.temp.toFixed(0) : "—", c.temp ? "°C" : "",
         c.temp ? "实时" : "未暴露传感器",
         c.temp ? tone(tempKind(c.temp)) : ""),
  ].join("");
}

/* 逐核：一个物理核一个圈。外环负载（取该核所有线程的平均），内环温度
   （coretemp 的 Core N 就是 core_id，按拓扑对得上）。两个环同心，核号与
   温度写在圈下面，比原来「32 根进度条 + 25 格温度」两张卡省一半高度。 */
function coreCells(d, topo) {
  const temps = {};
  (d.temp_each || []).forEach(t => {
    const m = /core\s*(\d+)/i.exec(String(t.label || ""));
    if (m) temps[+m[1]] = t.value;
  });
  const per = d.per_core || [];
  const groups = (topo && topo.length)
    ? topo
    : per.map((_, i) => ({ core: i, threads: [i] }));
  return groups.map(g => {
    const vals = (g.threads || []).map(i => per[i]).filter(v => typeof v === "number");
    const load = vals.length ? vals.reduce((a, b) => a + b, 0) / vals.length : null;
    return { core: g.core, n: (g.threads || []).length, load, temp: temps[g.core] };
  });
}

function coreRing(c) {
  const R1 = 23, R2 = 14.5;
  const c1 = 2 * Math.PI * R1, c2 = 2 * Math.PI * R2;
  const load = c.load == null ? 0 : Math.max(0, Math.min(100, c.load));
  const hasT = c.temp != null;
  const tArc = hasT ? Math.max(0, Math.min(100, c.temp)) : 0;
  // 负载环平时用青色，只有真正吃满/偏热才转黄红；温度环走温度色。
  // 两个都取 ok 色会变成两条绿弧，分不清谁是谁。
  const lk = load >= 90 ? "bad" : load >= 75 ? "warn" : "cyan";
  const tk = hasT ? tempKind(c.temp) : "";
  return `<div class="core-r" title="核 ${c.core}${c.n > 1 ? " · " + c.n + " 线程" : ""}
    · 负载 ${load.toFixed(0)}%${hasT ? " · " + c.temp.toFixed(0) + "°C" : " · 无温度传感器"}">
    <svg viewBox="0 0 54 54">
      <circle cx="27" cy="27" r="${R1}" fill="none" stroke="var(--bar-bg)" stroke-width="5"/>
      <circle cx="27" cy="27" r="${R1}" fill="none" stroke="${tone(lk)}" stroke-width="5"
        stroke-linecap="round" transform="rotate(-90 27 27)"
        stroke-dasharray="${(c1 * load / 100).toFixed(1)} ${c1.toFixed(1)}"/>
      <circle cx="27" cy="27" r="${R2}" fill="none" stroke="var(--bar-bg)" stroke-width="3.5"/>
      ${hasT ? `<circle cx="27" cy="27" r="${R2}" fill="none" stroke="${tone(tk)}" stroke-width="3.5"
        stroke-linecap="round" transform="rotate(-90 27 27)"
        stroke-dasharray="${(c2 * tArc / 100).toFixed(1)} ${c2.toFixed(1)}"/>` : ""}
    </svg>
    <b>${load.toFixed(0)}<i>%</i></b>
    <span class="cap">C${c.core}<em${hasT ? ` style="color:${tone(tk)}"` : ""}>${
      hasT ? Math.round(c.temp) + "°" : "—"}</em></span>
  </div>`;
}

function coreRingsHtml(d, topo) {
  const cells = coreCells(d, topo);
  if (!cells.length) return empty("未读到每核数据（需要 /proc/stat）");
  return `<div class="core-rings">${cells.map(coreRing).join("")}</div>`;
}

function threadBarsHtml(per) {
  return `<div class="core-grid">${(per || []).map((v, i) => `<div class="core-cell">
    <span class="core-id">#${i}</span>${bar(v, usageKind(v))}
    <span class="core-pct">${v.toFixed(0)}%</span></div>`).join("")}</div>`;
}

async function pageCpu(main, force) {
  main.innerHTML = loading("正在读取处理器信息…");
  const c = await api("/api/cpu");
  const per = c.per_core || [];
  const flags = c.flags || [];
  const sockets = c.sockets || 1;
  const pkgs = c.packages || [];
  const topo = c.core_threads || [];
  const KEY = ["sse4_2", "avx", "avx2", "avx512f", "aes", "sha_ni", "vmx", "smep",
               "fma", "bmi2", "rdrand", "pdpe1gb", "f16c", "xsave"];
  const has = KEY.filter(k => flags.includes(k));

  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">处理器</h1>
        <p class="page-desc">${sockets > 1 ? sockets + " 路 × " : ""}${esc(c.model || "—")}</p></div>
      <div class="actions">${liveBadge()}<button class="btn" id="btnRefresh">刷新</button></div>
    </div>

    <div class="grid g4 mb12" id="cpuStats">${cpuStatCards(c)}</div>

    <div class="grid g2 mb12">
      ${card("规格", kvRows([
        ["型号", esc(c.model || "—"), "plain"],
        ["厂商", esc(c.vendor || "—")],
        ["路数", sockets > 1
          ? `${sockets} 路${c.cores_per_socket ? " · 每路 " + c.cores_per_socket + " 核" : ""}`
          : "单路"],
        ["架构", esc(c.arch || "—")],
        ["标称频率", fmtHz(c.freq_base || (c.mhz ? c.mhz * 1e6 : 0))],
        ["缓存", esc(c.cache || "—")],
      ]))}
      ${card("缓存层级", (c.caches || []).length ? table(
        [{ t: "层级" }, { t: "类型" }, { t: "容量", num: true }],
        (c.caches || []).map(x => ["L" + x.level, x.type, x.size])
      ) : empty("未读取到缓存信息"), { flush: true })}
    </div>

    ${sockets > 1 && pkgs.length ? card("每路处理器", table(
      [{ t: "路" }, { t: "型号", name: true }, { t: "核心", num: true },
       { t: "线程", num: true }, { t: "频率", num: true }, { t: "缓存" }],
      pkgs.map(p => ["CPU" + p.id, esc(p.model || "—"), p.cores || "—", p.threads || "—",
                     p.mhz ? Math.round(p.mhz) + " MHz" : "—", p.cache || "—"])
    ), { flush: true, style: "margin-bottom:12px" }) : ""}

    ${card("逐核 · 负载与温度",
      `<div id="coreRings">${coreRingsHtml(c, topo)}</div>
       ${per.length ? `<details class="fold" style="margin-top:12px">
         <summary>按线程看（${per.length} 个逻辑核）</summary>
         <div class="fold-body"><div id="threadBars">${threadBarsHtml(per)}</div></div>
       </details>` : ""}`,
      { right: `<span class="ring-key"><i class="o"></i>负载<i class="i"></i>温度</span>` })}

    ${card("指令集与特性", `
      <div class="wrap" style="margin-bottom:10px">
        ${has.length ? has.map(f => tag(f.toUpperCase(), "cyan")).join("") : ""}
        ${flags.length - has.length > 0 ? tag(`+${flags.length - has.length} 项`, "") : ""}
      </div>
      <div style="font-size:10.5px;color:var(--fg-faint);font-family:var(--mono);line-height:1.8;
        white-space:nowrap;overflow:hidden;text-overflow:ellipsis"
        title="${esc(flags.join(" "))}">${esc(flags.join(" ")) || "—"}</div>`, { tight: true })}

    ${(c.top || []).length ? card("占用最高的进程", table(
      [{ t: "PID" }, { t: "名称", name: true }, { t: "CPU %", num: true }, { t: "内存 %", num: true }],
      c.top.map(p => [p.pid, esc(p.name), p.cpu, p.mem])
    ), { flush: true }) : ""}
  `;
  $("#btnRefresh").onclick = () => render(true);

  // 每秒只刷会变的三块：顶部数字、逐核圈、按线程的条
  const base = { cores: c.cores, threads: c.threads, sockets: sockets,
                 cores_per_socket: c.cores_per_socket, freq_max: c.freq_max,
                 vendor: c.vendor };
  mountPoll(() => api("/api/cpu/live"), d => {
    const st = $("#cpuStats");
    if (st) st.innerHTML = cpuStatCards(Object.assign({}, base, d));
    const rg = $("#coreRings");
    if (rg) rg.innerHTML = coreRingsHtml(d, topo);
    const tb = $("#threadBars");
    if (tb) tb.innerHTML = threadBarsHtml(d.per_core);
  });

  await renderRelatedTools(main, "cpu", "处理器 · 外部工具", force);
}

/* ============================================================
   页面：内存
   ============================================================ */
/* ---- 内存页的动态部分：四张数字卡 / 使用明细 / 内存条温度 ---- */
function memStatHtml(m) {
  const pct = m.total ? m.used * 100 / m.total : 0;
  const swapPct = m.swap_total ? m.swap_used * 100 / m.swap_total : 0;
  return [
    stat("物理内存", fmtBytes(m.total), "", "MemTotal"),
    stat("已用", fmtBytes(m.used), "", `占用 ${pct.toFixed(0)}%`, tone(usageKind(pct))),
    stat("可用", fmtBytes(m.available), "", "含可回收缓存"),
    stat("交换分区", m.swap_total ? fmtBytes(m.swap_total) : "未启用", "",
         m.swap_total ? `已用 ${swapPct.toFixed(0)}%` : "无 swap"),
  ].join("");
}

function memBarsHtml(m) {
  const pct = m.total ? m.used * 100 / m.total : 0;
  const buff = m.buffers || 0, cached = m.cached || 0;
  const swapPct = m.swap_total ? m.swap_used * 100 / m.swap_total : 0;
  const pc = v => (m.total ? v / m.total * 100 : 0);
  return `
    ${barRow("已用", pct, fmtBytes(m.used), usageKind(pct))}
    ${barRow("缓冲", pc(buff), fmtBytes(buff), "blue")}
    ${barRow("缓存", pc(cached), fmtBytes(cached), "blue")}
    ${m.swap_total ? barRow("交换", swapPct, fmtBytes(m.swap_used), usageKind(swapPct)) : ""}
    <div style="margin-top:12px;border-top:1px solid var(--line-soft);padding-top:10px">
      ${kvRows([
        ["MemFree", fmtBytes(m.free)],
        ["MemAvailable", fmtBytes(m.available)],
        ["Buffers", fmtBytes(buff)],
        ["Cached", fmtBytes(cached)],
      ])}
    </div>`;
}

/* 内存条温度：SPD 传感器的 label 各驱动写法不同（DIMM A1 / temp1 / spd5118…）。
   先按插槽名对齐（去掉 dimm / 空格 / 下划线），对不上且条数相同时按顺序配；
   没有传感器的插槽也保留一格显示「无传感器」，不把整块温度区藏起来。 */
function memSlotKey(s) {
  return String(s || "").toLowerCase().replace(/dimm|插槽|内存/g, "")
    .replace(/[^a-z0-9]/g, "");
}

function memTempsBySlot(m) {
  const mods = m.modules || [];
  const items = m.temp_each || [];
  const used = new Set();
  const rows = mods.map(mo => {
    const k = memSlotKey(mo.slot);
    const i = items.findIndex((it, idx) => !used.has(idx) && k &&
      memSlotKey(it.label) === k);
    if (i >= 0) { used.add(i); return items[i]; }
    return null;
  });
  if (items.length === mods.length) {
    rows.forEach((v, i) => {
      if (!v && !used.has(i)) { rows[i] = items[i]; used.add(i); }
    });
  }
  return { rows, extras: items.filter((_, i) => !used.has(i)) };
}

function memTempHtml(m) {
  const items = m.temp_each || [];
  const mods = m.modules || [];
  if (!items.length && !mods.length) return "";
  const cell = (slot, t) => `<div class="temp-cell">
    <span class="nm" title="${esc(slot)}">${esc(slot)}</span>
    ${t ? `<span class="vl" style="color:${tone(tempKind(t.value))}">${
        Math.round(t.value * 10) / 10}<small>°C</small></span>`
      : `<span class="vl" style="color:var(--fg-faint)">—<small>无传感器</small></span>`}</div>`;
  if (!mods.length) {
    // DMI 读不到（没授权 / 虚拟机）：只能按传感器自己的标签列
    return `<div class="temp-grid">${
      items.map(it => cell(it.label, it)).join("")}</div>`;
  }
  const { rows, extras } = memTempsBySlot(m);
  return `<div class="temp-grid">${
    mods.map((mo, i) => cell(mo.slot, rows[i])).join("")}</div>`
    + (extras.length ? `<div style="margin-top:8px;font-size:11px;color:var(--fg-faint)">
        另有 ${extras.length} 路没对上插槽的传感器：${
          extras.map(x => esc(x.label)).join("、")}</div>` : "");
}

async function pageMemory(main, force) {
  main.innerHTML = loading("正在读取内存信息…");
  const m = await api("/api/memory");
  const pct = m.total ? m.used * 100 / m.total : 0;
  const buff = m.buffers || 0, cached = m.cached || 0;
  const swapPct = m.swap_total ? m.swap_used * 100 / m.swap_total : 0;
  const mods = m.modules || [];
  const slotTemps = memTempsBySlot(m).rows;
  const slotTotal = m.slots_total || 0;
  const slotUsed = m.slots_used !== undefined ? m.slots_used : mods.length;
  const slotEmpty = m.slots_empty || 0;
  const needAuth = !!m.need_auth && !mods.length;
  const fromCache = m.source === "cache";
  const canAuth = !!(m.priv && m.priv.can_authorize);

  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">内存</h1>
        <p class="page-desc" id="memDesc">总量 ${fmtBytes(m.total)} · 已用 ${fmtBytes(m.used)}${
          mods.length ? ` · ${mods.length} 条内存` : ""}${
          slotTotal ? ` · ${slotUsed}/${slotTotal} 槽` : ""}</p></div>
      <div class="actions">${liveBadge()}<button class="btn" id="btnRefresh">刷新</button></div>
    </div>

    <div class="grid g4 mb12" id="memStats">${memStatHtml(m)}</div>

    <div class="grid g23 mb12">
      ${card("使用明细", `<div id="memBars">${memBarsHtml(m)}</div>`)}
      ${card("带宽实测", `
        <div style="padding:2px 0 12px;text-align:center">
          <div class="mono" style="font-size:26px;font-weight:700;color:var(--cyan)">
            ${m.bandwidth || "—"}</div>
          <div style="font-size:10.5px;color:var(--fg-faint);letter-spacing:.1em;margin-top:4px">
            MB/s 拷贝带宽（读 + 写）</div>
        </div>
        <div style="text-align:center">
          <button class="btn primary" id="btnMemBench">运行内存带宽测试</button>
        </div>
        <div id="memBenchMsg" style="font-size:11px;color:var(--fg-mute);margin-top:9px;text-align:center">
          约 1 秒，只搬两块临时内存，不碰系统数据</div>`, { cls: "fill" })}
    </div>

    ${card(slotTotal ? `内存条明细（${slotUsed}/${slotTotal} 槽）` : "内存条明细",
      mods.length ? table(
      [{ t: "插槽", name: true }, { t: "容量" }, { t: "类型" }, { t: "频率" },
       { t: "温度" }, { t: "厂商" }, { t: "型号" }, { t: "Rank" }],
      mods.map((x, i) => {
        const t = slotTemps[i];
        return [esc(x.slot), x.size, x.type, x.speed,
                t ? `<span style="color:${tone(tempKind(t.value))}">${
                      Math.round(t.value * 10) / 10} °C</span>`
                  : `<span style="color:var(--fg-faint)">—</span>`,
                esc(x.vendor), esc(x.part), x.rank];
      })
    ) : (needAuth ? authPanel("内存条明细",
        "普通用户读不到 DMI 内存表：dmidecode 要读 /dev/mem，必须 root。",
        "btnMemAuth", canAuth) : empty("这台机器没有提供 DMI 内存表（虚拟机常见）")),
      { flush: true })}

    ${fromCache ? `<div style="margin-top:10px">${note(
      `内存条数据来自缓存（授权读取于 ${fmtAgo(m.cache_ts)}）。`
      + `换过内存条就重新授权一次。`
      + ` <button class="btn xs ghost" id="btnMemReauth">重新授权</button>`,
      "")}</div>` : ""}

    ${((m.temp_each || []).length || mods.length)
      ? card("内存条温度", `<div id="memTemps">${memTempHtml(m)}</div>`, {
          right: (m.temp_each || []).length
            ? tag(`${m.temp_each.length}/${mods.length || "?"} 条有传感器`, "cyan")
            : tag("无温度传感器", "warn"),
          style: "margin-top:12px" }) : ""}
  `;
  // 每秒刷一次：四张数字卡、使用明细条、内存条温度
  mountPoll(() => api("/api/memory"), d => {
    const st = $("#memStats");
    if (st) st.innerHTML = memStatHtml(d);
    const br = $("#memBars");
    if (br) br.innerHTML = memBarsHtml(d);
    const tp = $("#memTemps");
    if (tp) tp.innerHTML = memTempHtml(d);
    const ds = $("#memDesc");
    if (ds) ds.textContent = `总量 ${fmtBytes(d.total)} · 已用 ${fmtBytes(d.used)}`;
  });
  const memAuthBtn = $("#btnMemAuth");
  if (memAuthBtn) {
    memAuthBtn.onclick = () => authorizePriv("memory", { after: () => render(true) });
  }
  const memReauth = $("#btnMemReauth");
  if (memReauth) {
    memReauth.onclick = () => authorizePriv("memory", { after: () => render(true) });
  }
  $("#btnRefresh").onclick = () => render(true);
  $("#btnMemBench").onclick = async (e) => {
    const btn = e.target, msg = $("#memBenchMsg");
    btn.disabled = true;
    msg.textContent = "测试中…";
    try {
      const r = await fetch("/api/job/mem", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ seconds: 1 }) });
      const j = (await r.json()).job;
      await pollJob(j.id, (snap) => { msg.textContent = snap.message || "测试中…"; });
      render(true);
    } catch (err) {
      msg.textContent = "失败：" + err.message;
      btn.disabled = false;
    }
  };
  await renderRelatedTools(main, "memory", "内存 · 外部工具", force);
}

/* ============================================================
   页面：磁盘
   ============================================================ */
async function pageStorage(main, force) {
  main.innerHTML = loading("正在枚举磁盘…");
  const r = await api("/api/disks" + (force ? "?fresh=1" : ""));
  const disks = r.disks || [];
  if (!disks.length) {
    main.innerHTML = `<div class="page-head"><div><h1>磁盘</h1></div></div>
      ${note("未检测到物理磁盘。若使用了 LVM/RAID，请用 lsblk 确认设备类型。", "warn")}`;
    return;
  }
  if (!S.disk || !disks.some(d => d.node === S.disk)) S.disk = disks[0].node;

  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">磁盘</h1>
        <p class="page-desc">${disks.length} 块物理设备 · SMART
          ${r.smartctl ? "已启用" : "不可用"}${r.need_auth ? " · 待授权" : ""}</p></div>
      <div class="actions">${liveBadge()}<button class="btn" id="btnRefresh">重新扫描</button></div>
    </div>

    ${!r.smartctl ? note(`未安装 <code>smartmontools</code>，健康度无法读取。安装后重试：
      <code>sudo apt install smartmontools</code>`, "warn") : ""}
    ${r.smartctl && r.need_auth ? authPanel("硬盘 SMART 健康",
      "SMART 要直接和硬盘通信（SG_IO / NVMe 管理命令），普通用户没有这个权限。",
      "btnSmartAuth", !!(r.priv && r.priv.can_authorize)) : ""}
    ${r.smartctl && !r.need_auth && disks.some(d => d.source === "cache") ? note(
      `健康数据来自缓存（授权读取于 ${fmtAgo((disks.find(d => d.source === "cache") || {}).cache_ts)}）。`
      + `硬盘换过或状态有变化时，重新授权一次即可刷新。`
      + ` <button class="btn xs ghost" id="btnSmartReauth">重新授权</button>`, "") : ""}

    <div class="grid g32 top">
      <div>
        <div class="card">
          <div class="card-head"><span class="card-title">设备列表</span>
            <span class="right" style="font-size:10.5px;color:var(--fg-faint)">
              占用与盘温每秒刷新</span></div>
          <div class="card-body flush"><div class="dev-list" id="devList"></div></div>
        </div>
        <div id="partBox"></div>
      </div>
      <div id="diskDetail"></div>
    </div>
  `;

  const smartAuthBtn = $("#btnSmartAuth");
  if (smartAuthBtn) {
    smartAuthBtn.onclick = () => authorizePriv("disks", { after: () => render(true) });
  }
  const smartReauth = $("#btnSmartReauth");
  if (smartReauth) {
    smartReauth.onclick = () => authorizePriv("disks", { after: () => render(true) });
  }

  renderDevList(disks);

  $("#btnRefresh").onclick = () => render(true);
  // 每秒只刷设备列表：占用条、盘温、健康标签
  mountPoll(() => api("/api/disks"), d => renderDevList(d.disks || []));
  showDisk(S.disk, force);
  await renderRelatedTools(main, "disk", "磁盘 · 外部工具", force);
}

/* 设备列表：占用条 + 盘温，每秒重画一次（重画要重新挂点击，否则点不动） */
function renderDevList(disks) {
  const list = $("#devList");
  if (!list) return;
  list.innerHTML = disks.map(d => `
    <div class="dev${d.node === S.disk ? " on" : ""}" data-node="${esc(d.node)}">
      <div class="r1"><span class="node">${esc(d.node)}</span>
        ${d.health ? tag(d.health.text, d.health.level) : ""}
        <span style="margin-left:auto;font-size:10.5px;color:var(--fg-faint)"
          class="mono">${fmtBytes(d.size)}</span></div>
      <div class="r2">${esc(d.model)} · ${esc(d.media)} · ${esc(d.bus)}${
        d.temp != null ? ` · <span style="color:${tone(tempKind(d.temp))}">${
          Math.round(d.temp)}°C</span>` : ""}</div>
      <div class="r3">${d.usage ? bar(d.usage.pct, usageKind(d.usage.pct)) : ""}
        <span class="cap">${d.usage ? d.usage.pct.toFixed(0) + "%" : "未挂载"}</span></div>
    </div>`).join("");
  $$(".dev").forEach(el => {
    el.onclick = () => {
      S.disk = el.dataset.node;
      $$(".dev").forEach(x => x.classList.toggle("on", x.dataset.node === S.disk));
      showDisk(S.disk);
    };
  });
}

async function showDisk(node, fresh) {
  const box = $("#diskDetail");
  const partBox = $("#partBox");
  if (!box) return;
  box.innerHTML = card("SMART 健康", loading("正在读取 SMART…"),
                       { right: tag("读取中…") }) + loading("");
  if (partBox) partBox.innerHTML = "";

  let s;
  try {
    s = await api("/api/disk/smart?node=" + encodeURIComponent(node)
                  + (fresh ? "&fresh=1" : ""));
  } catch (e) {
    box.innerHTML = card("SMART 健康", note(esc(e.message), "bad"));
    return;
  }
  const v = s.verdict || { level: "unknown", text: "未知" };
  const parts = s.partitions || [];
  const usage = s.usage;

  const cells = [];
  if (s.temp !== null && s.temp !== undefined)
    cells.push(stat("温度", s.temp, "°C", "当前盘温", tone(tempKind(s.temp))));
  if (s.power_on_hours !== null && s.power_on_hours !== undefined)
    cells.push(stat("通电时间", fmtNum(s.power_on_hours), "小时",
      "约 " + (s.power_on_hours / 8760).toFixed(1) + " 年"));
  if (s.power_cycles !== null && s.power_cycles !== undefined)
    cells.push(stat("通断次数", fmtNum(s.power_cycles), "次", "Power Cycle"));
  if (s.wear !== null && s.wear !== undefined)
    cells.push(stat("寿命消耗", s.wear, "%", "已用寿命", s.wear >= 80 ? "#f2b23e" : ""));

  box.innerHTML = `
    <div class="card">
      <div class="card-head"><span class="card-title">SMART 健康</span>
        <span class="right">${tag(v.text, v.level)}</span></div>
      <div class="card-body">
        ${cells.length ? `<div class="grid g4" style="gap:8px;margin-bottom:12px">${cells.join("")}</div>` : ""}
        ${kvRows([
          ["设备", esc(s.device || node)],
          ["型号", esc(s.model || "—"), "plain"],
          ["固件", esc(s.firmware || "—")],
          ["协议", esc(s.protocol || "—")],
          ["序列号", esc(s.serial || "—")],
          ["容量", s.capacity ? fmtBytes(s.capacity) : "—"],
        ])}
        ${s.error ? note(esc(s.error), "warn") : ""}
        ${(s.attrs || []).length ? `<details style="margin-top:10px">
          <summary style="cursor:pointer;font-size:11px;color:var(--fg-mute);user-select:none">
            全部属性（${s.attrs.length} 项）</summary>
          <div style="margin-top:8px">${table(
            [{ t: "ID" }, { t: "属性", name: true }, { t: "当前", num: true },
             { t: "最差", num: true }, { t: "阈值", num: true }, { t: "原始值", num: true }],
            s.attrs.map(a => [a.id, esc(a.name), a.value, a.worst, a.thresh, a.raw]))}</div>
        </details>` : ""}
      </div>
    </div>

    <div class="card" style="margin-top:12px">
      <div class="card-head"><span class="card-title">读写测速</span>
        <span class="right"><span style="font-size:10.5px;color:var(--fg-faint)">
          测试文件建在这块盘的文件系统里，测完自动删除</span></span></div>
      <div class="card-body">
        <div class="row" style="margin-bottom:10px">
          <span class="dim" style="font-size:11.5px">测试文件大小</span>
          <div class="seg" id="sizeSeg">
            <button data-sz="100">100 MB</button>
            <button data-sz="200" class="on">200 MB</button>
            <button data-sz="500">500 MB</button>
            <button data-sz="1000">1 GB</button>
          </div>
          <button class="btn primary" id="btnSpeed" style="margin-left:auto">开始测速</button>
        </div>
        <div id="speedOut">
          ${usage ? barRow("当前占用", usage.pct, fmtBytes(usage.used) + " / " + fmtBytes(usage.total),
                           usageKind(usage.pct)) : ""}
          <div style="font-size:11px;color:var(--fg-faint);margin-top:10px">
            顺序读写各测一次，再做 4K 随机。写入会真实落到介质，请勿在业务高峰执行。</div>
        </div>
      </div>
    </div>
  `;

  // 分区表挂在左栏（设备列表下面），右栏只留 SMART 与测速，两栏高度就不会一高一矮
  if (partBox) {
    partBox.innerHTML = card("分区结构", parts.length ? table(
      [{ t: "分区", name: true }, { t: "文件系统" }, { t: "卷标" }, { t: "挂载点" }, { t: "容量", num: true }],
      parts.map(p => [p.name, p.fstype, p.label || "—",
        p.mount || tag("未挂载", ""), fmtBytes(p.size)])
    ) : empty("该设备没有分区表，可能整盘使用或未初始化"), { flush: true, style: "margin-top:12px" });
  }

  let size = 200;
  $$("#sizeSeg button").forEach(b => {
    b.onclick = () => {
      size = Number(b.dataset.sz);
      $$("#sizeSeg button").forEach(x => x.classList.toggle("on", x === b));
    };
  });

  $("#btnSpeed").onclick = async (e) => {
    const btn = e.target;
    const out = $("#speedOut");
    btn.disabled = true;
    btn.textContent = "测试中…";
    out.innerHTML = loading("正在写入测试文件…");
    try {
      const r = await fetch("/api/job/speed", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ node: node, size_mb: size }) });
      const j = (await r.json()).job;
      const snap = await pollJob(j.id, s2 => {
        out.innerHTML = `<div class="row" style="gap:12px;padding:8px 0">
          ${bar(s2.progress * 100, "")}
          <span class="mono" style="font-size:11px;color:var(--fg-mute);flex:0 0 150px">
          ${esc(s2.message || "")}</span>
          <button class="btn danger" id="btnCancelSpeed">取消</button></div>`;
        const cb = $("#btnCancelSpeed");
        if (cb) cb.onclick = () => fetch("/api/job/cancel", { method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: j.id }) });
      });
      if (snap.state !== "done") {
        out.innerHTML = note(snap.state === "cancelled" ? "已取消。" :
          "测速失败：" + esc(snap.error || ""), "warn");
      } else {
        const d = snap.result;
        out.innerHTML = `
          <div class="grid g4" style="gap:8px;margin-bottom:10px">
            ${stat("顺序写", (d.seq.write || 0).toFixed(0), "MB/s", "1 MB 块", "#5b9dfa")}
            ${stat("顺序读", (d.seq.read || 0).toFixed(0), "MB/s", "1 MB 块", "#29d3e8")}
            ${stat("4K 随机写", fmtNum(Math.round(d.rand.write || 0)), "IOPS", "队列深度 1", "#35d39a")}
            ${stat("4K 随机读", fmtNum(Math.round(d.rand.read || 0)), "IOPS", "队列深度 1", "#35d39a")}
          </div>
          ${d.rand && d.rand.direct === false ? note(
            "这个文件系统不支持 O_DIRECT，4K 随机数值有一部分来自页缓存，只能横向对比。", "warn") : ""}
          <div style="font-size:11px;color:var(--fg-faint)">
            测试目录 ${esc(d.dir || d.mount)}（挂载点 ${esc(d.mount)}） · 得分 ${d.score}</div>`;
      }
    } catch (err) {
      out.innerHTML = note("测速失败：" + esc(err.message), "bad");
    }
    btn.disabled = false;
    btn.textContent = "重新测速";
  };
}

/* ============================================================
   页面：显卡
   ============================================================ */
/* ---- 显卡页：把 api/gpu 的原始数据配成可直接渲染的模型 ---- */
function gpuModel(g) {
  const pciShort = s => {
    const p = String(s || "").split(":").filter(Boolean);
    return p.length >= 2 ? p.slice(-2).join(":") : String(s || "");
  };
  const nvs = g.nvidia || [];
  const vrams = g.vram_temp || [];
  // 显存温度按 PCI 槽位对齐；nvidia-smi 自带的 mem_temp 作兜底
  const vramOf = (slot, nv) => {
    const p = pciShort(slot) || pciShort(nv && nv.pci);
    const hit = vrams.find(v => p && pciShort(v.pci) === p);
    if (hit) return hit;
    if (nv && nv.mem_temp !== undefined && nv.mem_temp !== "")
      return { value: nv.mem_temp, source: "nvidia-smi" };
    return null;
  };
  const used = new Set();
  const cards = (g.cards || []).map(c => {
    const nv = nvs.find(x => !used.has(String(x.index)) &&
      pciShort(x.pci) && pciShort(x.pci) === pciShort(c.slot));
    if (nv) used.add(String(nv.index));
    return Object.assign({}, c, { nv: nv || null, vram: vramOf(c.slot, nv) });
  });
  // lspci 缺失或没列全时，nvidia-smi 里的卡也补进来
  nvs.forEach(n => {
    if (!used.has(String(n.index))) {
      cards.push({ name: n.name, slot: n.pci || "", pci_id: "", nv: n,
                   vram: vramOf(n.pci, n) });
    }
  });
  const drvVers = [...new Set(nvs.map(x => x.driver).filter(Boolean))];
  const vram = nvs.reduce((a, x) => a + (parseInt(x.mem, 10) || 0), 0) * 1024 * 1024;
  return { cards, nvs, drvVers, vram, has_nvidia: !!g.has_nvidia,
           dcgm: g.dcgm || null, pcie_links: g.pcie_links || [] };
}

function gpuStatHtml(m) {
  // 只有一块卡时，这四项（数量 / 驱动 / 显存）全都在下面那张卡里，
  // 再来一排汇总就是纯重复；两张以上才作为多卡总览出现。
  if (m.cards.length < 2) return "";
  return [
    stat("显示适配器", m.cards.length, "个", "PCI 枚举"),
    stat("NVIDIA", m.nvs.length, "块", m.nvs.length ? "nvidia-smi" : "未检测到"),
    stat("驱动版本", m.drvVers.length ? m.drvVers.join(" / ") : "—", "",
         m.nvs.length ? "统一驱动" : "无专有驱动"),
    stat("NVIDIA 总显存", m.vram ? fmtBytes(m.vram) : "—", "", "所有卡合计"),
  ].join("");
}

function gpuCardsHtml(m) {
  const linkOf = (c, nv) => {
    const ls = m.pcie_links || [];
    if (nv && nv.index !== undefined && nv.index !== null) {
      const hit = ls.find(x => String(x.index) === String(nv.index));
      if (hit) return hit;
    }
    const slot = String(c.slot || (nv && nv.pci) || "");
    return ls.find(x => x.bdf && slot && (x.bdf.endsWith(slot) || slot.endsWith(x.bdf))) || null;
  };
  return m.cards.map((c, i) => {
    const nv = c.nv || {};
    const lk = linkOf(c, nv);
    let linkHtml = `<span style="color:var(--fg-faint)">未知</span>`;
    if (lk && (lk.link_speed || lk.link_width)) {
      const cur = `${esc(lk.link_speed || "—")}${lk.link_width ? " x" + esc(lk.link_width) : ""}`;
      const max = (lk.max_speed || lk.max_width)
        ? ` <span style="color:var(--fg-faint)">/ 最大 ${esc(lk.max_speed || "—")}${
            lk.max_width ? " x" + esc(lk.max_width) : ""}</span>` : "";
      linkHtml = `<span${lk.degraded ? ` style="color:${tone("warn")}" title="${esc(lk.degraded_reason || "链路降宽")}"`
          : (lk.speed_reduced ? ` title="${esc(lk.speed_note || "速率低于上限，空闲省电也可能降速")}"` : "")}>${cur}${max}</span>`
        + (lk.degraded ? ` ${tag("链路降级", "warn")}` : "");
    }
    const replayHtml = lk && lk.replay_timeout !== null && lk.replay_timeout !== undefined
      ? `<span style="color:${lk.replay_timeout > 0 ? tone("warn") : tone("ok")}">${fmtNum(lk.replay_timeout)}</span>`
      : "—";
    return card(
      c.name || nv.name || "适配器 " + (i + 1),
      kvRows([
        ["PCI 插槽", esc(c.slot || nv.pci || "—")],
        ["PCI ID", esc(c.pci_id || "—")],
        ["驱动", esc(nv.driver || "—")],
        ["显存", nv.mem ? nv.mem + " MB" : "—"],
        ["PCIe 链路", linkHtml],
        ["PCIe Replay（AER）", replayHtml],
        ["显存温度", c.vram && c.vram.value != null
          ? `<span style="color:${tone(tempKind(c.vram.value))}">${
              Math.round(c.vram.value * 10) / 10} °C</span>`
          : `<span style="color:var(--fg-faint)">无传感器</span>`],
        ["核心温度", nv.temp ? `<span style="color:${tone(tempKind(nv.temp))}">${
          nv.temp} °C</span>` : "—"],
        ["利用率", nv.util !== undefined && nv.util !== "" ? nv.util + " %" : "—"],
      ]), { right: tag(nv.mem ? "NVIDIA" : (i === 0 ? "主显示" : "副"),
                       nv.mem ? "cyan" : ""),
            // 单卡（或奇数张）时最后一张横跨两栏，右边不留半格空白
            style: (m.cards.length % 2 && i === m.cards.length - 1)
                   ? "grid-column: 1 / -1" : "" }
    );
  }).join("");
}

/* DCGM 指标表：温度 / 功耗 / 利用率 / 显存 / PCIe 链路与 Replay / NVLink / ECC */
function dcgmTableHtml(dc) {
  if (!dc) return "";
  const title = "DCGM 指标 / NVML 直采（温度 / 功耗 / Replay / 链路）";
  if (!dc.installed) {
    return card(title, note("未检测到 <code>dcgmi</code>，内置 NVML 直采也不可用：" +
      esc(dc.error || "NVIDIA 驱动未就绪") +
      "。如仍需这些指标，可安装 NVIDIA DCGM（<code>datacenter-gpu-manager</code>）" +
      "并启动 <code>nvidia-dcgm</code> 主机引擎；装好驱动后内置 NVML 直采也会自动生效。", ""));
  }
  if (!dc.ready) {
    return card(title, note("已安装 DCGM，但当前读不到指标：" + esc(dc.error || "未知原因"), "warn"));
  }
  const n0 = (v, d) => (v === null || v === undefined) ? "—"
    : (Number(v).toFixed(d === undefined ? 0 : d));
  const rows = (dc.gpus || []).map(g => {
    const v = g.values || g;
    const link = (v.link_gen != null ? "Gen" + v.link_gen : "—")
      + (v.link_width != null ? " x" + v.link_width : "");
    const maxLink = (v.max_link_gen != null || v.max_link_width != null)
      ? ((v.max_link_gen != null ? "Gen" + v.max_link_gen : "—")
         + (v.max_link_width != null ? " x" + v.max_link_width : "")) : "";
    const widthLow = v.max_link_width != null && v.link_width != null
      && Number(v.link_width) < Number(v.max_link_width);
    const genLow = v.max_link_gen != null && v.link_gen != null
      && Number(v.link_gen) < Number(v.max_link_gen);
    // 与 sysfs 口径一致：只有宽度缩水标「降级」；代数降低可能是空闲省电
    const degraded = widthLow;
    const replay = v.replay;
    const replayHtml = replay == null ? "—"
      : `<span style="color:${Number(replay) >= 1000 ? tone("bad")
          : Number(replay) > 0 ? tone("warn") : tone("ok")}">${fmtNum(replay)}</span>`;
    const memTxt = (v.mem_used != null && v.mem_total != null)
      ? `${fmtNum(Math.round(v.mem_used))} / ${fmtNum(Math.round(v.mem_total))} MB`
      : (v.mem_total != null ? fmtNum(Math.round(v.mem_total)) + " MB" : "—");
    const temp = v.temp != null
      ? `<span style="color:${tone(tempKind(Number(v.temp)))}">${n0(v.temp)} °C</span>` : "—";
    return [
      "GPU " + esc(g.gpu),
      temp,
      v.power != null ? n0(v.power, 1) + " W" : "—",
      v.gpu_util != null ? n0(v.gpu_util) + " %" : "—",
      memTxt,
      `<span${degraded ? ` style="color:${tone("warn")}"` : ""}>${link}`
        + (maxLink ? ` <span style="color:var(--fg-faint)">/ 最大 ${maxLink}</span>` : "")
        + (genLow && !degraded
          ? ` <span style="color:var(--fg-faint)" title="链路代数/速率可能因空闲省电降低">速率低于上限</span>` : "")
        + `</span>${degraded ? " " + tag("降级", "warn") : ""}`,
      replayHtml,
      v.nvlink_replay != null ? fmtNum(v.nvlink_replay) : "—",
      (v.ecc_sbe != null || v.ecc_dbe != null)
        ? `${fmtNum(v.ecc_sbe || 0)} / ${fmtNum(v.ecc_dbe || 0)}` : "—",
    ];
  });
  return card(title,
    table([{ t: "GPU", name: true }, { t: "温度", num: true }, { t: "功耗", num: true },
           { t: "利用率", num: true }, { t: "显存已用 / 总量", num: true },
           { t: "PCIe 链路 / 最大" }, { t: "PCIe Replay", num: true },
           { t: "NVLink Replay", num: true }, { t: "ECC SBE/DBE", num: true }], rows)
    + `<div style="font-size:10.5px;color:var(--fg-faint);padding:8px 12px 0">
        数据源：${esc(dc.source || "dcgmi dmon")}${dc.dcgm_error ? "（DCGM 未就绪：" + esc(dc.dcgm_error) + "）" : ""} · 每 5 秒刷新。Replay 计数持续增长通常提示
        链路信号质量或接触问题；链路代数/宽度低于最大值时标为「降级」。</div>`,
    { flush: true });
}

async function pageGpu(main, force) {
  main.innerHTML = loading("正在读取显卡信息…");
  const g = await api("/api/gpu");
  const m = gpuModel(g);

  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">显卡</h1>
        <p class="page-desc">${m.cards.length} 个显示适配器${
          m.nvs.length ? ` · ${m.nvs.length} 块 NVIDIA` : ""}</p></div>
      <div class="actions">${liveBadge()}<button class="btn" id="btnRefresh">刷新</button></div>
    </div>

    ${m.cards.length > 1 ? `<div class="grid g4 mb12" id="gpuStats">${gpuStatHtml(m)}</div>` : ""}

    ${m.cards.length ? `<div class="grid g2" id="gpuCards">${gpuCardsHtml(m)}</div>`
      : empty("未检测到显卡（lspci 不可用或为纯核显服务器）")}

    <div id="gpuDcgm" style="${m.cards.length ? "margin-top:12px" : ""}">${dcgmTableHtml(g.dcgm)}</div>

    ${!m.has_nvidia ? note(`未检测到 <code>nvidia-smi</code>。NVIDIA 卡的实时状态需要专有驱动，
      装好后这里会多出每块卡的显存、温度与利用率。`, "") : ""}
  `;
  $("#btnRefresh").onclick = () => render(true);
  // 每秒刷温度 / 利用率 / 显存：直接重画整块，卡面里其他字段本来也是死的
  if (m.cards.length) {
    mountPoll(() => api("/api/gpu"), d => {
      const mm = gpuModel(d);
      const st = $("#gpuStats");
      if (st) st.innerHTML = gpuStatHtml(mm);
      const cs = $("#gpuCards");
      if (cs) cs.innerHTML = gpuCardsHtml(mm);
      const dg = $("#gpuDcgm");
      if (dg) dg.innerHTML = dcgmTableHtml(d.dcgm);
    });
  }
  await renderGpuChain(main, force);
  // 驱动 / CUDA / gpustress 在上面的「一键就绪」链里已经有了，这里不重复列
  await renderRelatedTools(main, "gpu", "显卡 · 外部工具", force,
    ["NVIDIA 驱动", "CUDA Toolkit", "gpustress"]);
}

/* 显卡页顶部：装驱动 → 重启 → 装 CUDA → 烤机 的一键链。
   几步用的都是同一套安装/运行按钮，这里只把它们按顺序列出来 + 讲清先后。 */
async function renderGpuChain(main, force) {
  let d;
  try { d = await relGetTools(force); } catch (e) { return; }
  const want = ["NVIDIA 驱动", "CUDA Toolkit", "gpustress"];
  const tools = want.map(n => (d.tools || []).find(x => x.name === n)).filter(Boolean);
  if (!tools.length) return;
  const byName = Object.fromEntries(tools.map(x => [x.name, x]));
  const drv = byName["NVIDIA 驱动"] || {};
  const cuda = byName["CUDA Toolkit"] || {};
  const gps = byName["gpustress"] || {};
  const step = (n, title, desc, it) => `
    <div class="chain-step">
      <div class="chain-n">${n}</div>
      <div class="chain-body">
        <div class="chain-title">${esc(title)} ${
          it.not_ready ? '<span class="tag bad">驱动异常</span>'
            : it.blocked_by ? `<span class="tag warn" title="${esc(it.why_not || "")}">等驱动</span>`
            : it.installed ? '<span class="tag ok">已就绪</span>'
            : '<span class="tag">待安装</span>'}</div>
        <div class="chain-desc">${desc}</div>
        <div class="acts">${toolActsFor(it)}</div>
      </div>
    </div>`;
  const box = document.createElement("div");
  box.innerHTML = `
    <div class="card gpu-chain">
      <div class="card-head"><span class="card-title">GPU 一键就绪 · 驱动 → CUDA → 烤机</span></div>
      <div class="card-body">
        <div class="chain-note">按顺序来：<b>① 装驱动 → 重启机器</b> → <b>② 装 CUDA（可选，编 CUDA 外部工具才需要）</b> →
          <b>③ 运行内嵌 gpustress（内置，装完驱动就能跑）</b>。
          每台机器的安装/运行都要输一次 sudo 密码（仅本次页面有效）。驱动装完<b>必须重启</b>才会生效；
          没有 NVIDIA 显卡的机器装驱动会失败，属正常。</div>
        ${step(1, "安装 NVIDIA 驱动",
          drv.not_ready
            ? "检测到显卡，但驱动没在正常工作 —— 点「安装」自动选推荐版本重装，装完重启。"
            : "ubuntu-drivers 自动挑推荐驱动、编译内核模块；装完重启生效。", drv)}
        ${step(2, "安装 CUDA Toolkit",
          "装发行版源里的 CUDA（含 nvcc），编译 CUDA 外部工具时用得到；内嵌 gpustress 不需要它。", cuda)}
        ${step(3, "运行内嵌 gpustress 烤机",
          `已随 hwbox 内置的 Linux 版 gpustress：不需要 CUDA Toolkit，驱动就绪就能跑；这里一键跑 60 秒算力烤机（带 CPU 逐位校验）。完整模式 / 时长 / 负载选择去 <a href="#stress">压力测试页</a> 的 gpustress 面板。`, gps)}
      </div>
    </div>
    ${relConsoleHtml()}
  `;
  while (box.firstChild) main.appendChild(box.firstChild);
  relBind(main);
  if (toolLog) relShowLog(toolLogTitle, toolLog, toolLogState);
}

/* ============================================================
   页面：传感器
   ============================================================ */
/* ---- 传感器：4 张数字卡 + 四张读数表，每秒重画 ---- */
function sensorBodyHtml(s) {
  const grp = s.groups || {};
  const temps = grp.temp || [], fans = grp.fan || [];
  const volts = grp.in || [], pows = grp.power || [];

  const rowsHtml = (arr, fmt, unit) => arr.length ? arr.map(it => {
    let color = "";
    if (it.kind === "temp") color = tone(tempKind(it.value));
    const val = fmt(it.value);
    return `<div class="sensor-row">
      <span class="nm" title="${esc(it.chip + " " + it.label)}">${esc(it.chip)} · ${esc(it.label)}</span>
      <span class="vl" style="${color ? "color:" + color : ""}">${val}</span>
      <span class="u">${esc(unit || it.unit)}</span></div>`;
  }).join("") : empty("暂无数据");

  const num1 = v => (v === null || v === undefined) ? "—" : v.toFixed(1);
  const num0 = v => (v === null || v === undefined) ? "—" : Math.round(v);
  const num3 = v => (v === null || v === undefined) ? "—" : v.toFixed(3);

  const maxTemp = temps.length ? Math.max(...temps.map(t => t.value)) : null;

  return `
    <div class="grid g4 mb12">
      ${stat("处理器温度", s.cpu_temp ? s.cpu_temp.toFixed(0) : "—", s.cpu_temp ? "°C" : "",
             s.cpu_temp ? "实时" : "未暴露", s.cpu_temp ? tone(tempKind(s.cpu_temp)) : "")}
      ${stat("温度传感器", temps.length, "路", maxTemp ? "最高 " + maxTemp.toFixed(0) + "°C" : "无数据")}
      ${stat("风扇", fans.length, "路", fans.length ? "有转速数据" : "无风扇数据")}
      ${stat("电压 / 功耗", `${volts.length} / ${pows.length}`, "路", "hwmon 采集")}
    </div>

    <div class="grid g2 top sensor-grid">
      <div>${card("温度", `<div class="sensor-scroll">${rowsHtml(temps, num1, "°C")}</div>`)}</div>
      <div>
        ${card("风扇转速", rowsHtml(fans, num0, "RPM"))}
        ${card("电压", rowsHtml(volts, num3, "V"))}
        ${card("功耗", rowsHtml(pows, num1, "W"))}
      </div>
    </div>`;
}

async function pageSensors(main) {
  main.innerHTML = loading("正在读取传感器…");
  const s = await api("/api/sensors");
  const total = (s.items || []).length;

  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">传感器</h1>
        <p class="page-desc">数据来自内核 hwmon 子系统，共 ${total} 个读数 · 每秒刷新</p></div>
      <div class="actions">${liveBadge()}<button class="btn" id="btnRefresh">刷新</button></div>
    </div>

    <div id="sensorBody">${sensorBodyHtml(s)}</div>

    ${total === 0 ? note(`没有读到任何 hwmon 传感器。先加载内核模块：
      <code>sudo modprobe coretemp</code>（Intel）或 <code>sudo modprobe k10temp</code>（AMD），
      也可安装 <code>lm-sensors</code> 后执行 <code>sudo sensors-detect</code>。`, "warn") : ""}
  `;
  $("#btnRefresh").onclick = () => render(true);
  mountPoll(() => api("/api/sensors"), dd => {
    const box = $("#sensorBody");
    if (!box) return;
    // 重画会重建 DOM，滚动条会回顶；先记住位置，画完再放回去
    const sc = box.querySelector(".sensor-scroll");
    const top = sc ? sc.scrollTop : 0;
    box.innerHTML = sensorBodyHtml(dd);
    const ns = box.querySelector(".sensor-scroll");
    if (ns) ns.scrollTop = top;
  });
}

/* ============================================================
   页面：网络
   ============================================================ */
/* ---- 网络：接口表每秒重画，收发速率由相邻两次采样的差值算 ---- */
let _netPrev = null;

function netRates(list) {
  const now = Date.now();
  const out = {};
  if (_netPrev && now - _netPrev.ts >= 200) {
    const dt = (now - _netPrev.ts) / 1000.0;
    list.forEach(i => {
      const p = _netPrev.rx[i.name];
      if (p == null) return;
      out[i.name] = {
        rx: Math.max(0, (i.rx - p) / dt),
        tx: Math.max(0, (i.tx - _netPrev.tx[i.name]) / dt),
      };
    });
  }
  _netPrev = {
    ts: now,
    rx: Object.fromEntries(list.map(i => [i.name, i.rx])),
    tx: Object.fromEntries(list.map(i => [i.name, i.tx])),
  };
  return out;
}

function fmtRate(bps) {
  if (bps == null) return "—";
  const u = ["B/s", "KB/s", "MB/s", "GB/s"];
  let v = bps, i = 0;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return (v >= 100 || i === 0 ? Math.round(v) : v.toFixed(1)) + " " + u[i];
}

function netBodyHtml(n, rates) {
  const list = n.ifaces || [];
  const up = list.filter(i => i.state === "up");
  const speedCell = i => {
    if (i.speed) return i.speed + " Mb/s";
    const why = i.state === "up"
      ? "无线 / 虚拟网卡一般不报协商速率，实际速率随频段、信道、客户端变"
      : "接口是 down，没有协商速率";
    return `<span style="color:var(--fg-faint);cursor:help" title="${esc(why)}">—</span>`;
  };
  const flow = (i, dir) => {
    const r = (rates[i.name] || {})[dir];
    const total = fmtBytes(i[dir] || 0);
    return `<span class="flow"><b>${fmtRate(r)}</b><i>共 ${total}</i></span>`;
  };
  const pcieCell = i => {
    const p = i.pcie;
    if (!p || (!p.link_speed && !p.link_width)) {
      return i.pci ? `<span style="color:var(--fg-mute)">${esc(i.pci)}</span>` : "—";
    }
    const link = `${esc(p.link_speed || "—")}${p.link_width ? " x" + esc(p.link_width) : ""}`;
    const warn = p.degraded;
    return `<span${warn ? ` style="color:${tone("warn")}" title="${esc(p.degraded_reason || "链路降速/降宽")}"` : ""}>${link}</span>`
      + (warn ? " " + tag("降级", "warn") : "")
      + (i.pci ? `<div style="font-size:10px;color:var(--fg-faint)">${esc(i.pci)}</div>` : "");
  };
  return `
    <div class="grid g4 mb12">
      ${stat("接口总数", list.length, "个", "不含 loopback")}
      ${stat("已启用", up.length, "个", "operstate = up")}
      ${stat("总接收", fmtBytes(list.reduce((a, i) => a + (i.rx || 0), 0)), "", "自开机累计")}
      ${stat("总发送", fmtBytes(list.reduce((a, i) => a + (i.tx || 0), 0)), "", "自开机累计")}
    </div>

    ${card("接口列表", table(
      [{ t: "接口", name: true }, { t: "状态" }, { t: "速率", num: true }, { t: "驱动" },
       { t: "PCIe 链路" }, { t: "MAC" }, { t: "IPv4" }, { t: "接收", num: true },
       { t: "发送", num: true }],
      list.map(i => [
        i.name,
        i.state === "up" ? tag("UP", "ok") : tag((i.state || "down").toUpperCase(), "warn"),
        speedCell(i),
        i.driver || "—",
        pcieCell(i),
        i.mac || "—",
        (i.ipv4 || []).join(", ") || "—",
        flow(i, "rx"), flow(i, "tx"),
      ])), { flush: true })}

    <p style="margin:10px 2px 0;font-size:11px;color:var(--fg-faint);line-height:1.7">
      「速率」是 ethtool 的链路协商速率（有线口 up 才有）；表格右侧两列上行是每秒实测吞吐，
      由相邻两次采样的字节差算出，下行是累计值。</p>`;
}

async function pageNet(main, force) {
  main.innerHTML = loading("正在读取网卡…");
  const n = await api("/api/net");
  const list = n.ifaces || [];
  const up = list.filter(i => i.state === "up");

  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">网络</h1>
        <p class="page-desc" id="netDesc">${list.length} 个接口 · ${up.length} 个已启用</p></div>
      <div class="actions">${liveBadge()}<button class="btn" id="btnRefresh">刷新</button></div>
    </div>

    <div id="netBody">${netBodyHtml(n, netRates(list))}</div>

    ${card("网卡吞吐测试（内置，不依赖 iperf）", `
      <div class="row" style="gap:12px;flex-wrap:wrap;align-items:flex-end">
        <label class="fld" style="flex:1 1 160px;min-width:140px">对端地址
          <input class="inp" id="nicHost" placeholder="192.168.1.20"></label>
        <label class="fld" style="flex:0 0 86px">端口
          <input class="inp" id="nicPort" type="number" min="1" max="65535"
                 value="${esc(n.bw_port || 5201)}"></label>
        <label class="fld" style="flex:0 0 82px">时长(秒)
          <input class="inp" id="nicSec" type="number" min="1" max="120" value="5"></label>
        <label class="fld" style="flex:0 0 120px">出口网卡
          <select class="inp" id="nicIface"><option value="">自动</option>${
            up.map(i => `<option value="${esc(i.name)}">${esc(i.name)}</option>`).join("")}</select></label>
        <button class="btn primary" id="btnNicRun" type="button">开始测速</button>
        <button class="btn danger" id="btnNicCancel" type="button" hidden>取消</button>
      </div>
      <div id="nicOut" style="margin-top:10px">${note(
        `测速需要在对端机器运行 <code>hwbox --bw-server</code>（默认监听 5201）；` +
        `本机自测可另开终端运行同一命令，对端地址填 <code>127.0.0.1</code>。`, "")}</div>
    `, { style: "margin-top:12px" })}

    ${(n.users || []).length ? card("登录用户", table(
      [{ t: "会话", name: true }], (n.users || []).map(u => [esc(u)])
    ), { flush: true, style: "margin-top:12px" }) : ""}
  `;
  $("#btnRefresh").onclick = () => render(true);

  const nicOut = $("#nicOut");
  let nicJobId = null;
  const nicCancel = $("#btnNicCancel");
  nicCancel.onclick = () => {
    if (!nicJobId) return;
    fetch("/api/job/cancel", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: nicJobId }) }).catch(() => {});
  };
  $("#btnNicRun").onclick = async () => {
    const host = ($("#nicHost").value || "").trim();
    if (!host) { toast("请填写对端地址（运行 hwbox --bw-server 的机器）", "warn"); return; }
    const body = {
      host: host,
      port: Number($("#nicPort").value || n.bw_port || 5201),
      seconds: Number($("#nicSec").value || 5),
      iface: $("#nicIface").value || "",
    };
    const btn = $("#btnNicRun");
    btn.disabled = true; btn.textContent = "测速中…";
    nicCancel.hidden = false;
    nicOut.innerHTML = loading("正在连接 " + host + ":" + body.port + " …");
    try {
      const r = await fetch("/api/job/nic", { method: "POST",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const jr = await r.json();
      if (jr.error) throw new Error(jr.error);
      nicJobId = jr.job.id;
      const snap = await pollJob(nicJobId, s2 => {
        nicOut.innerHTML = `<div class="row" style="gap:12px;padding:6px 0">
          ${bar((s2.progress || 0) * 100, "")}
          <span class="mono" style="font-size:11px;color:var(--fg-mute);flex:1 1 auto">
            ${esc(s2.message || "测速中…")}</span></div>`;
      });
      if (snap.state === "done" && snap.result && !snap.result.cancelled) {
        const d2 = snap.result;
        nicOut.innerHTML = `<div class="grid g4" style="gap:8px">
          ${stat("吞吐", Number(d2.gbps || 0).toFixed(2), "Gbps",
                 `${esc(d2.host)}:${esc(d2.port)}`, "#29d3e8")}
          ${stat("发送速率", Math.round(d2.mb_s || 0), "MB/s", "客户端 → 服务端")}
          ${stat("发送量", fmtBytes(d2.bytes || 0), "", `时长 ${esc(d2.seconds)} s`)}
          ${stat("连接耗时", d2.connect_ms != null ? d2.connect_ms : "—", "ms",
                 d2.iface ? "出口 " + esc(d2.iface)
                   : (d2.bind_ip ? "源 " + esc(d2.bind_ip) : "自动出口"))}
        </div>${d2.error_tail ? note(esc(d2.error_tail), "warn") : ""}`;
      } else if (snap.state === "error") {
        nicOut.innerHTML = note("测速失败：" + esc(snap.error || "未知错误")
          + `<br><span style="color:var(--fg-faint)">请确认对端已运行 <code>hwbox --bw-server</code>，端口未被防火墙拦截。</span>`, "bad");
      } else {
        nicOut.innerHTML = note(snap.state === "cancelled" ? "已取消。" : "测速未完成", "warn");
      }
    } catch (err) {
      nicOut.innerHTML = note("测速失败：" + esc(err.message), "bad");
    }
    nicJobId = null;
    nicCancel.hidden = true;
    btn.disabled = false; btn.textContent = "开始测速";
  };
  mountPoll(() => api("/api/net"), d => {
    const box = $("#netBody");
    if (!box) return;
    const ifs = d.ifaces || [];
    box.innerHTML = netBodyHtml(d, netRates(ifs));
    const ds = $("#netDesc");
    if (ds) {
      ds.textContent = `${ifs.length} 个接口 · ${ifs.filter(i => i.state === "up").length} 个已启用`;
    }
  });
  await renderRelatedTools(main, "net", "网络 · 外部工具", force);
}

/* ============================================================
   页面骨架：状态监控（只读）→ 测试操作（可编辑）→ 日志与结果
   测试类页面统一套这三段：上面只放看的数据，中间只放能点的东西，
   下面才是过程日志和跑完的报告，三块互不混。
   ============================================================ */
const MODE_KEY = "hwbox-mode";

function uiMode() {
  try { return localStorage.getItem(MODE_KEY) === "deep" ? "deep" : "fast"; }
  catch (e) { return "fast"; }
}

function modeSeg() {
  const m = uiMode();
  return `<div class="seg" id="modeSeg" title="快速验收：只看结论与是否告警；深度调试：开放全部参数、原始数值与完整日志">
    <button data-m="fast"${m === "fast" ? ' class="on"' : ""}>快速验收</button>
    <button data-m="deep"${m === "deep" ? ' class="on"' : ""}>深度调试</button></div>`;
}

function bindMode(main) {
  main.classList.toggle("deep", uiMode() === "deep");
  const box = $("#modeSeg");
  if (!box) return;
  $$("button", box).forEach(b => {
    b.onclick = () => {
      try { localStorage.setItem(MODE_KEY, b.dataset.m); } catch (e) {}
      render();
    };
  });
}

function secHead(no, title, sub, right) {
  return `<div class="sec-h"><span class="sec-n">${no}</span>
    <div class="sec-t"><b>${esc(title)}</b>${sub ? `<i>${esc(sub)}</i>` : ""}</div>
    ${right ? `<div class="sec-r">${right}</div>` : ""}</div>`;
}

/* ---------- 只读状态条 ---------- */
let _liveTimer = 0;
function stopLive() {
  if (_liveTimer) { clearInterval(_liveTimer); _liveTimer = 0; }
}

function liveTile(k, v, unit, sub, kind, pct) {
  const col = kind ? tone(kind) : "var(--fg)";
  return `<div class="live-tile">
    <div class="k">${esc(k)}</div>
    <div class="v" style="color:${col}">${v}<small>${esc(unit || "")}</small></div>
    <div class="s">${esc(sub || "")}</div>
    ${pct === null || pct === undefined ? "" : bar(pct, kind === "ok" ? "" : kind)}
  </div>`;
}

function liveTiles(d) {
  const g = (d.gpu && d.gpu[0]) || null;
  const cpu = d.cpu, t = d.temp, mem = d.mem, ld = d.load;
  const cores = (d.cores || []).length;
  return [
    liveTile("CPU 占用", cpu == null ? "—" : cpu.toFixed(0), "%",
             cores ? cores + " 线程" : "", cpu == null ? "" : usageKind(cpu), cpu),
    liveTile("封装温度", t == null ? "—" : t.toFixed(0), "°C",
             t == null ? "未暴露" : (t >= 85 ? "偏热" : "正常"),
             t == null ? "" : tempKind(t), t == null ? null : Math.min(100, t)),
    liveTile("实时频率", d.freq_mhz ? (d.freq_mhz / 1000).toFixed(2) : "—", "GHz",
             "当前运行频率"),
    liveTile("内存占用", mem == null ? "—" : mem.toFixed(0), "%",
             "已用 / 总量", mem == null ? "" : usageKind(mem), mem),
    liveTile("系统负载", ld == null ? "—" : ld.toFixed(2), "",
             "1 分钟均值"),
    liveTile("显卡温度", g && g.temp != null ? String(Math.round(g.temp)) : "—", "°C",
             g ? (g.util != null ? "占用 " + g.util + "%" : "nvidia-smi") : "无 NVIDIA 驱动",
             g && g.temp != null ? tempKind(g.temp) : ""),
  ].join("");
}

async function mountLive(id) {
  const host = $("#" + id);
  if (!host) return;
  stopLive();
  let busy = false;
  const tick = async () => {
    if (busy || document.hidden) return;
    busy = true;
    try { host.innerHTML = liveTiles(await api("/api/live")); }
    catch (e) { /* 一次拉不到就留着上一秒的数，不闪 */ }
    busy = false;
  };
  await tick();
  _liveTimer = setInterval(tick, 1000);
}

/* ---------- 日志：自动滚动 / 清空 / 导出 / 错误标红 ---------- */
const LOGS = {};

function logLineHtml(l) {
  const hh = l.t.toLocaleTimeString("zh-CN", { hour12: false });
  return `<div class="ln${l.level ? " " + l.level : ""}"><span class="ts">${hh}</span>`
    + `<span class="tx">${esc(l.text)}</span></div>`;
}

/* bare = 只要日志框（外面已经有分区标题时用，免得两个标题叠一起） */
function logCard(id, title, hint, opt) {
  opt = opt || {};
  const st = LOGS[id] || (LOGS[id] = { lines: [] });
  const body = `<div class="logbox" id="${id}" data-empty="${esc(hint || "暂无日志")}">${
    st.lines.map(logLineHtml).join("")}</div>`;
  if (opt.bare) return `<div class="card log-card">${body}</div>`;
  return `<div class="card log-card">
    <div class="card-head"><span class="card-title">${esc(title)}</span>
      <span class="right">${logTools(id)}</span></div>
    ${body}</div>`;
}

/* 行数 + 导出 + 清空：放进分区标题右侧 */
function logTools(id) {
  const st = LOGS[id] || (LOGS[id] = { lines: [] });
  return `<span class="cnt" id="${id}-n">${st.lines.length} 行</span>
    <button class="btn xs ghost" data-log="export" data-id="${id}" title="导出为 txt 文本">导出</button>
    <button class="btn xs ghost" data-log="clear" data-id="${id}" title="清空当前日志">清空</button>`;
}

function logAdd(id, text, level) {
  const st = LOGS[id];
  if (!st || !text) return;
  const lv = level
    || (/错误|失败|异常|拒绝|超时|\berror\b|\bfail|denied|not permitted|cannot|timeout/i.test(text) ? "err" : "");
  const line = { t: new Date(), text: text, level: lv };
  st.lines.push(line);
  const box = $("#" + id);
  if (box) {
    box.insertAdjacentHTML("beforeend", logLineHtml(line));
    box.scrollTop = box.scrollHeight;
  }
  const n = $("#" + id + "-n");
  if (n) n.textContent = st.lines.length + " 行";
}

function downloadText(name, text) {
  try {
    const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 0);
    return true;
  } catch (e) { return false; }
}

/* 日志按钮走事件委托：页面重绘后按钮是新 DOM，绑一次就够 */
document.addEventListener("click", ev => {
  const b = ev.target.closest && ev.target.closest("[data-log]");
  if (!b) return;
  const id = b.dataset.id, st = LOGS[id];
  if (!st) return;
  if (b.dataset.log === "clear") {
    st.lines = [];
    const box = $("#" + id);
    if (box) box.innerHTML = "";
    const n = $("#" + id + "-n");
    if (n) n.textContent = "0 行";
    return;
  }
  const stamp = new Date().toISOString().replace(/[:T]/g, "-").slice(0, 19);
  const text = st.lines.map(l =>
    l.t.toLocaleTimeString("zh-CN", { hour12: false }) + "  " + l.text).join("\n");
  if (downloadText("hwbox-" + id + "-" + stamp + ".txt", text || "（没有日志）"))
    toast("日志已导出", "ok");
  else
    copyToClipboard(text).then(ok => toast(ok ? "下载失败，已复制到剪贴板" : "导出失败", "warn"));
});

/* 图表跳转按钮 */
document.addEventListener("click", ev => {
  const el = ev.target.closest && ev.target.closest("[data-gopage]");
  if (el) go(el.dataset.gopage);
});

/* 后台还有测试在跑就说一声：两个一起跑，分数会互相拖累 */
async function runningBanner(hostId, mine) {
  const host = $("#" + hostId);
  if (!host) return;
  try {
    const d = await api("/api/jobs");
    const jobs = (d.jobs || []).filter(j => j.state === "running" && j.kind !== mine);
    if (!jobs.length) { host.innerHTML = ""; return; }
    const j = jobs[0];
    host.innerHTML = note("已经有一个测试在后台跑：<b>" + esc(j.title) + "</b> · "
      + Math.round((j.progress || 0) * 100) + "% · " + esc(j.message || "")
      + "。同时跑两个会互相拖累成绩，等它结束再开。", "warn");
  } catch (e) { /* 拉不到就当没有 */ }
}

/* ---------- 折线图：左侧刻度 + 底部时间，线只用两条 ---------- */
function sparkChart(series, opt) {
  opt = opt || {};
  const W = 1000, H = 150, padT = 6, padB = 6;
  const innerH = H - padT - padB;
  const yMax = opt.yMax || 100;
  const yMin = opt.yMin || 0;
  const span = Math.max(1, yMax - yMin);
  const yOf = v => padT + innerH * (1 - Math.min(1, Math.max(0, ((v || 0) - yMin) / span)));
  const grid = [0, 0.5, 1].map(f => {
    const y = (padT + innerH * (1 - f)).toFixed(1);
    return `<line x1="0" y1="${y}" x2="${W}" y2="${y}"/>`;
  }).join("");
  const polys = series.map(sr => {
    const n = sr.data.length;
    const pts = sr.data.map((v, i) => {
      const x = (n <= 1 ? W / 2 : W * i / (n - 1)).toFixed(1);
      const y = yOf(v).toFixed(1);
      return x + "," + y;
    });
    const area = sr.fill
      ? `<polygon points="0,${H - padB} ${pts.join(" ")} ${W},${H - padB}"
           fill="${sr.color}" opacity=".09"/>` : "";
    const line = `<polyline points="${pts.join(" ")}" fill="none" stroke="${sr.color}"
      stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/>`;
    return area + line;
  }).join("");
  return `<div class="chart">
    <div class="chart-y"><span>${yMax}</span><span>${Math.round((yMax + yMin) / 2)}</span><span>${yMin}</span></div>
    <div class="chart-main">
      <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">${grid}${polys}</svg>
      <div class="chart-x"><span>${esc(opt.x0 || "0s")}</span>
        <span>${esc(opt.xm || "")}</span><span>现在</span></div>
    </div>
  </div>`;
}

/* ============================================================
   页面：PCIe 拓扑
   ============================================================ */
function pcieLinkCell(d) {
  if (!d.has_link || (!d.link_speed && d.link_width == null)) {
    return `<span style="color:var(--fg-faint)">—</span>`;
  }
  const cur = `${esc(d.link_speed || "—")}${d.link_width ? " x" + d.link_width : ""}`;
  return `<span${d.degraded ? ` style="color:${tone("warn")}"` : ""}>${cur}</span>`;
}

function pcieMaxCell(d) {
  if (!d.max_speed && d.max_width == null) return "—";
  return `${esc(d.max_speed || "—")}${d.max_width ? " x" + d.max_width : ""}`;
}

async function pagePcie(main) {
  main.innerHTML = loading("正在读取 PCIe 拓扑…");
  const d = await api("/api/pcie");
  const devs = d.devices || [];
  const sm = d.summary || {};
  const deL = sm.degraded_list || [];
  const ifaces = d.ifaces || {};
  const links = devs.filter(x => x.has_link);
  const rows = devs.map(x => {
    const indent = Math.min(Number(x.depth) || 0, 5) * 10;
    return [
      `<span class="mono">${esc(x.short || x.bdf)}</span>`,
      esc(x.category_name || x.category || "其他"),
      `<span style="display:inline-block;padding-left:${indent}px">${
        x.driver ? `<span style="color:var(--fg-faint);font-size:10px">${esc(x.driver)}</span> · ` : ""
      }${esc(x.name || "未知设备")}</span>`,
      pcieLinkCell(x),
      pcieMaxCell(x),
      x.replay_timeout != null && x.replay_timeout !== ""
        ? `<span style="color:${Number(x.replay_timeout) > 0 ? tone("warn") : ""}">${fmtNum(x.replay_timeout)}</span>`
        : "—",
      x.degraded ? `<span title="${esc(x.degraded_reason || "")}">${tag("降级", "warn")}</span>`
        : (x.speed_reduced
          ? `<span title="${esc(x.speed_note || "速率低于上限，空闲省电也可能降速")}">${tag("速率低于上限", "")}</span>`
          : (x.has_link ? tag("正常", "ok") : "—")),
    ];
  });
  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">PCIe 拓扑</h1>
        <p class="page-desc">来自 sysfs 的 PCIe 设备树与链路状态 · 共 ${devs.length} 个设备</p></div>
      <div class="actions"><button class="btn" id="btnRefresh">重新枚举</button></div>
    </div>

    <div class="grid g4 mb12">
      ${stat("PCIe 设备", devs.length, "个", "sysfs 枚举")}
      ${stat("带链路设备", links.length, "个", "有 current_link_*")}
      ${stat("链路降级", sm.degraded || 0, "个",
             sm.degraded ? "协商宽度低于最大值"
               : (sm.speed_reduced ? sm.speed_reduced + " 个速率低于上限（可能省电）" : "全部正常"),
             (sm.degraded || 0) > 0 ? tone("warn") : "")}
      ${stat("显卡 / 网卡", `${sm.gpus || 0} / ${sm.nics || 0}`, "",
             "GPU / NIC 数量")}
    </div>

    ${deL.length ? note("发现 PCIe 链路降级：<b>" + deL.slice(0, 4).map(x =>
        `${esc(x.bdf)} ${esc(x.name || "")}（${esc(x.reason || "降级")}）`).join("；")
      + (deL.length > 4 ? ` 等 ${deL.length} 项` : "") + "</b>", "warn") : ""}

    ${card("设备与链路", devs.length ? table(
      [{ t: "BDF", name: true }, { t: "类别" }, { t: "名称 / 驱动" }, { t: "当前链路" },
       { t: "最大链路" }, { t: "AER Replay", num: true }, { t: "状态" }],
      rows) : empty("没有读到 PCIe 设备（非 Linux 或无 sysfs 权限）"), { flush: true })}

    ${Object.keys(ifaces).length ? card("网卡接口 → PCI 地址", kvRows(
      Object.keys(ifaces).sort().map(k => [k, `<span class="mono">${esc(ifaces[k] || "—")}</span>`])
    ), { style: "margin-top:12px" }) : ""}

    ${note(`「最大链路」取自设备 max_link_speed / max_link_width，低于最大值会标为降级；
      「AER Replay」来自 /sys/bus/pci/devices/&lt;BDF&gt;/aer_dev_correctable 的 Replay Timer Timeout 计数，
      持续增长通常提示信号完整性或接触问题。`, "")}
  `;
  $("#btnRefresh").onclick = () => render(true);
}

/* ============================================================
   页面：一键验收
   ============================================================ */
function acceptPill(st) {
  const m = { pass: ["通过", "ok"], warn: ["注意", "warn"], fail: ["失败", "bad"], skip: ["跳过", ""] };
  const x = m[st] || [st || "—", ""];
  return `<span class="tag ${x[1]}">${esc(x[0])}</span>`;
}

function acceptResultHtml(r) {
  if (!r || !r.items) return empty("还没有验收记录，点击上面的「开始一键验收」");
  const ov = { pass: ["通过", "ok"], warn: ["有注意项", "warn"], fail: ["未通过", "bad"],
               incomplete: ["部分完成", "warn"] }[r.overall]
    || [r.overall || "—", ""];
  const rows = (r.items || []).map(it => {
    const metrics = (it.metrics || []).map(m =>
      `<span class="tag" style="margin:2px 4px 2px 0">${esc(m.label)} ${esc(m.value)}</span>`).join("");
    return [
      `<b>${esc(it.name)}</b>`,
      acceptPill(it.status),
      esc(it.summary || "") + (metrics ? `<div style="margin-top:4px">${metrics}</div>` : ""),
      it.duration != null ? it.duration + " s" : "—",
    ];
  });
  const rp = r.report || {};
  const files = [];
  if (rp.txt) files.push(`<div style="font-size:10.5px;color:var(--fg-faint)">文本：<span class="mono">${esc(rp.txt)}</span></div>`);
  if (rp.html) files.push(`<div style="font-size:10.5px;color:var(--fg-faint)">HTML：<span class="mono">${esc(rp.html)}</span></div>`);
  if (r.report_error) files.push(`<div style="font-size:10.5px;color:${tone("warn")}">报告生成失败：${esc(r.report_error)}</div>`);
  return `
    <div class="row" style="gap:12px;flex-wrap:wrap;align-items:center;margin-bottom:10px">
      <span class="tag ${ov[1]}">${esc(ov[0])}</span>
      <b style="font-size:13px">${esc(r.summary || "")}</b>
      <span style="font-size:11px;color:var(--fg-faint)">${esc(r.time || "")}${
        r.elapsed != null ? " · 用时 " + r.elapsed + " s" : ""}</span>
      <span style="margin-left:auto;display:flex;gap:8px;flex-wrap:wrap">
        <a class="btn xs" href="/api/report/html" target="_blank" rel="noopener">打开完整报告</a>
        <a class="btn xs" href="/api/report/html?download=1">下载 HTML</a>
        <a class="btn xs" href="/api/report/pdf">下载 PDF</a>
      </span>
    </div>
    ${table([{ t: "项目", name: true }, { t: "结果" }, { t: "摘要 / 指标" }, { t: "耗时", num: true }], rows)}
    ${files.length ? `<div style="margin-top:8px">${files.join("")}</div>` : ""}`;
}

function acceptResultsTable(results) {
  const list = (results || []).filter(x => x.kind !== "acceptance").slice(0, 8);
  const lvTag = lv => lv === "bad" ? tag("异常", "bad") : lv === "warn" ? tag("注意", "warn") : tag("正常", "ok");
  if (!list.length) {
    return empty("暂无单项测试记录（跑分、压力、硬盘测速、GPU 烤机、网卡测速后会汇总到这里）");
  }
  return table([{ t: "测试", name: true }, { t: "结果" }, { t: "摘要" }, { t: "时间" }],
    list.map(x => [esc(x.title || x.kind), lvTag(x.level), esc(x.summary || ""), esc(x.time || "")]));
}

async function pageAcceptance(main) {
  main.innerHTML = loading("正在读取验收记录…");
  const d = await api("/api/acceptance");
  let latest = d.latest;

  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">一键验收</h1>
        <p class="page-desc">依次执行 CPU / 内存 / 硬盘 / GPU（含 FP8/BF16 跑分）/ PCIe / DCGM / 网卡，
          自动生成文本与 HTML 验收报告，结果同步写入检测报告</p></div>
      <div class="actions"><button class="btn" id="btnAcRefresh">刷新记录</button></div>
    </div>

    ${card("验收任务", `
      <div class="row" style="gap:10px;flex-wrap:wrap;align-items:center">
        <button class="btn primary" id="btnAcRun" type="button">开始一键验收</button>
        <button class="btn danger" id="btnAcCancel" type="button" hidden>取消</button>
        <span style="font-size:11px;color:var(--fg-faint)">
          默认约 15 秒（CPU 1s / 内存 0.8s / 磁盘 64MB / GPU 5s / 网卡不测）</span>
      </div>
      <details style="margin-top:10px">
        <summary style="cursor:pointer;font-size:11.5px;color:var(--fg-mute);user-select:none">高级参数（网卡打流对端、磁盘大小、GPU 时长）</summary>
        <div class="form-grid" style="margin-top:10px">
          <label class="fld">网卡测速对端
            <input class="inp" id="acPeer" placeholder="留空则跳过吞吐测试"></label>
          <label class="fld">对端端口
            <input class="inp" id="acPort" type="number" min="1" max="65535" value="5201"></label>
          <label class="fld">网卡时长(秒)
            <input class="inp" id="acNicSec" type="number" min="1" max="60" value="5"></label>
          <label class="fld">出口网卡
            <input class="inp" id="acIface" placeholder="自动（可留空）"></label>
          <label class="fld">磁盘测试大小(MB)
            <input class="inp" id="acDiskMb" type="number" min="16" max="1024" value="64"></label>
          <label class="fld">GPU 烤机时长(秒)
            <input class="inp" id="acGpuSec" type="number" min="1" max="120" value="5"></label>
          <label class="fld">CPU 时长(秒)
            <input class="inp" id="acCpuSec" type="number" min="0.5" max="10" step="0.5" value="1"></label>
          <label class="fld">内存时长(秒)
            <input class="inp" id="acMemSec" type="number" min="0.3" max="10" step="0.1" value="0.8"></label>
        </div>
        <div style="font-size:10.5px;color:var(--fg-faint);margin-top:6px">
          网卡测速需对端运行 <code>hwbox --bw-server</code>；GPU 项需要 NVIDIA 驱动与内置 gpustress。</div>
      </details>
      <div id="acProg" style="margin-top:10px"></div>
    `)}

    <div class="card" style="margin-top:12px">
      <div class="card-head"><span class="card-title">最近一次验收</span></div>
      <div class="card-body" id="acResult">${acceptResultHtml(latest)}</div>
    </div>

    <div class="card" style="margin-top:12px">
      <div class="card-head"><span class="card-title">最近单项测试结果</span>
        <span class="right" style="font-size:10.5px;color:var(--fg-faint)">跑分 / 压力 / 硬盘 / GPU / 网卡自动记录</span></div>
      <div class="card-body flush" id="acHistory">${acceptResultsTable(d.results)}</div>
    </div>
  `;

  let acJobId = null;
  const acCancel = $("#btnAcCancel");
  acCancel.onclick = () => {
    if (!acJobId) return;
    fetch("/api/job/cancel", { method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: acJobId }) }).catch(() => {});
  };
  const loadLatest = async () => {
    const dd = await api("/api/acceptance");
    latest = dd.latest;
    $("#acResult").innerHTML = acceptResultHtml(latest);
    $("#acHistory").innerHTML = acceptResultsTable(dd.results);
  };
  $("#btnAcRefresh").onclick = () => loadLatest()
    .then(() => toast("已刷新", "ok")).catch(e => toast("刷新失败：" + e.message, "bad"));

  $("#btnAcRun").onclick = async () => {
    const body = {
      nic_peer: ($("#acPeer").value || "").trim(),
      nic_port: Number($("#acPort").value || 5201),
      nic_seconds: Number($("#acNicSec").value || 5),
      nic_iface: ($("#acIface").value || "").trim(),
      disk_mb: Number($("#acDiskMb").value || 64),
      gpu_seconds: Number($("#acGpuSec").value || 5),
      cpu_seconds: Number($("#acCpuSec").value || 1),
      mem_seconds: Number($("#acMemSec").value || 0.8),
    };
    const btn = $("#btnAcRun");
    const prog = $("#acProg");
    btn.disabled = true; btn.textContent = "验收中…";
    acCancel.hidden = false;
    prog.innerHTML = loading("正在启动验收…");
    try {
      const r = await fetch("/api/job/acceptance", { method: "POST",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const jr = await r.json();
      if (jr.error) throw new Error(jr.error);
      acJobId = jr.job.id;
      const snap = await pollJob(acJobId, s2 => {
        prog.innerHTML = `<div class="row" style="gap:10px;padding:4px 0">
          ${bar((s2.progress || 0) * 100, "")}
          <span class="mono" style="font-size:11px;color:var(--fg-mute);flex:1 1 auto">
            ${Math.round((s2.progress || 0) * 100)}% · ${esc(s2.message || "…")}</span></div>`;
      });
      if (snap.state === "done" && snap.result && !snap.result.cancelled) {
        latest = snap.result;
        prog.innerHTML = "";
        $("#acResult").innerHTML = acceptResultHtml(latest);
        await loadLatest();
        toast("验收完成：" + (latest.summary || ""),
              latest.overall === "pass" ? "ok"
                : (latest.overall === "fail" ? "bad" : "warn"), 4200);
      } else if (snap.state === "error") {
        prog.innerHTML = note("验收失败：" + esc(snap.error || "未知错误"), "bad");
      } else {
        prog.innerHTML = note(snap.state === "cancelled" ? "验收已取消。" : "验收未完成", "warn");
      }
    } catch (err) {
      prog.innerHTML = note("验收失败：" + esc(err.message), "bad");
    }
    acJobId = null;
    acCancel.hidden = true;
    btn.disabled = false; btn.textContent = "开始一键验收";
  };
}

/* ============================================================
   页面：告警与审计
   ============================================================ */
function alertFormHtml(d) {
  const c = d.config || {};
  const dis = d.can_edit ? "" : " disabled";
  const num = (id, key, label, min, max, step) => `<label class="fld">${esc(label)}
    <input class="inp" id="${id}" type="number" min="${min}" max="${max}"${
      step ? ` step="${step}"` : ""} value="${esc(c[key])}"${dis}></label>`;
  const chk = (id, key, label) => `<label class="chk">
    <input type="checkbox" id="${id}"${c[key] ? " checked" : ""}${dis}> ${esc(label)}</label>`;
  return `
    <div class="form-grid">
      ${num("alInterval", "interval", "巡检间隔(秒)", 5, 3600)}
      ${num("alTempW", "temp_warn", "温度偏高(°C)", 30, 110)}
      ${num("alTempB", "temp_bad", "温度过高(°C)", 35, 120)}
      ${num("alGpuW", "gpu_temp_warn", "GPU 偏高(°C)", 30, 110)}
      ${num("alGpuB", "gpu_temp_bad", "GPU 过高(°C)", 35, 120)}
      ${num("alDiskW", "disk_temp_warn", "硬盘偏高(°C)", 30, 85)}
      ${num("alDiskB", "disk_temp_bad", "硬盘过高(°C)", 35, 95)}
      ${num("alMemW", "mem_warn", "内存占用偏高(%)", 30, 100)}
      ${num("alMemB", "mem_bad", "内存占用过高(%)", 30, 100)}
      ${num("alDiskUse", "disk_usage_warn", "分区占用过高(%)", 30, 100)}
      ${num("alReplay", "pcie_replay_warn", "PCIe Replay 告警阈值", 1, 1000000)}
      ${chk("alEnabled", "enabled", "启用后台告警巡检")}
      ${chk("alPcieDeg", "pcie_degraded", "PCIe 链路降级告警")}
      ${chk("alNotifyAcc", "notify_acceptance", "验收完成后发送通知")}
      ${chk("alNotifyRec", "notify_recovery", "告警恢复时发送通知")}
      <label class="fld" style="grid-column: span 2">Webhook 地址（POST JSON）
        <input class="inp" id="alWebhook" placeholder="https://example.com/hook"
               value="${esc(c.webhook || "")}"${dis}></label>
    </div>
    ${d.can_edit ? `<div class="row" style="gap:10px;margin-top:12px;flex-wrap:wrap">
      <button class="btn primary" id="btnAlSave" type="button">保存配置</button>
      <button class="btn" id="btnAlTest" type="button">发送测试通知</button>
      <span id="alMsg" style="font-size:11px;color:var(--fg-mute);align-self:center"></span>
    </div>` : note("局域网远程访问为只读：告警配置、webhook 测试与告警确认只能在主机本机页面操作。", "warn")}`;
}

async function pageAlerts(main) {
  main.innerHTML = loading("正在读取告警与审计…");
  const d = await api("/api/alerts");
  const cfg = d.config || {};
  const active = d.active || [];
  const hist = d.history || [];
  const audit = d.audit || [];
  const evName = { firing: "触发", escalated: "升级", resolved: "恢复", ack: "确认", unack: "取消确认" };
  const lvTag = lv => lv === "bad" ? tag("严重", "bad") : lv === "warn" ? tag("注意", "warn")
    : lv === "ok" ? tag("正常", "ok") : tag(lv || "—");
  const fmtTs = ts => {
    if (!ts) return "—";
    try { return new Date(Number(ts) * 1000).toLocaleString("zh-CN", { hour12: false }); }
    catch (e) { return String(ts); }
  };
  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">告警与审计</h1>
        <p class="page-desc">后台按间隔巡检温度 / 内存 / 磁盘 / SMART / PCIe 链路与 Replay，
          触发、升级、恢复都记入历史并可推送 webhook；操作日志在此可查</p></div>
      <div class="actions"><button class="btn" id="btnAlRefresh">刷新</button></div>
    </div>

    <div class="grid g4 mb12">
      ${stat("活跃告警", active.length, "项",
             active.filter(a => !a.acked).length + " 项未确认",
             active.length ? (active.some(a => a.level === "bad") ? tone("bad") : tone("warn")) : "")}
      ${stat("后台巡检", (cfg.enabled && d.background) ? "运行中"
               : (cfg.enabled ? "未启动" : "已停用"), "",
             "每 " + (cfg.interval || 30) + " 秒",
             (cfg.enabled && d.background) ? tone("ok") : tone("mute"))}
      ${stat("历史事件", hist.length, "条", "最近记录")}
      ${stat("Webhook", cfg.webhook ? "已配置" : "未配置", "",
             cfg.webhook ? "通知通道开启" : "仅本页查看")}
    </div>

    ${card("当前活跃告警", active.length ? table(
      [{ t: "级别" }, { t: "告警", name: true }, { t: "详情" }, { t: "开始时间" }, { t: "状态" }],
      active.map(a => [
        lvTag(a.level),
        esc(a.title || a.id),
        esc(a.detail || ""),
        fmtTs(a.since),
        a.acked ? '<span class="tag">已确认</span>'
          : (d.can_edit
              ? `<button class="btn xs" type="button" data-ack="${esc(a.id)}">确认</button>`
              : tag("未确认", "")),
      ])) : empty("当前没有活跃告警"), { flush: true })}

    <div class="card" style="margin-top:12px">
      <div class="card-head"><span class="card-title">告警规则与通知</span>
        <span class="right">${d.can_edit ? tag("本机可编辑", "cyan") : tag("远程只读", "warn")}</span></div>
      <div class="card-body">${alertFormHtml(d)}</div>
    </div>

    <div class="card" style="margin-top:12px">
      <div class="card-head"><span class="card-title">告警历史</span>
        <span class="right" style="font-size:10.5px;color:var(--fg-faint)">最近 ${hist.length} 条 · ~/.local/state/hwbox/alerts.jsonl</span></div>
      <div class="card-body flush">${hist.length ? table(
        [{ t: "时间" }, { t: "事件" }, { t: "级别" }, { t: "告警 / 详情" }, { t: "告警 ID" }],
        hist.map(e => [
          fmtTs(e.ts),
          tag(evName[e.event] || e.event || "—",
              e.event === "resolved" ? "ok"
                : (e.event === "firing" || e.event === "escalated") ? ""
                  : "cyan"),
          lvTag(e.level),
          `<b>${esc(e.title || "")}</b>${e.detail ? `<div style="font-size:10.5px;color:var(--fg-mute)">${esc(e.detail)}</div>` : ""}`,
          `<span class="mono" style="font-size:10px;color:var(--fg-faint)">${esc(e.id || "")}</span>`,
        ])) : empty("暂无告警历史")}</div>
    </div>

    <div class="card" style="margin-top:12px">
      <div class="card-head"><span class="card-title">操作审计</span>
        <span class="right" style="font-size:10.5px;color:var(--fg-faint)">最近 ${audit.length} 条 · ~/.local/state/hwbox/audit.jsonl</span></div>
      <div class="card-body flush">${audit.length ? table(
        [{ t: "时间" }, { t: "操作" }, { t: "详情" }, { t: "来源" }, { t: "结果" }],
        audit.map(a => [
          esc(a.time || fmtTs(a.ts)),
          `<span class="mono">${esc(a.action || "")}</span>`,
          esc(a.detail || ""),
          esc(a.client || "—"),
          a.ok === false ? tag("拒绝/失败", "bad") : tag("成功", "ok"),
        ])) : empty("暂无操作记录")}</div>
    </div>
  `;
  $("#btnAlRefresh").onclick = () => render(true);
  $$("[data-ack]").forEach(b => {
    b.onclick = async () => {
      try {
        const r = await fetch("/api/alerts/ack", { method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: b.dataset.ack, acked: true }) });
        const j = await r.json();
        if (j.error) throw new Error(j.error);
        toast("已确认告警", "ok");
        alarmTick();
        render(true);
      } catch (e) { toast("确认失败：" + e.message, "bad"); }
    };
  });
  if (!d.can_edit) return;
  const msg = $("#alMsg");
  const collect = () => ({
    enabled: $("#alEnabled").checked,
    interval: Number($("#alInterval").value),
    temp_warn: Number($("#alTempW").value),
    temp_bad: Number($("#alTempB").value),
    gpu_temp_warn: Number($("#alGpuW").value),
    gpu_temp_bad: Number($("#alGpuB").value),
    disk_temp_warn: Number($("#alDiskW").value),
    disk_temp_bad: Number($("#alDiskB").value),
    mem_warn: Number($("#alMemW").value),
    mem_bad: Number($("#alMemB").value),
    disk_usage_warn: Number($("#alDiskUse").value),
    pcie_replay_warn: Number($("#alReplay").value),
    pcie_degraded: $("#alPcieDeg").checked,
    notify_acceptance: $("#alNotifyAcc").checked,
    notify_recovery: $("#alNotifyRec").checked,
    webhook: ($("#alWebhook").value || "").trim(),
  });
  $("#btnAlSave").onclick = async () => {
    try {
      const r = await fetch("/api/alerts/config", { method: "POST",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(collect()) });
      const j = await r.json();
      if (j.error) throw new Error(j.error);
      toast("告警配置已保存", "ok");
      alarmTick();
      render(true);
    } catch (e) { toast("保存失败：" + e.message, "bad", 4200); }
  };
  $("#btnAlTest").onclick = async () => {
    msg.style.color = "";
    msg.textContent = "正在发送测试通知…";
    try {
      const r = await fetch("/api/alerts/test-webhook", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ webhook: ($("#alWebhook").value || "").trim() }) });
      const j = await r.json();
      if (j.error) throw new Error(j.error);
      msg.textContent = j.ok ? "测试通知已发送：" + (j.message || "成功")
        : "发送失败：" + (j.message || "未知错误");
      msg.style.color = j.ok ? tone("ok") : tone("bad");
    } catch (e) {
      msg.textContent = "发送失败：" + e.message;
      msg.style.color = tone("bad");
    }
  };
}

/* ============================================================
   页面：综合跑分
   ============================================================ */
function benchIdle() {
  return `<div class="card report"><div class="card-body">
    <div class="row" style="gap:18px">
      ${ring(0, "#2a3446", 108)}
      <div style="min-width:0">
        <div class="rt" style="color:var(--fg-mute)">尚未测试</div>
        <div class="rs">点上面「开始跑分」，约 40 秒后这里给出总分、等级和三个分项；
          其余时间它不会占地方。</div>
      </div>
    </div></div></div>`;
}

function benchVerdict(d) {
  if (d.total >= 1400) return "这台机器算力充足，重负载业务、编译、容器集群都撑得住。";
  if (d.total >= 1000) return "主流水平，常规服务、数据库、虚拟化都没问题。";
  if (d.total >= 650) return "够用，适合轻量 Web、文件服务、定时任务，别指望跑重活。";
  return "偏弱，建议只做代理、下载、备份这类轻负载。";
}

async function pageBench(main) {
  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">综合跑分</h1>
        <p class="page-desc">处理器 · 内存 · 磁盘三项加权，同一基准归一化</p></div>
      <div class="actions">${modeSeg()}</div>
    </div>

    <div id="benchBusy"></div>

    <section class="sec">
      ${secHead(1, "实时状态", "只读 · 每秒刷新", `<span class="ro-tag">只读</span>`)}
      <div class="live-strip" id="benchLive"></div>
    </section>

    <section class="sec">
      ${secHead(2, "测试操作", "参数与启动都在这一段")}
      <div class="ops">
        <div class="ops-grp">
          <span class="ops-k">测试时长</span>
          <div class="seg" id="durSeg">
            <button data-s="1" class="on">快速 · 约 40 秒</button>
            <button data-s="3">标准 · 约 2 分钟</button>
          </div>
        </div>
        <div class="ops-act">
          <button class="btn primary lg" id="btnRun">开始跑分</button>
          <button class="btn danger lg" id="btnStop" style="display:none">停止</button>
        </div>
      </div>
      <div class="adv">
        <div class="ops-grp">
          <span class="ops-k">自定义时长</span>
          <input class="inp" id="secInp" type="number" min="1" max="20" step="1" value="1">
          <span class="dim" style="font-size:11px">
            秒 · 越大越稳也越慢；磁盘项固定写 64 MB 临时文件，测完删除</span>
        </div>
      </div>
    </section>

    <section class="sec">
      ${secHead(3, "结果与报告", "跑完才生成，和运行日志分开",
                `<span id="benchState"></span>`)}
      <div id="benchReport">${benchIdle()}</div>
    </section>

    <section class="sec" id="benchLogSec" style="display:none">
      ${secHead(4, "运行日志", "自动滚动 · 出错标红", logTools("benchLog"))}
      ${logCard("benchLog", "", "点「开始跑分」后这里逐条记录", { bare: true })}
    </section>

    <details class="fold">
      <summary>评分口径与等级对照</summary>
      <div class="fold-body"><div class="grid g2">
        ${card("评分口径", `<div class="kv-rows">
          ${[["处理器", "单核 60% + 多核 40%，再按基准归一"],
             ["总评", "处理器 50% + 内存 25% + 磁盘 25%"],
             ["归一基准", "单核 16M 次/秒、多核 240M 次/秒、内存 48 GB/s（拷贝，读写合计）、磁盘 2 GB/s"],
             ["磁盘项", "顺序读写平均，测的是目标目录所在的文件系统"]].map(([k, v]) =>
            `<div class="kv-row"><span class="k">${k}</span><span class="v">${esc(v)}</span></div>`).join("")}
        </div>`)}
        ${card("等级对照", table(
          [{ t: "总分" }, { t: "等级" }, { t: "典型场景", name: true }],
          [["≥ 1800", tag("旗舰", "ok"), "高并发服务、编译、批处理"],
           ["1400 – 1799", tag("高性能", "ok"), "重负载业务、容器集群"],
           ["1000 – 1399", tag("主流", "blue"), "常见服务、数据库、虚拟化"],
           ["650 – 999", tag("够用", "warn"), "轻量 Web、文件服务、定时任务"],
           ["300 – 649", tag("入门", "warn"), "代理、下载、备份节点"]]), { flush: true })}
      </div></div>
    </details>
  `;

  bindMode(main);
  mountLive("benchLive");
  runningBanner("benchBusy", "bench");

  let dur = 1;
  const setState = html => { const el = $("#benchState"); if (el) el.innerHTML = html; };

  $$("#durSeg button").forEach(b => {
    b.onclick = () => {
      dur = Number(b.dataset.s);
      $$("#durSeg button").forEach(x => x.classList.toggle("on", x === b));
      const inp = $("#secInp"); if (inp) inp.value = String(dur);
    };
  });
  const inp = $("#secInp");
  if (inp) inp.onchange = () => {
    const v = Math.max(1, Math.min(20, Math.round(Number(inp.value) || 1)));
    inp.value = String(v); dur = v;
    $$("#durSeg button").forEach(x => x.classList.toggle("on", Number(x.dataset.s) === v));
  };

  $("#btnRun").onclick = async () => {
    const btn = $("#btnRun"), stop = $("#btnStop"), rep = $("#benchReport");
    btn.disabled = true;
    btn.textContent = "跑分中…";
    stop.style.display = "";
    $("#benchLogSec").style.display = "";
    setState(tag("运行中", "cyan"));
    logAdd("benchLog", "开始跑分 · 时长参数 " + dur + " · 磁盘项写 64 MB 临时文件");
    rep.innerHTML = `<div class="card"><div class="card-body">
      <div class="row"><span class="spin"></span>
        <span class="dim" style="font-size:12px" id="benchStep">准备中…</span>
        <span class="mono" id="benchPct" style="margin-left:auto;font-size:11px;color:var(--fg-mute)">0%</span></div>
      <div id="benchProg" style="margin-top:10px">${bar(0, "")}</div>
      <div class="rs">跑完这里会换成报告卡；过程逐条进下面的日志。</div>
    </div></div>`;

    let lastMsg = "";
    try {
      const r = await fetch("/api/job/bench", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ seconds: dur }) });
      const j = (await r.json()).job;
      S.jobId = j.id;
      stop.onclick = () => {
        fetch("/api/job/cancel", { method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: j.id }) });
        logAdd("benchLog", "已请求停止，等当前子项跑完就退出", "warn");
        stop.disabled = true;
      };
      const snap = await pollJob(j.id, s => {
        const step = $("#benchStep"), pct = $("#benchPct"), prog = $("#benchProg");
        if (step && s.message) step.textContent = s.message;
        if (pct) pct.textContent = Math.round((s.progress || 0) * 100) + "%";
        if (prog) prog.innerHTML = bar((s.progress || 0) * 100, "");
        if (s.message && s.message !== lastMsg) { lastMsg = s.message; logAdd("benchLog", s.message); }
      });

      if (snap.state !== "done") {
        setState(tag("已中断", "warn"));
        logAdd("benchLog", "跑分中断：" + (snap.error || "已取消"), "warn");
        rep.innerHTML = `<div class="card"><div class="card-body">
          ${note("这次没有跑完：" + esc(snap.error || "已取消") + "。重跑一次即可。", "warn")}</div></div>`;
      } else {
        const d = snap.result;
        setState(tag("完成 · 用时 " + snap.elapsed + " 秒", "ok"));
        logAdd("benchLog", "完成：总分 " + d.total + "（" + d.grade + "），用时 " + snap.elapsed + " 秒");
        const max = Math.max(...d.parts.map(p => p.score), 1);
        rep.innerHTML = `<div class="card report"><div class="card-body">
          <div class="row" style="gap:20px;align-items:flex-start">
            ${ring(d.total, tone(d.level), 112)}
            <div style="min-width:0;flex:1">
              <div class="rt" style="color:${tone(d.level)}">${esc(d.grade)} · ${d.total} 分</div>
              <div class="rs">${esc(d.desc || benchVerdict(d))}</div>
              <div class="mono" style="font-size:10.5px;color:var(--fg-faint);margin-top:6px">
                用时 ${snap.elapsed}s · 单核 ${fmtNum(d.raw.cpu_single)} / 多核 ${fmtNum(d.raw.cpu_multi)} ops/s</div>
            </div>
          </div>
          <div class="grid g4" style="gap:10px;margin-top:14px">
            ${stat("单核", fmtNum(d.raw.cpu_single), "ops/s", "单线程整数")}
            ${stat("多核", fmtNum(d.raw.cpu_multi), "ops/s", "全核并行")}
            ${stat("内存带宽", fmtNum(d.raw.mem), "MB/s", "64MB 拷贝 · 读+写")}
            ${stat("磁盘顺序", fmtNum(Math.round((d.raw.disk_write + d.raw.disk_read) / 2)),
                   "MB/s", "读 + 写平均")}
          </div>
          <div style="margin-top:14px;padding-top:12px;border-top:1px solid var(--line-soft)">
            ${d.parts.map(p => barRow(p.name, p.score / max * 100, p.score + " 分",
                p.score >= 1200 ? "ok" : p.score >= 800 ? "" : "warn")).join("")}
          </div>
          <div class="adv" style="margin-top:12px">
            <div class="card-title" style="margin-bottom:6px">原始数值</div>
            ${table([{ t: "项目", name: true }, { t: "实测值", num: true }, { t: "得分", num: true }],
              [["处理器 单核", fmtNum(d.raw.cpu_single) + " ops/s", d.sub[0].score],
               ["处理器 多核", fmtNum(d.raw.cpu_multi) + " ops/s", d.sub[1].score],
               ["内存带宽", fmtNum(d.raw.mem) + " MB/s", d.parts[1].score],
               ["磁盘顺序写", fmtNum(d.raw.disk_write) + " MB/s", "—"],
               ["磁盘顺序读", fmtNum(d.raw.disk_read) + " MB/s", d.parts[2].score],
               ["合计", "", d.total]])}
          </div>
        </div></div>`;
      }
    } catch (err) {
      setState(tag("失败", "bad"));
      logAdd("benchLog", "跑分失败：" + err.message, "err");
      rep.innerHTML = `<div class="card"><div class="card-body">${note("跑分失败：" + esc(err.message), "bad")}</div></div>`;
    }
    btn.disabled = false;
    btn.textContent = "重新跑分";
    stop.style.display = "none";
    stop.disabled = false;
  };
}

/* ============================================================
   内嵌 Linux 版 gpustress：压力测试页的 GPU 烤机面板
   参数与结果走 /api/gpustress 与 /api/job/gpustress；
   界面只负责选模式、时长与负载，日志 / 结果由服务端回传。
   ============================================================ */
function gpPanelHtml(info) {
  const inf = info || {};
  const modes = inf.modes || [];
  const loads = inf.loads || [];
  const gpus = inf.gpus || [];
  const d = inf.defaults || {};
  const ready = !!inf.available && !!inf.ready;
  const readyTag = !inf.available
    ? tag("二进制缺失", "bad")
    : inf.ready ? tag("就绪", "ok") : tag("等驱动", "warn");
  const noteHtml = !inf.available
    ? note(esc(inf.ready_reason || "内置 gpustress 不可用"), "bad")
    : !inf.ready
      ? note(esc(inf.driver_reason || "NVIDIA 驱动没就绪，先按显卡页「GPU 一键就绪」装驱动并重启。"), "warn")
      : "";
  return {
    tagHtml: readyTag,
    body: `
      ${noteHtml}
      <div class="gp-row">
        <div class="ops-grp">
          <span class="ops-k">测试模式</span>
          <div class="seg" id="gpModeSeg">
            ${modes.map(m => `<button type="button" data-m="${esc(m.id)}"${m.id === (d.mode || "stress") ? ' class="on"' : ""}>${esc(m.name)}</button>`).join("")}
          </div>
        </div>
        <div class="ops-grp">
          <span class="ops-k">显卡</span>
          <select class="inp gp-sel" id="gpGpuSel">
            <option value="">全部 GPU（${gpus.length || "自动识别"}）</option>
            ${gpus.map(g => `<option value="${esc(g.index)}">GPU ${esc(g.index)} · ${esc(g.name)}${g.temp ? " · " + esc(g.temp) + "°C" : ""}</option>`).join("")}
          </select>
        </div>
      </div>
      <p class="gp-desc" id="gpModeDesc"></p>
      <div class="gp-row">
        <div class="ops-grp">
          <span class="ops-k">时长</span>
          <div class="seg" id="gpDurSeg">
            <button type="button" data-s="30" class="on">30s</button>
            <button type="button" data-s="60">60s</button>
            <button type="button" data-s="300">5min</button>
            <button type="button" data-s="600">10min</button>
          </div>
          <input class="inp" id="gpSecInp" type="number" min="1" max="86400" step="1" value="${esc(d.seconds || 30)}">
          <span class="dim">秒</span>
        </div>
        <div class="ops-grp">
          <span class="ops-k">显存占用</span>
          <input class="inp" id="gpMemInp" type="number" min="5" max="98" step="1" value="${esc(d.mem || 80)}">
          <span class="dim">%</span>
        </div>
      </div>
      <div class="gp-loads" id="gpLoadsWrap">
        <div class="ops-grp">
          <span class="ops-k">负载</span>
          <div class="gp-chips" id="gpLoadChips">
            ${loads.map(l => `<button type="button" class="gp-chip${(d.loads || []).indexOf(l.id) >= 0 ? " on" : ""}" data-load="${esc(l.id)}" title="${esc(l.name)} · ${esc(l.unit)}">${esc(l.name)}</button>`).join("")}
          </div>
          <span class="dim gp-load-hint" id="gpLoadHint">全选：FP64 按显卡自动决定</span>
        </div>
      </div>
      <div class="gp-foot">
        <button class="btn primary" id="gpRun"${ready ? "" : " disabled"}>开始 GPU 烤机</button>
        <button class="btn danger" id="gpStop" style="display:none">停止</button>
        <span class="dim" id="gpState">未开始</span>
      </div>
      <div id="gpResult" class="gp-result" hidden></div>
      <div class="job-console gp-console" id="gpCon" hidden>
        <div class="jc-top"><span class="jc-dot"></span><b>gpustress 输出</b>
          <span class="jc-state" id="gpConState"></span><span class="jc-grow"></span>
          <button class="btn xs ghost" id="gpConHide">收起</button></div>
        <pre id="gpLog"></pre>
      </div>`,
  };
}

function gpResultHtml(d) {
  d = d || {};
  const gpus = d.gpus || [];
  const ok = d.ok === true;
  const nv = v => (v === null || v === undefined || v === "" || isNaN(Number(v))) ? null : Number(v);
  const fp = (v, n) => {
    const x = nv(v);
    if (x === null || x < 0) return "—";
    return n === 0 ? String(Math.round(x)) : x >= 1000 ? fmtNum(Math.round(x)) : x.toFixed(n == null ? 2 : n);
  };
  const statsFor = g => {
    const mode = d.mode || g.mode;
    if (mode === "memtest") {
      const first = nv(g.first_bad_byte);
      return [
        ["坏字数", fp(g.mem_bad_words, 0), "个"],
        ["首个坏字节", first && first > 0 ? fmtBytes(first) : "—", ""],
        ["测试带宽", fp(g.bw_gbs, 1), "GB/s"],
        ["峰值温度", fp(g.peak_temp_c, 0), "°C"],
      ];
    }
    if (mode === "fill") {
      return [
        ["写带宽", fp(g.bw_gbs, 1), "GB/s"],
        ["最高温度", fp(g.peak_temp_c, 0), "°C"],
        ["最高功耗", fp(g.peak_power_w, 0), "W"],
        ["错误 / 坏字", `${fp(g.errors, 0)} / ${fp(g.mem_bad_words, 0)}`, ""],
      ];
    }
    if (mode === "bench") {
      return [
        ["峰值 FP32", fp(g.best_fp32_tflops), "TFLOPS"],
        ["峰值 FP64", fp(g.best_fp64_tflops), "TFLOPS"],
        ["峰值 INT64", fp(g.best_int64_gops, 1), "GIOPS"],
        ["显存带宽", fp(g.bw_gbs, 1), "GB/s"],
      ];
    }
    return [
      ["FP32", fp(g.tflops_fp32), "TFLOPS"],
      ["INT64", fp(g.gops_int64, 1), "GIOPS"],
      ["显存带宽", fp(g.bw_gbs, 1), "GB/s"],
      ["校验错误", fp(g.errors, 0), "个"],
    ];
  };
  const cards = gpus.map(g => {
    const pass = String(g.verdict || "").toUpperCase() === "PASS";
    const n = g.name || ("GPU " + g.index);
    const temp = nv(g.peak_temp_c), power = nv(g.peak_power_w);
    const cap = nv(g.power_limit_w), capMin = nv(g.power_limit_min_w);
    const capTxt = cap == null ? "" : (capMin != null && capMin !== cap ? `${capMin}~${cap} W` : `${cap} W`);
    const clockTxt = (nv(g.min_clock_mhz) || nv(g.max_clock_mhz))
      ? ` · SM ${fp(g.min_clock_mhz, 0)}~${fp(g.max_clock_mhz, 0)} MHz` : "";
    const thrTxt = ` · 热降频 ${fp(g.thermal_throttle_samples, 0)} / 功耗墙 ${fp(g.power_throttle_samples, 0)} 次采样`;
    const low = [
      ["FP16", nv(g.tflops_fp16), "TFLOPS"], ["BF16", nv(g.tflops_bf16), "TFLOPS"],
      ["TF32", nv(g.tflops_tf32), "TFLOPS"], ["FP8", nv(g.tflops_fp8), "TFLOPS"],
      ["INT8", nv(g.tops_int8), "TOPS"], ["INT4", nv(g.tops_int4), "TOPS"],
    ].filter(x => x[1] != null && x[1] > 0)
     .map(x => `${x[0]} ${x[1].toFixed(2)} ${x[2]}`).join(" · ");
    const fp64skip = (d.mode === "stress") && nv(g.tflops_fp64) != null && nv(g.tflops_fp64) < 0
      ? `<div class="gp-res-line dim">FP64 未参与本次压测（游戏卡 1/64 速率默认跳过，或本次未勾选）</div>` : "";
    const err = g.error_message ? `<div class="gp-res-line bad">${esc(g.error_message)}</div>` : "";
    return `<div class="gp-res-card">
      <div class="gp-res-title">
        <div><b>[${esc(g.index)}] ${esc(n)}</b><span class="dim"> · sm_${esc(g.compute_capability || "?")} · ${esc(g.sm_count == null ? "?" : g.sm_count)} SM · ${fp(g.mem_total_mb, 0)} MB${esc(clockTxt)}</span></div>
        ${tag(pass ? "PASS" : "FAIL", pass ? "ok" : "bad")}
      </div>
      <div class="grid g4 gp-res-stats">${statsFor(g).map(s => stat(s[0], esc(s[1]), s[2] || "")).join("")}</div>
      <div class="gp-res-line">峰值温度 ${temp == null ? "—" : temp.toFixed(0) + "°C"} · 最高功耗 ${power == null ? "—" : power.toFixed(0) + " W"}${capTxt ? "（本次上限 " + capTxt + "）" : ""}${thrTxt} · 错误 ${fp(g.errors, 0)}</div>
      ${low ? `<div class="gp-res-line dim">低精度：${esc(low)}</div>` : ""}
      ${fp64skip}${err}
    </div>`;
  }).join("");
  return `<div class="gp-res-head">
      <div><b>${ok ? "全部 GPU 校验通过" : "存在 FAIL 或异常"}</b>
        <span class="dim"> · ${esc(d.mode_name || d.mode || "")} · ${d.elapsed != null ? esc(d.elapsed) + " 秒" : ""}</span></div>
      ${tag(ok ? "PASS" : "FAIL", ok ? "ok" : "bad")}
    </div>${cards}`;
}

function bindGpPanel(info) {
  const inf = info || {};
  const runBtn = $("#gpRun");
  if (!runBtn) return;
  const stopBtn = $("#gpStop");
  const stateEl = $("#gpState");
  const secInp = $("#gpSecInp");
  const memInp = $("#gpMemInp");
  const gpuSel = $("#gpGpuSel");
  const descEl = $("#gpModeDesc");
  const chips = $$("#gpLoadChips .gp-chip");
  const loadsWrap = $("#gpLoadsWrap");
  const loadHint = $("#gpLoadHint");
  const resBox = $("#gpResult");
  const con = $("#gpCon");
  const logPre = $("#gpLog");
  const conState = $("#gpConState");
  const modes = inf.modes || [];
  const limits = inf.limits || {};
  let mode = (inf.defaults && inf.defaults.mode) || "stress";
  let dur = Number((inf.defaults && inf.defaults.seconds) || 30) || 30;
  let running = false;
  let jobId = "";

  const modeInfo = () => modes.find(x => x.id === mode) || {};
  const selectedLoads = () => chips.filter(b => b.classList.contains("on")).map(b => b.dataset.load);
  function updateLoadHint() {
    if (!loadHint) return;
    const sel = selectedLoads();
    if (sel.length === chips.length && chips.length) loadHint.textContent = "全选：FP64 按显卡自动决定";
    else if (!sel.length) loadHint.textContent = "至少选择一项负载";
    else loadHint.textContent = `已选 ${sel.length}/${chips.length} 项` + (sel.indexOf("fp64") >= 0 ? " · FP64 强制开启" : " · FP64 关闭");
  }
  function syncModeUi() {
    $$("#gpModeSeg button").forEach(b => b.classList.toggle("on", b.dataset.m === mode));
    if (descEl) descEl.textContent = modeInfo().desc || "";
    const loadsOn = mode === "stress" || mode === "bench";
    if (loadsWrap) loadsWrap.classList.toggle("off", !loadsOn);
    chips.forEach(b => { b.disabled = running || !loadsOn; });
    updateLoadHint();
  }
  function setBusy(b) {
    running = b;
    [secInp, memInp, gpuSel].forEach(el => { if (el) el.disabled = b; });
    $$("#gpModeSeg button").forEach(x => { x.disabled = b; });
    $$("#gpDurSeg button").forEach(x => { x.disabled = b; });
    chips.forEach(x => { x.disabled = b || !(mode === "stress" || mode === "bench"); });
    runBtn.disabled = b || !(inf.available && inf.ready);
    runBtn.textContent = b ? "烤机中…" : "开始 GPU 烤机";
    if (stopBtn) { stopBtn.style.display = b ? "" : "none"; stopBtn.disabled = false; }
  }
  function showLog(text, state) {
    if (!con) return;
    con.hidden = false;
    if (conState) conState.textContent = state || "";
    if (logPre) {
      const stick = logPre.scrollHeight - logPre.scrollTop - logPre.clientHeight < 48;
      logPre.textContent = text || "";
      if (stick) logPre.scrollTop = logPre.scrollHeight;
    }
  }

  $$("#gpModeSeg button").forEach(b => {
    b.onclick = () => { if (running) return; mode = b.dataset.m; syncModeUi(); };
  });
  $$("#gpDurSeg button").forEach(b => {
    b.onclick = () => {
      if (running) return;
      dur = Number(b.dataset.s);
      if (secInp) secInp.value = String(dur);
      $$("#gpDurSeg button").forEach(x => x.classList.toggle("on", x === b));
    };
  });
  if (secInp) secInp.onchange = () => {
    const lo = limits.seconds_min || 1, hi = limits.seconds_max || 86400;
    let v = Math.round(Number(secInp.value));
    if (!isFinite(v) || v < lo) v = lo;
    if (v > hi) v = hi;
    secInp.value = String(v);
    dur = v;
    $$("#gpDurSeg button").forEach(x => x.classList.toggle("on", Number(x.dataset.s) === v));
  };
  if (memInp) memInp.onchange = () => {
    let v = Math.round(Number(memInp.value));
    if (!isFinite(v)) v = 80;
    v = Math.max(limits.mem_min || 5, Math.min(limits.mem_max || 98, v));
    memInp.value = String(v);
  };
  chips.forEach(b => {
    b.onclick = () => {
      if (running || b.disabled) return;
      if (b.classList.contains("on") && selectedLoads().length === 1) {
        toast("至少保留一项负载", "warn");
        return;
      }
      b.classList.toggle("on");
      updateLoadHint();
    };
  });
  const hide = $("#gpConHide");
  if (hide) hide.onclick = () => { if (con) con.hidden = true; };
  syncModeUi();

  runBtn.onclick = async () => {
    if (running) return;
    if (!inf.available) { toast(inf.ready_reason || "内置 gpustress 不可用", "bad"); return; }
    if (!inf.ready) { toast(inf.driver_reason || "NVIDIA 驱动没就绪", "warn", 3800); return; }
    const secs = Math.round(Number(secInp.value));
    if (!isFinite(secs) || secs < (limits.seconds_min || 1) || secs > (limits.seconds_max || 86400)) {
      toast(`时长请输入 ${limits.seconds_min || 1}~${limits.seconds_max || 86400} 的整数`, "warn");
      secInp.focus();
      return;
    }
    const mem = Math.round(Number(memInp.value));
    if (!isFinite(mem) || mem < (limits.mem_min || 5) || mem > (limits.mem_max || 98)) {
      toast(`显存占用请输入 ${limits.mem_min || 5}~${limits.mem_max || 98} 的整数`, "warn");
      memInp.focus();
      return;
    }
    if (secs >= 3600) {
      const ok = await ask("长时间 GPU 烤机",
        `将连续压测 ${secs} 秒（${(secs / 3600).toFixed(1)} 小时），请确认散热与供电正常。继续？`,
        "开始烤机");
      if (!ok) return;
    }
    const loadsOn = mode === "stress" || mode === "bench";
    const loads = selectedLoads();
    if (loadsOn && !loads.length) { toast("至少选择一项负载", "warn"); return; }
    const body = {
      mode, seconds: secs, mem,
      gpu: gpuSel && gpuSel.value !== "" ? Number(gpuSel.value) : null,
      loads: loadsOn ? loads : null,
    };
    setBusy(true);
    stateEl.textContent = "正在启动…";
    if (resBox) { resBox.hidden = true; resBox.innerHTML = ""; }
    showLog("", "启动中…");
    try {
      const r = await fetch("/api/job/gpustress", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const jd = await r.json();
      if (!r.ok || !jd.job) throw new Error(jd.error || ("启动失败（HTTP " + r.status + "）"));
      jobId = jd.job.id;
      stopBtn.onclick = () => {
        api("/api/job/cancel", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: jobId }) });
        stateEl.textContent = "正在停止…";
        stopBtn.disabled = true;
        showLog(logPre ? logPre.textContent : "", "正在停止…");
      };
      const snap = await pollJob(jobId, s => {
        if (s.state === "running") {
          const el = Math.floor(s.elapsed || 0);
          stateEl.textContent = `运行中 ${el}s / ${secs}s · ${modeInfo().name || mode}`;
          showLog(s.log || "", `运行中 ${el}s / ${secs}s`);
        }
      }, 500);
      showLog(snap.log || "", snap.state === "done" ? "完成" : snap.state === "cancelled" ? "已停止" : "失败");
      if (snap.state === "done") {
        const res = snap.result || {};
        const ok = res.ok === true;
        stateEl.textContent = ok ? "完成：全部 PASS" : "完成：存在 FAIL / 异常";
        if (resBox) {
          resBox.hidden = false;
          resBox.innerHTML = gpResultHtml(res);
        }
        toast(ok ? "gpustress 完成：全部 PASS" : "gpustress 完成：有 FAIL 或异常，看结果卡",
          ok ? "" : "warn", 4200);
      } else if (snap.state === "cancelled") {
        stateEl.textContent = "已停止";
        toast("已停止 GPU 烤机", "warn");
      } else {
        const msg = snap.error || "运行失败";
        stateEl.textContent = "失败：" + msg;
        if (resBox) {
          resBox.hidden = false;
          resBox.innerHTML = `<div class="card"><div class="card-body">${
            note("gpustress 运行失败：" + esc(msg), "bad")}</div></div>`;
        }
        toast("gpustress 失败：" + msg, "bad", 5200);
      }
    } catch (e) {
      stateEl.textContent = "失败：" + e.message;
      showLog(logPre ? logPre.textContent : "", "失败");
      if (resBox) {
        resBox.hidden = false;
        resBox.innerHTML = `<div class="card"><div class="card-body">${
          note("gpustress 启动失败：" + esc(e.message), "bad")}</div></div>`;
      }
      toast("gpustress 启动失败：" + e.message, "bad", 5200);
    } finally {
      jobId = "";
      setBusy(false);
    }
  };
}

/* ============================================================
   页面：压力测试
   操作区按 处理器 / 内存 / 磁盘 / 显卡 分开，各自一个按钮
   ============================================================ */
let stressTimer = 0;

async function pageStress(main) {
  const [cpu, gpi] = await Promise.all([
    api("/api/cpu"),
    api("/api/gpustress").catch(() => null),
  ]);
  const threads = cpu.threads || 1;
  const workers = Math.min(32, threads);
  const gp = gpPanelHtml(gpi);
  const gpReady = !!(gpi && gpi.available && gpi.ready);

  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">压力测试</h1>
        <p class="page-desc">处理器满载与 GPU 烤机都在这一页：前者逐秒记录温度与占用，后者用内嵌
          gpustress 做算力 / 显存校验；模型持续推理压测在「模型测试」页单独跑</p></div>
      <div class="actions">${modeSeg()}</div>
    </div>

    <div id="stressBusy"></div>

    <section class="sec">
      ${secHead(1, "实时状态", "只读 · 每秒刷新", `<span class="ro-tag">只读</span>`)}
      <div class="live-strip" id="stressLive"></div>
    </section>

    <section class="sec">
      ${secHead(2, "测试操作", "按部件分开，各自一个按钮")}
      <div class="op-grid">
        <div class="op-card main">
          <h4>处理器 <span class="tag cyan">加压</span></h4>
          <p>启动 ${workers} 个满载进程，期间整机响应会变慢；服务器请在业务低峰跑。</p>
          <div class="ops-grp">
            <span class="ops-k">时长</span>
            <div class="seg" id="durSeg">
              <button data-s="15">15s</button>
              <button data-s="30" class="on">30s</button>
              <button data-s="60">60s</button>
              <button data-s="180">3min</button>
            </div>
          </div>
          <div class="foot">
            <button class="btn primary" id="btnRun">开始满载</button>
            <button class="btn danger" id="btnStop" style="display:none">停止</button>
            <span class="dim" style="font-size:10.5px">${workers} 进程 · 每秒采样</span>
          </div>
          <div class="adv">
            <div class="ops-grp">
              <span class="ops-k">自定义时长</span>
              <input class="inp" id="secInp" type="number" min="5" max="600" step="5" value="30">
              <span class="dim" style="font-size:10.5px">秒</span>
            </div>
          </div>
        </div>

        <div class="op-card">
          <h4>内存</h4>
          <p>顺序带宽实测，看这块内存实际能跑多少。</p>
          <div class="big" id="memVal">—</div>
          <div class="foot"><button class="btn" id="btnMem">测内存带宽</button></div>
        </div>

        <div class="op-card">
          <h4>磁盘</h4>
          <p>顺序读写 + 4K 随机要选盘选大小，在磁盘页逐块测。</p>
          <div class="foot"><button class="btn" data-gopage="storage">去磁盘页</button></div>
        </div>

        <div class="op-card">
          <h4>显卡 <span class="tag cyan">gpustress</span></h4>
          <p>内嵌 Linux 版 gpustress：算力烤机 / 显存坏块 / 带宽 / 跑分，带逐位校验。${gpReady ? "驱动已就绪，下方直接开跑。" : "需要 NVIDIA 驱动就绪。"}</p>
          <div class="foot">
            <button class="btn primary" id="btnGpuPanel">配置 GPU 烤机</button>
            <button class="btn" data-gopage="gpu">去显卡页</button>
          </div>
        </div>

        <div class="op-card">
          <h4>模型</h4>
          <p>内置网络多进程持续推理，逐秒看吞吐与温度，在模型测试页单独跑。</p>
          <div class="foot"><button class="btn" data-gopage="modeltest">去模型测试页</button></div>
        </div>
      </div>
    </section>

    <section class="sec" id="gpSec">
      <div class="sec-h"><span class="sec-n">3</span>
        <div class="sec-t"><b>GPU 烤机 · gpustress</b><i>内嵌 Linux 版 · 驱动就绪即可跑，无需另装 CUDA Toolkit</i></div>
        <div class="sec-r" id="gpReadyTag">${gp.tagHtml}</div>
      </div>
      <div class="card gp-panel"><div class="card-body">${gp.body}</div></div>
    </section>

    <section class="sec" id="stressChartSec" style="display:none">
      ${secHead(4, "实时曲线", "只留温度和占用两条",
                `<label class="dim" style="font-size:10.5px;cursor:pointer">
                  <input type="checkbox" id="chartAuto" checked> 跟随</label>`)}
      <div class="card">
        <div class="card-head"><span class="card-title">满载过程</span>
          <span class="right" style="font-size:10.5px;color:var(--fg-mute)" id="chartLegend"></span></div>
        <div class="card-body" id="stressChart"></div>
      </div>
    </section>

    <section class="sec" id="stressResultSec" style="display:none">
      ${secHead(5, "结果报告", "跑完才出现，和日志分开")}
      <div id="stressResult"></div>
    </section>

    <section class="sec" id="stressLogSec" style="display:none">
      ${secHead(6, "运行日志", "自动滚动 · 出错标红", logTools("stressLog"))}
      ${logCard("stressLog", "", "开始后逐条记录采样与状态", { bare: true })}
    </section>
  `;

  bindMode(main);
  mountLive("stressLive");
  runningBanner("stressBusy", "stress");
  bindGpPanel(gpi);
  const gpJump = $("#btnGpuPanel");
  if (gpJump) gpJump.onclick = () => {
    const sec = $("#gpSec");
    if (sec) sec.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  let dur = 30;
  $$("#durSeg button").forEach(b => {
    b.onclick = () => {
      dur = Number(b.dataset.s);
      $$("#durSeg button").forEach(x => x.classList.toggle("on", x === b));
      const i2 = $("#secInp"); if (i2) i2.value = String(dur);
    };
  });
  const inp = $("#secInp");
  if (inp) inp.onchange = () => {
    const v = Math.max(5, Math.min(600, Math.round(Number(inp.value) || 30)));
    inp.value = String(v); dur = v;
    $$("#durSeg button").forEach(x => x.classList.toggle("on", Number(x.dataset.s) === v));
  };

  /* ---- 曲线：每 30 秒一格，主面板只放数字，曲线单独一段 ---- */
  const curve = [];
  function drawCurve() {
    const host = $("#stressChart");
    if (!host) return;
    if (!curve.length) { host.innerHTML = empty("还没有采样"); return; }
    // 纵轴跟着数据走：温度 82→87 这种变化，固定 0–100 的轴会压成一条直线
    const vals = [];
    curve.forEach(p => { vals.push(p.temp || 0, p.cpu || 0); });
    const lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals);
    const yMin = Math.max(0, Math.floor((lo - 6) / 10) * 10);
    let yMax = Math.min(100, Math.ceil((hi + 6) / 10) * 10);
    if (yMax - yMin < 20) yMax = Math.min(100, yMin + 20);
    host.innerHTML = sparkChart([
      { data: curve.map(p => p.temp || 0), color: tone("warn"), fill: true },
      { data: curve.map(p => p.cpu || 0), color: tone("cyan") },
    ], { yMin: yMin, yMax: yMax, x0: "0s", xm: Math.round(curve.length / 2) + "s" });
    const lg = $("#chartLegend");
    if (lg) lg.innerHTML = `<span style="color:${tone("warn")}">■ 温度 °C</span>
      &nbsp;&nbsp;<span style="color:${tone("cyan")}">■ 占用 %</span>
      &nbsp;&nbsp;最近 ${curve.length}s`;
  }
  function startCurve() {
    stopCurve();
    stressTimer = setInterval(async () => {
      if (document.hidden) return;
      try {
        const d = await api("/api/live");
        curve.push({ temp: d.temp == null ? 0 : d.temp, cpu: d.cpu == null ? 0 : d.cpu });
        if (curve.length > 60) curve.shift();
        if (!$("#chartAuto") || $("#chartAuto").checked) { drawCurve(); }
      } catch (e) { /* 忽略抖动 */ }
    }, 1000);
  }
  function stopCurve() { if (stressTimer) { clearInterval(stressTimer); stressTimer = 0; } }

  $("#btnRun").onclick = async () => {
    const btn = $("#btnRun"), stop = $("#btnStop");
    btn.disabled = true;
    btn.textContent = "满载中…";
    stop.style.display = "";
    stop.disabled = false;
    $("#stressChartSec").style.display = "";
    $("#stressResultSec").style.display = "none";
    $("#stressLogSec").style.display = "";
    curve.length = 0;
    drawCurve();
    startCurve();
    logAdd("stressLog", "开始满载：时长 " + dur + " 秒，" + workers + " 个进程");

    try {
      const r = await fetch("/api/job/stress", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ seconds: dur }) });
      const j = (await r.json()).job;
      stop.onclick = () => {
        fetch("/api/job/cancel", { method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: j.id }) });
        logAdd("stressLog", "已请求停止", "warn");
        stop.disabled = true;
      };
      let lastMsg = "";
      const snap = await pollJob(j.id, s => {
        if (s.message && s.message !== lastMsg) {
          lastMsg = s.message;
          logAdd("stressLog", s.message);
        }
      });
      stopCurve();

      if (snap.state !== "done") {
        logAdd("stressLog", "压测中断：" + (snap.error || "已取消"), "warn");
        $("#stressResultSec").style.display = "";
        $("#stressResult").innerHTML = `<div class="card"><div class="card-body">
          ${note("这次没有跑完：" + esc(snap.error || "已取消") + "。", "warn")}</div></div>`;
      } else {
        const d = snap.result;
        logAdd("stressLog", "完成：峰值 " + (d.temp_max ? d.temp_max.toFixed(0) : "—") + "°C，"
          + "均值 " + (d.temp_avg || "—") + "°C，占用均值 " + (d.usage_avg || "—") + "%");
        $("#stressResultSec").style.display = "";
        const tmax = d.temp_max || 0;
        const hot = tmax >= 85;
        $("#stressResult").innerHTML = `<div class="card report"><div class="card-body">
          <div class="grid g4" style="gap:10px">
            ${stat("满载时长", d.seconds, "秒", d.workers + " 进程")}
            ${stat("最高温度", d.temp_max ? d.temp_max.toFixed(0) : "—", d.temp_max ? "°C" : "",
                   "峰值", d.temp_max ? tone(tempKind(d.temp_max)) : "")}
            ${stat("平均温度", d.temp_avg || "—", d.temp_avg ? "°C" : "", "全程均值")}
            ${stat("平均使用率", d.usage_avg || "—", "%", "全部线程")}
          </div>
          <div style="margin-top:12px">${hot
            ? note(`满载温度到 ${tmax.toFixed(0)}°C，已经踩到 85°C 这条过热线上，散热余量不足，长期高负载会降频。`, "bad")
            : note(`满载温度 ${tmax ? tmax.toFixed(0) + "°C" : "—"}，离 85°C 过热线还有 ${tmax ? (85 - tmax).toFixed(0) + "°C" : "—"}。`, "")}</div>
        </div></div>`;
      }
    } catch (err) {
      stopCurve();
      logAdd("stressLog", "压测失败：" + err.message, "err");
      $("#stressResultSec").style.display = "";
      $("#stressResult").innerHTML = `<div class="card"><div class="card-body">
        ${note("压测失败：" + esc(err.message), "bad")}</div></div>`;
    }
    btn.disabled = false;
    btn.textContent = "再跑一次";
    stop.style.display = "none";
  };

  $("#btnMem").onclick = async () => {
    const b = $("#btnMem"), v = $("#memVal");
    b.disabled = true; b.textContent = "测试中…";
    v.textContent = "…";
    try {
      const r = await fetch("/api/job/mem", { method: "POST",
        headers: { "Content-Type": "application/json" }, body: "{}" });
      const j = (await r.json()).job;
      const snap = await pollJob(j.id);
      if (snap.state === "done") {
        v.innerHTML = `${fmtNum(snap.result.mb_s)} <small style="font-size:11px;color:var(--fg-mute)">MB/s</small>`;
        logAdd("stressLog", "内存带宽 " + fmtNum(snap.result.mb_s) + " MB/s");
      } else {
        v.textContent = "—";
        logAdd("stressLog", "内存带宽测试中断：" + (snap.error || "已取消"), "warn");
      }
    } catch (e) {
      v.textContent = "—";
      logAdd("stressLog", "内存带宽测试失败：" + e.message, "err");
    }
    b.disabled = false; b.textContent = "重测内存带宽";
  };
}

/* ============================================================
   页面：综合测试（能装、能跑）
   外部工具不再单开一页：处理器 / 内存 / 磁盘 / 显卡 / 网络的工具跟着部件走，
   这一页只留整套基准与系统级压测、剖析。
   ============================================================ */
let toolLog = "";             // 上一次任务的输出：重绘后还能接上，不会一装完就没日志
let toolLogTitle = "";
let toolLogState = "";
let jobId = "";

/* ============================================================
   硬件检测页里内嵌的外部工具
   与综合测试页共用 /api/tools 和 /api/tools/{install,run}；
   按后端 api_tools 标的 page 字段分组，看硬件的同时就能装、能跑。
   ============================================================ */
let relToolsCache = null;

async function relGetTools(force) {
  if (!force && relToolsCache && Date.now() - relToolsCache.ts < 15000)
    return relToolsCache.d;
  const d = await api("/api/tools");
  relToolsCache = { d: d, ts: Date.now() };
  return d;
}

function relRiskTag(it) {
  const cls = it.risk_level === "mute" ? "" : it.risk_level;
  return `<span class="tag ${cls}">${esc(it.risk_label)}</span>`;
}

/* 一行固定四个按钮：复制 / 安装 / 运行 / 官网。
   不可用的按钮不隐藏，置灰并带 title 说明为什么要先做什么——
   免得用户对着「没有运行按钮」猜。 */
function toolActsFor(it) {
  const copy = it.installed ? (it.run || "") : (it.cmd || it.url || "");
  const copyHint = it.installed
    ? (it.runnable ? "复制运行命令" : (it.why_not || "复制运行命令"))
    : it.cmd ? "复制安装命令：" + it.cmd
      : it.url ? "复制下载地址：" + it.url : "没有可复制的命令";
  const bCopy = `<button class="btn xs ghost" data-copy="${esc(copy)}"
    title="${esc(copyHint)}"${copy ? "" : " disabled"}>复制</button>`;

  // 安装：apt 包或源码配方，未装就可一键装
  let bInstall;
  if (it.installed) {
    bInstall = `<button class="btn xs ghost" disabled title="已安装，无需重复安装">安装</button>`;
  } else if (it.recipe) {
    const miss = (it.recipe_missing || []).length
      ? "（缺前置：" + it.recipe_missing.join("、") + "）" : "";
    const label = it.not_ready ? "重装" : "安装";
    bInstall = `<button class="btn xs primary" data-install="${esc(it.name)}"
      title="一键安装 / 重装${miss}${it.recipe_note ? "；" + esc(it.recipe_note) : ""}">${label}</button>`;
  } else if (it.pkg_here) {
    bInstall = `<button class="btn xs primary" data-install="${esc(it.name)}"
      title="装 ${esc(it.pkg_here)}">安装</button>`;
  } else {
    bInstall = `<button class="btn xs ghost" disabled
      title="源里没有对应包，请用「官网」或自行下载">安装</button>`;
  }

  // 运行：只有「已装且可代跑」才可点
  let bRun;
  if (!it.installed) {
    bRun = `<button class="btn xs ghost" disabled title="先安装才能运行">运行</button>`;
  } else if (it.runnable) {
    const danger = it.risk === "load";
    bRun = `<button class="btn xs${danger ? " danger" : ""}"
      data-run="${esc(it.name)}" data-danger="${danger ? "1" : "0"}"
      title="运行 ${esc(it.name)}，上限 ${it.run_sec} 秒${danger ? "（加压，需点两次确认）" : ""}">运行</button>`;
  } else {
    bRun = `<button class="btn xs ghost" disabled
      title="${esc(it.why_not || "要自己定参数，用「复制」拿命令自己跑")}">运行</button>`;
  }

  // 官网：有链接才可点（打开新窗口）
  const bWeb = it.url
    ? `<a class="btn xs ghost" href="${esc(it.url)}" target="_blank" rel="noopener"
        title="打开官网：${esc(it.url)}" onclick="event.stopPropagation()">官网</a>`
    : `<button class="btn xs ghost" disabled title="没有官网链接">官网</button>`;

  return bCopy + bInstall + bRun + bWeb;
}

function relRowHtml(it) {
  const copy = it.installed ? (it.run || "") : (it.cmd || it.url || "");
  const hint = it.installed
    ? (it.runnable ? "点行空白处复制运行命令" : (it.why_not || "复制运行命令"))
    : it.cmd ? "复制安装命令：" + it.cmd : "复制下载地址：" + (it.url || "");
  const gone = it.missing_here && !it.installed ? `<span class="tag gone">本系无包</span>` : "";
  return `<div class="tool-row ${it.installed ? "on" : "off"}"
    data-copy="${esc(copy)}" title="${esc(hint)}">
    <span class="tk"></span>
    <div class="tn"><b>${esc(it.name)}</b>
      <i>${esc(it.what)}${it.note ? " · " + esc(it.note) : ""}</i></div>
    <div class="acts">${gone}${relRiskTag(it)}${toolActsFor(it)}</div>
  </div>`;
}

/* 一组工具 → 一条安装命令。借任一工具的 cmd 当模板（"sudo apt install -y fio"），
   把包名换成整组的。这样不必知道本机是 apt 还是 dnf —— 后端已经算好了。 */
function bulkCmdFor(list) {
  const first = (list || [])[0];
  if (!first || !first.cmd || !first.pkg_here) return "";
  const pkgs = list.map(x => x.pkg_here).sort();
  return first.cmd.replace(first.pkg_here, pkgs.join(" "));
}

function relConsoleHtml() {
  return `<div class="job-console" id="jobCon" ${toolLog ? "" : "hidden"}>
    <div class="jc-top">
      <span class="jc-dot"></span>
      <b id="jcTitle">${esc(toolLogTitle)}</b>
      <span class="jc-state" id="jcState">${esc(toolLogState)}</span>
      <span class="jc-grow"></span>
      <button class="btn xs" id="jcStop">停止</button>
      <button class="btn xs ghost" id="jcHide">收起</button>
    </div>
    <div class="jc-live" id="jcLive"></div>
    <pre id="jcLog">${esc(toolLog)}</pre>
  </div>`;
}

/* 执行窗口公共渲染：浮到右下角、自动滚到底、跑起来就开实时指标 */
function jcFrame(title, text, state) {
  const box = $("#jobCon");
  if (!box) return;
  box.hidden = false;
  box.classList.add("dock");
  $("#jcTitle").textContent = title || "";
  $("#jcState").textContent = state || "";
  const pre = $("#jcLog");
  pre.textContent = text || "";
  pre.scrollTop = pre.scrollHeight;
  // 只在真的「在跑 / 在等授权」时拉实时指标：还没提权成功时不要假装在运行
  const running = !!state && /运行|等待|执行|启动/.test(state)
    && !/完成|失败|取消|结束|退出|超时/.test(state);
  if (running) liveStart(); else liveStop();
}

function relShowLog(title, text, state) {
  toolLog = text || "";
  toolLogTitle = title || "";
  toolLogState = state || "";
  jcFrame(title, text, state);
}

async function relCopyText(txt, row) {
  if (!txt) { toast("这一行没有可复制的命令", "warn"); return; }
  const ok = await copyToClipboard(txt);
  if (row) { row.classList.add("copied"); setTimeout(() => row.classList.remove("copied"), 1100); }
  if (ok) toast("已复制到剪贴板");
  else toast("复制失败：浏览器不允许访问剪贴板，请手动选中命令", "bad");
}

async function relStartJob(path, body, title) {
  relShowLog(title, "正在准备…（要 root 的话会先弹一次密码框）", "准备…");
  const box = $("#jobCon");
  if (box) box.scrollIntoView({ block: "nearest", behavior: "smooth" });
  try {
    const r = await postJob(path, body);
    if (!r || !r.job) throw new Error((r && r.error) || "任务没启动起来");
    toast("已提交：" + title);
    jobId = r.job.id;
    let seen = -1, authToasted = false;
    const snap = await pollJob(jobId, j => {
      if (j.auth_required && !authToasted) {
        authToasted = true;
        toast("请在屏幕中央的系统授权框输入密码（系统弹窗，不是 hwbox 卡住）", "warn", 6000);
      }
      if (j.log_n !== seen || j.auth_required) {
        seen = j.log_n;
        const label = j.state !== "running" ? ""
          : j.auth_required ? "等待系统授权…（屏幕中央弹窗）" : "运行中";
        relShowLog(title, j.log || "", label);
      }
    }, 700);
    let tail = snap.log || "";
    if (snap.error) tail += (tail ? "\n\n" : "") + "[失败] " + snap.error;
    relShowLog(title, tail, snap.state === "done" ? "完成" : snap.state === "error" ? "失败" : snap.state);
    if (snap.state === "error") toast("失败：" + (snap.error || "见上方执行窗口"), "bad");
    else if (snap.state === "done") toast("完成：" + title);
    if (path.indexOf("install") >= 0 && snap.state === "done") {
      toast("安装完成，正在重新扫描…");
      relToolsCache = null;
      render(true);
    }
  } catch (e) {
    relShowLog(title, "启动失败：" + e.message, "失败");
    toast("启动失败：" + e.message, "bad");
  } finally {
    jobId = "";
  }
}

function relBind(root) {
  const stop = $("#jcStop");
  if (stop) stop.onclick = () => {
    if (!jobId) return;
    api("/api/job/cancel", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: jobId }) });
  };
  const hide = $("#jcHide");
  if (hide) hide.onclick = () => {
    liveStop();
    toolLog = "";
    const b = $("#jobCon");
    if (b) b.hidden = true;
  };
  const bc = $("#relBulkCopy");
  if (bc) bc.onclick = ev => { ev.stopPropagation(); relCopyText(bc.dataset.cmd, null); };
  const br = $("#relBulkRun");
  if (br) br.onclick = ev => {
    ev.stopPropagation();
    const names = (br.dataset.names || "").split(",").filter(Boolean);
    if (!names.length) return;
    relStartJob("/api/tools/install", { names: names }, "安装本页 " + names.length + " 个工具");
  };
  $$(".tool-row", root).forEach(el => {
    el.onclick = ev => { if (ev.target.closest("button, a")) return; relCopyText(el.dataset.copy, el); };
  });
  $$("button[data-copy]", root).forEach(b => {
    b.onclick = ev => { ev.stopPropagation(); relCopyText(b.dataset.copy, b.closest(".tool-row")); };
  });
  $$("button[data-run]", root).forEach(b => {
    b.onclick = ev => {
      ev.stopPropagation();
      // 加压类第一次点只改成「确认运行」，4 秒内不点就撤回 —— 防误触
      if (b.dataset.danger === "1" && b.dataset.armed !== "1") {
        b.dataset.armed = "1"; b.textContent = "确认运行";
        setTimeout(() => {
          if (b.dataset.armed === "1") { b.dataset.armed = "0"; b.textContent = "运行"; }
        }, 4000);
        return;
      }
      b.dataset.armed = "0"; b.textContent = "运行";
      relStartJob("/api/tools/run", { name: b.dataset.run }, "运行 " + b.dataset.run);
    };
  });
  $$("button[data-install]", root).forEach(b => {
    b.onclick = ev => {
      ev.stopPropagation();
      relStartJob("/api/tools/install", { names: [b.dataset.install] }, "安装 " + b.dataset.install);
    };
  });
}

/* 把某个检测页的工具做成一张卡片，追加到该页 main 末尾。
   pageKey 是 tools.py PAGE_CATS 里的页面 key（cpu / memory / disk / gpu / net），
   分组由后端 api_tools 标的 page 字段决定，前端不另存一份映射。 */
async function renderRelatedTools(main, pageKey, title, force, exclude) {
  let d;
  try { d = await relGetTools(force); } catch (e) { return; }
  const tools = (d.tools || []).filter(x => x.page === pageKey
    && !(exclude && exclude.indexOf(x.name) >= 0));
  if (!tools.length) return;
  const have = tools.filter(x => x.installed).length;
  const installable = tools.filter(x => !x.installed && x.pkg_here && x.bulk);
  const bulk = bulkCmdFor(installable);
  const bulkBar = (installable.length > 1 && bulk) ? `
        <div class="rel-bulk">
          <span>本页 ${installable.length} 个包，一条命令装完</span>
          <code>${esc(bulk)}</code>
          <button class="btn xs ghost" id="relBulkCopy" data-cmd="${esc(bulk)}">复制</button>
          <button class="btn xs primary" id="relBulkRun"
                  data-names="${esc(installable.map(x => x.name).join(","))}">一键安装</button>
        </div>` : "";
  const box = document.createElement("div");
  box.innerHTML = `
    <div class="card rel-tools">
      <div class="card-head"><span class="card-title">${esc(title)}</span>
        <span class="right"><span class="cnt${have ? " on" : ""}">${have}/${tools.length} 已装</span></span></div>
      <div class="card-body flush">
        <div class="rel-note">每行四个按钮：<b>复制</b>命令 / <b>安装</b> / <b>运行</b> / <b>官网</b>；灰掉的是暂时用不了，鼠标停上去看原因。左边「只读 / 加压」是风险标记，不是按钮。加压类运行要点两次确认。</div>
        ${bulkBar}
        <div class="rel-rows">${tools.map(relRowHtml).join("")}</div>
      </div>
    </div>
    ${relConsoleHtml()}
  `;
  while (box.firstChild) main.appendChild(box.firstChild);
  relBind(main);
  if (toolLog) relShowLog(toolLogTitle, toolLog, toolLogState);
}

/* ============================================================
   页面：屏幕测试（纯前端，测访问者面前的显示器）
   ============================================================ */
const SCR_COLORS = [
  { name: "纯白", v: "#ffffff" }, { name: "纯黑", v: "#000000" },
  { name: "红", v: "#ff0000" },   { name: "绿", v: "#00ff00" },
  { name: "蓝", v: "#0000ff" },   { name: "青", v: "#00ffff" },
  { name: "品红", v: "#ff00ff" }, { name: "黄", v: "#ffff00" },
];
const SCR_GRID_PALETTE = ["#ffffff", "#000000", "#ff0000", "#00ff00", "#0000ff"];
const SCR_GRAYS = ["#000000", "#1a1a1a", "#333333", "#4d4d4d", "#666666",
                   "#808080", "#999999", "#b3b3b3", "#cccccc", "#e6e6e6", "#ffffff"];
const SCR_GRADS = [
  { name: "红色渐变", css: "linear-gradient(90deg,#000000,#ff0000)" },
  { name: "绿色渐变", css: "linear-gradient(90deg,#000000,#00ff00)" },
  { name: "蓝色渐变", css: "linear-gradient(90deg,#000000,#0000ff)" },
  { name: "灰阶渐变", css: "linear-gradient(90deg,#000000,#ffffff)" },
  { name: "彩色色带", css: "linear-gradient(90deg,#ff0000,#ffff00,#00ff00,#00ffff,#0000ff,#ff00ff,#ff0000)" },
];
const SCR_MODES = [
  { id: "solid", name: "纯色", desc: "白/黑/三原色循环，找坏点、亮点、暗点" },
  { id: "grid", name: "坏点定位", desc: "网格点选切换颜色，精准定位坏点位置" },
  { id: "bleed", name: "漏光", desc: "纯黑背景，检查边缘漏光与亮度均匀性" },
  { id: "gray", name: "灰阶", desc: "11 级灰阶条，检查色阶过渡与灰阶表现" },
  { id: "color", name: "色彩", desc: "RGB 渐变与彩色色带，检查色彩表现" },
  { id: "text", name: "文本", desc: "多字号与彩色文字，检查清晰度与彩边" },
];
const SCR = { on: false, mode: "solid", page: 0, ctrl: true,
              grid: new Array(24 * 14).fill(0), bound: false };

function scrPages() {
  if (SCR.mode === "solid") return SCR_COLORS.length;
  if (SCR.mode === "bleed") return 2;
  if (SCR.mode === "color") return SCR_GRADS.length;
  if (SCR.mode === "text") return 3;
  return 1;
}
function scrStage() {
  let el = document.getElementById("scr-stage");
  if (!el) {
    el = document.createElement("div");
    el.id = "scr-stage";
    el.className = "scr-stage";
    document.body.appendChild(el);
    el.addEventListener("click", scrStageClick);
    el.addEventListener("mousemove", ev => {
      if (ev.clientY < 70 && !SCR.ctrl) { SCR.ctrl = true; scrRender(); }
    });
    document.addEventListener("fullscreenchange", () => {
      if (!document.fullscreenElement && SCR.on) scrExit();
    });
    document.addEventListener("keydown", scrKey);
    SCR.bound = true;
  }
  return el;
}
function scrCtrl(label) {
  const m = SCR_MODES.find(x => x.id === SCR.mode);
  const idx = SCR_MODES.indexOf(m) + 1;
  return `<div class="scr-ctrl">
    <span class="scr-badge">${idx}/6 ${esc(m.name)}</span>
    <span>${esc(label)}</span>
    <span class="scr-spacer"></span>
    <button data-scr="prev">‹ 上一张</button>
    <button data-scr="next">下一张 ›</button>
    <button data-scr="hide">隐藏(H)</button>
    <button data-scr="exit">退出(Esc)</button>
  </div>`;
}
function scrRender() {
  const el = scrStage();
  if (SCR.mode === "solid") {
    const c = SCR_COLORS[SCR.page % SCR_COLORS.length];
    el.style.background = c.v;
    el.innerHTML = scrCtrl(c.name + " · 检查坏点/亮点/暗点");
  } else if (SCR.mode === "grid") {
    el.style.background = "#000";
    const cells = SCR.grid.map((c, i) =>
      `<div class="scr-cell" data-i="${i}" style="background:${SCR_GRID_PALETTE[c]}"></div>`).join("");
    el.innerHTML = scrCtrl("点击格子换色定位坏点") +
      `<div class="scr-grid">${cells}</div>`;
  } else if (SCR.mode === "bleed") {
    el.style.background = "#000";
    el.innerHTML = scrCtrl(SCR.page ? "十字准星 · 看中心与四角" : "纯黑 · 看边缘漏光") +
      (SCR.page ? "<div class=\"scr-cross-h\"></div><div class=\"scr-cross-v\"></div>" : "");
  } else if (SCR.mode === "gray") {
    el.style.background = "#000";
    el.innerHTML = scrCtrl("11 级灰阶 · 0% 到 100%") + SCR_GRAYS.map((g, i) =>
      `<div class="scr-gray" style="background:${g}"><span style="color:${i < 5 ? "#fff" : "#000"}">${i * 10}%</span></div>`).join("");
  } else if (SCR.mode === "color") {
    const g = SCR_GRADS[SCR.page % SCR_GRADS.length];
    el.style.background = g.css;
    el.innerHTML = scrCtrl(g.name);
  } else if (SCR.mode === "text") {
    const sizes = [14, 18, 24, 32, 48, 64];
    let bg, fg, lines;
    if (SCR.page === 0) { bg = "#ffffff"; fg = "#000000"; lines = sizes.map(s =>
      `<div style="font-size:${s}px">屏幕测试 ${s}px · 中文 ABC 0123</div>`).join(""); }
    else if (SCR.page === 1) { bg = "#000000"; fg = "#ffffff"; lines = sizes.map(s =>
      `<div style="font-size:${s}px">屏幕测试 ${s}px · 中文 ABC 0123</div>`).join(""); }
    else { bg = "#808080"; fg = "#ffffff"; lines =
      ["#ff0000", "#00ff00", "#0000ff", "#ffff00", "#00ffff", "#ff00ff"].map(c =>
        `<div style="font-size:32px;color:${c}">彩色文字 · 检查彩边与清晰度</div>`).join(""); }
    el.style.background = bg;
    el.innerHTML = scrCtrl(SCR.page === 2 ? "灰底彩色文字 · 查彩边" : (SCR.page ? "黑底白字" : "白底黑字")) +
      `<div class="scr-text" style="color:${fg}">${lines}</div>`;
  }
  const ctrlEl = el.querySelector(".scr-ctrl");
  if (ctrlEl && !bar) ctrlEl.style.display = "none";
}
function scrEnter(mode) {
  SCR.on = true; SCR.mode = mode || "solid"; SCR.page = 0; SCR.ctrl = true;
  const el = scrStage();
  el.classList.add("show");
  scrRender();
  if (el.requestFullscreen) el.requestFullscreen().catch(() => {});
  else if (el.webkitRequestFullscreen) el.webkitRequestFullscreen();
}
function scrExit() {
  SCR.on = false;
  const el = document.getElementById("scr-stage");
  if (el) { el.classList.remove("show"); el.innerHTML = ""; el.style.background = ""; }
  if (document.fullscreenElement && document.exitFullscreen) document.exitFullscreen().catch(() => {});
}
function scrStep(d) {
  const n = scrPages();
  SCR.page = (SCR.page + d + n) % n;
  SCR.ctrl = true;
  scrRender();
}
function scrStageClick(e) {
  if (!SCR.on) return;
  const b = e.target.closest("button[data-scr]");
  if (b) {
    const a = b.dataset.scr;
    if (a === "prev") scrStep(-1);
    else if (a === "next") scrStep(1);
    else if (a === "hide") { SCR.ctrl = false; scrRender(); }
    else if (a === "exit") scrExit();
    return;
  }
  const cell = e.target.closest(".scr-cell");
  if (cell) {
    const i = +cell.dataset.i;
    SCR.grid[i] = (SCR.grid[i] + 1) % SCR_GRID_PALETTE.length;
    cell.style.background = SCR_GRID_PALETTE[SCR.grid[i]];
    return;
  }
  if (e.target.closest(".scr-ctrl")) return;
  scrStep(1);
}
function scrKey(e) {
  if (!SCR.on) return;
  if (e.key === "Escape") { scrExit(); return; }
  if (e.key === "ArrowRight") { scrStep(1); e.preventDefault(); }
  else if (e.key === "ArrowLeft") { scrStep(-1); e.preventDefault(); }
  else if (e.key === "h" || e.key === "H" || e.key === " ") {
    SCR.ctrl = !SCR.ctrl; scrRender(); e.preventDefault();
  } else if (/^[1-6]$/.test(e.key)) {
    SCR.mode = SCR_MODES[+e.key - 1].id; SCR.page = 0; SCR.ctrl = true; scrRender();
  }
}

async function pageScreen(main) {
  const sc = window.screen || {};
  const w = sc.width || 0, h = sc.height || 0;
  const aw = sc.availWidth || 0, ah = sc.availHeight || 0;
  const dpr = +(window.devicePixelRatio || 1).toFixed(2);
  const depth = sc.colorDepth || 0;
  const orient = (sc.orientation && sc.orientation.type) || "—";

  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">屏幕测试</h1>
        <p class="page-desc">测的是你面前的这块显示器：服务在服务器上，测试画面由本地浏览器全屏渲染</p></div>
      <div class="actions"><button class="btn primary" id="scrFull">进入全屏测试</button></div>
    </div>

    <div class="grid g4 mb12">
      ${stat("屏幕分辨率", w ? w + " × " + h : "—", "px", "物理像素")}
      ${stat("可用区域", aw ? aw + " × " + ah : "—", "px", "扣除任务栏")}
      ${stat("像素比 DPR", dpr + "×", "", dpr > 1 ? "高分屏 / 缩放" : "标准 1×")}
      ${stat("色彩深度", depth ? depth : "—", "bit", "每像素")}
    </div>

    ${card("测试模式", `<div class="scr-modes">
      ${SCR_MODES.map((m, i) => `<button class="scr-mode" data-mode="${m.id}">
        <span class="k">${i + 1}</span>
        <span class="n">${esc(m.name)}</span>
        <span class="d">${esc(m.desc)}</span></button>`).join("")}
    </div>`)}

    ${note(`鼠标移回屏幕顶部或按 <code>H</code> 唤出控制条；<code>← →</code> 切上一张/下一张，
      数字键 <code>1–6</code> 直接切模式，<code>Esc</code> 退出全屏。
      刷新率浏览器读不到，请在系统显示设置里查看。`, "")}
  `;
  $("#scrFull").onclick = () => scrEnter("solid");
  $$(".scr-mode").forEach(el => el.onclick = () => scrEnter(el.dataset.mode));
}

/* ============================================================
   页面：模型测试（独立一页，排在「屏幕测试」与「综合测试」之间）
   - 推理算力：零依赖纯 Python MLP 前向，单核/多核吞吐 → 1000 分口径
   - 本地大模型：vLLM / llama.cpp / Python 库探测，能测的给 token/s
   后端 /api/modelbench 一次给全 info + 探测结果；运行走 /api/job/modelbench
   与 /api/job/llm，与其它长任务共用 job 轮询。
   ============================================================ */

/* 运行时的行：状态 + 模型选择（候选可点选、也可手填）+ 一键测 token/s。
   vLLM / llama.cpp 支持测速；Python 推理库只报状态。 */
function llmRuntimeRows(rts) {
  if (!rts || !rts.length) return `<div class="empty">没有探测到运行时</div>`;
  return rts.map(r => {
    const dot = r.installed ? (r.speed_ready ? "ok" : "warn") : "mute";
    const stateTag = r.installed
      ? (r.speed_ready ? tag("可测速", "ok") : tag("已装", "blue"))
      : tag("未安装", "mute");
    const models = (r.models || []);
    const canSpeed = !!(r.installed && r.can_speed);
    const opts = models.map(m => {
      const v = m.path || m.name;
      return `<option value="${esc(v)}">${esc(m.name)}${
        m.size ? " · " + fmtBytes(m.size) : ""}</option>`;
    }).join("");
    const first = models.length ? (models[0].path || models[0].name) : "";
    const pick = canSpeed ? `
      <div class="llm-pick">
        <input class="inp llm-model" id="llmModel-${esc(r.id)}" list="llmList-${esc(r.id)}"
          value="${esc(first)}" placeholder="${esc(r.model_hint || "模型路径 / 名称")}"
          spellcheck="false" autocomplete="off">
        <datalist id="llmList-${esc(r.id)}">${opts}</datalist>
        <span class="dim llm-pick-hint">${models.length
          ? "候选 " + models.length + " 个 · 点输入框可换，也可手填路径"
          : "没找到模型 · 手填路径，或按下面清单下载"}</span>
      </div>` : "";
    const needLine = (r.installed && r.need)
      ? `<div class="llm-need">还缺：<b>${esc(r.need)}</b></div>` : "";
    const btns = [];
    if (canSpeed) {
      btns.push(`<button class="btn xs primary" data-llm-speed="${esc(r.id)}"
        title="实测生成速度（token/s）">测 token/s</button>`);
    }
    const cmd = r.installed ? (r.run_cmd || r.install || "") : (r.install || "");
    if (cmd) {
      btns.push(`<button class="btn xs ghost" data-copy="${esc(cmd)}"
        title="${r.installed ? "复制运行命令" : "复制安装命令"}">${
          r.installed ? "复制命令" : "复制安装"}</button>`);
    }
    return `<div class="llm-row" id="llm-${esc(r.id)}">
      <span class="llm-dot ${dot}"></span>
      <div class="llm-main">
        <div class="llm-t"><b>${esc(r.name)}</b>${stateTag}
          ${r.version ? `<span class="dim mono" style="font-size:10.5px">${esc(r.version)}</span>` : ""}</div>
        <div class="dim" style="font-size:11.5px">${esc(r.note || "")}</div>
        ${r.howto ? `<div class="llm-how">${esc(r.howto)}</div>` : ""}
        ${needLine}
        ${pick}
        <div class="llm-res" id="llmres-${esc(r.id)}"></div>
      </div>
      <div class="llm-acts">${btns.join("")}</div>
    </div>`;
  }).join("");
}

function modelBenchIdle(info) {
  const cores = (info && info.cores) || "?";
  const py = info && info.python;
  return `<div class="row" style="gap:18px">
    ${ring(0, "#2a3446", 104)}
    <div style="min-width:0;flex:1">
      <div class="rt" style="color:var(--fg-mute)">尚未测推理算力</div>
      <div class="rs">点「测推理算力」，约 3 秒：用零依赖的小神经网络前向跑单核 + ${cores} 线程多核，
        给出样本吞吐、延迟和折算算力。和「综合跑分」同一套 1000 分口径。</div>
      ${py ? `<div class="mono" style="font-size:10.5px;color:var(--fg-faint);margin-top:6px">
        解释器 ${esc(py.impl)} ${esc(py.version)}${py.bundled ? " · 随包自带" : " · 系统 Python"}</div>` : ""}
    </div></div>`;
}

function modelBenchReport(d, elapsed) {
  const max = Math.max(...d.parts.map(p => p.score), 1);
  const raw = d.raw || {};
  return `<div class="row" style="gap:18px;align-items:flex-start">
      ${ring(d.total, tone(d.level), 100)}
      <div style="min-width:0;flex:1">
        <div class="rt" style="color:${tone(d.level)}">${esc(d.grade)} · ${d.total} 分</div>
        <div class="rs">${esc(d.desc || "")}</div>
        <div class="mono" style="font-size:10.5px;color:var(--fg-faint);margin-top:6px">
          用时 ${elapsed}s · ${esc(raw.mode || "")} · 单样本 ${raw.latency_ms} ms</div>
      </div>
    </div>
    <div class="grid g4" style="gap:10px;margin-top:14px">
      ${stat("单核推理", fmtNum(Math.round(raw.single)), "样本/s", "单线程前向")}
      ${stat("多核推理", fmtNum(Math.round(raw.multi)), "样本/s", (raw.cores || "") + " 线程并行")}
      ${stat("单样本延迟", raw.latency_ms, "ms", "越小越快")}
      ${stat("折算算力", raw.gflops_multi, "GFLOPS", "多核 · 纯 Python")}
    </div>
    <div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--line-soft)">
      ${d.parts.map(p => barRow(p.name, p.score / max * 100, p.score + " 分",
          p.score >= 1200 ? "ok" : p.score >= 800 ? "" : "warn")).join("")}
    </div>`;
}

async function runModelBench(btn) {
  const out = $("#modelBenchOut");
  if (!out) return;
  const stop = $("#modelBenchStop");
  btn.disabled = true; btn.textContent = "测速中…";
  if (stop) stop.style.display = "";
  out.innerHTML = `<div class="row"><span class="spin"></span>
    <span class="dim" style="font-size:12px" id="mbStep">准备中…</span>
    <span class="mono" id="mbPct" style="margin-left:auto;font-size:11px;color:var(--fg-mute)">0%</span></div>
    <div id="mbProg" style="margin-top:10px">${bar(0, "")}</div>`;
  let jid = "";
  try {
    const r = await api("/api/job/modelbench", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ seconds: 1.0 }),
    });
    const j = r.job;
    jid = j.id;
    if (stop) stop.onclick = () => {
      api("/api/job/cancel", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: j.id }) });
      stop.disabled = true;
    };
    const snap = await pollJob(j.id, s => {
      const step = $("#mbStep"), pct = $("#mbPct"), prog = $("#mbProg");
      if (step && s.message) step.textContent = s.message;
      if (pct) pct.textContent = Math.round((s.progress || 0) * 100) + "%";
      if (prog) prog.innerHTML = bar((s.progress || 0) * 100, "");
    });
    if (snap.state !== "done") {
      out.innerHTML = note("这次没跑完：" + esc(snap.error || "已取消") + "，可重试。", "warn");
    } else {
      out.innerHTML = modelBenchReport(snap.result, snap.elapsed);
      toast("推理算力：" + snap.result.total + " 分（" + snap.result.grade + "）");
    }
  } catch (e) {
    out.innerHTML = note("基准失败：" + esc(e.message), "bad");
  } finally {
    btn.disabled = false; btn.textContent = "重测";
    if (stop) { stop.style.display = "none"; stop.disabled = false; }
  }
}

async function runLlmSpeed(id, btn) {
  const res = $("#llmres-" + id);
  if (!res) return;
  const inp = $("#llmModel-" + id);
  const model = inp ? (inp.value || "").trim() : "";
  btn.disabled = true; const old = btn.textContent; btn.textContent = "测速中…";
  res.innerHTML = `<div class="row" style="gap:6px;margin-top:4px"><span class="spin"></span>
    <span class="dim" style="font-size:11px" id="llmStep-${esc(id)}">准备中…</span></div>`;
  try {
    const r = await api("/api/job/llm", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ runtime: id, model: model || null }),
    });
    const snap = await pollJob(r.job.id, s => {
      const step = $("#llmStep-" + id);
      if (step && s.message) step.textContent = s.message;
    }, 1000);
    if (snap.state !== "done") {
      res.innerHTML = `<div class="dim" style="font-size:11px;color:var(--bad);margin-top:4px">
        失败：${esc(snap.error || "已取消")}</div>`;
    } else {
      const d = snap.result || {};
      res.innerHTML = `<div class="llm-speed" style="margin-top:6px;flex-wrap:wrap">
        <b style="color:var(--ok);font-size:16px">${esc(String(d.tokens_per_s))}</b>
        <span class="dim" style="font-size:11px">token/s · ${esc(d.model || "")}${
          d.tokens ? " · 生成 " + d.tokens + " token" : ""}${
          d.mode ? " · " + esc(d.mode) : ""}</span></div>`;
      toast((d.model || id) + "：" + d.tokens_per_s + " token/s");
    }
  } catch (e) {
    res.innerHTML = `<div class="dim" style="font-size:11px;color:var(--bad);margin-top:4px">
      失败：${esc(e.message)}</div>`;
  } finally {
    btn.disabled = false; btn.textContent = old;
  }
}

/* 基准的静态描述：网络结构、单样本乘加量、线程数 */
function modelArchLine(info) {
  const l = (info && info.layers) || [];
  const macs = (info && info.macs) || 0;
  const cores = (info && info.cores) || "?";
  return `网络 ${l.join(" → ") || "MLP"} · 单样本 ${fmtNum(macs)} 次乘加
    （${(macs * 2 / 1e6).toFixed(2)} MFLOPs）· ${cores} 线程并行 · 纯 Python 前向`;
}

function modelBenchCard(info) {
  const cores = (info && info.cores) || "?";
  return card("", `
      <div class="mono model-arch">${modelArchLine(info)}</div>
      <div class="ops-act" style="margin-top:10px">
        <button class="btn primary" id="modelBenchRun">测推理算力</button>
        <button class="btn danger" id="modelBenchStop" style="display:none">停止</button>
        <span class="dim" style="font-size:11.5px;margin-left:4px">
          约 3 秒 · 单核先跑，再开 ${cores} 进程满载跑同一段时间</span>
      </div>
      <div id="modelBenchOut" style="margin-top:12px">${modelBenchIdle(info)}</div>`,
    { cls: "model-card" });
}

function modelRtCard(d) {
  return card("", `<div class="llm-list">${llmRuntimeRows((d && d.runtimes) || [])}</div>`,
    { cls: "model-card" });
}

/* ============================================================
   模型下载：推荐清单 + 搜索 hf-mirror 全部模型 + 一键下载
   ============================================================ */
let DL = { job: null, polling: false };

function dlIsBusy() {
  return !!(DL.job && DL.job.state === "running");
}

function dlJobHtml() {
  const j = DL.job;
  const running = !!(j && j.state === "running");
  const st = j ? j.state : "";
  const cls = running ? "run" : st === "done" ? "ok" : st === "cancelled" ? "warn" : "bad";
  const title = running ? "正在下载模型…" : st === "done" ? "模型下载完成"
    : st === "cancelled" ? "下载已停止" : "下载失败";
  const pct = Math.round(((j && j.progress) || 0) * 100);
  const res = (j && j.result) || {};
  return `<div class="dl-job-box ${cls}">
    <div class="dl-job-head">
      <b>${title}</b>
      <span class="dim">${esc((j && j.title) || "")}</span>
      <span class="jc-grow"></span>
      ${running ? `<span class="mono dim" style="font-size:11px">${pct}%</span>
        <button class="btn xs ghost" id="dlStopBtn">停止</button>` : ""}
    </div>
    ${running ? bar(pct, "") : ""}
    <div class="dl-job-msg">${esc((j && (j.state === "error" ? (j.error || "下载失败") : j.message)) || "")}</div>
    ${st === "done" ? `<div class="dl-job-res">已保存到 <code class="mono">${esc(res.path || "")}</code>
      · ${esc(String(res.count || 0))} 个文件 · 用时 ${esc(String(res.elapsed || 0))} 秒${
      res.avg_mb_s ? ` · 平均 ${esc(String(res.avg_mb_s))} MB/s` : ""}</div>` : ""}
    ${!running && j ? `<div style="margin-top:6px"><button class="btn xs ghost" id="dlCloseBtn">关闭</button></div>` : ""}
  </div>`;
}

function dlRender() {
  const box = $("#dlJob");
  if (box) {
    if (!DL.job) { box.hidden = true; box.innerHTML = ""; }
    else {
      box.hidden = false;
      box.innerHTML = dlJobHtml();
      const stop = $("#dlStopBtn", box);
      if (stop) stop.onclick = dlStop;
      const close = $("#dlCloseBtn", box);
      if (close) close.onclick = () => { DL.job = null; dlRender(); };
    }
  }
  const busy = dlIsBusy();
  $$("[data-dl-repo]").forEach(b => { b.disabled = busy; });
}

async function dlPoll(id) {
  if (DL.polling) return;
  DL.polling = true;
  try {
    while (true) {
      let snap;
      try {
        snap = await api("/api/job?id=" + encodeURIComponent(id));
      } catch (e) {
        DL.job = Object.assign({}, DL.job || {}, { state: "error", error: e.message });
        dlRender();
        toast("模型下载失败：" + e.message, "bad", 5200);
        break;
      }
      DL.job = snap;
      dlRender();
      if (snap.state !== "running") {
        if (snap.state === "done") {
          const r = snap.result || {};
          toast("模型下载完成：" + (r.path || ""));
        } else if (snap.state === "cancelled") {
          toast("下载已停止（已下部分保留，可重新点下载续传）", "warn", 3600);
        } else {
          toast("模型下载失败：" + (snap.error || ""), "bad", 5200);
        }
        break;
      }
      await new Promise(done => setTimeout(done, 600));
    }
  } finally {
    DL.polling = false;
  }
}

function dlStop() {
  if (!DL.job || !DL.job.id || DL.job.state !== "running") return;
  const btn = $("#dlStopBtn");
  if (btn) btn.disabled = true;
  api("/api/job/cancel", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: DL.job.id }),
  }).catch(() => {});
  toast("正在停止下载…", "warn");
}

async function dlStart(repo, file, label) {
  if (dlIsBusy()) { toast("已有下载任务在进行中，先等它结束或点停止", "warn"); return; }
  const body = { repo: repo };
  if (file) body.files = Array.isArray(file) ? file : [file];
  DL.job = { state: "running", title: label || repo, message: "正在连接 hf-mirror…", progress: 0 };
  dlRender();
  const jb = $("#dlJob");
  if (jb && jb.scrollIntoView) jb.scrollIntoView({ behavior: "smooth", block: "nearest" });
  try {
    const r = await api("/api/job/download", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    DL.job = r.job;
    dlRender();
    await dlPoll(r.job.id);
  } catch (e) {
    DL.job = { state: "error", title: label || repo, error: e.message };
    dlRender();
    toast("下载启动失败：" + e.message, "bad", 4600);
  }
}

function bindDlButtons(root) {
  $$("[data-dl-repo]", root).forEach(b => {
    if (b.dataset.dlBound) return;
    b.dataset.dlBound = "1";
    b.onclick = () => {
      const repo = b.dataset.dlRepo || "";
      if (!repo) return;
      if (dlIsBusy()) { toast("已有下载任务在进行中，先等它结束或点停止", "warn"); return; }
      dlStart(repo, b.dataset.dlFile || null, b.dataset.dlName || repo);
    };
  });
  dlRender();
}

function hfSearchItemsHtml(items) {
  return (items || []).map(m => {
    const tags = (m.tags || []).slice(0, 4);
    return `<div class="hf-row">
      <div class="hf-main">
        <div class="dl-t"><b class="mono hf-id">${esc(m.id)}</b>
          ${m.gguf ? '<span class="tag cyan">GGUF</span>' : ""}
          ${m.pipeline_tag ? `<span class="tag">${esc(m.pipeline_tag)}</span>` : ""}</div>
        <div class="hf-meta dim" style="font-size:11px">↓ ${fmtNum(m.downloads || 0)} · ♥ ${fmtNum(m.likes || 0)}${
          tags.length ? " · " + tags.map(esc).join(" · ") : ""}</div>
        <div class="hf-files" hidden></div>
      </div>
      <div class="dl-acts">
        <a class="btn xs" href="${esc(m.url)}" target="_blank" rel="noopener">hf-mirror ↗</a>
        <button class="btn xs primary" data-dl-repo="${esc(m.id)}"
          data-dl-name="${esc(m.id.split("/").pop() || m.id)}"
          title="下载整个仓库到 ~/models">下载</button>
        <button class="btn xs ghost" data-hf-open="${esc(m.id)}">文件</button>
      </div>
    </div>`;
  }).join("");
}

function hfSearchHtml(data) {
  const items = (data && data.items) || [];
  if (!items.length)
    return `<div class="empty">没搜到匹配的模型，换个关键词试试（如 Qwen、DeepSeek、gguf）</div>`;
  return hfSearchItemsHtml(items) + (data && data.next
    ? `<div class="hf-more"><button class="btn xs" id="hfMoreBtn" data-hf-more>加载更多</button></div>`
    : "");
}

function hfFilesHtml(d) {
  const files = (d && d.files) || [];
  if (!files.length) return `<div class="empty">这个仓库没有可下载的文件</div>`;
  const shown = files.slice(0, 60);
  return `<div class="hf-files-inner">
    <div class="hf-file-top">
      <button class="btn xs primary" data-dl-repo="${esc(d.repo)}"
        data-dl-name="${esc(d.repo.split("/").pop() || d.repo)}">下载整个仓库</button>
      <span class="dim">共 ${files.length} 个文件 · ${fmtBytes(d.total_size || 0)}</span>
      ${files.length > shown.length ? `<span class="dim">· 仅列最大 ${shown.length} 个</span>` : ""}
    </div>
    ${shown.map(f => `<div class="hf-file-row">
      <span class="mono hf-file-name" title="${esc(f.path)}">${esc(f.path)}</span>
      <span class="dim hf-file-size">${fmtBytes(f.size || 0)}</span>
      <button class="btn xs" data-dl-repo="${esc(d.repo)}" data-dl-file="${esc(f.path)}"
        data-dl-name="${esc(f.path.split("/").pop() || f.path)}">下载</button>
    </div>`).join("")}
  </div>`;
}

function bindHfSearchRows(root) {
  $$("[data-hf-open]", root).forEach(b => {
    b.onclick = async () => {
      const row = b.closest(".hf-row");
      const box = row && row.querySelector(".hf-files");
      if (!box) return;
      if (!box.hidden) {
        box.hidden = true; b.textContent = "文件"; return;
      }
      box.hidden = false; b.textContent = "收起";
      if (box.dataset.loaded) return;
      box.innerHTML = loading("读取文件列表…");
      try {
        const d = await api("/api/hf/files?repo=" + encodeURIComponent(b.dataset.hfOpen));
        box.dataset.loaded = "1";
        box.innerHTML = hfFilesHtml(d);
        bindDlButtons(box);
      } catch (e) {
        box.innerHTML = note("读取文件失败：" + esc(e.message), "bad");
        box.dataset.loaded = "";
      }
    };
  });
}

function downloadRows(list) {
  if (!list || !list.length) return `<div class="empty">暂无推荐</div>`;
  return list.map(m => `
    <div class="dl-row">
      <div class="dl-main">
        <div class="dl-t"><b>${esc(m.name)}</b>
          <span class="tag blue">${esc(m.runtime)}</span>
          ${m.tier ? `<span class="tag">${esc(m.tier)}</span>` : ""}
          <span class="dim" style="font-size:11px">${esc(m.size || "")}</span></div>
        <div class="dim" style="font-size:11.5px">${esc(m.note || "")}</div>
        <div class="dim dl-repo-line mono">${esc(m.repo)}${m.file ? " / " + esc(m.file) : " · 整个仓库"}</div>
      </div>
      <div class="dl-acts">
        <a class="btn xs" href="${esc(m.url)}" target="_blank" rel="noopener"
           title="在 hf-mirror 打开这个仓库">hf-mirror ↗</a>
        <button class="btn xs primary" data-dl-repo="${esc(m.repo)}"${
          m.file ? ` data-dl-file="${esc(m.file)}"` : ""}
          data-dl-name="${esc(m.name)}" title="一键下载到 ~/models">下载</button>
      </div>
    </div>`).join("");
}

function modelDlCard(d) {
  const list = (d && d.downloads) || [];
  const gguf = list.filter(m => m.runtime === "llama.cpp");
  const full = list.filter(m => m.runtime === "vLLM");
  const dir = (d && d.model_dir) || "~/models";
  return card("", `
    <div class="dl-prep">
      <span class="dim">保存到</span><code class="mono">${esc(dir)}</code>
      <span class="dim dl-tip">内置下载器直连 hf-mirror.com：支持断点续传、实时速度与停止；
        下完到「本地大模型」点「重新探测」即可认出</span>
    </div>
    <div class="dl-search">
      <input class="inp hf-search-inp" id="hfSearchInp" spellcheck="false" autocomplete="off"
        placeholder="搜索 hf-mirror 全部模型（如 Qwen、DeepSeek、gguf）；留空看热门">
      <button class="btn primary" id="hfSearchBtn">搜索</button>
      <span class="dim hf-search-hint" id="hfSearchHint"></span>
    </div>
    <div class="hf-res" id="hfSearchRes" hidden></div>
    <div class="dl-job" id="dlJob" hidden></div>
    <div class="dl-grp-t">给 llama.cpp · GGUF 量化单文件
      <span class="dim">下到 ~/models/&lt;owner&gt;__&lt;仓库名&gt;/ 后，上面 llama.cpp 行会自动认出来</span></div>
    ${downloadRows(gguf)}
    <div class="dl-grp-t">给 vLLM · safetensors 全精度
      <span class="dim">下载整个仓库到 ~/models/&lt;owner&gt;__&lt;名字&gt;/ 后，把路径填进上面 vLLM 的模型框</span></div>
    ${downloadRows(full)}`,
    { cls: "model-card" });
}

function bindModelDl(host, d) {
  bindDlButtons(host);
  const inp = $("#hfSearchInp", host);
  const btn = $("#hfSearchBtn", host);
  const res = $("#hfSearchRes", host);
  const hint = $("#hfSearchHint", host);
  // 搜索状态：分页游标 + 已累积结果；seq 用来丢弃快速连搜时过期的响应
  const ss = { seq: 0, q: "", cursor: "", items: [], loading: false };

  const paint = () => {
    res.innerHTML = hfSearchHtml({ items: ss.items, next: ss.cursor });
    bindHfSearchRows(res);
    bindDlButtons(res);
    const more = $("#hfMoreBtn", res);
    if (more) more.onclick = () => {
      if (ss.loading || !ss.cursor) return;
      runSearch(true);
    };
  };

  const runSearch = async (more) => {
    if (!res) return;
    if (more && (ss.loading || !ss.cursor)) return;
    const q = inp ? inp.value.trim() : "";
    if (!more) { ss.q = q; ss.cursor = ""; ss.items = []; }
    const seq = ++ss.seq;
    ss.loading = true;
    if (!more) {
      res.hidden = false;
      res.innerHTML = loading("正在搜索 hf-mirror…");
      if (hint) hint.textContent = "搜索中…";
    } else {
      const old = $("#hfMoreBtn", res);
      if (old) { old.disabled = true; old.textContent = "加载中…"; }
      if (hint) hint.textContent = "已显示 " + ss.items.length + " 个 · 加载更多…";
    }
    if (btn) btn.disabled = true;
    try {
      let url = "/api/hf/search?q=" + encodeURIComponent(ss.q) + "&limit=30";
      if (more && ss.cursor) url += "&cursor=" + encodeURIComponent(ss.cursor);
      const data = await api(url);
      if (seq !== ss.seq) return;
      const incoming = data.items || [];
      if (more) {
        const seen = new Set(ss.items.map(x => x.id));
        for (const m of incoming) if (!seen.has(m.id)) ss.items.push(m);
      } else {
        ss.items = incoming.slice();
      }
      ss.cursor = data.next || "";
      res.hidden = false;
      paint();
      if (hint) {
        hint.textContent = "已显示 " + ss.items.length + " 个 · 按下载量排序" +
          (ss.cursor ? " · 可加载更多" : "");
      }
    } catch (e) {
      if (seq !== ss.seq) return;
      if (more) {
        const old = $("#hfMoreBtn", res);
        if (old) { old.disabled = false; old.textContent = "加载更多"; }
        if (hint) hint.textContent = "已显示 " + ss.items.length + " 个 · 按下载量排序";
        toast("加载更多失败：" + e.message, "bad", 4200);
      } else {
        res.innerHTML = note("搜索失败：" + esc(e.message), "bad");
        if (hint) hint.textContent = "";
      }
    } finally {
      if (seq === ss.seq) {
        ss.loading = false;
        if (btn) btn.disabled = false;
      }
    }
  };
  if (btn) btn.onclick = () => runSearch(false);
  if (inp) inp.onkeydown = ev => {
    if (ev.key === "Enter") { ev.preventDefault(); runSearch(false); }
  };
  if (DL.job) dlRender();
  else {
    // 页面刷新 / 切页回来时恢复仍在跑的下载任务
    api("/api/jobs").then(j => {
      if (DL.job) return;
      const cur = (j.jobs || []).find(x => x.kind === "download");
      if (cur) { DL.job = cur; dlRender(); dlPoll(cur.id); }
    }).catch(() => {});
  }
}

/* ---------- 模型压力测试：持续满载推理 + 逐秒采样 ---------- */
function modelStressIdle(workers) {
  return `<div class="rs" style="color:var(--fg-mute)">点「开始压力测试」：${workers} 个进程同时跑内置网络推理，
    每秒记录吞吐、温度和占用；跑完给出平均 / 峰值吞吐、末段保持率和最高温度，
    用来看长时间满载会不会因散热或供电而降频。</div>`;
}

function modelStressCard(d) {
  const st = (d && d.stress) || {};
  const workers = st.workers || Math.min(32, (d.info && d.info.cores) || 1);
  return card("", `
    <div class="mono model-arch">${workers} 进程持续满载推理 · 逐秒采样吞吐 / 温度 / 占用 · 最长 ${
      st.max_seconds || 600} 秒</div>
    <div class="ops-act" style="margin-top:10px;flex-wrap:wrap">
      <span class="ops-k">时长</span>
      <div class="seg" id="msSeg">
        <button data-s="15">15s</button>
        <button data-s="30" class="on">30s</button>
        <button data-s="60">60s</button>
        <button data-s="180">3min</button>
      </div>
      <button class="btn primary" id="msRun">开始压力测试</button>
      <button class="btn danger" id="msStop" style="display:none">停止</button>
      <span class="dim" style="font-size:11.5px">期间整机响应会变慢；建议先跑上面的短基准再压测对比</span>
    </div>
    <div id="msOut" style="margin-top:12px">${modelStressIdle(workers)}</div>
    <div id="msCharts" style="display:none;margin-top:14px">
      <div class="grid g2" style="gap:14px">
        <div>
          <div class="ms-chart-t">吞吐（样本/s）
            <span style="color:${tone("cyan")}">■ 逐秒吞吐</span></div>
          <div id="msSpsChart"></div>
        </div>
        <div>
          <div class="ms-chart-t">温度 / 占用
            <span><span style="color:${tone("warn")}">■ 温度 °C</span>
            &nbsp;<span style="color:${tone("cyan")}">■ 占用 %</span></span></div>
          <div id="msTempChart"></div>
        </div>
      </div>
    </div>`,
    { cls: "model-card" });
}

function modelStressReport(d) {
  const lvl = d.level || "ok";
  const ret = d.retention != null ? d.retention : null;
  return `<div class="grid g4" style="gap:10px">
      ${stat("平均吞吐", fmtNum(Math.round(d.sps_avg || 0)), "样本/s",
             "峰值 " + fmtNum(Math.round(d.sps_peak || 0)) + " · " + (d.workers || "?") + " 进程")}
      ${stat("末段保持率", ret != null ? ret + "%" : "—", "",
             ret != null ? "末段 " + fmtNum(Math.round(d.sps_last)) + " / 前段 "
               + fmtNum(Math.round(d.sps_first)) : "时长太短未算",
             ret != null ? (ret >= 95 ? "ok" : ret >= 88 ? "" : "warn") : "")}
      ${stat("最高温度", d.temp_max != null ? d.temp_max.toFixed(0) : "—",
             d.temp_max != null ? "°C" : "",
             d.temp_avg != null ? "平均 " + d.temp_avg.toFixed(1) + "°C" : "无温度传感器",
             d.temp_max != null ? tone(tempKind(d.temp_max)) : "")}
      ${stat("平均占用", d.usage_avg != null ? d.usage_avg.toFixed(0) : "—",
             d.usage_avg != null ? "%" : "",
             "全程 · 共 " + fmtNum(d.total_samples || 0) + " 样本")}
    </div>
    <div style="margin-top:12px">${note(esc(d.verdict || ""),
      lvl === "bad" ? "bad" : lvl === "warn" ? "warn" : "")}</div>`;
}

function msDrawCharts(samples) {
  if (!samples || !samples.length) return;
  const sps = samples.map(s => s.sps || 0);
  const hi = Math.max.apply(null, sps.concat([1]));
  const lo = Math.min.apply(null, sps);
  const pad = Math.max((hi - lo) * 0.15, hi * 0.03, 1);
  const yMax = Math.max(Math.ceil(hi + pad), 1);
  const yMin = Math.max(0, Math.floor(lo - pad));
  const lastT = samples[samples.length - 1].t || samples.length;
  const xm = Math.round(lastT / 2) + "s";
  const spsHost = $("#msSpsChart");
  if (spsHost) spsHost.innerHTML = sparkChart(
    [{ data: sps, color: tone("cyan"), fill: true }],
    { yMin: yMin, yMax: yMax, x0: "0s", xm: xm });
  const tempHost = $("#msTempChart");
  if (tempHost) tempHost.innerHTML = sparkChart([
    { data: samples.map(s => s.temp || 0), color: tone("warn") },
    { data: samples.map(s => s.usage || 0), color: tone("cyan") },
  ], { yMin: 0, yMax: 100, x0: "0s", xm: xm });
}

async function runModelStress(btn) {
  const out = $("#msOut"), stop = $("#msStop"), charts = $("#msCharts");
  const on = document.querySelector("#msSeg button.on");
  const dur = Number((on && on.dataset.s) || 30);
  btn.disabled = true; btn.textContent = "压力测试中…";
  if (stop) { stop.style.display = ""; stop.disabled = false; }
  if (charts) charts.style.display = "";
  if (out) out.innerHTML = `<div class="row"><span class="spin"></span>
    <span class="dim" style="font-size:12px" id="msStep">启动推理进程…</span></div>`;
  try {
    const r = await api("/api/job/modelstress", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ seconds: dur }),
    });
    const j = r.job;
    if (stop) stop.onclick = () => {
      api("/api/job/cancel", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: j.id }) });
      stop.disabled = true;
    };
    let lastN = -1;
    const snap = await pollJob(j.id, s => {
      const step = $("#msStep");
      if (step && s.message) step.textContent = s.message;
      const res = s.result || {};
      const list = res.samples || [];
      if (!list.length) return;
      if (list.length !== lastN) {
        lastN = list.length;
        const last = list[list.length - 1];
        if (out) out.innerHTML = `<div class="grid g4" style="gap:10px">
          ${stat("已跑", Math.round(last.t), "s", "共 " + dur + " 秒")}
          ${stat("当前吞吐", fmtNum(Math.round(last.sps)), "样本/s",
                 (res.workers || "?") + " 进程")}
          ${stat("当前温度", last.temp != null ? last.temp.toFixed(0) : "—",
                 last.temp != null ? "°C" : "", "实时",
                 last.temp != null ? tone(tempKind(last.temp)) : "")}
          ${stat("当前占用", last.usage != null ? last.usage.toFixed(0) : "—",
                 last.usage != null ? "%" : "", "全部线程")}
        </div>`;
        msDrawCharts(list);
      }
    }, 1000);
    if (snap.state !== "done" || (snap.result || {}).cancelled) {
      if (out) out.innerHTML = note("这次没跑完：" + esc(snap.error || "已取消") + "。", "warn");
    } else {
      const d = snap.result || {};
      if (d.samples) msDrawCharts(d.samples);
      if (out) out.innerHTML = modelStressReport(d);
      toast("模型压力测试：" + (d.level === "ok" ? "吞吐稳定"
        : d.level === "bad" ? "温度过热" : "已完成，留意结果"));
    }
  } catch (e) {
    if (out) out.innerHTML = note("压力测试失败：" + esc(e.message), "bad");
  } finally {
    btn.disabled = false; btn.textContent = "再压一次";
    if (stop) { stop.style.display = "none"; stop.disabled = false; }
  }
}

async function pageModelTest(main) {
  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">模型测试</h1>
        <p class="page-desc">这台机器跑 AI 推理有多快、扛不扛得住持续满载。内置算力基准和模型压力测试
          不依赖任何第三方库，用包里自带的解释器就能跑；本机装了 vLLM / llama.cpp 且模型就绪，还能实测 token/s。
          模型不随 hwbox 分发，可在下方搜索 hf-mirror 全部模型并一键下载。</p></div>
      <div class="actions"><button class="btn" id="btnModelRescan">重新探测</button></div>
    </div>

    <section class="sec">
      ${secHead(1, "推理算力", "内置基准 · 单核 + 多核样本吞吐，折算成同一套 1000 分口径",
                `<span class="ro-tag">零依赖 · 可反复跑</span>`)}
      <div id="modelBenchHost">${loading("读取基准信息…")}</div>
    </section>

    <section class="sec">
      ${secHead(2, "模型压力测试", "持续满载推理 · 逐秒采样吞吐、温度与占用，看长时间会不会降频",
                `<span class="ro-tag">零依赖 · 可反复跑</span>`)}
      <div id="modelStressHost">${loading("准备压力测试…")}</div>
    </section>

    <section class="sec">
      ${secHead(3, "本地大模型", "vLLM / llama.cpp / Python 推理库 · 装了且模型就绪才能测",
                `<span class="ro-tag" id="modelRtTag">探测中</span>`)}
      <div id="modelRtHost">${loading("探测运行环境…")}</div>
    </section>

    <section class="sec">
      ${secHead(4, "模型下载", "搜索 hf-mirror 全部模型 · 一键下载到 ~/models · 断点续传 / 实时速度",
                `<span class="ro-tag">hf-mirror 直连</span>`)}
      <div id="modelDlHost">${loading("读取推荐模型清单…")}</div>
    </section>

    <section class="sec">
      ${secHead(5, "这些数字怎么读", "口径、单位，以及它不能说明什么")}
      ${card("", kvRows([
        ["总分", '单核 40% + 多核 60%，按参考机归一化到 1000 分；参考机为 '
                 + '<b id="mbRefSingle">480</b> 样本/秒（单核）、<b id="mbRefMulti">4500</b> 样本/秒（多核），'
                 + "与「综合跑分」同一台参考口径"],
        ["单核 / 多核", "在固定时长内连续跑前向，用总次数 ÷ 总时间算吞吐，不取瞬时值；"
                       + "多核是按 CPU 线程数开进程真并行，不是超线程估算"],
        ["单样本延迟", "单核吞吐的倒数，代表单次前向要多久；CPU 降频、后台抢核都会让它变差"],
        ["折算算力", "多核吞吐 × 单样本乘加 × 2。纯 Python 的解释器开销占大头，"
                    + "数值远低于硬件理论峰值，只适合同一台机器前后对比、或同架构横向比。"
                    + "跑它的解释器是包里自带的那份 CPython（3.12），换机器时解释器版本不变，横向比更公平；"
                    + "参考值也按 3.12 定，同一台机器改用系统 3.13 跑会高 4% 左右，两类分数别混比"],
        ["运行时怎么选", "vLLM：GPU 上起 OpenAI 兼容服务，吞吐最高，适合服务化 / 批量；"
                       + "llama.cpp：GGUF 单文件，CPU 或消费级显卡都能跑，最省事"],
        ["压力测试看什么", "和上面的短基准同一份网络负载，但按秒持续跑满所选时长："
                        + "「末段保持率」是后段平均吞吐 ÷ 前段平均吞吐，掉到 88% 以下通常意味着"
                        + "热降频、供电墙或后台在抢核；最高温度 ≥90°C 直接判过热。"
                        + "压测结果只和同一台机器的短基准对照有意义"],
        ["token/s", "llama.cpp 用 llama-bench 测 tg128；vLLM 复用已运行的服务，"
                   + "或临时起一个 vllm serve（测完自动关）。"
                   + "和模型大小、量化方式、上下文长度强相关，换模型 / 换量化就不可比"],
        ["不能说明什么", "内置基准只测 CPU 前向，不是 GPU 算力测试；GPU 真实吞吐看上面 "
                        + "vLLM / llama.cpp 的 token/s"],
      ]), { flush: true })}
    </section>
  `;

  const fill = async () => {
    let d;
    try { d = await api("/api/modelbench"); }
    catch (e) {
      $("#modelBenchHost").innerHTML = note("读不到基准信息：" + esc(e.message), "bad");
      $("#modelRtHost").innerHTML = note("探测失败：" + esc(e.message), "bad");
      $("#modelDlHost").innerHTML = note("读不到模型清单：" + esc(e.message), "bad");
      return;
    }
    const bh = $("#modelBenchHost");
    if (bh) {
      bh.innerHTML = modelBenchCard(d.info);
      $("#modelBenchRun").onclick = () => runModelBench($("#modelBenchRun"));
    }
    // 参考机数值以后端常量为准，别让说明文字和评分口径对不上
    const info = d.info || {};
    const rs = $("#mbRefSingle"), rm = $("#mbRefMulti");
    if (rs && info.ref_single) rs.textContent = info.ref_single;
    if (rm && info.ref_multi) rm.textContent = info.ref_multi;
    const sh = $("#modelStressHost");
    const msRunning = !!($("#msRun") && $("#msRun").disabled);
    if (sh && !msRunning) {
      sh.innerHTML = modelStressCard(d);
      $$("#msSeg button").forEach(b => {
        b.onclick = () => $$("#msSeg button").forEach(x => x.classList.toggle("on", x === b));
      });
      const srun = $("#msRun");
      if (srun) srun.onclick = () => runModelStress(srun);
    }
    const rh = $("#modelRtHost");
    if (rh) {
      rh.innerHTML = modelRtCard(d);
      bindLlmRows(rh);
      const rts = d.runtimes || [];
      const ready = rts.filter(r => r.speed_ready).length;
      const inst = rts.filter(r => r.installed).length;
      const rtTag = $("#modelRtTag");
      if (rtTag) {
        rtTag.textContent = ready ? ready + " 个可测速"
          : (inst ? "已装 " + inst + " 个，还没就绪" : "都没装");
      }
    }
    const dh = $("#modelDlHost");
    if (dh) {
      dh.innerHTML = modelDlCard(d);
      bindModelDl(dh, d);
    }
  };

  await fill();
  const re = $("#btnModelRescan");
  if (re) re.onclick = async () => { re.disabled = true; await fill(); re.disabled = false; };
}

/* 行内按钮绑定：测 token/s、复制命令 */
function bindLlmRows(host) {
  $$("button[data-llm-speed]", host).forEach(b => {
    b.onclick = () => runLlmSpeed(b.dataset.llmSpeed, b);
  });
  $$("button[data-copy]", host).forEach(b => {
    b.onclick = async () => {
      const ok = await copyToClipboard(b.dataset.copy);
      toast(ok ? "已复制" : "复制失败：请手动选中", ok ? "" : "bad");
    };
  });
}

/* 工具归属的页面 key（后端口径：cpu / memory / disk / gpu / net / suite）
   与前端路由 id 不完全同名 —— 磁盘页在网页里叫 storage。 */
const PAGE_ROUTE = { cpu: "cpu", memory: "memory", disk: "storage",
                     gpu: "gpu", net: "net", suite: "suite" };

async function pageSuite(main) {
  let d = null;

  // 直接复用共享的按钮/行渲染，外部工具页和检测页保持一致
  const riskTag = relRiskTag;
  const actsFor = toolActsFor;
  const rowHtml = relRowHtml;

  const legend = [
    ["只读", "ok", "看一眼就走，随时可跑"],
    ["加压", "warn", "会占满 CPU / GPU / 磁盘，别在业务高峰跑"],
    ["改引导", "bad", "要改引导项并重启，进专用环境里做"],
    ["写固件", "bad", "写固件不可逆，务必先备份"],
    ["需编译", "mute", "发行版没包，要先自己 build"],
  ].map(x => `<span class="lg"><b class="${x[1]}">${x[0]}</b>${x[2]}</span>`).join("");

  function showLog(title, text, state) {
    toolLog = text || "";
    toolLogTitle = title || "";
    toolLogState = state || "";
    jcFrame(title, text, state);
  }

  async function copyText(txt, row) {
    if (!txt) {
      toast("这一行没有可复制的命令", "warn");
      return;
    }
    const ok = await copyToClipboard(txt);
    if (row) {
      row.classList.add("copied");
      setTimeout(() => row.classList.remove("copied"), 1100);
    }
    if (ok) toast("已复制到剪贴板");
    else toast("复制失败：浏览器不允许访问剪贴板，请手动选中命令", "bad");
  }

  async function startJob(path, body, title) {
    // 先把执行窗口摆出来（用户要知道输出会去哪），但别说「已提交」——
    // 要 root 的时候这一步还在等密码框，说提交了就误导
    showLog(title, "正在准备…（要 root 的话会先弹一次密码框）", "准备…");
    const box = $("#jobCon");
    if (box) box.scrollIntoView({ block: "nearest", behavior: "smooth" });
    try {
      const r = await postJob(path, body);
      if (!r || !r.job) throw new Error((r && r.error) || "任务没启动起来");
      toast("已提交：" + title);
      jobId = r.job.id;
      let seen = -1;
      let authToasted = false;
      const snap = await pollJob(jobId, j => {
        // pkexec 在等授权框时页面必须说清楚，不然用户只看到「运行中」以为卡死
        if (j.auth_required && !authToasted) {
          authToasted = true;
          toast("请在屏幕中央的系统授权框输入密码（这是系统弹窗，不是 hwbox 卡住）", "warn", 6000);
        }
        if (j.log_n !== seen || j.auth_required) {
          seen = j.log_n;
          const label = j.state !== "running" ? ""
            : j.auth_required ? "等待系统授权…（屏幕中央的弹窗）" : "运行中";
          showLog(title, j.log || "", label);
        }
      }, 700);
      let tail = snap.log || "";
      if (snap.error) tail += (tail ? "\n\n" : "") + "[失败] " + snap.error;
      showLog(title, tail, snap.state === "done" ? "完成"
        : snap.state === "error" ? "失败" : snap.state);
      if (snap.state === "error") {
        toast("失败：" + (snap.error || "见上方执行窗口"), "bad");
      } else if (snap.state === "done") {
        toast("完成：" + title);
      }
      if (path.indexOf("install") >= 0 && snap.state === "done") {
        toast("安装完成，正在重新扫描…");
        await draw();
      }
    } catch (e) {
      showLog(title, "启动失败：" + e.message, "失败");
      toast("启动失败：" + e.message, "bad");
    } finally {
      jobId = "";
    }
  }

  function bind(s, names) {
    // 重绘后把键盘选中行找回来，不然后续按键没有落点
    const rows = toolsRows();
    if (rows.length) toolsSelect(toolSel, false);
    $("#btnRefresh").onclick = () => { toolLog = ""; draw(); };
    $("#btnInstallAll") && ($("#btnInstallAll").onclick = async () => {
      const n = names.length;
      if (!n) return;
      const ok = await ask("一键安装",
        `会用 ${s.pm || "本机包管理器"} 装这 ${n} 个工具，需要 root 权限（普通用户会弹一次授权框）。继续？`,
        "开始安装");
      if (!ok) return;
      startJob("/api/tools/install", { names: names }, "安装本页 " + n + " 个工具");
    });
    $("#jcHide").onclick = () => { liveStop(); toolLog = ""; $("#jobCon").hidden = true; };
    $("#jcStop").onclick = () => {
      if (!jobId) return;
      api("/api/job/cancel", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: jobId }) });
    };
    $$(".tool-row").forEach(el => {
      el.onclick = ev => {
        if (ev.target.closest("button, a")) return;
        copyText(el.dataset.copy, el);
      };
    });
    $$("button[data-copy]").forEach(b => {
      b.onclick = ev => {
        ev.stopPropagation();
        copyText(b.dataset.copy, b.closest(".tool-row"));
      };
    });
    $$("button[data-run]").forEach(b => {
      b.onclick = ev => {
        ev.stopPropagation();
        // 加压类第一次点只改成「确认运行」，四秒内不点就撤回 —— 防误触
        if (b.dataset.danger === "1" && b.dataset.armed !== "1") {
          b.dataset.armed = "1";
          b.textContent = "确认运行";
          setTimeout(() => {
            if (b.dataset.armed === "1") { b.dataset.armed = "0"; b.textContent = "运行"; }
          }, 4000);
          return;
        }
        b.dataset.armed = "0";
        b.textContent = "运行";
        startJob("/api/tools/run", { name: b.dataset.run }, "运行 " + b.dataset.run);
      };
    });
    $$("button[data-install]").forEach(b => {
      b.onclick = ev => {
        ev.stopPropagation();
        startJob("/api/tools/install", { names: [b.dataset.install] }, "安装 " + b.dataset.install);
      };
    });
  }

  async function draw() {
    d = await api("/api/tools");
    const s = d.summary || {};
    const pages = d.pages || [];
    const page = pages.find(p => p.key === "suite") || { cats: [] };
    const tools = (d.tools || []).filter(x => x.page === "suite");
    const cats = (d.cats || [])
      .filter(c => (page.cats || []).indexOf(c.key) >= 0)
      .map(c => Object.assign({}, c, { items: c.items.filter(x => x.page === "suite") }))
      .filter(c => c.items.length);
    const have = tools.filter(x => x.installed).length;
    const total = tools.length;
    const installable = tools.filter(x => !x.installed && x.pkg_here && x.bulk);
    const manual = tools.filter(x => !x.installed && (!x.pkg_here || !x.bulk)).length;
    const canRun = tools.filter(x => x.installed && x.runnable).length;
    const others = pages.filter(p => p.key !== "suite");

    main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">综合测试</h1>
        <p class="page-desc">整套基准（UnixBench / Phoronix）与系统级压测、剖析都在这页。
          处理器、内存、磁盘、显卡、网络各自的专业工具已经跟着部件分到对应页 ——
          在哪一页看硬件，就在哪一页装、跑。部件 → 工具对照：终端 <code>hwbox --map</code></p></div>
      <div class="actions">
        <button class="btn" id="btnRefresh">重新扫描</button>
        ${installable.length ? `<button class="btn primary" id="btnInstallAll">
          一键装完本页 ${installable.length} 个</button>` : ""}
      </div>
    </div>

    ${!s.root ? note(
      s.can_install
        ? (s.elevate === "pkexec"
          ? `当前是<b>普通用户</b>：装包和少数要 root 的工具（perf、trace-cmd、ipmitool 等）会在点击时
             弹一次<b>系统授权框</b>，输密码即可，其余都能直接用。没看到弹窗就改用
             <code>sudo hwbox --gui</code> 启动。`
          : `当前是<b>普通用户</b>：装包和少数要 root 的工具（perf、trace-cmd、ipmitool 等）第一次点击时
             会弹一个<b>密码框</b>，输一次 sudo 密码，本次打开页面内都有效（不保存、刷新即失效）。
             其余工具不用 root，点了直接跑。`)
        : `当前是<b>普通用户</b>，且这台机器上没有 pkexec / sudo 可用 —— 装包和要 root 的工具跑不了。
           请改用 <code>sudo hwbox --gui</code> 启动。`, s.can_install ? "" : "bad") : ""}

    <div class="job-console" id="jobCon" ${toolLog ? "" : "hidden"}>
      <div class="jc-top">
        <span class="jc-dot"></span>
        <b id="jcTitle">${esc(toolLogTitle)}</b>
        <span class="jc-state" id="jcState">${esc(toolLogState)}</span>
        <span class="jc-grow"></span>
        <button class="btn xs" id="jcStop">停止</button>
        <button class="btn xs ghost" id="jcHide">收起</button>
      </div>
      <div class="jc-live" id="jcLive"></div>
      <pre id="jcLog">${esc(toolLog)}</pre>
    </div>

    <div class="kbd-hint">
      <span>键盘操作：</span>
      <span><kbd>↑</kbd><kbd>↓</kbd> 选行</span>
      <span><kbd>Enter</kbd> 一键运行 / 安装</span>
      <span><kbd>i</kbd> 安装</span><span><kbd>r</kbd> 运行</span>
      <span><kbd>c</kbd> 复制命令</span><span><kbd>o</kbd> 官网</span>
    </div>

    <div class="grid g4 mb12">
      ${stat("已安装", have, "/ " + total,
             have ? "可直接调用" : "都在等你装", have ? "var(--ok)" : "")}
      ${stat("源里可装", installable.length, "个", (s.pm_label || "本机") + " 口径")}
      ${stat("需自行下载", manual, "个", "官方渠道或源码")}
      ${stat("能在界面跑", canRun, "个", canRun ? "点「运行」直接执行" : "先装再跑")}
    </div>

    ${page.bulk ? card("一条命令装完本页源里可得的 " + installable.length + " 个包",
      `<div class="cmdbox"><code>${esc(page.bulk)}</code>
        <button class="btn sm" id="btnBulk">复制</button></div>`,
      { flush: true, style: "margin-bottom:12px" }) : ""}

    ${others.length ? card("工具按部件分到了各页",
      `<div class="rel-rows">${others.map(p => `
        <div class="tool-row jump ${p.have ? "on" : "off"}" data-gopage="${esc(PAGE_ROUTE[p.key] || p.key)}"
             title="去「${esc(p.title)}」页看看">
          <span class="tk"></span>
          <div class="tn"><b>${esc(p.title)}</b>
            <i>${p.total} 个工具 · 该页末尾就能装、能跑</i></div>
          <div class="acts"><span class="cnt${p.have ? " on" : ""}">${p.have}/${p.total} 已装</span>
            <button class="btn xs ghost">去这页</button></div>
        </div>`).join("")}</div>`,
      { flush: true, style: "margin-bottom:12px" }) : ""}

    ${note("每行四个按钮：<b>复制</b>（拿命令自己跑）/ <b>安装</b> / <b>运行</b> / <b>官网</b>。灰掉的是当前用不了，鼠标停上去看原因。左边「只读 / 加压 / 改引导 / 写固件」是风险标记，不是按钮；「加压」类运行要点两次确认。"
      + " 能在界面里跑的都是「参数固定、单次跑完、有硬超时」的；TUI 监控（htop / btop / sensors）、要填对端地址的、写固件的只给命令，不代跑。"
      + (s.missing ? ` 其中 ${s.missing} 个在 ${esc(s.pm_label || "当前发行版")} 的源里没有对应包。` : ""), "")}

    <div class="tool-cats">
      ${cats.map(c => card(c.title, c.items.map(rowHtml).join(""), {
        flush: true,
        right: `<span class="cnt${c.have ? " on" : ""}">${c.have}/${c.total}</span>`
      })).join("")}
    </div>

    <div class="legend-box">${legend}</div>
    `;
    bind(s, installable.map(x => x.name));
    if (toolLog) showLog(toolLogTitle, toolLog, toolLogState);

    $$("[data-gopage]").forEach(el => {
      el.onclick = ev => { if (!ev.target.closest("button")) go(el.dataset.gopage); };
    });

    const bulkBtn = $("#btnBulk");
    if (bulkBtn) {
      bulkBtn.onclick = async () => {
        const ok = await copyToClipboard(page.bulk);
        bulkBtn.textContent = ok ? "已复制" : "复制失败";
        if (!ok) toast("复制失败：请手动选中命令框里的文字", "bad");
        setTimeout(() => { bulkBtn.textContent = "复制"; }, 1600);
      };
    }
  }

  main.innerHTML = loading("正在扫描本机已装的工具…");
  await draw();
}

/* ============================================================
   页面：报告
   ============================================================ */
async function pageReport(main) {
  main.innerHTML = loading("正在生成报告…");
  const [r, meta] = await Promise.all([api("/api/report"), api("/api/meta")]);
  const hasPdf = !!(meta && meta.pdf);
  const d = new Date();
  const stamp = `${d.getFullYear()}${String(d.getMonth() + 1).padStart(2, "0")}${
    String(d.getDate()).padStart(2, "0")}-${String(d.getHours()).padStart(2, "0")}${
    String(d.getMinutes()).padStart(2, "0")}`;

  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">检测报告</h1>
        <p class="page-desc">下面这份排版好的报告可以打印成 PDF 发给客户，
          纯文本那份贴工单、发聊天窗口</p></div>
      <div class="actions">
        <button class="btn" id="btnCopy">复制纯文本</button>
        <button class="btn" id="btnTxt">下载 TXT</button>
        <a class="btn" href="/api/report/html" target="_blank" rel="noopener">新窗口打开</a>
        <a class="btn" href="/api/report/html?download=1">下载 HTML</a>
        <a class="btn primary${hasPdf ? "" : " off"}" id="btnPdf"
           href="${hasPdf ? "/api/report/pdf" : "#"}"
           title="${hasPdf ? "用本机 Chrome/Chromium 内核直接打印成 PDF"
                            : "没找到 Chrome/Edge/Chromium，打开报告后按 Ctrl+P 另存为 PDF"}">
          ${hasPdf ? "下载 PDF" : "PDF（需浏览器）"}</a>
      </div>
    </div>

    ${card("排版版报告（A4，可直接打印）",
      `<iframe class="rep-frame" src="/api/report/html" title="硬件检测报告"></iframe>`,
      { flush: true })}

    <div class="rep-txt">
      <details>
        <summary>纯文本版（贴工单用，${r.text.length} 字符）</summary>
        <pre class="report">${esc(r.text)}</pre>
      </details>
    </div>
  `;

  if (!hasPdf) {
    $("#btnPdf").onclick = ev => {
      ev.preventDefault();
      toast("没找到 Chrome/Chromium：请用「新窗口打开」后按 Ctrl+P 另存为 PDF", "warn");
    };
  }
  $("#btnCopy").onclick = async () => {
    const ok = await copyToClipboard(r.text);
    $("#btnCopy").textContent = ok ? "已复制" : "复制失败";
    if (!ok) toast("复制失败：请展开纯文本版手动选中", "bad");
    setTimeout(() => { $("#btnCopy").textContent = "复制纯文本"; }, 1600);
  };
  $("#btnTxt").onclick = () => {
    const blob = new Blob([r.text], { type: "text/plain;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `hwbox-report-${stamp}.txt`;
    a.click();
    URL.revokeObjectURL(a.href);
  };
}

/* ============================================================
   任务轮询
   ============================================================ */
function pollJob(id, onTick, every) {
  return new Promise((resolve, reject) => {
    let alive = true;
    const tick = async () => {
      if (!alive) return;
      try {
        const snap = await api("/api/job?id=" + encodeURIComponent(id));
        if (onTick) onTick(snap);
        if (snap.state === "running") {
          setTimeout(tick, every || 400);
        } else {
          alive = false;
          resolve(snap);
        }
      } catch (e) {
        alive = false;
        reject(e);
      }
    };
    tick();
  });
}

/* ============================================================
   路由与启动
   ============================================================ */
/* ---------- 工具页：↑↓ 选行、Enter 一键跑/装、i 安装 r 运行 c 复制 o 官网 ---------- */
let toolSel = 0;

function toolsRows() {
  return Array.prototype.slice.call(document.querySelectorAll(".tool-row:not(.jump)"));
}

function toolsSelect(i, scroll) {
  const rows = toolsRows();
  if (!rows.length) return;
  toolSel = Math.max(0, Math.min(rows.length - 1, i));
  rows.forEach((r, k) => r.classList.toggle("sel", k === toolSel));
  if (scroll !== false) rows[toolSel].scrollIntoView({ block: "nearest" });
}

function toolsAct(kind) {
  const row = toolsRows()[toolSel];
  if (!row) return;
  const name = ((row.querySelector(".tn b") || {}).textContent || "").trim();
  let btn;
  if (kind === "run") btn = row.querySelector("button[data-run]");
  else if (kind === "install") btn = row.querySelector("button[data-install]");
  else if (kind === "copy") btn = row.querySelector("button[data-copy]");
  else if (kind === "web") btn = row.querySelector("a.btn");
  else {
    btn = row.querySelector("button[data-run]")
      || row.querySelector("button[data-install]")
      || row.querySelector("button[data-copy]");
  }
  if (!btn || btn.disabled) {
    const what = kind === "install" ? "安装" : kind === "run" ? "运行" : "执行";
    toast(name + "：这一项不能直接" + what + "，把鼠标移到行尾按钮上看原因", "warn", 3800);
    return;
  }
  btn.click();
  // 加压类第一次点只是「上膛」，键盘用户看不到鼠标的悬停提示，得明说要再按一次
  if (btn.dataset && btn.dataset.danger === "1" && btn.dataset.armed === "1") {
    toast(name + " 是加压测试，再按一次 " + (kind === "run" ? "r" : "Enter")
          + " 确认运行（4 秒内）", "warn", 4200);
  }
}

document.addEventListener("keydown", ev => {
  if (S.page !== "suite") return;
  const t = ev.target;
  if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable)) return;
  if (document.querySelector(".modal-mask")) return;
  const rows = toolsRows();
  if (!rows.length) return;
  const k = ev.key;
  if (k === "ArrowDown" || k === "j") { ev.preventDefault(); toolsSelect(toolSel + 1); }
  else if (k === "ArrowUp" || k === "k") { ev.preventDefault(); toolsSelect(toolSel - 1); }
  else if (k === "Enter") { ev.preventDefault(); toolsAct("any"); }
  else if (k === "i" || k === "I") { ev.preventDefault(); toolsAct("install"); }
  else if (k === "r" || k === "R") { ev.preventDefault(); toolsAct("run"); }
  else if (k === "c" || k === "C") { ev.preventDefault(); toolsAct("copy"); }
  else if (k === "o" || k === "O") { ev.preventDefault(); toolsAct("web"); }
});

const PAGES = {
  overview: pageOverview,
  cpu: pageCpu,
  memory: pageMemory,
  storage: pageStorage,
  gpu: pageGpu,
  sensors: pageSensors,
  net: pageNet,
  pcie: pagePcie,
  bench: pageBench,
  stress: pageStress,
  screen: pageScreen,
  modeltest: pageModelTest,
  suite: pageSuite,
  acceptance: pageAcceptance,
  tools: pageSuite,     // 老链接 #tools 仍然可用：外部工具已拆到各部件页
  report: pageReport,
  alerts: pageAlerts,
};

/* ---------- 页面级定时刷新：每秒拉自己的接口，只重画该重画的那几块 ----------
   不整页重排：整页 re-render 会闪、会丢滚动位置、会打断正在点的按钮。
   apply(d) 自己决定动哪几个节点，拉失败就留着上一轮的数。 */
let _polls = [];

function stopPolls() {
  _polls.forEach(t => clearInterval(t));
  _polls = [];
}

function mountPoll(fetchFn, apply, ms) {
  let busy = false;
  const tick = async () => {
    if (busy || document.hidden) return;
    busy = true;
    try { apply(await fetchFn()); } catch (e) { /* 这一次没拿到，下一秒再说 */ }
    busy = false;
  };
  tick();
  _polls.push(setInterval(tick, ms || 1000));
}

/* 页头的「每秒刷新」标记，插在按钮前面 */
function liveBadge() {
  return `<span class="ro-tag"><i class="live-dot"></i>1 s</span>`;
}

async function render(force) {
  const main = $("#content");
  const fn = PAGES[S.page] || PAGES.overview;
  // 换页先掐掉上一页的实时轮询，免得越积越多；深度模式由页面自己重新标
  stopPageTimers();
  main.classList.remove("deep");
  try {
    await fn(main, force);
  } catch (e) {
    main.innerHTML = `<div class="page-head"><div><h1>出错了</h1></div></div>
      ${note(esc(e.message || String(e)), "bad")}`;
  }
}

function stopPageTimers() {
  stopLive();
  stopPolls();
  if (stressTimer) { clearInterval(stressTimer); stressTimer = 0; }
}

/* ---------- 全机告警：后台规则（温度 / 内存 / 磁盘 / SMART / PCIe / Replay） ----------
   每 5 秒拉一次 /api/alerts，未确认的活跃告警按严重程度压在顶栏下面；
   点「✓」确认这条告警（写入告警状态，后台恢复前不再打扰顶栏），
   点「查看告警」进入 #alerts 页配置规则、看历史与操作审计。 */
let _alarmTimer = 0;

async function alarmTick() {
  const box = $("#alarmStrip");
  if (!box) return;
  let d;
  try { d = await api("/api/alerts?light=1"); } catch (e) { return; }
  const active = (d.active || []).filter(a => !a.acked);
  if (!active.length) {
    box.hidden = true; box.innerHTML = "";
    return;
  }
  const bad = active.some(a => a.level === "bad");
  const top = active.find(a => a.level === "bad") || active[0];
  const more = active.length > 1 ? `；另有 ${active.length - 1} 项` : "";
  const canAck = d.can_edit !== false;
  box.className = "alarm-strip " + (bad ? "bad" : "warn");
  box.hidden = false;
  box.innerHTML = `
    <span class="as-ic">!</span>
    <span class="as-txt"><b>${bad ? "严重告警" : "异常告警"}</b>
      ${esc(top.title || "")}
      <span class="as-th">${esc(top.detail || "")}${more}</span></span>
    <a class="as-go" href="#alerts">查看告警</a>
    ${canAck ? `<button class="as-x" id="alarmAck" title="确认这条告警">✓</button>` : ""}`;
  const ack = $("#alarmAck");
  if (ack) ack.onclick = async () => {
    try {
      const r = await fetch("/api/alerts/ack", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: top.id, acked: true }) });
      const j = await r.json();
      if (j.error) throw new Error(j.error);
    } catch (e) { toast("确认失败：" + e.message, "warn", 3200); }
    alarmTick();
    if (S.page === "alerts") render(true);
  };
}

function startAlarmWatch() {
  alarmTick();
  if (!_alarmTimer) _alarmTimer = setInterval(() => {
    if (!document.hidden) alarmTick();
  }, 5000);
}

// 主题切换：色点按钮 + localStorage 记住选择
function initTheme() {
  const box = $("#themePick");
  if (!box) return;
  const saved = (() => { try { return localStorage.getItem("hwbox-theme") || "graphite"; } catch (e) { return "graphite"; } })();
  const apply = name => {
    if (name && name !== "graphite") document.documentElement.setAttribute("data-theme", name);
    else document.documentElement.removeAttribute("data-theme");
    try { localStorage.setItem("hwbox-theme", name); } catch (e) {}
    Array.prototype.forEach.call(box.querySelectorAll("button"), b => {
      b.classList.toggle("on", b.dataset.theme === name);
    });
  };
  Array.prototype.forEach.call(box.querySelectorAll("button"), b => {
    b.onclick = () => apply(b.dataset.theme);
  });
  apply(saved);
}

function boot() {
  const hash = (location.hash || "").replace("#", "");
  if (PAGES[hash]) S.page = hash;
  initTheme();
  renderNav();
  refreshTop();
  startAlarmWatch();
  render();

  // 心跳用于服务端判断窗口是否已关闭：隐藏标签页也要发，否则最小化两分钟会被当成已关闭
  setInterval(() => {
    fetch("/api/ping").catch(() => {});
  }, 15000);
}

window.addEventListener("hashchange", () => {
  const hash = (location.hash || "").replace("#", "");
  if (PAGES[hash] && hash !== S.page) go(hash);
});

document.addEventListener("DOMContentLoaded", boot);
