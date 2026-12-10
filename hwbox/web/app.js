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
  return `<div class="card"${opt.style ? ` style="${opt.style}"` : ""}>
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

function note(html, kind) {
  const ic = kind === "bad" ? "✕" : kind === "warn" ? "!" : "i";
  return `<div class="note ${kind || ""}"><span class="ic">${ic}</span><div>${html}</div></div>`;
}

function ring(score, color, size) {
  size = size || 112;
  const r = size / 2 - 9, c = 2 * Math.PI * r;
  const pct = Math.max(0, Math.min(100, score / 26));
  return `<div class="ring" style="width:${size}px;height:${size}px">
    <svg width="${size}" height="${size}">
      <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none"
        stroke="#1b2431" stroke-width="9"/>
      <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none"
        stroke="${color}" stroke-width="9" stroke-linecap="round"
        stroke-dasharray="${c}" stroke-dashoffset="${c * (1 - pct / 100)}"
        style="transition:stroke-dashoffset .6s ease"/>
    </svg>
    <div class="mid"><div class="n" style="color:${color}">${score === null ? "—" : score}</div>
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
  return { ok: "#35d39a", warn: "#f2b23e", bad: "#fb7185", blue: "#5b9dfa",
           cyan: "#29d3e8", mute: "#6b7789" }[kind] || "#dde5ef";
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
  bench: '<path d="M2 13V7M6 13V3M10 13V6M14 13V9"/>',
  stress: '<path d="M8 1.5 2 12.5h12L8 1.5z"/><path d="M8 6v3.5"/>',
  screen: '<rect x="1.2" y="2.5" width="12.6" height="9" rx="1.4"/><path d="M5.2 14h4.6M7.5 11.5V14"/>',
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
  { sec: "测试" },
  { id: "bench", name: "综合跑分" },
  { id: "stress", name: "压力测试" },
  { id: "screen", name: "屏幕测试" },
  { sec: "工具" },
  { id: "tools", name: "外部工具" },
  { sec: "输出" },
  { id: "report", name: "检测报告" },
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
    chips.push(`<span class="chip${m.root ? "" : " warn"}"><span class="d"></span>${
      m.root ? "root" : "普通用户"}</span>`);
    chips.push(`<span class="chip${m.smartctl ? "" : " bad"}"><span class="d"></span>SMART ${
      m.smartctl ? "可用" : "缺失"}</span>`);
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
  // 统计卡放不下「CPU @ 2.40GHz」这一截，频率在核心配置里已经有了
  const shortCpu = cpuName.replace(/\s*CPU\s*@.*$/i, "").replace(/\s+/g, " ").trim();
  const gpus = o.gpu || [];
  const disks = o.disks || [];
  // 显卡名动辄 30+ 字符（NVIDIA Corporation GA102GL [RTX A6000]），
  // 厂商名在副标题和详情里都有，卡面上先去掉再截，别被硬切在半个型号上
  const gpuFull = gpus.length ? (gpus[0].name || "—") : "未检测到";
  const gpuShort = gpuFull
    .replace(/^(NVIDIA|AMD|ATI|Intel)\s+(Corporation|Inc\.?|Advanced Micro Devices.*?)\s*/i, "")
    .replace(/\s+/g, " ").trim();
  const gpuName = gpuShort.length > 24 ? gpuShort.slice(0, 23) + "…" : gpuShort;

  const diskTotal = disks.reduce((a, d) => a + (d.size || 0), 0);
  const hs = o.health.items || [];
  const hl = o.health.level;

  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">系统概览</h1>
        <p class="page-desc">${esc(sys.hostname)} · ${esc(sys.os)} · 内核 ${esc(sys.kernel)}</p></div>
      <div class="actions"><button class="btn" id="btnRefresh">重新检测</button></div>
    </div>

    <div class="grid g4 mb12">
      ${stat("处理器", esc(shortCpu.length > 34 ? shortCpu.slice(0, 34) + "…" : shortCpu), "",
             `${cpu.cores || "?"} 核 / ${cpu.threads || "?"} 线程`, "", cpuName)}
      ${stat("内存", fmtBytes(mem.total), "",
             `已用 ${memPct.toFixed(0)}% · 可用 ${fmtBytes(mem.available)}`)}
      ${stat("存储", fmtBytes(diskTotal), "", `${disks.length} 块物理设备`)}
      ${stat("显卡", esc(gpuName), "",
             gpus.length > 1 ? `共 ${gpus.length} 个适配器` : "板载或集成",
             "", gpuFull)}
    </div>

    <div class="grid g23 mb12">
      ${card("核心配置", kvRows([
        ["处理器", esc(cpuName), "plain"],
        ["主频", `${fmtHz(cpu.freq)}${cpu.freq_max ? " / 最高 " + fmtHz(cpu.freq_max) : ""}`],
        ["核心", `${cpu.cores || "?"} 核 ${cpu.threads || "?"} 线程`],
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
  `;
  $("#btnRefresh").onclick = () => render(true);
  await renderRelatedTools(main, ["sys"], "系统与追踪 · 相关压测工具", force);
}

/* ============================================================
   页面：处理器
   ============================================================ */
async function pageCpu(main, force) {
  main.innerHTML = loading("正在读取处理器信息…");
  const c = await api("/api/cpu");
  const per = c.per_core || [];
  const flags = c.flags || [];
  const KEY = ["sse4_2", "avx", "avx2", "avx512f", "aes", "sha_ni", "vmx", "smep",
               "fma", "bmi2", "rdrand", "pdpe1gb", "f16c", "xsave"];
  const has = KEY.filter(k => flags.includes(k));

  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">处理器</h1>
        <p class="page-desc">${esc(c.model || "—")}</p></div>
      <div class="actions"><button class="btn" id="btnRefresh">刷新</button></div>
    </div>

    <div class="grid g4 mb12">
      ${stat("核心 / 线程", `${c.cores || "?"} / ${c.threads || "?"}`, "",
             esc(c.vendor || "—"))}
      ${stat("当前频率", fmtHz(c.freq), "",
             c.freq_max ? "最高 " + fmtHz(c.freq_max) : "无 cpufreq")}
      ${stat("使用率", (c.usage || 0).toFixed(0), "%", "总体负载",
             tone(usageKind(c.usage || 0)))}
      ${stat("温度", c.temp ? c.temp.toFixed(0) : "—", c.temp ? "°C" : "",
             c.temp ? "实时" : "未暴露传感器",
             c.temp ? tone(tempKind(c.temp)) : "")}
    </div>

    <div class="grid g2 mb12">
      ${card("规格", kvRows([
        ["型号", esc(c.model || "—"), "plain"],
        ["厂商", esc(c.vendor || "—")],
        ["架构", esc(c.arch || "—")],
        ["标称频率", c.mhz ? Math.round(c.mhz) + " MHz" : "—"],
        ["缓存", esc(c.cache || "—")],
      ]))}
      ${card("缓存层级", (c.caches || []).length ? table(
        [{ t: "层级" }, { t: "类型" }, { t: "容量", num: true }],
        (c.caches || []).map(x => ["L" + x.level, x.type, x.size])
      ) : empty("未读取到缓存信息"), { flush: true })}
    </div>

    ${card("每核负载", per.length ? `<div class="grid" style="grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px">
      ${per.map((v, i) => `<div class="row" style="gap:7px">
        <span class="mono" style="font-size:10.5px;color:var(--fg-faint);flex:0 0 26px">
          #${i}</span>${bar(v, usageKind(v))}
        <span class="mono" style="font-size:10.5px;color:var(--fg-dim);flex:0 0 32px;text-align:right">
          ${v.toFixed(0)}%</span></div>`).join("")}</div>`
      : empty("未读到每核数据（需要 /proc/stat）"))}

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
  await renderRelatedTools(main, ["cpu"], "处理器 · 相关压测工具", force);
}

/* ============================================================
   页面：内存
   ============================================================ */
async function pageMemory(main, force) {
  main.innerHTML = loading("正在读取内存信息…");
  const m = await api("/api/memory");
  const pct = m.total ? m.used * 100 / m.total : 0;
  const buff = m.buffers || 0, cached = m.cached || 0;
  const swapPct = m.swap_total ? m.swap_used * 100 / m.swap_total : 0;

  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">内存</h1>
        <p class="page-desc">总量 ${fmtBytes(m.total)} · 已用 ${fmtBytes(m.used)}</p></div>
      <div class="actions"><button class="btn" id="btnRefresh">刷新</button></div>
    </div>

    <div class="grid g4 mb12">
      ${stat("物理内存", fmtBytes(m.total), "", "MemTotal")}
      ${stat("已用", fmtBytes(m.used), "", `占用 ${pct.toFixed(0)}%`, tone(usageKind(pct)))}
      ${stat("可用", fmtBytes(m.available), "", "含可回收缓存")}
      ${stat("交换分区", m.swap_total ? fmtBytes(m.swap_total) : "未启用", "",
             m.swap_total ? `已用 ${swapPct.toFixed(0)}%` : "无 swap")}
    </div>

    <div class="grid g23 mb12">
      ${card("使用明细", `
        ${barRow("已用", pct, fmtBytes(m.used), usageKind(pct))}
        ${barRow("缓冲", buff / m.total * 100, fmtBytes(buff), "blue")}
        ${barRow("缓存", cached / m.total * 100, fmtBytes(cached), "blue")}
        ${m.swap_total ? barRow("Swap", swapPct, fmtBytes(m.swap_used), usageKind(swapPct)) : ""}
        <div style="margin-top:12px;border-top:1px solid var(--line-soft);padding-top:10px">
          ${kvRows([
            ["MemFree", fmtBytes(m.free)],
            ["MemAvailable", fmtBytes(m.available)],
            ["Buffers", fmtBytes(buff)],
            ["Cached", fmtBytes(cached)],
          ])}
        </div>`)}
      ${card("带宽实测", `
        <div style="padding:6px 0 10px;text-align:center">
          <div class="mono" style="font-size:26px;font-weight:700;color:var(--cyan)">
            ${m.bandwidth || "—"}</div>
          <div style="font-size:10.5px;color:var(--fg-faint);letter-spacing:.1em;margin-top:4px">
            MB/s 顺序读写</div>
        </div>
        <button class="btn primary" id="btnMemBench" style="width:100%">运行内存带宽测试</button>
        <div id="memBenchMsg" style="font-size:11px;color:var(--fg-mute);margin-top:9px;text-align:center">
          约 1 秒，只读遍历内存，不影响系统</div>`)}
    </div>

    ${card("内存条明细", (m.modules || []).length ? table(
      [{ t: "插槽", name: true }, { t: "容量" }, { t: "类型" }, { t: "频率" },
       { t: "厂商" }, { t: "型号" }, { t: "Rank" }],
      m.modules.map(x => [esc(x.slot), x.size, x.type, x.speed,
                          esc(x.vendor), esc(x.part), x.rank])
    ) : empty("需要 dmidecode 与 root 权限才能读取内存条信息"), { flush: true })}
  `;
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
  await renderRelatedTools(main, ["mem"], "内存 · 相关压测工具", force);
}

/* ============================================================
   页面：磁盘
   ============================================================ */
async function pageStorage(main, force) {
  main.innerHTML = loading("正在枚举磁盘…");
  const r = await api("/api/disks");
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
          ${r.smartctl ? "已启用" : "不可用"}${r.root ? "" : " · 非 root，健康数据可能读不到"}</p></div>
      <div class="actions"><button class="btn" id="btnRefresh">重新扫描</button></div>
    </div>

    ${!r.smartctl ? note(`未安装 <code>smartmontools</code>，健康度无法读取。安装后重试：
      <code>sudo apt install smartmontools</code>`, "warn") : ""}
    ${r.smartctl && !r.root ? note(`读取 SMART 需要 root。可以这样启动：
      <code>sudo hwbox --gui</code>`, "warn") : ""}

    <div class="grid g32">
      <div class="card">
        <div class="card-head"><span class="card-title">设备列表</span></div>
        <div class="card-body flush"><div class="dev-list" id="devList"></div></div>
      </div>
      <div id="diskDetail"></div>
    </div>
  `;

  const list = $("#devList");
  list.innerHTML = disks.map(d => `
    <div class="dev${d.node === S.disk ? " on" : ""}" data-node="${esc(d.node)}">
      <div class="r1"><span class="node">${esc(d.node)}</span>
        ${d.health ? tag(d.health.text, d.health.level) : ""}
        <span style="margin-left:auto;font-size:10.5px;color:var(--fg-faint)"
          class="mono">${fmtBytes(d.size)}</span></div>
      <div class="r2">${esc(d.model)} · ${esc(d.media)} · ${esc(d.bus)}</div>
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

  $("#btnRefresh").onclick = () => render(true);
  showDisk(S.disk);
  await renderRelatedTools(main, ["disk"], "磁盘 · 相关压测工具", force);
}

async function showDisk(node) {
  const box = $("#diskDetail");
  if (!box) return;
  box.innerHTML = card("SMART 健康", loading("正在读取 SMART…"),
                       { right: tag("读取中…") }) + loading("");

  let s;
  try {
    s = await api("/api/disk/smart?node=" + encodeURIComponent(node));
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

    ${card("分区结构", parts.length ? table(
      [{ t: "分区", name: true }, { t: "文件系统" }, { t: "卷标" }, { t: "挂载点" }, { t: "容量", num: true }],
      parts.map(p => [p.name, p.fstype, p.label || "—",
        p.mount || tag("未挂载", ""), fmtBytes(p.size)])
    ) : empty("该设备没有分区表，可能整盘使用或未初始化"), { flush: true, style: "margin-top:12px" })}

    <div class="card" style="margin-top:12px">
      <div class="card-head"><span class="card-title">读写测速</span>
        <span class="right"><span style="font-size:10.5px;color:var(--fg-faint)">
          测试文件建在 ${esc(s.usage ? "挂载点" : "临时目录")}，测完自动删除</span></span></div>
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
          <div style="font-size:11px;color:var(--fg-faint)">
            测试目录 ${esc(d.mount)} · 得分 ${d.score}</div>`;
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
async function pageGpu(main, force) {
  main.innerHTML = loading("正在读取显卡信息…");
  const g = await api("/api/gpu");
  const cards = g.cards || [];
  const drv = g.driver || {};

  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">显卡</h1>
        <p class="page-desc">${cards.length} 个显示适配器</p></div>
      <div class="actions"><button class="btn" id="btnRefresh">刷新</button></div>
    </div>

    ${cards.length ? `<div class="grid g2">${cards.map((c, i) => card(
      c.name || "适配器 " + (i + 1),
      kvRows([
        ["PCI 插槽", esc(c.slot || "—")],
        ["PCI ID", esc(c.pci_id || "—")],
        ["驱动", esc(drv.driver || "—")],
      ]), { right: tag(i === 0 ? "主显示" : "副", i === 0 ? "cyan" : "") }
    )).join("")}</div>` : empty("未检测到显卡（lspci 不可用或为纯核显服务器）")}

    ${Object.keys(drv).length ? card("运行状态", table(
      [{ t: "项目" }, { t: "数值", name: true }],
      [["型号", esc(drv.name || "—")], ["驱动版本", drv.driver || "—"],
       ["显存", drv.mem ? drv.mem + " MB" : "—"],
       ["温度", drv.temp ? drv.temp + " °C" : "—"],
       ["利用率", drv.util !== undefined ? drv.util + " %" : "—"]]
    ), { flush: true, style: "margin-top:12px" }) : ""}

    ${!g.has_nvidia ? note(`未检测到 <code>nvidia-smi</code>。NVIDIA 卡的实时状态需要专有驱动，
      装好后这里会多出显存、温度与利用率。`, "") : ""}
  `;
  $("#btnRefresh").onclick = () => render(true);
  await renderRelatedTools(main,
    ["gpu_drv", "gpu_nv", "gpu_amd", "gpu_intel", "gpu_gen"], "显卡 · 相关压测工具", force);
}

/* ============================================================
   页面：传感器
   ============================================================ */
async function pageSensors(main) {
  main.innerHTML = loading("正在读取传感器…");
  const s = await api("/api/sensors");
  const grp = s.groups || {};
  const temps = grp.temp || [], fans = grp.fan || [];
  const volts = grp.in || [], pows = grp.power || [];
  const total = (s.items || []).length;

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

  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">传感器</h1>
        <p class="page-desc">数据来自内核 hwmon 子系统，共 ${total} 个读数</p></div>
      <div class="actions"><button class="btn" id="btnRefresh">刷新</button></div>
    </div>

    <div class="grid g4 mb12">
      ${stat("处理器温度", s.cpu_temp ? s.cpu_temp.toFixed(0) : "—", s.cpu_temp ? "°C" : "",
             s.cpu_temp ? "实时" : "未暴露", s.cpu_temp ? tone(tempKind(s.cpu_temp)) : "")}
      ${stat("温度传感器", temps.length, "路", maxTemp ? "最高 " + maxTemp.toFixed(0) + "°C" : "无数据")}
      ${stat("风扇", fans.length, "路", fans.length ? "有转速数据" : "无风扇数据")}
      ${stat("电压 / 功耗", `${volts.length} / ${pows.length}`, "路", "hwmon 采集")}
    </div>

    <div class="grid g2">
      ${card("温度", rowsHtml(temps, num1, "°C"))}
      ${card("风扇转速", rowsHtml(fans, num0, "RPM"))}
      ${card("电压", rowsHtml(volts, num3, "V"))}
      ${card("功耗", rowsHtml(pows, num1, "W"))}
    </div>

    ${total === 0 ? note(`没有读到任何 hwmon 传感器。先加载内核模块：
      <code>sudo modprobe coretemp</code>（Intel）或 <code>sudo modprobe k10temp</code>（AMD），
      也可安装 <code>lm-sensors</code> 后执行 <code>sudo sensors-detect</code>。`, "warn") : ""}
  `;
  $("#btnRefresh").onclick = () => render(true);
}

/* ============================================================
   页面：网络
   ============================================================ */
async function pageNet(main, force) {
  main.innerHTML = loading("正在读取网卡…");
  const n = await api("/api/net");
  const list = n.ifaces || [];
  const up = list.filter(i => i.state === "up");

  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">网络</h1>
        <p class="page-desc">${list.length} 个接口 · ${up.length} 个已启用</p></div>
      <div class="actions"><button class="btn" id="btnRefresh">刷新</button></div>
    </div>

    <div class="grid g4 mb12">
      ${stat("接口总数", list.length, "个", "不含 loopback")}
      ${stat("已启用", up.length, "个", "operstate = up")}
      ${stat("总接收", fmtBytes(list.reduce((a, i) => a + (i.rx || 0), 0)), "", "自开机累计")}
      ${stat("总发送", fmtBytes(list.reduce((a, i) => a + (i.tx || 0), 0)), "", "自开机累计")}
    </div>

    ${card("接口列表", table(
      [{ t: "接口", name: true }, { t: "状态" }, { t: "速率", num: true }, { t: "驱动" },
       { t: "MAC" }, { t: "IPv4" }, { t: "接收", num: true }, { t: "发送", num: true }],
      list.map(i => [
        i.name,
        i.state === "up" ? tag("UP", "ok") : tag((i.state || "down").toUpperCase(), "warn"),
        i.speed ? i.speed + " Mb/s" : "—",
        i.driver || "—",
        i.mac || "—",
        (i.ipv4 || []).join(", ") || "—",
        fmtBytes(i.rx), fmtBytes(i.tx),
      ])) , { flush: true })}

    ${(n.users || []).length ? card("登录用户", table(
      [{ t: "会话", name: true }], (n.users || []).map(u => [esc(u)])
    ), { flush: true, style: "margin-top:12px" }) : ""}
  `;
  $("#btnRefresh").onclick = () => render(true);
  await renderRelatedTools(main, ["net"], "网络 · 相关压测工具", force);
}

/* ============================================================
   页面：综合跑分
   ============================================================ */
async function pageBench(main) {
  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">综合跑分</h1>
        <p class="page-desc">处理器、内存、磁盘三项加权，分数以同一基准归一化</p></div>
      <div class="actions">
        <div class="seg" id="durSeg">
          <button data-s="1" class="on">快速</button>
          <button data-s="3">标准</button>
        </div>
        <button class="btn primary" id="btnRun">开始跑分</button>
      </div>
    </div>

    <div class="grid g23">
      <div class="card">
        <div class="card-head"><span class="card-title">总评</span></div>
        <div class="card-body" id="benchTop">
          <div class="row" style="gap:18px">
            ${ring(0, "#2a3446", 118)}
            <div style="min-width:0">
              <div style="font-size:15px;font-weight:650;color:var(--fg-mute)" id="gradeText">尚未测试</div>
              <div style="font-size:11.5px;color:var(--fg-mute);margin-top:5px;line-height:1.6"
                id="gradeDesc">点击右上角开始，约 10 秒</div>
            </div>
          </div>
        </div>
      </div>
      <div class="card">
        <div class="card-head"><span class="card-title">分项</span>
          <span class="right" id="benchState"></span></div>
        <div class="card-body" id="benchBody">
          ${barRow("处理器", 0, "—")}
          ${barRow("内存", 0, "—", "blue")}
          ${barRow("磁盘", 0, "—", "ok")}
        </div>
      </div>
    </div>

    <div class="card" id="rawCard" style="margin-top:12px;display:none">
      <div class="card-head"><span class="card-title">原始数值</span></div>
      <div class="card-body flush" id="rawBox"></div>
    </div>

    <div class="grid g2 mt12">
      ${card("评分口径", `
        <div class="kv-rows">
          ${[["处理器", "单核 60% + 多核 40%，再按基准归一"],
             ["总评", "处理器 50% + 内存 25% + 磁盘 25%"],
             ["归一基准", "单核 16M 次/秒、多核 240M 次/秒、内存 12 GB/s、磁盘 2 GB/s"],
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
    </div>

    <div id="benchNote">${note(`跑分会在临时目录写入 64 MB 测试文件并删除；多核成绩靠多进程并行测得。
      同一台机器两次结果差异超过 5% 时，多半是有其他负载在跑。`, "")}</div>
  `;

  let dur = 1;
  $$("#durSeg button").forEach(b => {
    b.onclick = () => {
      dur = Number(b.dataset.s);
      $$("#durSeg button").forEach(x => x.classList.toggle("on", x === b));
    };
  });

  $("#btnRun").onclick = async (e) => {
    const btn = e.target;
    btn.disabled = true;
    btn.textContent = "测试中…";
    const st = $("#benchState"), body = $("#benchBody");
    st.innerHTML = tag("运行中", "cyan");
    try {
      const r = await fetch("/api/job/bench", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ seconds: dur }) });
      const j = (await r.json()).job;
      const snap = await pollJob(j.id, s => {
        body.innerHTML = `${barRow("处理器", 0, "…")}
          <div style="font-size:11px;color:var(--cyan);margin-top:10px">${esc(s.message || "")}</div>
          <div style="margin-top:9px">${bar(s.progress * 100, "")}</div>`;
      });
      if (snap.state !== "done") {
        st.innerHTML = tag("已中断", "warn");
        body.innerHTML = note(esc(snap.error || "已取消"), "warn");
      } else {
        const d = snap.result;
        $("#benchTop").innerHTML = `<div class="row" style="gap:18px">
          ${ring(d.total, tone(d.level), 118)}
          <div style="min-width:0">
            <div style="font-size:16px;font-weight:700;color:${tone(d.level)}">${esc(d.grade)}</div>
            <div style="font-size:11.5px;color:var(--fg-mute);margin-top:5px;line-height:1.6">
              ${esc(d.desc)}</div>
            <div class="mono" style="font-size:10.5px;color:var(--fg-faint);margin-top:8px">
              用时 ${snap.elapsed}s · ${esc(d.raw.mode || "")}</div>
          </div></div>`;

        const max = Math.max(...d.parts.map(p => p.score), 1);
        body.innerHTML = d.parts.map(p =>
          barRow(p.name, p.score / max * 100, p.score + " 分",
                 p.score >= 1200 ? "warn" : p.key === "mem" ? "blue" : p.key === "disk" ? "ok" : "")
        ).join("") + `<div style="margin-top:10px;border-top:1px solid var(--line-soft);padding-top:8px">
          ${d.sub.map(s => barRow("　" + s.name, s.score / Math.max(max, 1) * 100, s.score + " 分", "")).join("")}
        </div>`;
        st.innerHTML = tag("完成", "ok");

        $("#rawCard").style.display = "";
        $("#rawBox").innerHTML = table(
          [{ t: "项目", name: true }, { t: "实测值", num: true }, { t: "得分", num: true }],
          [["处理器 单核", fmtNum(d.raw.cpu_single) + " ops/s", d.sub[0].score],
           ["处理器 多核", fmtNum(d.raw.cpu_multi) + " ops/s", d.sub[1].score],
           ["内存带宽", fmtNum(d.raw.mem) + " MB/s", d.parts[1].score],
           ["磁盘顺序写", fmtNum(d.raw.disk_write) + " MB/s", "—"],
           ["磁盘顺序读", fmtNum(d.raw.disk_read) + " MB/s", d.parts[2].score],
           ["合计", "", d.total]]
        );
      }
    } catch (err) {
      body.innerHTML = note("跑分失败：" + esc(err.message), "bad");
    }
    btn.disabled = false;
    btn.textContent = "重新跑分";
  };
}

/* ============================================================
   页面：压力测试
   ============================================================ */
async function pageStress(main) {
  const cpu = await api("/api/cpu");
  const threads = cpu.threads || 1;
  main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">压力测试</h1>
        <p class="page-desc">让全部 ${threads} 个线程满载，同时记录温度与使用率，用于验证散热与供电</p></div>
      <div class="actions">
        <div class="seg" id="durSeg">
          <button data-s="15">15 秒</button>
          <button data-s="30" class="on">30 秒</button>
          <button data-s="60">60 秒</button>
          <button data-s="180">3 分钟</button>
        </div>
        <button class="btn primary" id="btnRun">开始</button>
      </div>
    </div>

    <div id="stressArea">
      ${card("就绪", `<div style="font-size:12px;color:var(--fg-dim);line-height:1.9">
        将启动 ${Math.min(32, threads)} 个满载进程，每秒钟采样一次处理器温度。
        测试期间整机响应会变慢，服务器上请在业务低峰执行。</div>`, { tight: true })}
    </div>
  `;

  let dur = 30;
  $$("#durSeg button").forEach(b => {
    b.onclick = () => {
      dur = Number(b.dataset.s);
      $$("#durSeg button").forEach(x => x.classList.toggle("on", x === b));
    };
  });

  $("#btnRun").onclick = async (e) => {
    const btn = e.target;
    btn.disabled = true;
    btn.textContent = "进行中…";
    const area = $("#stressArea");
    area.innerHTML = card("满载中", loading("正在启动…"));
    try {
      const r = await fetch("/api/job/stress", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ seconds: dur }) });
      const j = (await r.json()).job;
      const snap = await pollJob(j.id, s => {
        area.innerHTML = card("满载中", `
          <div class="row" style="margin-bottom:10px">${bar(s.progress * 100, "warn")}
            <span class="mono" style="font-size:11px;color:var(--fg-mute);flex:0 0 210px">
            ${esc(s.message || "")}</span></div>
          <div style="font-size:11px;color:var(--fg-faint)">持续 ${dur} 秒，温度每秒采样</div>`,
          { right: `<button class="btn danger" id="btnStop">停止</button>` });
        const st = $("#btnStop");
        if (st) st.onclick = () => fetch("/api/job/cancel", { method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: j.id }) });
      });

      if (snap.state !== "done") {
        area.innerHTML = card("已中断", note("测试被取消。", "warn"));
      } else {
        const d = snap.result;
        const samples = d.samples || [];
        const mx = Math.max(...samples.map(s => s.temp || 0), 1);
        area.innerHTML = `
          <div class="grid g4 mb12">
            ${stat("满载时长", d.seconds, "秒", `${d.workers} 进程`)}
            ${stat("最高温度", d.temp_max ? d.temp_max.toFixed(0) : "—", d.temp_max ? "°C" : "",
                   "峰值", d.temp_max ? tone(tempKind(d.temp_max)) : "")}
            ${stat("平均温度", d.temp_avg || "—", d.temp_avg ? "°C" : "", "全程均值")}
            ${stat("平均使用率", d.usage_avg || "—", "%", "全部线程")}
          </div>
          ${card("温度曲线", `<div class="row" style="align-items:flex-end;gap:3px;height:120px">
            ${samples.map(s => `<div title="${s.t}s · ${s.temp || "—"}°C" style="flex:1;
              height:${s.temp ? Math.max(4, s.temp / mx * 100) : 2}%;
              background:linear-gradient(180deg,${tone(tempKind(s.temp || 0))},#1b2431);
              border-radius:2px 2px 0 0"></div>`).join("")}</div>
            <div class="row" style="justify-content:space-between;margin-top:6px;
              font-size:10px;color:var(--fg-faint);font-family:var(--mono)">
              <span>0s</span><span>峰值 ${mx.toFixed(0)}°C</span><span>${d.seconds}s</span></div>`)}
          ${d.temp_max && d.temp_max >= 90
            ? note(`满载温度达到 ${d.temp_max.toFixed(0)}°C，散热余量不足，长期高负载可能降频。`, "bad")
            : note("满载温度在安全范围内。", "")}
        `;
      }
    } catch (err) {
      area.innerHTML = card("失败", note(esc(err.message), "bad"));
    }
    btn.disabled = false;
    btn.textContent = "重新测试";
  };
}

/* ============================================================
   页面：外部工具
   ============================================================ */
/* ============================================================
   页面：外部工具（能装、能跑）
   ============================================================ */
let toolLog = "";             // 上一次任务的输出：重绘后还能接上，不会一装完就没日志
let toolLogTitle = "";
let toolLogState = "";
let jobId = "";

/* ============================================================
   硬件检测页里内嵌的「相关压测工具」
   与外部工具页共用 /api/tools 和 /api/tools/{install,run}，
   把某一类工具直接放到对应的 CPU / 内存 / 磁盘 / 显卡 / 网络页，
   看硬件的同时就能装、能跑，不必再跳到外部工具页翻。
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

  // 安装：只有「有包名且未装」才可点
  let bInstall;
  if (it.installed) {
    bInstall = `<button class="btn xs ghost" disabled title="已安装，无需重复安装">安装</button>`;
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
    <pre id="jcLog">${esc(toolLog)}</pre>
  </div>`;
}

function relShowLog(title, text, state) {
  toolLog = text || "";
  toolLogTitle = title || "";
  toolLogState = state || "";
  const box = $("#jobCon");
  if (!box) return;
  box.hidden = false;
  $("#jcTitle").textContent = title || "";
  $("#jcState").textContent = state || "";
  const pre = $("#jcLog");
  pre.textContent = text || "";
  pre.scrollTop = pre.scrollHeight;
}

async function relCopyText(txt, row) {
  if (!txt) { toast("这一行没有可复制的命令", "warn"); return; }
  const ok = await copyToClipboard(txt);
  if (row) { row.classList.add("copied"); setTimeout(() => row.classList.remove("copied"), 1100); }
  if (ok) toast("已复制到剪贴板");
  else toast("复制失败：浏览器不允许访问剪贴板，请手动选中命令", "bad");
}

async function relStartJob(path, body, title) {
  relShowLog(title, "", "启动…");
  const box = $("#jobCon");
  if (box) box.scrollIntoView({ block: "nearest", behavior: "smooth" });
  toast("已提交：" + title);
  try {
    const r = await api(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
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
    api("/api/job/cancel", { method: "POST", body: JSON.stringify({ id: jobId }) });
  };
  const hide = $("#jcHide");
  if (hide) hide.onclick = () => {
    toolLog = "";
    const b = $("#jobCon");
    if (b) b.hidden = true;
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

/* 把某几类工具做成一张卡片，追加到检测页 main 末尾。
   cats 是 tools.py 里的分类 key，title 是卡片标题。 */
async function renderRelatedTools(main, cats, title, force) {
  let d;
  try { d = await relGetTools(force); } catch (e) { return; }
  const tools = (d.tools || []).filter(x => cats.indexOf(x.cat) >= 0);
  if (!tools.length) return;
  const have = tools.filter(x => x.installed).length;
  const box = document.createElement("div");
  box.innerHTML = `
    <div class="card rel-tools">
      <div class="card-head"><span class="card-title">${esc(title)}</span>
        <span class="right"><span class="cnt${have ? " on" : ""}">${have}/${tools.length} 已装</span></span></div>
      <div class="card-body flush">
        <div class="rel-note">每行四个按钮：<b>复制</b>命令 / <b>安装</b> / <b>运行</b> / <b>官网</b>；灰掉的是暂时用不了，鼠标停上去看原因。左边「只读 / 加压」是风险标记，不是按钮。加压类运行要点两次确认。</div>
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

async function pageTools(main) {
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
  ].map(x => `<span class="lg"><b class="${x[1]}">${x[0]}</b>${x[2]}</span>`).join("");

  function showLog(title, text, state) {
    toolLog = text || "";
    toolLogTitle = title || "";
    toolLogState = state || "";
    const box = $("#jobCon");
    if (!box) return;
    box.hidden = false;
    $("#jcTitle").textContent = title || "";
    $("#jcState").textContent = state || "";
    const pre = $("#jcLog");
    pre.textContent = text || "";
    pre.scrollTop = pre.scrollHeight;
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
    showLog(title, "", "启动…");
    const box = $("#jobCon");
    if (box) box.scrollIntoView({ block: "nearest", behavior: "smooth" });
    toast("已提交：" + title);
    try {
      const r = await api(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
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

  function bind(s) {
    $("#btnRefresh").onclick = () => { toolLog = ""; draw(); };
    $("#btnInstallAll") && ($("#btnInstallAll").onclick = async () => {
      const n = (s.aptable || []).length;
      if (!n) return;
      const ok = await ask("一键安装",
        `会执行 ${s.pm} 安装 ${n} 个包，需要 root 权限（普通用户会弹一次授权框）。继续？`,
        "开始安装");
      if (!ok) return;
      startJob("/api/tools/install", {}, "安装源里可得的 " + n + " 个包");
    });
    $("#jcHide").onclick = () => { toolLog = ""; $("#jobCon").hidden = true; };
    $("#jcStop").onclick = () => {
      if (!jobId) return;
      api("/api/job/cancel", { method: "POST", body: JSON.stringify({ id: jobId }) });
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
    const s = d.summary || {}, cats = d.cats || [];
    const tools = d.tools || [];
    const canRun = tools.filter(x => x.installed && x.runnable).length;
    main.innerHTML = `
    <div class="page-head">
      <div><h1 class="page-title">外部工具</h1>
        <p class="page-desc">${s.total || 0} 个工具，已装 ${s.have || 0} 个；能在界面里直接跑 ${canRun} 个，
          其余给命令</p></div>
      <div class="actions">
        <button class="btn" id="btnRefresh">重新扫描</button>
        ${(s.apt_cover && s.bulk) ? `<button class="btn primary" id="btnInstallAll">
          一键装完可装的 ${s.apt_cover} 个</button>` : ""}
      </div>
    </div>

    ${!s.root ? note(
      s.can_install
        ? `当前是<b>普通用户</b>：安装软件包、以及少数要 root 的工具（SMART 直读、nvme-cli 等）需要提权，
           点「安装」时会弹一次系统授权框（走 ${esc(s.elevate || "pkexec")}）。授权框没弹出来、
           或者点了没反应，就关掉窗口改用 <code>sudo hwbox --gui</code> 启动，所有按钮都能直接用。`
        : `当前是<b>普通用户</b>，而且这台机器上没有 pkexec / sudo 可用 —— 安装和要 root 的工具跑不了。
           请改用 <code>sudo hwbox --gui</code> 启动。`, s.can_install ? "warn" : "bad") : ""}

    <div class="job-console" id="jobCon" ${toolLog ? "" : "hidden"}>
      <div class="jc-top">
        <span class="jc-dot"></span>
        <b id="jcTitle">${esc(toolLogTitle)}</b>
        <span class="jc-state" id="jcState">${esc(toolLogState)}</span>
        <span class="jc-grow"></span>
        <button class="btn xs" id="jcStop">停止</button>
        <button class="btn xs ghost" id="jcHide">收起</button>
      </div>
      <pre id="jcLog">${esc(toolLog)}</pre>
    </div>

    <div class="grid g4 mb12">
      ${stat("已安装", s.have || 0, "/ " + (s.total || 0),
             (s.have || 0) ? "可直接调用" : "都在等你装", (s.have || 0) ? "var(--ok)" : "")}
      ${stat("源里可装", s.apt_cover || 0, "个",
             (s.pm_label || "本机") + " 口径")}
      ${stat("需自行下载", s.manual || 0, "个", "官方渠道或源码")}
      ${stat("能在界面跑", canRun, "个", canRun ? "点「运行」直接执行" : "先装再跑")}
    </div>

    ${s.bulk ? card("一条命令装完源里可得的 " + (s.aptable || []).length + " 个包",
      `<div class="cmdbox"><code>${esc(s.bulk)}</code>
        <button class="btn sm" id="btnBulk">复制</button></div>`,
      { flush: true, style: "margin-bottom:12px" }) : ""}

    ${note("每行四个按钮：<b>复制</b>（拿命令自己跑）/ <b>安装</b> / <b>运行</b> / <b>官网</b>。灰掉的是当前用不了，鼠标停上去看原因。左边「只读 / 加压 / 改引导 / 写固件」是风险标记，不是按钮；「加压」类运行要点两次确认。"
      + " 能在界面里跑的都是「参数固定、单次跑完、有硬超时」的；TUI 监控（nvtop / i7z）、要填对端地址的（iperf3）、写固件的（sas3flash）只给命令，不代跑。"
      + (s.missing ? ` 其中 ${s.missing} 个在 ${esc(s.pm_label || "当前发行版")} 的源里没有对应包。` : ""), "")}

    <div class="tool-cats">
      ${cats.map(c => card(c.title, c.items.map(rowHtml).join(""), {
        flush: true,
        right: `<span class="cnt${c.have ? " on" : ""}">${c.have}/${c.total}</span>`
      })).join("")}
    </div>

    <div class="legend-box">${legend}</div>
    `;
    bind(s);
    if (toolLog) showLog(toolLogTitle, toolLog, toolLogState);

    const bulkBtn = $("#btnBulk");
    if (bulkBtn) {
      bulkBtn.onclick = async () => {
        const ok = await copyToClipboard(s.bulk);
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
const PAGES = {
  overview: pageOverview,
  cpu: pageCpu,
  memory: pageMemory,
  storage: pageStorage,
  gpu: pageGpu,
  sensors: pageSensors,
  net: pageNet,
  bench: pageBench,
  stress: pageStress,
  screen: pageScreen,
  tools: pageTools,
  report: pageReport,
};

async function render(force) {
  const main = $("#content");
  const fn = PAGES[S.page] || PAGES.overview;
  try {
    await fn(main, force);
  } catch (e) {
    main.innerHTML = `<div class="page-head"><div><h1>出错了</h1></div></div>
      ${note(esc(e.message || String(e)), "bad")}`;
  }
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
  render();

  // 页面可见时的心跳，用于服务端判断窗口是否已关闭
  setInterval(() => {
    if (!document.hidden) fetch("/api/ping").catch(() => {});
  }, 15000);
}

window.addEventListener("hashchange", () => {
  const hash = (location.hash || "").replace("#", "");
  if (PAGES[hash] && hash !== S.page) go(hash);
});

document.addEventListener("DOMContentLoaded", boot);
