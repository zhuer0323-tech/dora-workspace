/* ==========================================================
   Dora 賺錢小能手 · LINE 小秘書

   朱兒在 LINE 打一句話 → 排進工作台 → 回一句確認。
   這一版只做「新增任務」，查詢與打勾完成之後再加。

   兩道門檻缺一不可：
     1. 簽章驗證：確定訊息真的來自 LINE
     2. 使用者比對：只聽朱兒本人的（工作台裡有客戶名稱）
   ========================================================== */

import { makeDb } from './firebase.js';
import { classify } from './classify.js';
import { parseDue, todayStr } from './date.js';
import { addMoney, isMoneyText } from './money.js';
import { queueReport } from './report.js';
import { handleStock, runStockJob } from './stock.js';
import { runAdsDaily, adsSlotOf } from './adsDaily.js';

/* 2026-11-14 記帳停用：她日常記帳回到原本的 App，理財網頁只留分配、存款目標、股票。
   true ＝LINE 不再把訊息當記帳（數字開頭、記帳字眼、$、+ 開頭都回到排任務），手機捷徑回一句已停用、不寫入。
   改回 false 就恢復；money.js 沒動。股價與定期定額（stock.js）不受這個開關影響 */
const MONEY_OFF = true;

export default {
  async fetch(request, env, ctx){
    const url = new URL(request.url);

    // iPhone 捷徑走這條：POST /money，帶 x-dora-token
    // 走自己的路徑，跟 LINE 的 webhook（根目錄）完全分開，改這裡不會影響排任務
    if (url.pathname === '/money') return handleShortcut(request, env, url);

    // 記帳網頁輸入股票代號時查名稱與價格（公開資料，不用密碼）
    if (url.pathname === '/stock') return handleStock(request, env, url);

    if (request.method === 'GET') return new Response('OK');           // 給自己確認有活著用
    if (request.method !== 'POST') return new Response('Not found', { status: 404 });

    const raw = await request.text();
    const sig = request.headers.get('x-line-signature') || '';
    if (!(await validSignature(raw, sig, env.LINE_CHANNEL_SECRET))){
      return new Response('bad signature', { status: 401 });
    }

    let body;
    try { body = JSON.parse(raw); } catch { return new Response('bad json', { status: 400 }); }

    // LINE 規定 10 秒內要回 200，實際處理丟到背景做
    for (const ev of body.events || []) ctx.waitUntil(handleEvent(ev, env));
    return new Response('OK');
  },

  // 定時跑（wrangler.toml 的 crons）：廣告日報那兩組看 adsSlotOf()，其餘是收盤後更新持股價格、定期定額自動記帳
  async scheduled(event, env, ctx){
    const ads = adsSlotOf(event.cron, new Date(event.scheduledTime));
    if (ads){
      ctx.waitUntil(runAdsDaily(env, ads)
        .then(r => console.log('ads daily', ads.slot, JSON.stringify(r)))
        .catch(e => console.error('ads daily failed', ads.slot, e)));
      return;
    }
    ctx.waitUntil(runStockJob(env)
      .then(log => console.log('stock job', JSON.stringify(log)))
      .catch(e => console.error('stock job failed', e)));
  }
};

async function validSignature(raw, sig, secret){
  if (!sig || !secret) return false;
  const key = await crypto.subtle.importKey(
    'raw', new TextEncoder().encode(secret),
    { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']
  );
  const mac = await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(raw));
  const expected = btoa(String.fromCharCode(...new Uint8Array(mac)));
  // 長度不同直接判否，長度相同才逐字元比對（避免用時間長短反推簽章）
  if (expected.length !== sig.length) return false;
  let diff = 0;
  for (let i = 0; i < expected.length; i++) diff |= expected.charCodeAt(i) ^ sig.charCodeAt(i);
  return diff === 0;
}

async function handleEvent(ev, env){
  // 被邀進群組：記下群組編號（lineGroups/{groupId}），之後才能把會議摘要推進群組。不回話
  if (ev.type === 'join' && ev.source?.type === 'group' && ev.source.groupId){
    console.log('joined group', ev.source.groupId);
    try { await makeDb(env).put(`lineGroups/${ev.source.groupId}`, { at: Date.now() }); }
    catch (err) { console.log('記群組失敗：', err && err.message); }
    return;
  }
  // 群組裡有人講話：只記下這個人的 userId 與名稱（推播時要 @ 他才查得到），不回話、不排任務
  if (ev.type === 'message' && ev.source?.type === 'group' && ev.source.groupId && ev.source.userId){
    await rememberGroupMember(ev.source.groupId, ev.source.userId, env);
    return;
  }
  if (ev.type !== 'message' || ev.message?.type !== 'text') return;
  if (ev.source?.type !== 'user') return;                // 其他非一對一的訊息一律不理
  if (ev.source?.userId !== env.LINE_USER_ID) return;   // 不是朱兒本人，完全不理

  const text = String(ev.message.text || '').trim();
  if (!text) return;

  try {
    // 「120 午餐」「記帳 120 午餐」「$120 午餐」→ 記個人帳；規則在 money.js 的 isMoneyText()。
    // 數字後面緊接日期寫法的照舊當任務，免得「8/20 漁三 結案報表」被當成花了 8 塊
    if (!MONEY_OFF && isMoneyText(text)){
      await lineReply(ev.replyToken, await addMoney(text, env, makeDb(env, env.MN_ROOM)), env);
      return;
    }
    // 「漁三回報」「回報 優逸」→ 排一筆待辦，由她的 Mac 跑完再推回來
    // （分析要 AI，Worker 自己做就得另外接付費 API，所以交給電腦上現成的 Claude Code）
    if (isReport(text)){
      await lineReply(ev.replyToken, await queueReport(text, env, makeDb(env)), env);
      return;
    }
    await lineReply(ev.replyToken, await addTask(text, env), env);
  } catch (err) {
    console.log('出錯：', err && err.message);
    await lineReply(ev.replyToken, '⚠️ 沒存成功，請稍後再試一次', env);
  }
}


