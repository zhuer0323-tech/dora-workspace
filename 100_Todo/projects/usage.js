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
function niceMax(v){
  if (v <= 0) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v))), n = v / p;
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p;
}
function lineChart(pts, h){
  const W = 560, H = h, L = 44, R = 14, T = 16, B = 30;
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
function donut(by, size){
  const t = total(by), r = 38, C = 2 * Math.PI * r;
  let acc = 0;
  const segs = t ? TYPES.filter(k => fresh(by[k])).map(k => {
    const f = fresh(by[k]) / t, len = f * C;
    const el = `<circle r="${r}" cx="50" cy="50" fill="none" stroke="${COLOR[k]}" stroke-width="16"
      stroke-dasharray="${len.toFixed(2)} ${(C-len).toFixed(2)}" stroke-dashoffset="${(-acc).toFixed(2)}" transform="rotate(-90 50 50)"><title>${k}：${fmt(fresh(by[k]))}（${Math.round(f*100)}%）</title></circle>`;
    acc += len; return el;
  }).join('') : '';
  return `<svg class="ug-donut" viewBox="0 0 100 100" width="${size}" height="${size}" role="img" aria-label="本週依類型分佈">
    <circle r="${r}" cx="50" cy="50" fill="none" stroke="var(--pink-xl)" stroke-width="16"/>${segs}
    <text x="50" y="47" text-anchor="middle" class="ug-dc1">本週</text><text x="50" y="62" text-anchor="middle" class="ug-dc2">${fmt(t)}</text></svg>`;
}
function legend(by){
  const t = total(by) || 1;
  const rows = TYPES.filter(k => fresh(by[k])).sort((a,b) => fresh(by[b]) - fresh(by[a]));
  return `<div class="ug-leg">${rows.map(k => `<div><b style="background:${COLOR[k]}"></b><span>${k}</span><em>${Math.round(fresh(by[k])/t*100)}%</em></div>`).join('') || '<div class="tiny">本週還沒有紀錄</div>'}</div>`;
}
const stamp = u => u ? `更新：${u.slice(5,10).replace('-','/')} ${u.slice(11,16)}` : '';

/* 三張數字卡（小卡、分頁共用） */
function kpis(ws, q){
  const qv = !q ? '—' : q.expired ? '—' : `${q.pct % 1 ? q.pct.toFixed(1) : q.pct}%`;
  const qs = !q ? '等狀態列刷新一次' : q.expired ? '已重置，等下次更新' : `${when(q.reset)} 重置${q.five ? `｜5 小時 ${Math.round(q.five.pct)}%` : ''}`;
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
      <div class="ug-mpie">${donut(ws.by, 92)}${legend(ws.by)}</div>
    </div>
    <div class="ug-foot"><span class="tiny">${stamp(updated)}</span><a href="#" data-usage-open>看細項 ›</a></div>`;
}

/* ---------- 分頁 ---------- */
function renderPage(){
  const el = $('#usageBody'); if (!el) return;
  if (!raw){ el.innerHTML = `<div class="card"><div class="tiny">還沒有資料。Mac 上的同步程式（dora-claude-usage.py）跑過一次就會出現，之後每小時自動更新。</div></div>` + help(); return; }
  const { days, sessions, updated, limits, machines } = merged();
  const ws = weekStats(days), q = quota(limits);
  const today = new Date(), td = ymd(today);
  const from = ymd(addDays(today, -(range-1)));
  const by = sumRange(days, from, td);
  const list = sessions.filter(r => (r.l || r.d) >= from && (!typeFilter || r.k === typeFilter));

  el.innerHTML = `
    <div class="card">${kpis(ws, q)}${estimate(q)}</div>

    <div class="ug-charts">
      <div class="card"><h2>📈 本週每天 token <span class="en">週一～週日</span></h2>${lineChart(ws.pts, 200)}</div>
      <div class="card"><h2>🍩 本週依類型 <span class="en">BY TYPE</span></h2><div class="ug-pie">${donut(ws.by, 150)}${legend(ws.by)}</div></div>
    </div>

    <div class="card">
      <h2>📊 各類工作用量 <span class="spacer"></span>
        <span class="ug-seg">${[7,30].map(n => `<button data-usage-range="${n}" class="${n===range?'on':''}">近 ${n} 天</button>`).join('')}</span></h2>
      <table class="ug-tbl"><thead><tr><th>類型</th><th>次數</th><th>輸入</th><th>輸出</th><th>快取寫入</th><th>合計</th><th class="ug-dim">快取讀取</th></tr></thead><tbody>
      ${TYPES.map(k => { const v = by[k]; return `<tr data-usage-type="${k}" class="${typeFilter===k?'on':''}">
        <td><b class="ug-dot" style="background:${COLOR[k]}"></b>${k}</td><td>${v.n}</td><td>${fmt(v.i)}</td><td>${fmt(v.o)}</td><td>${fmt(v.cw)}</td><td><b>${fmt(fresh(v))}</b></td><td class="ug-dim">${fmt(v.cr)}</td></tr>`; }).join('')}
      </tbody></table>
      <div class="tiny">「合計」＝輸入＋輸出＋快取寫入。點一列可以只看那一類的工作。次數＝這段時間有用到的工作次數。</div>
    </div>

    <div class="card">
      <h2>🧾 每次工作 <span class="en">${typeFilter ? esc(typeFilter) + '・' : ''}近 ${range} 天 ${list.length} 次</span><span class="spacer"></span>
        ${typeFilter ? `<button class="btn sm" data-usage-type="">看全部</button>` : ''}</h2>
      <div class="ug-list">${list.length ? list.slice(0, 200).map(r => `
        <div class="ug-row">
          <div class="ug-when">${md(r.d)}${r.l && r.l !== r.d ? '–' + md(r.l) : ''}</div>
          <div class="ug-title"><span class="ug-tag" style="background:${COLOR[r.k] || COLOR['其他']}">${esc(r.k)}</span>${esc(r.t)}</div>
          <div class="ug-num"><b>${fmt(fresh(r))}</b><span class="tiny">輸入 ${fmt(r.i)}・輸出 ${fmt(r.o)}・讀取 ${fmt(r.cr)}</span></div>
        </div>`).join('') : '<div class="tiny">這段時間沒有這類工作</div>'}</div>
      <div class="tiny">一次工作 = 一個 Claude Code 對話；同一個對話開好幾天，數字是整個對話的總和。${machines > 1 ? `（${machines} 台電腦合計）` : ''}${stamp(updated) ? '｜' + stamp(updated) : ''}</div>
    </div>
    ${help()}`;
}

function help(){
  return `<div class="card ug-help"><h2>💡 這些數字怎麼看</h2>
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
