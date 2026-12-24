/* ==========================================================
   AI 用量：今日代辦的整排小卡（#usageMini）＋「AI 用量」分頁（#p-usage）
   資料：Mac 上 scripts/dora-claude-usage.py 每小時寫進 Firebase
         {ROOM}/usage/machines/{電腦名稱}，兩台 Mac 各一份，這裡合起來算。
         limits＝statusline 存下的額度 %（7 日窗、5 小時窗）＋ 7 日窗內的 token，用來推估週額度。
   讀取沿用工作台已登入的 Firebase（規則只認朱兒的 Google 帳號），本機另存一份離線看。
   主程式不用改資料流程，這支自己等工作台登入好再接上。
   圖表都是純 SVG，不用任何套件。
   ========================================================== */
const FB = 'https://www.gstatic.com/firebasejs/10.12.2/';
const ROOM = 'ws_k7m2q9xr4t';
const LS_KEY = 'ws_usage_cache';
const TYPES = ['影片剪輯', '輪播', '會議分析', '簡報', '其他'];
const COLOR = { '影片剪輯':'#F48FB1', '輪播':'#F7C948', '會議分析':'#6FC79A', '簡報':'#7FB6E0', '其他':'#CDB8C0' };
const WEEKDAY = ['一','二','三','四','五','六','日'];
const EST_MIN_PCT = 5;          // 額度 % 低於這個就不推估（分母太小，誤差太大）

let raw = null;                 // Firebase 原始資料 {machines:{...}}
let range = 7;                  // 分頁表格的統計區間（天）
let typeFilter = '';            // 分頁的每次工作清單篩選
const openFold = new Set();     // 分頁裡點開的收合區（重畫時保持打開）

