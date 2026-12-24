/* ==========================================================
   AI 用量：首頁每週小卡（#usageMini）＋「AI 用量」分頁（#p-usage）
   資料：Mac 上 scripts/dora-claude-usage.py 每小時寫進 Firebase
         {ROOM}/usage/machines/{電腦名稱}，兩台 Mac 各一份，這裡合起來算。
   讀取沿用工作台已登入的 Firebase（規則只認朱兒的 Google 帳號），本機另存一份離線看。
   主程式不用改資料流程，這支自己等工作台登入好再接上。
   ========================================================== */
const FB = 'https://www.gstatic.com/firebasejs/10.12.2/';
const ROOM = 'ws_k7m2q9xr4t';
const LS_KEY = 'ws_usage_cache';
const TYPES = ['影片剪輯', '輪播', '會議分析', '簡報', '其他'];
const COLOR = { '影片剪輯':'#F48FB1', '輪播':'#F7C948', '會議分析':'#6FC79A', '簡報':'#7FB6E0', '其他':'#CDB8C0' };

let raw = null;                 // Firebase 原始資料 {machines:{...}}
let range = 7;                  // 分頁的統計區間（天）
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

/* 兩台電腦合起來 */
function merged(){
  const days = {}, sessions = []; let updated = '';
  const machines = (raw && raw.machines) || {};
  for (const m of Object.values(machines)){
    if (!m) continue;
    if ((m.updated||'') > updated) updated = m.updated;
    for (const [day, kinds] of Object.entries(m.days || {})){
      for (const [k, v] of Object.entries(kinds || {})){
        const s = ((days[day] ||= {})[k] ||= { i:0, o:0, cw:0, cr:0, n:0 });
        for (const f of ['i','o','cw','cr','n']) s[f] += v[f] || 0;
      }
    }
    for (const r of Object.values(m.sessions || {})) sessions.push({ ...r, host: m.host || '' });
  }
  sessions.sort((a,b) => (b.l||b.d||'').localeCompare(a.l||a.d||''));
  return { days, sessions, updated, machines: Object.keys(machines).length };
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

/* 疊色長條：cols = [{label, by}] */
function bars(cols, h){
  const max = Math.max(1, ...cols.map(c => total(c.by)));
  return `<div class="ug-bars" style="height:${h}px">${cols.map(c => {
    const t = total(c.by);
    const seg = TYPES.map(k => {
      const v = fresh(c.by[k]); if (!v) return '';
      return `<i style="height:${(v/max*100).toFixed(2)}%;background:${COLOR[k]}" title="${k}：${fmt(v)}"></i>`;
    }).join('');
    return `<div class="ug-col${c.now ? ' now' : ''}" title="${esc(c.label)}：${fmt(t)}"><div class="ug-stack">${seg}</div><span>${esc(c.label)}</span></div>`;
  }).join('')}</div>`;
}
function shares(by){
  const t = total(by) || 1;
  return `<div class="ug-share">${TYPES.filter(k => fresh(by[k])).map(k =>
    `<span><b style="background:${COLOR[k]}"></b>${k} ${Math.round(fresh(by[k])/t*100)}%</span>`).join('') || '<span class="tiny">這段時間沒有紀錄</span>'}</div>`;
}
const stamp = u => u ? `更新：${u.slice(5,10).replace('-','/')} ${u.slice(11,16)}` : '';

/* ---------- 首頁小卡 ---------- */
function renderMini(){
  const el = $('#usageMini'); if (!el) return;
  if (!raw){ el.innerHTML = `<div class="tiny">還沒有資料。Mac 上的同步程式跑過一次就會出現（每小時更新）。</div>`; return; }
  const { days, updated } = merged();
  const mon = monday(new Date());
  const weeks = [];
  for (let w = 7; w >= 0; w--){
    const s = addDays(mon, -7*w), e = addDays(s, 6);
    weeks.push({ label: md(ymd(s)), by: sumRange(days, ymd(s), ymd(e)), now: w === 0 });
  }
  const tw = total(weeks[7].by), lw = total(weeks[6].by);
  const diff = lw ? Math.round((tw - lw) / lw * 100) : null;
  el.innerHTML = `
    <div class="ug-head"><div><div class="ug-big">${fmt(tw)}</div><div class="tiny">本週 token（週一起算）</div></div>
      <div class="ug-cmp">${diff === null ? '' : `上週 ${fmt(lw)}｜${diff >= 0 ? '多' : '少'} ${Math.abs(diff)}%`}</div></div>
    ${shares(weeks[7].by)}
    ${bars(weeks, 70)}
    <div class="ug-foot"><span class="tiny">${stamp(updated)}</span><a href="#" data-usage-open>看細項 ›</a></div>`;
}

/* ---------- 分頁 ---------- */
function renderPage(){
  const el = $('#usageBody'); if (!el) return;
  if (!raw){ el.innerHTML = `<div class="card"><div class="tiny">還沒有資料。Mac 上的同步程式（dora-claude-usage.py）跑過一次就會出現，之後每小時自動更新。</div></div>` + help(); return; }
  const { days, sessions, updated, machines } = merged();
  const today = new Date(), td = ymd(today);
  const from = ymd(addDays(today, -(range-1)));
  const by = sumRange(days, from, td);
  const mon = monday(today);
  const wk = total(sumRange(days, ymd(mon), td));
  const d7 = total(sumRange(days, ymd(addDays(today,-6)), td));
  const d30 = total(sumRange(days, ymd(addDays(today,-29)), td));
  const daily = [];
  for (let i = range-1; i >= 0; i--){ const d = ymd(addDays(today, -i)); daily.push({ label: md(d), by: sumRange(days, d, d), now: i === 0 }); }
  const list = sessions.filter(r => (r.l || r.d) >= from && (!typeFilter || r.k === typeFilter));

  el.innerHTML = `
    <div class="ug-kpis">
      <div class="card"><div class="tiny">本週</div><div class="ug-big">${fmt(wk)}</div></div>
      <div class="card"><div class="tiny">近 7 天</div><div class="ug-big">${fmt(d7)}</div></div>
      <div class="card"><div class="tiny">近 30 天</div><div class="ug-big">${fmt(d30)}</div></div>
    </div>

    <div class="card">
      <h2>📊 各類工作用量 <span class="spacer"></span>
        <span class="ug-seg">${[7,30].map(n => `<button data-usage-range="${n}" class="${n===range?'on':''}">近 ${n} 天</button>`).join('')}</span></h2>
      ${shares(by)}
      <table class="ug-tbl"><thead><tr><th>類型</th><th>次數</th><th>輸入</th><th>輸出</th><th>快取寫入</th><th>合計</th><th class="ug-dim">快取讀取</th></tr></thead><tbody>
      ${TYPES.map(k => { const v = by[k]; return `<tr data-usage-type="${k}" class="${typeFilter===k?'on':''}">
        <td><b class="ug-dot" style="background:${COLOR[k]}"></b>${k}</td><td>${v.n}</td><td>${fmt(v.i)}</td><td>${fmt(v.o)}</td><td>${fmt(v.cw)}</td><td><b>${fmt(fresh(v))}</b></td><td class="ug-dim">${fmt(v.cr)}</td></tr>`; }).join('')}
      </tbody></table>
      <div class="tiny">「合計」＝輸入＋輸出＋快取寫入。點一列可以只看那一類的工作。次數＝這段時間有用到的工作次數。</div>
    </div>

    <div class="card"><h2>📈 每天用量 <span class="en">近 ${range} 天</span></h2>${bars(daily, 120)}</div>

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
    <p><b>輸入</b>：你這次打的字、貼的檔案，加上 Claude 為了做事讀進來的新內容。</p>
    <p><b>輸出</b>：Claude 寫出來的東西，包括回覆、程式碼、文案。</p>
    <p><b>快取寫入</b>：第一次讀進對話的內容，會先記起來，之後重複用。</p>
    <p><b>快取讀取</b>：每回一句話，Claude 都會把整段對話重新看一次，這部分就是重讀記起來的內容。對話越長、這個數字越大，所以另外列。它的計價比一般輸入便宜很多，所以「合計」沒有算它。想省額度：一件事做完就開新對話，不要在同一個對話裡做很多件事。</p>
    <p><b>跟終端機狀態列的關係</b>：狀態列的「5時窗」「7日窗」是整個方案的額度用了幾 %，包含另一台電腦、網頁版和手機上的使用。這裡只算有裝同步程式的電腦上的 Claude Code，所以兩邊對不起來是正常的。這頁是用來看「哪一類工作最花」，不是看額度還剩多少。</p>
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