/* 什麼樣的句子算「要跑廣告回報」：**以「回報」開頭或結尾**。
   帶日期的一律當任務——「8/20 漁三 廣告回報」是要排一件事，不是要現在跑數字 */
function isReport(text){
  const t = text.trim();
  if (/\d+\s*[\/月-]\s*\d+/.test(t)) return false;          // 有日期 → 排任務
  return /^(廣告)?回報\s*/.test(t) || /回報$/.test(t);
}

/** 回覆「正在跑OO的」用的，抓不到就不寫客戶名 */
function reportTargetLabel(text){
  const m = text.trim().replace(/^(廣告)?回報\s*/, '').replace(/\s*(廣告)?回報$/, '').trim();
  return m ? `「${m}」` : '';
}

/* iPhone 捷徑：POST /money
   身分認什麼？一組只有她手機裡有的密碼（MONEY_TOKEN）。
   LINE 那邊靠簽章＋userId，捷徑沒有那些，所以改用密碼。 */
async function handleShortcut(request, env, url){
  if (request.method !== 'POST')
    return new Response('只收 POST', { status: 405 });

  const token = request.headers.get('x-dora-token') || '';
  if (!env.MONEY_TOKEN || !safeEqual(token, env.MONEY_TOKEN))
    return new Response('密碼不對', { status: 401 });

  let text = '';
  const body = await request.text();
  try {
    const j = JSON.parse(body);
    text = String(j.text ?? j.q ?? '').trim();
  } catch { text = body.trim(); }          // 直接送純文字也接受

  if (!text) return new Response('沒有內容', { status: 400 });

  if (MONEY_OFF)
    return new Response('記帳功能已停用，這筆沒有記下來。', { headers: { 'Content-Type': 'text/plain; charset=utf-8' } });

  try {
    const dry = url.searchParams.get('dry') === '1';     // 測試用：只回結果不寫進帳本
    const reply = await addMoney(text, env, makeDb(env, env.MN_ROOM), dry);
    return new Response(reply, { headers: { 'Content-Type': 'text/plain; charset=utf-8' } });
  } catch (err) {
    console.log('記帳出錯：', err && err.message);
    return new Response('沒存成功，請稍後再試一次', { status: 500 });
  }
}

function safeEqual(a, b){
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

async function addTask(text, env){
  const db = makeDb(env);
  const [clients, ui] = await Promise.all([db.get('clients'), db.get('ui')]);

  const { due: parsedDue, rest } = parseDue(text);
  const name = rest || text;                       // 整句都是日期時就退回原文
  const due = parsedDue || todayStr();
  const guess = classify(name, clients || {}, ui || {});

  const id = Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
  // 欄位與工作台「快速記一筆」建出來的一致（index.html 的 quickAdd）
  await db.put(`tasks/${id}`, {
    id, name, area: 'work',
    client: guess.client || '',
    type: guess.type || '其他',
    prio: 'today', status: 'todo',
    repeat: 'none', wdays: [], doneDates: {},
    start: '', due, time: '', mins: 0,
    progress: 0, note: '', star: false, notionId: '',
    source: 'line',                                // 標記從 LINE 進來的，之後要查得出來
    createdAt: Date.now(), doneAt: null
  });

  const c = guess.client ? (clients?.[guess.client] || null) : null;
  const clientLabel = c ? (c.short || c.name)
    : guess.clientIsGuessNew ? `未指定（看起來像「${guess.clientIsGuessNew}」，要建客戶請到工作台）`
    : '未指定（之後在工作台補）';

  const lines = [
    `✅ 已排入 ${due.slice(5).replace('-', '/')}`,
    name,
    `客戶：${clientLabel}`,
    `類型：${guess.type}`
  ];
  if (!parsedDue) lines.push('（沒抓到日期，先排今天）');
  return lines.join('\n');
}

/** 主動推一則（replyToken 只能用一次，第二則以後走這裡） */
async function linePush(text, env){
  const r = await fetch('https://api.line.me/v2/bot/message/push', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${env.LINE_ACCESS_TOKEN}`
    },
    body: JSON.stringify({ to: env.LINE_USER_ID, messages: [{ type: 'text', text }] })
  });
  if (!r.ok) console.log('推播失敗', r.status, await r.text());
}

async function lineReply(replyToken, text, env){
  if (!replyToken) return;
  const r = await fetch('https://api.line.me/v2/bot/message/reply', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${env.LINE_ACCESS_TOKEN}`
    },
    body: JSON.stringify({ replyToken, messages: [{ type: 'text', text }] })
  });
  if (!r.ok) console.log('回覆失敗', r.status, await r.text());
}

/* 記群組成員：lineGroups/{groupId}/members/{userId} = { name, at }。
   群組成員名單 API 只開放認證帳號，所以靠對方在群組講過話才知道他的 userId */
async function rememberGroupMember(groupId, userId, env){
  try {
    let name = '';
    const r = await fetch(`https://api.line.me/v2/bot/group/${groupId}/member/${userId}`, {
      headers: { Authorization: `Bearer ${env.LINE_ACCESS_TOKEN}` }
    });
    if (r.ok) name = (await r.json()).displayName || '';
    await makeDb(env).put(`lineGroups/${groupId}/members/${userId}`, { name, at: Date.now() });
  } catch (err) {
    console.log('記群組成員失敗：', err && err.message);
  }
}