const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fresh = v => (v.i||0) + (v.o||0) + (v.cw||0);          // 新處理＝輸入＋快取寫入＋輸出
function fmt(n){
  n = Math.round(n || 0);
  if (n >= 1e8) return (n/1e8).toFixed(n >= 1e9 ? 0 : 1) + ' 億';
  if (n >= 1e4) return (n/1e4).toFixed(n >= 1e6 ? 0 : 1) + ' 萬';
  return n.toLocaleString();
}
const ymd = d => `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;
function addDays(d, n){ const x = new Date(d); x.setDate(x.getDate()+n); return x; }
function monday(d){ const x = new Date(d.getFullYear(), d.getMonth(), d.getDate()); const w = (x.getDay()+6)%7; return addDays(x, -w); }
const md = s => s ? `${+s.slice(5,7)}/${+s.slice(8,10)}` : '';
const pad = n => String(n).padStart(2,'0');
const when = sec => { const d = new Date(sec*1000); return `${d.getMonth()+1}/${d.getDate()} ${pad(d.getHours())}:${pad(d.getMinutes())}`; };

/* 兩台電腦合起來 */
function merged(){
  const days = {}, sessions = []; let updated = '', limits = null;
  const machines = (raw && raw.machines) || {};
  const list = Object.values(machines).filter(Boolean);
  for (const m of list){
    if ((m.updated||'') > updated) updated = m.updated;
    for (const [day, kinds] of Object.entries(m.days || {})){
      for (const [k, v] of Object.entries(kinds || {})){
        const s = ((days[day] ||= {})[k] ||= { i:0, o:0, cw:0, cr:0, n:0 });
        for (const f of ['i','o','cw','cr','n']) s[f] += v[f] || 0;
      }
    }
    for (const r of Object.values(m.sessions || {})) sessions.push({ ...r, host: m.host || '' });
    // 額度是整個方案共用：拿最新存的那一份
    if (m.limits && (!limits || (m.limits.saved_at||0) > (limits.saved_at||0))) limits = { ...m.limits };
  }
  // 7 日窗內的 token：同一個窗（起點差不到 1 小時）的電腦相加
  if (limits && limits.win7){
    const st = limits.win7.start;
    limits.winTokens = list.reduce((a, m) => a + ((m.limits && m.limits.win7 && Math.abs(m.limits.win7.start - st) < 3600) ? (m.limits.win7.tokens || 0) : 0), 0);
  }
  sessions.sort((a,b) => (b.l||b.d||'').localeCompare(a.l||a.d||''));
  return { days, sessions, updated, limits, machines: list.length };
}
function sumRange(days, from, to){            // [from, to] 含頭含尾，回傳每類加總
  const out = Object.fromEntries(TYPES.map(k => [k, { i:0, o:0, cw:0, cr:0, n:0 }]));
  for (const [day, kinds] of Object.entries(days)){
    if (day < from || day > to) continue;
    for (const [k, v] of Object.entries(kinds)){
      const s = out[TYPES.includes(k) ? k : '其他'];
      for (const f of ['i','o','cw','cr','n']) s[f] += v[f] || 0;
    }
  }
  return out;
}
const total = by => Object.values(by).reduce((a,v) => a + fresh(v), 0);

/* 本週（週一到週日）每天、今日、本週合計、本週類型分佈 */
function weekStats(days){
  const today = new Date(), td = ymd(today), mon = monday(today);
  const pts = WEEKDAY.map((w, i) => {
    const d = ymd(addDays(mon, i));
    return { label: w, date: d, v: d > td ? null : total(sumRange(days, d, d)), now: d === td };
  });
  const by = sumRange(days, ymd(mon), td);
  return { pts, by, today: total(sumRange(days, td, td)), week: total(by) };
}

/* 額度：7 日窗 % ＋ 推估週額度 */
function quota(limits){
  if (!limits || !limits.seven_day) return null;
  const now = Date.now() / 1000;
  const sd = limits.seven_day, fh = limits.five_hour;
  const q = { pct: sd.pct, reset: sd.resets_at, expired: sd.resets_at && now > sd.resets_at,
              five: fh && fh.resets_at && now <= fh.resets_at ? fh : null,
              win: limits.winTokens || 0, start: limits.win7 && limits.win7.start, est: null };
  if (!q.expired && q.pct >= EST_MIN_PCT && q.win > 0) q.est = q.win / (q.pct / 100);
  return q;
}

/* ---------- 圖表（純 SVG） ---------- */
// 分頁的折線圖照螢幕寬度畫，字才不會被放大或縮小（分頁沒打開時量不到寬度，用視窗寬推）
const chartW = () => innerWidth < 760 ? Math.max(300, innerWidth - 64) : Math.min(1040, innerWidth - 300);
const heroVal = n => fmt(n).replace(/ (萬|億)$/, '<small>$1</small>');
function niceMax(v){
  if (v <= 0) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v))), n = v / p;
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p;
}
function lineChart(pts, h, w){
  const W = w || 560, H = h, L = 44, R = 14, T = 16, B = 30;
  const max = niceMax(Math.max(...pts.map(p => p.v || 0)));
  const x = i => L + i * (W - L - R) / (pts.length - 1);
  const y = v => T + (1 - v / max) * (H - T - B);
  const have = pts.map((p, i) => [p, i]).filter(([p]) => p.v !== null);
  const line = have.map(([p, i]) => `${x(i).toFixed(1)},${y(p.v).toFixed(1)}`).join(' ');
  const area = have.length ? `M${x(have[0][1])},${y(0)} L${line.replace(/ /g,' L')} L${x(have[have.length-1][1])},${y(0)} Z` : '';
  const grid = [0, .5, 1].map(f => `<line x1="${L}" x2="${W-R}" y1="${y(max*f)}" y2="${y(max*f)}" class="ug-gl"/><text x="${L-6}" y="${y(max*f)+4}" text-anchor="end" class="ug-ax">${fmt(max*f)}</text>`).join('');
  const dots = have.map(([p, i]) => `<circle cx="${x(i)}" cy="${y(p.v)}" r="${p.now ? 5 : 3.5}" class="ug-pt${p.now ? ' now' : ''}"><title>${md(p.date)}（週${p.label}）：${fmt(p.v)}</title></circle>`).join('');
  const peak = have.reduce((a, b) => (b[0].v > (a ? a[0].v : -1) ? b : a), null);
  const peakLbl = peak && peak[0].v > 0 ? `<text x="${x(peak[1])}" y="${y(peak[0].v)-9}" text-anchor="middle" class="ug-pk">${fmt(peak[0].v)}</text>` : '';
  const xl = pts.map((p, i) => `<text x="${x(i)}" y="${H-10}" text-anchor="middle" class="ug-ax${p.now ? ' now' : ''}">${p.label}</text>`).join('');
  return `<svg class="ug-line" viewBox="0 0 ${W} ${H}" role="img" aria-label="本週每天 token">
    ${grid}<path d="${area}" class="ug-area"/><polyline points="${line}" class="ug-stroke"/>${dots}${peakLbl}${xl}</svg>`;
}
/* 本週排行：依合計 token 由多到少，沒用到的類型不列；limit＝只列前幾名 */
function rank(by, limit){
  const t = total(by);
  const rows = TYPES.filter(k => fresh(by[k])).sort((a, b) => fresh(by[b]) - fresh(by[a])).slice(0, limit || TYPES.length);
  if (!rows.length) return '<div class="ug-rank"><div class="tiny">本週還沒有紀錄</div></div>';
  const top = fresh(by[rows[0]]);
  return `<ol class="ug-rank">${rows.map((k, i) => { const v = fresh(by[k]); return `
    <li><span class="ug-rk">${i + 1}</span>
      <div class="ug-rb"><div class="ug-rt"><b class="ug-dot" style="background:${COLOR[k]}"></b><span class="ug-rn">${k}</span><em>${fmt(v)}</em><i>${Math.round(v / t * 100)}%</i></div>
        <div class="ug-rbar"><span style="width:${(v / top * 100).toFixed(1)}%;background:${COLOR[k]}"></span></div></div></li>`; }).join('')}</ol>`;
}
const stamp = u => u ? `更新：${u.slice(5,10).replace('-','/')} ${u.slice(11,16)}` : '';

/* 三張數字卡（小卡、分頁共用） */
function kpis(ws, q, big){
  const qv = !q ? '—' : q.expired ? '—' : `${q.pct % 1 ? q.pct.toFixed(1) : q.pct}%`;
  const qs = !q ? '等狀態列刷新一次' : q.expired ? '已重置，等下次更新' : `${when(q.reset)} 重置${q.five ? `｜5 小時 ${Math.round(q.five.pct)}%` : ''}`;
  if (big) return `<div class="ug-hero">
    <div><div class="ug-hl">今日 token</div><div class="ug-hv">${heroVal(ws.today)}</div></div>
    <div><div class="ug-hl">本週 token</div><div class="ug-hv">${heroVal(ws.week)}</div></div>
    <div><div class="ug-hl">本週額度已用</div><div class="ug-hv">${qv}</div></div>
  </div>`;
  return `<div class="ug-kpis">
    <div class="ug-kpi"><div class="tiny">今日 token</div><div class="ug-big">${fmt(ws.today)}</div></div>
    <div class="ug-kpi"><div class="tiny">本週 token（週一起）</div><div class="ug-big">${fmt(ws.week)}</div></div>
    <div class="ug-kpi"><div class="tiny">本週額度已用</div><div class="ug-big">${qv}</div><div class="ug-sub">${esc(qs)}</div></div>
  </div>`;
}
function estimate(q){
  if (!q) return `<div class="ug-est tiny">額度 % 要等終端機狀態列刷新一次、同步程式跑過才有。</div>`;
  if (q.expired) return `<div class="ug-est tiny">7 日窗已經重置，等下一次同步再推估。</div>`;
  if (!q.est) return `<div class="ug-est tiny">額度只用了 ${q.pct}%，低於 ${EST_MIN_PCT}% 先不推估（分母太小，誤差很大）。</div>`;
  return `<div class="ug-est"><b>推估週額度約 ${fmt(q.est)} token</b>
    <span class="tiny">＝7 日窗內（${when(q.start)} 起）用了 ${fmt(q.win)} ÷ 已用 ${q.pct}%。% 也算進網頁版、手機等用量，所以只供參考，實際額度可能更大。</span></div>`;
}

/* ---------- 今日代辦的整排小卡 ---------- */
function renderMini(){
  const el = $('#usageMini'); if (!el) return;
  if (!raw){ el.innerHTML = `<div class="tiny">還沒有資料。Mac 上的同步程式跑過一次就會出現（每小時更新）。</div>`; return; }
  const { days, updated, limits } = merged();
  const ws = weekStats(days), q = quota(limits);
  el.innerHTML = `<div class="ug-mini">
      ${kpis(ws, q)}
      <div class="ug-mchart">${lineChart(ws.pts, 120)}</div>
      <div class="ug-mrank"><div class="tiny ug-rh">本週排行</div>${rank(ws.by, 3)}</div>
    </div>
    <div class="ug-foot"><span class="tiny">${stamp(updated)}</span><a href="#" data-usage-open>看細項 ›</a></div>`;
}

/* ---------- 分頁 ---------- */
function renderPage(){
  const el = $('#usageBody'); if (!el) return;
  if (!raw){ el.innerHTML = `<div class="card"><div class="tiny">還沒有資料。Mac 上的同步程式（dora-claude-usage.py）跑過一次就會出現，之後每小時自動更新。</div></div><div class="card">${help()}</div>`; return; }
  const { days, sessions, updated, limits, machines } = merged();
  const ws = weekStats(days), q = quota(limits);
  const today = new Date(), td = ymd(today);
  const from = ymd(addDays(today, -(range-1)));
  const by = sumRange(days, from, td);
  const list = sessions.filter(r => (r.l || r.d) >= from && (!typeFilter || r.k === typeFilter));

  const fold = (id, title, body) => `<details class="card ug-fold" data-fold="${id}"${openFold.has(id) ? ' open' : ''}><summary>${title}</summary><div class="ug-fb">${body}</div></details>`;
  const fiveTxt = q && q.five ? `5 小時窗已用 ${Math.round(q.five.pct)}%（${when(q.five.resets_at)} 重置）` : '5 小時窗：目前沒有資料';
  const resetTxt = q && !q.expired ? `7 日窗 ${when(q.reset)} 重置。` : '';

  el.innerHTML = `
    <div class="card ug-herocard">${kpis(ws, q, true)}<div class="tiny">本週從週一算起；token＝輸入＋輸出＋快取寫入。${stamp(updated)}</div></div>

    <div class="card"><h2>🏆 本週最耗 token 的工作 <span class="en">排行</span></h2>${rank(ws.by)}</div>

    <div class="card"><h2>📈 本週每天 token <span class="en">週一～週日</span></h2>${lineChart(ws.pts, innerWidth < 760 ? 190 : 240, chartW())}</div>

    ${fold('quota', '額度推估與 5 小時窗', `${estimate(q)}<p class="tiny">${resetTxt}${fiveTxt}</p>`)}

    ${fold('table', '各類工作細項（輸入、輸出、快取）', `
      <div class="ug-segrow"><span class="ug-seg">${[7,30].map(n => `<button data-usage-range="${n}" class="${n===range?'on':''}">近 ${n} 天</button>`).join('')}</span></div>
      <table class="ug-tbl"><thead><tr><th>類型</th><th>次數</th><th>輸入</th><th>輸出</th><th>快取寫入</th><th>合計</th><th class="ug-dim">快取讀取</th></tr></thead><tbody>
      ${TYPES.map(k => { const v = by[k]; return `<tr data-usage-type="${k}" class="${typeFilter===k?'on':''}">
        <td><b class="ug-dot" style="background:${COLOR[k]}"></b>${k}</td><td>${v.n}</td><td>${fmt(v.i)}</td><td>${fmt(v.o)}</td><td>${fmt(v.cw)}</td><td><b>${fmt(fresh(v))}</b></td><td class="ug-dim">${fmt(v.cr)}</td></tr>`; }).join('')}
      </tbody></table>
      <div class="tiny">「合計」＝輸入＋輸出＋快取寫入。點一列，下面「每次工作」就只看那一類。次數＝這段時間有用到的工作次數。</div>`)}

    ${fold('list', `每次工作清單（近 ${range} 天 ${list.length} 次${typeFilter ? '・' + esc(typeFilter) : ''}）`, `
      ${typeFilter ? `<button class="btn sm" data-usage-type="">看全部</button>` : ''}
      <div class="ug-list">${list.length ? list.slice(0, 200).map(r => `
        <div class="ug-row">
          <div class="ug-when">${md(r.d)}${r.l && r.l !== r.d ? '–' + md(r.l) : ''}</div>
          <div class="ug-title"><span class="ug-tag" style="background:${COLOR[r.k] || COLOR['其他']}">${esc(r.k)}</span>${esc(r.t)}</div>
          <div class="ug-num"><b>${fmt(fresh(r))}</b><span class="tiny">輸入 ${fmt(r.i)}・輸出 ${fmt(r.o)}・讀取 ${fmt(r.cr)}</span></div>
        </div>`).join('') : '<div class="tiny">這段時間沒有這類工作</div>'}</div>
      <div class="tiny">一次工作 = 一個 Claude Code 對話；同一個對話開好幾天，數字是整個對話的總和。${machines > 1 ? `（${machines} 台電腦合計）` : ''}</div>`)}

    ${fold('help', '💡 這些數字怎麼看', help())}`;
}

function help(){
  return `<div class="ug-help">
    <p><b>Token</b>：Claude 讀和寫的文字單位，大約一個中文字算 1～2 個 token。</p>
    <p><b>今日／本週 token</b>：輸入＋輸出＋快取寫入的合計。本週從週一算起。</p>
    <p><b>輸入</b>：你這次打的字、貼的檔案，加上 Claude 為了做事讀進來的新內容。</p>
    <p><b>輸出</b>：Claude 寫出來的東西，包括回覆、程式碼、文案。</p>
    <p><b>快取寫入</b>：第一次讀進對話的內容，會先記起來，之後重複用。</p>
    <p><b>快取讀取</b>：每回一句話，Claude 都會把整段對話重新看一次，這部分就是重讀記起來的內容。對話越長、這個數字越大，所以另外列。它的計價比一般輸入便宜很多，所以「合計」沒有算它。想省額度：一件事做完就開新對話，不要在同一個對話裡做很多件事。</p>
    <p><b>本週額度已用 %</b>：就是終端機狀態列的「7日窗」，整個方案這 7 天的額度用了幾 %。它不是週一到週日，而是從「重置時間」往回推 7 天的滾動區間，重置時間到了才歸零。旁邊的「5 小時」是狀態列的「5時窗」。這個 % 包含另一台電腦、網頁版和手機上的使用。</p>
    <p><b>推估週額度</b>：方案沒有公開 token 上限，所以用「7 日窗內這裡記到的 token ÷ 已用 %」倒推一個大概的量。因為 % 還算進網頁版、手機這些這裡記不到的用量，推估出來會偏小，實際額度可能更大，只供參考。% 低於 ${EST_MIN_PCT}% 時誤差太大，先不顯示。</p>
    <p><b>類型怎麼判斷</b>：開工第一句寫【影片】【輪播】【會議】【簡報】【其他】最準；沒寫的話會從對話內容猜，猜不到算「其他」。</p>
  </div>`;
}

function renderAll(){ renderMini(); renderPage(); }

/* ---------- 互動 ---------- */
document.addEventListener('click', e => {
  const open = e.target.closest('[data-usage-open]');
  if (open){ e.preventDefault(); document.querySelector('#tabNav .tb[data-tab="usage"]')?.click(); return; }
  const r = e.target.closest('[data-usage-range]');
  if (r){ range = +r.dataset.usageRange; renderPage(); return; }
  const t = e.target.closest('[data-usage-type]');
  if (t && t.closest('#p-usage')){ const k = t.dataset.usageType; typeFilter = (typeFilter === k) ? '' : k; renderPage(); }
});

let _rz; addEventListener('resize', () => { clearTimeout(_rz); _rz = setTimeout(renderPage, 200); });
document.addEventListener('toggle', e => {
  const d = e.target; if (!d.matches || !d.matches('details[data-fold]')) return;
  d.open ? openFold.add(d.dataset.fold) : openFold.delete(d.dataset.fold);
}, true);

/* ---------- 資料 ---------- */
try { raw = JSON.parse(localStorage.getItem(LS_KEY) || 'null'); } catch { raw = null; }
renderAll();

(async () => {
  const { getApps, getApp } = await import(FB + 'firebase-app.js');
  // 等工作台主程式登入好（它會建立 Firebase app），最多一直等，很便宜
  while (!getApps().length) await new Promise(r => setTimeout(r, 1000));
  const app = getApp();
  const { getAuth, onAuthStateChanged } = await import(FB + 'firebase-auth.js');
  const { getDatabase, ref, onValue } = await import(FB + 'firebase-database.js');
  let off = null;
  onAuthStateChanged(getAuth(app), u => {
    if (off){ off(); off = null; }
    if (!u) return;
    off = onValue(ref(getDatabase(app), `${ROOM}/usage`), s => {
      raw = s.exists() ? s.val() : null;
      try { localStorage.setItem(LS_KEY, JSON.stringify(raw)); } catch {}
      renderAll();
    }, err => console.warn('AI 用量讀取失敗：', err));
  });
})().catch(e => console.warn('AI 用量初始化失敗：', e));
