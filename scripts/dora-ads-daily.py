#!/usr/bin/env python3
"""廣告日報：每天 9:00（昨日）與 17:00（今日截至目前）推一張卡片到 LINE。

2026-08-23 改版二：**不再用朱兒自己的 Meta App token**。
  她的 Meta 開發人員帳號被停權（違反開放平台使用條款 7.e.i.2），
  8/30 token 到期後就無法再產生新的。改成叫 Claude Code 用 claude.ai 的
  Meta Ads 連線抓數字——跟「廣告回報」同一條路，不必另接付費 API，也不吃她的 App。

分工：**Claude 只負責搬數字**（呼叫 ads 工具、輸出原始 JSON），
      卡片版面與推播由這支自己做，AI 不碰輸出格式。

2026-10-07 改：**Mac 版只負責「客戶自己的廣告帳戶」**（目前只有 Feebees）。
  完整日報 9/28 起由雲端（LINE 小秘書 Worker）送，雲端的系統使用者 token 看不到
  客戶自己的帳戶，只有她本人的 claude.ai Meta 連線看得到，所以這幾家交給這裡用 Claude 抓。
  名單＝工作台客戶有填 `adAcc`（廣告帳戶編號）且今天在走期內的；
  該帳戶裡的活動**全部算那一家**（活動名稱裡不一定有客戶名）。
  要退回原本的完整版：加 `--all-clients`（舊版備份 .bak-20261007）。

2026-10-21 改：**雲端那把 token 失效時，Mac 自動接手送完整日報**（用 Claude 抓，見 token_alive）。
  token 還有效就跟以前一樣只送客戶帳戶那則，不會跟雲端重複；換好新 token 自動退回。
2026-10-23 改：新 token 看得到 Feebees，客戶帳戶那則也搬到雲端送，**token 有效時 Mac 什麼都不送**，
  只有 token 失效才接手（客戶帳戶＋完整日報都用 Claude 抓）。
  測試：`--dry --pretend-token-dead` 假裝 token 失效跑一次（舊版備份 .bak-20261021）。

用法：
    python3 dora-ads-daily.py           # 正常跑（只送客戶自有帳戶那幾家）
    python3 dora-ads-daily.py --dry     # 只印卡片內容，不推播
    python3 dora-ads-daily.py --raw     # 連 Claude 抓回來的原始數字也印出來（除錯用）
    python3 dora-ads-daily.py --all-clients   # 原本的完整日報（全部客戶）
"""
import base64, json, os, re, subprocess, sys, tempfile, time
from datetime import datetime, timezone, timedelta
from urllib.parse import urlencode
from urllib.request import urlopen, Request
from urllib.error import HTTPError

ENV     = os.path.expanduser('~/Library/Scripts/dora.env')
CLAUDE  = '/Users/zhuer/.local/bin/claude'
WORKDIR = '/Users/zhuer/Downloads/Dora專屬'
FETCH_TIMEOUT = 600          # 抓數字最多跑 10 分鐘
NTD = "NT$"

# 2026-08-31：Mac 早上常常只用 Power Nap 那種 2~13 秒的短暫喚醒在撐，
# 一次長時間等待（原本的 3 分鐘網路等待＋一路做到底）根本撐不過一次短暫喚醒。
# 改法：plist 在 9:00–9:35／17:00–17:35 每 5 分鐘各排一次輕量嘗試，
# 靠很多次短暫喚醒去撞，撞到夠長的那次就會成功；用標記檔避免撞成功後還重複推播。
# LOCK_FILE 要等 SLOT 算出來後才能定（見下面），這裡先留常數
STATE_DIR = os.path.expanduser('~/Library/Scripts/.dora-ads-state')
# 鎖過期門檻要蓋過 Claude 最長的執行時間，不然它還在抓，下一次就誤判鎖是死的、又叫一份
# （2026-10-07 從 300 改；agent-hub 2026-08-30 踩過同一個坑）
LOCK_STALE = 600 + 120

DRY = '--dry' in sys.argv
RAW = '--raw' in sys.argv
ALL_CLIENTS = '--all-clients' in sys.argv
# 17:00 那則要不要「沒異常就安靜」。
# 2026-08-25 早上因為 token 快死、只剩吃額度的 Claude 那條路，一度改成 True 省額度；
# 同一天下午換到系統使用者 token、Graph API 活過來不吃額度，朱兒要求恢復每天照推。
# 異常偵測的程式碼留著沒刪，哪天又要省額度把這裡改回 True 就好。
EVENING_QUIET = False
FULL = '--full' in sys.argv   # EVENING_QUIET 開著時，強制推完整版
alerts = []                   # 17:00 判斷要不要推的依據

# 卡片顏色。進度條三色跑過 dataviz 的 validate_palette.js（最差 CVD ΔE 15.1）
INK, INK_SOFT, CARD_BG = "#2E2740", "#6E6784", "#F7F5FB"
STATE = {'ok': ("#7C5CBF", "#E5DDF5"), 'slow': ("#1FA08A", "#D3EFE8"), 'fast': ("#C0453B", "#F5DEDB"),
         'over': ("#C0453B", "#F5DEDB")}   # 已超支沿用燒太快的紅
STATE_LABEL = {'fast': '⚡ 燒太快', 'slow': '🐢 偏慢', 'ok': '✓ 正常', 'over': '⚡ 已超支'}
BRAND_EMOJI = {'李老闆': '🛒', '漁三': '🎣', '優逸': '💬', 'TOTO': '🏆'}

# results 的 indicator → 這家要看哪一種數字
KIND_BY_INDICATOR = [
    ('messaging',  ('messaging_conversation', 'messaging_conversation_started')),
    ('leads',      ('lead',)),
    ('sales',      ('purchase', 'omni_purchase')),
    ('traffic',    ('link_click', 'landing_page_view')),
    ('engagement', ('post_engagement', 'page_engagement')),
]
KIND_NAME  = {'sales': '銷售', 'messaging': '訊息', 'leads': '名單', 'traffic': '流量',
              'engagement': '互動', 'other': '成果'}
KIND_EMOJI = {'sales': '🛒', 'messaging': '💬', 'leads': '📋', 'traffic': '🔗',
              'engagement': '📣', 'other': '📌'}

warnings = []
ws_ok = True


def load_env():
    cfg = {}
    if os.path.exists(ENV):
        for line in open(ENV):
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                k, v = line.split('=', 1)
                cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg


CFG = load_env()

tw_now = datetime.now(timezone.utc) + timedelta(hours=8)
# --as-evening：不管現在幾點都當成 17:00 那則來跑，用來測「沒異常就不推」那條路
# --as-morning：反過來，不管現在幾點都當成 9:00 那則（昨日）——
# 2026-09-01 加的，給晚上那個時段拿來「補送今天早上完全沒送出的那則」用（見 maybe_catchup_morning）
AS_MORNING = '--as-morning' in sys.argv
if (tw_now.hour < 12 or AS_MORNING) and '--as-evening' not in sys.argv:
    report_date, report_label = (tw_now - timedelta(days=1)).strftime("%Y-%m-%d"), "昨日"
else:
    report_date, report_label = tw_now.strftime("%Y-%m-%d"), "今日截至目前"
today_str = tw_now.strftime("%Y-%m-%d")

# 這一輪是不是這個時段（9:00-9:35 或 17:00-17:35）的最後一次嘗試。
# 前面幾次求快：只試 token、不叫慢的 Claude 備援，失敗就安靜結束等下一次。
# 最後一次才動用完整版（含 Claude 備援），這時還失敗才真的推失敗通知。
# 直接跟 report_label 綁在一起算，不要重複判斷一次 hour<12——
# 不然 --as-evening 在中午前測試時，SLOT 會跟 report_label 對不起來（2026-09-01 修）
SLOT = 'morning' if report_label == '昨日' else 'evening'
IS_LAST_TRY = tw_now.minute >= 35 or '--as-last-try' in sys.argv
# 鎖檔按時段分開，晚上那個時段呼叫補送早上那則時（各自是獨立的子行程）才不會互相卡住
LOCK_FILE = f'/tmp/dora-ads-daily-{SLOT}.lock'


def _state_path(kind):
    os.makedirs(STATE_DIR, exist_ok=True)
    return os.path.join(STATE_DIR, f'{today_str}-{SLOT}.{kind}')


# 送過的記號叫什麼。客戶帳戶日報用 'sent'；雲端 token 失效、Mac 接手送的完整日報用 'full.sent'，
# 兩則各記各的，同一次執行先送客戶帳戶、再送完整日報（見 main()）
MARK = 'sent'


def already_sent():
    return os.path.exists(_state_path(MARK))


def mark_sent():
    open(_state_path(MARK), 'w').close()
    # 順手清掉 3 天前的舊標記檔，不用另外排程清
    try:
        cutoff = time.time() - 3 * 86400
        for f in os.listdir(STATE_DIR):
            p = os.path.join(STATE_DIR, f)
            if os.path.getmtime(p) < cutoff:
                os.unlink(p)
    except Exception:
        pass


def acquire_lock():
    if os.path.exists(LOCK_FILE) and time.time() - os.path.getmtime(LOCK_FILE) < LOCK_STALE:
        return False
    open(LOCK_FILE, 'w').close()
    return True


def release_lock():
    try:
        os.unlink(LOCK_FILE)
    except FileNotFoundError:
        pass


def maybe_catchup_morning():
    """2026-09-01 加的保底：早上 9:00-9:35 那 8 次重試，理論上任何一次撞到夠長的
    喚醒視窗就會成功，但撞到 2026-09-01 那種「整個早上連一次真正完整醒著都沒有」
    的極端狀況時，8 次全部落空，連最後一次該推的失敗通知都推不出來——因為 9:35
    那個時間點本身也沒被喚醒。
    保底做法：晚上這個時段第一次執行時，先檢查今天早上那則是不是真的完全沒送出，
    沒送出就用完整版（含 Claude 備援）**開一個子行程**補送一次昨日的報告，跟晚上
    自己要送的「今日截至目前」互不干擾（各自的 report_date/report_label/鎖檔都不同）。
    只嘗試一次（不管成功或失敗都做記號），避免每 5 分鐘重試一次白白燒 Claude 額度。"""
    if AS_MORNING or SLOT != 'evening' or DRY:
        return
    os.makedirs(STATE_DIR, exist_ok=True)
    morning_sent = os.path.join(STATE_DIR, f'{today_str}-morning.sent')
    full_sent = os.path.join(STATE_DIR, f'{today_str}-morning.full.sent')
    attempted = os.path.join(STATE_DIR, f'{today_str}-morning-catchup-attempted')
    if os.path.exists(attempted):
        return
    # 雲端 token 失效時早上要送兩則，兩則都送過才算送過
    if os.path.exists(morning_sent) and (ALL_CLIENTS or token_alive() or os.path.exists(full_sent)):
        return
    open(attempted, 'w').close()
    print("CATCHUP: 今天早上那則好像完全沒送出，先補跑一次（用完整版）", file=sys.stderr)
    try:
        subprocess.run([sys.executable, os.path.abspath(__file__), '--as-morning', '--as-last-try']
                       + (['--all-clients'] if ALL_CLIENTS else []),
                       timeout=FETCH_TIMEOUT + 120)
    except Exception as e:
        print(f"CATCHUP failed: {e}", file=sys.stderr)


# ---------- 工作台（唯讀）----------
def _b64u(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b'=')


def ws_token(key_path):
    """自己簽 JWT 換 OAuth token，RSA 簽章交給系統 openssl，不裝任何套件"""
    sa = json.load(open(key_path))
    ts = int(time.time())
    header = _b64u(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claims = _b64u(json.dumps({
        "iss": sa['client_email'],
        "scope": "https://www.googleapis.com/auth/firebase.database "
                 "https://www.googleapis.com/auth/userinfo.email",
        "aud": "https://oauth2.googleapis.com/token",
        "iat": ts, "exp": ts + 3600}).encode())
    signing_input = header + b'.' + claims
    fd, pem = tempfile.mkstemp(suffix='.pem')
    try:
        os.write(fd, sa['private_key'].encode()); os.close(fd); os.chmod(pem, 0o600)
        sig = subprocess.run(['openssl', 'dgst', '-sha256', '-sign', pem],
                             input=signing_input, capture_output=True, check=True).stdout
    finally:
        os.unlink(pem)
    body = urlencode({'grant_type': 'urn:ietf:params:oauth:grant-type:jwt-bearer',
                      'assertion': (signing_input + b'.' + _b64u(sig)).decode()}).encode()
    with urlopen(Request('https://oauth2.googleapis.com/token', data=body, method='POST'), timeout=15) as r:
        return json.loads(r.read())['access_token']


def fetch_clients():
    global ws_ok
    key, db, room = CFG.get('WS_SA_KEY'), CFG.get('WS_DB_URL'), CFG.get('WS_ROOM')
    try:
        tok = ws_token(os.path.expanduser(key))
        req = Request(f"{db.rstrip('/')}/{room}/clients.json", headers={'Authorization': f'Bearer {tok}'})
        with urlopen(req, timeout=20) as r:
            data = json.loads(r.read()) or {}
        rows = [c for c in data.values() if isinstance(c, dict) and c.get('active')]
        if rows:
            return rows
    except Exception as e:
        print(f"Warning: workspace read failed: {e}", file=sys.stderr)
    ws_ok = False
    warnings.append("讀不到工作台，這次沒辦法判斷是誰的專案")
    return []


def runs_of(c):
    rs = c.get('runs')
    if isinstance(rs, list):
        return [r for r in rs if isinstance(r, dict) and (r.get('start') or r.get('end'))]
    if isinstance(rs, dict):
        return [r for r in rs.values() if isinstance(r, dict) and (r.get('start') or r.get('end'))]
    return []


def current_run(c, today):
    return next((r for r in runs_of(c)
                 if (not r.get('start') or r['start'] <= today) and (not r.get('end') or r['end'] >= today)),
                None)


def parse_budget(s):
    m = re.search(r'(\d[\d,]*)', str(s or ''))
    return float(m.group(1).replace(',', '')) if m else 0.0


# ---------- 叫 Claude 抓數字 ----------
ADS_SERVERS = ('claude_ai', 'claude_ai_2')
ALLOWED = ','.join([
    # claude.ai 的 Meta 連線改名過（2026-09 變成「禾言 (2)」，前綴從 claude_ai 變 claude_ai_2），
    # 舊名字對不到就會回「找不到 Meta Ads 工具」，看起來像要重新授權。兩種前綴都列，只開讀取的工具
    *[f'mcp__{srv}__{t}' for srv in ADS_SERVERS for t in ['ads_get_ad_accounts', 'ads_get_ad_entities', 'ads_get_field_context']],
    'Bash(python3:*)', 'Read', 'Write',
])

FETCH_PROMPT = """抓廣告日報要的數字，**寫進檔案**，不要印在回覆裡。

1. `ads_get_ad_accounts` 取得所有 `is_queryable` 為 true 的廣告帳戶。
2. 當日：對**每一個**帳戶呼叫 `ads_get_ad_entities`，`time_range={{"since":"{day}","until":"{day}"}}`。
3. 累計：只對第 2 步**當天有花費**的帳戶，下面每一個起日各呼叫一次 `ads_get_ad_entities`，
   `time_range={{"since":"<起日>","until":"{day}"}}`，**不要加 time_increment**（要的是整段加總）：
   起日：{starts}
   （帳戶數 × 起日數，一次都不能漏；回傳有 next_cursor 就要翻到最後一頁）
   第 2、3 步都用：
     level="campaign"
     fields=["id","name","objective","amount_spent","results","cost_per_result",
             "reach","impressions","link_click","post_engagement","purchase_roas"]
     filtering=[{{"field":"campaign.amount_spent","operator":"GREATER_THAN","value":["0"]}}]
   工具輸出太大被存成檔案時，用 python3 讀那個檔取值，不要整份讀進對話。
4. 把結果寫成 JSON 存到 `{out}`，格式：
   {{"day": [{{"account":"<帳戶名>","name":"<活動名>","objective":"...","spend":<數字>,
              "result_indicator":"<results.indicator，沒有就空字串>","result_value":<數字>,
              "reach":<數字>,"impressions":<數字>,"link_click":<數字>,
              "post_engagement":<數字>,"roas":<數字或 0>}}],
    "range": [{{"name":"<活動名>","since":"<那次查詢的起日>","spend":<數字>}}]}}
   **金額一律轉成純數字**（"NT$1,234 TWD" → 1234）。沒有的欄位填 0。
5. 寫完只回一行：`OK <day 幾筆> <range 幾筆>`。不要解釋、不要貼 JSON。
"""
# 2026-10-21 改：累計原本叫 Claude 從最早起日一天一列抓（time_increment=1），十個帳戶的資料量太大，
# 實測漏掉一大半（漁三少一半、優逸與 AZIKU 抓成 0）。改成每個走期起日各查一次整段加總，
# 每一家只取自己起日那一組（見 _main 的走期累計）。起日清單由 _main 算好放這裡
RANGE_STARTS = []


_token_alive = None


def token_alive():
    """2026-10-21 加：雲端日報用的系統使用者 token（跟 dora.env 的 META_TOKEN 同一把）還有沒有效。
    有效＝雲端照常送完整日報，Mac 只送客戶帳戶那則；失效＝Mac 接手、用 Claude 抓數字送完整日報。
    換好新 token 就自動退回。**只有 Meta 明確說 token 失效（錯誤碼 190）才算失效**，
    網路不通之類的一律當有效，免得網路抖一下就跟雲端重複送一則"""
    global _token_alive
    if '--pretend-token-dead' in sys.argv:
        _token_alive = False
    if _token_alive is not None:
        return _token_alive
    token = CFG.get('META_TOKEN')
    _token_alive = bool(token)
    if token:
        try:
            urlopen(Request(f"https://graph.facebook.com/v25.0/me?fields=id&access_token={token}",
                            headers={"User-Agent": "DoraMonitor/1.0"}), timeout=15).read()
        except HTTPError as e:
            try:
                code = json.loads(e.read()).get('error', {}).get('code')
            except Exception:
                code = None
            _token_alive = code != 190
        except Exception as e:
            print(f"Warning: 檢查 token 時連不上 Meta（{e}），先當它有效", file=sys.stderr)
    if not _token_alive:
        print("INFO: 雲端那把 token 失效了，這次 Mac 接手送完整日報", file=sys.stderr)
    return _token_alive


def fetch_via_graph(since):
    """優先走這條：直接用她自己的 Meta token 打 Graph API。
    快（幾秒）、不吃 Claude 額度。**但 token 2026-08-30 到期，
    開發人員帳號被停權後沒辦法再產生新的**，所以失敗就換下面那條。"""
    token = CFG.get('META_TOKEN')
    if not token:
        raise RuntimeError('沒有 META_TOKEN')

    def api(path, params=""):
        url = f"https://graph.facebook.com/v25.0/{path}?access_token={token}{params}"
        with urlopen(Request(url, headers={"User-Agent": "DoraMonitor/1.0"}), timeout=25) as r:
            return json.loads(r.read())

    def api_all(path, params="", max_pages=6):
        out, nxt = [], None
        for _ in range(max_pages):
            if nxt is None:
                data = api(path, params)
            else:
                with urlopen(Request(nxt, headers={"User-Agent": "DoraMonitor/1.0"}), timeout=25) as r:
                    data = json.loads(r.read())
            out.extend(data.get("data", []))
            nxt = (data.get("paging") or {}).get("next")
            if not nxt:
                break
        return out

    def val(actions, *types):
        for a in (actions or []):
            if a.get('action_type') in types:
                try:
                    return float(a.get('value', 0))
                except Exception:
                    return 0.0
        return 0.0

    accounts = [a['account_id'] for a in api('me/adaccounts', '&fields=account_id&limit=100').get('data', [])]
    day_rows, range_rows = [], []
    for acc in accounts:
        rows = api_all(f"act_{acc}/insights",
                       f'&level=campaign&time_increment=1'
                       f'&fields=campaign_name,objective,spend,actions,action_values,reach,impressions'
                       f'&time_range={{"since":"{since}","until":"{report_date}"}}&limit=300')
        for r in rows:
            spend = float(r.get('spend') or 0)
            if spend <= 0:
                continue
            name = r.get('campaign_name', '')
            range_rows.append({'name': name, 'date': r.get('date_start'), 'spend': spend})
            if r.get('date_start') != report_date:
                continue
            acts, vals = r.get('actions'), r.get('action_values')
            purchase = val(acts, 'purchase', 'offsite_conversion.fb_pixel_purchase', 'omni_purchase')
            msg = val(acts, 'onsite_conversion.messaging_conversation_started_7d',
                      'messaging_conversation_started_7d')
            lead = val(acts, 'lead', 'offsite_conversion.fb_pixel_lead', 'onsite_conversion.lead_grouped')
            click = val(acts, 'link_click')
            eng = val(acts, 'post_engagement')
            obj = r.get('objective') or ''
            # 成果類型**以活動目標為準**，不是看哪個 action 有數字。
            # （訊息廣告偶爾會歸因到一筆購買，purchase 優先的話整家會被誤判成銷售）
            if obj in ('OUTCOME_SALES', 'CONVERSIONS', 'PRODUCT_CATALOG_SALES'):
                ind, value = 'actions:purchase', purchase
            elif obj in ('OUTCOME_LEADS', 'LEAD_GENERATION'):
                ind, value = 'actions:lead', lead
            elif obj in ('LINK_CLICKS', 'OUTCOME_TRAFFIC'):
                ind, value = 'actions:link_click', click
            elif '訊息' in name or msg > 0 or obj == 'MESSAGES':
                ind, value = 'actions:messaging_conversation_started', msg
            elif purchase:
                ind, value = 'actions:purchase', purchase
            elif lead:
                ind, value = 'actions:lead', lead
            else:
                ind, value = 'actions:post_engagement', eng
            rev = val(vals, 'purchase', 'offsite_conversion.fb_pixel_purchase', 'omni_purchase')
            day_rows.append({
                'account': acc, 'name': name, 'objective': obj, 'spend': spend,
                'result_indicator': ind, 'result_value': value,
                'reach': float(r.get('reach') or 0), 'impressions': float(r.get('impressions') or 0),
                'link_click': click, 'post_engagement': eng,
                'roas': (rev / spend if spend else 0),
            })
    if not day_rows and not range_rows:
        raise RuntimeError('Graph 回來是空的')
    return day_rows, range_rows


def fetch_via_claude(since):
    """叫 Claude 用 Meta Ads 連線把數字抓回來，寫成 JSON 檔"""
    out = tempfile.mktemp(prefix='dora-ads-', suffix='.json')
    prompt = FETCH_PROMPT.format(day=report_date, starts="、".join(RANGE_STARTS or [since]), out=out)
    p = subprocess.run([CLAUDE, '-p', prompt, '--allowedTools', ALLOWED],
                       cwd=WORKDIR, capture_output=True, text=True, timeout=FETCH_TIMEOUT)
    if not os.path.exists(out):
        raise RuntimeError((p.stdout or p.stderr or '')[-400:] or 'Claude 沒有產出檔案')
    try:
        data = json.load(open(out))
    finally:
        if not RAW:
            os.unlink(out)
        else:
            print(f'原始數字留在 {out}', file=sys.stderr)
    return data.get('day', []), data.get('range', [])


FETCH_OWN_PROMPT = """抓廣告日報要的數字，**寫進檔案**，不要印在回覆裡。只看下面列的廣告帳戶，其他帳戶不要碰。

帳戶與走期起日：
{accounts}

對**每一個**帳戶呼叫 `ads_get_ad_entities` 兩次：
1. 當日：level="campaign"，`time_range={{"since":"{day}","until":"{day}"}}`，
   fields=["id","name","objective","amount_spent","results","cost_per_result",
           "reach","impressions","link_click","post_engagement","purchase_roas"]，
   filtering=[{{"field":"campaign.amount_spent","operator":"GREATER_THAN","value":["0"]}}]
2. 走期累計：level="ad_account"，fields=["amount_spent"]，
   `time_range={{"since":"<那個帳戶的走期起日>","until":"{day}"}}`
工具輸出太大被存成檔案時，用 python3 讀那個檔取值，不要整份讀進對話。

把結果寫成 JSON 存到 `{out}`，格式：
{{"<帳戶編號>": {{"range_spend": <走期累計花費數字>,
                 "day": [{{"name":"<活動名>","objective":"...","spend":<數字>,
                          "result_indicator":"<results.indicator，沒有就空字串>","result_value":<數字>,
                          "reach":<數字>,"impressions":<數字>,"link_click":<數字>,
                          "post_engagement":<數字>,"roas":<數字或 0>}}]}}}}
**金額一律轉成純數字**（"NT$1,234 TWD" → 1234）。沒有的欄位填 0，當天沒花費 day 就是空陣列。
寫完只回一行：`OK`。不要解釋、不要貼 JSON。
"""


def fetch_own_via_claude(targets):
    """客戶自己的帳戶：雲端 token 看不到，只能叫 Claude 用她本人的 Meta 連線抓。
    targets = [(帳戶編號, 走期起日), ...]；回傳 {帳戶編號: {'range_spend', 'day'}}"""
    out = tempfile.mktemp(prefix='dora-ads-own-', suffix='.json')
    accounts = "\n".join(f"- 帳戶編號 {acc}：走期起日 {st}" for acc, st in targets)
    prompt = FETCH_OWN_PROMPT.format(accounts=accounts, day=report_date, out=out)
    p = subprocess.run([CLAUDE, '-p', prompt, '--allowedTools', ALLOWED],
                       cwd=WORKDIR, capture_output=True, text=True, timeout=FETCH_TIMEOUT)
    if not os.path.exists(out):
        raise RuntimeError((p.stdout or p.stderr or '')[-300:] or 'Claude 沒有產出檔案')
    try:
        data = json.load(open(out))
    finally:
        if not RAW:
            os.unlink(out)
        else:
            print(f'原始數字留在 {out}', file=sys.stderr)
    missing = [acc for acc, _ in targets if acc not in data]
    if missing:
        raise RuntimeError(f'少了帳戶 {", ".join(missing)} 的數字')
    return data


# ---------- 把活動歸給客戶 ----------
def build_matcher(clients):
    keys, skipped = [], []
    for c in clients:
        pool = [c.get('name'), c.get('short')] + \
               [k.strip() for k in str(c.get('kw') or '').replace('，', ',').split(',')]
        for k in pool:
            k = (k or '').strip()
            if not k:
                continue
            # 單字關鍵字（「沐」「Y」「H」）會誤中別家，不拿來比對
            if len(k) < 2:
                skipped.append((k, c))
            else:
                keys.append((k.lower(), c))
    return keys, skipped


def match_client(name, keys):
    low = (name or '').lower()
    best, blen = None, 0
    for k, c in keys:
        if k in low and len(k) > blen:
            best, blen = c, len(k)
    return best


def kind_of(indicator):
    ind = (indicator or '').lower()
    for kind, needles in KIND_BY_INDICATOR:
        if any(n in ind for n in needles):
            return kind
    return 'other'


# ---------- 卡片零件 ----------
def compact(v, money=False, dec=0):
    pre = NTD if money else ""
    if v >= 10000:
        return f"{pre}{v / 10000:.1f}萬"
    return f"{pre}{v:,.{dec}f}"


def metric_tiles(kind, a):
    spend = a['spend']
    t = [("花費", compact(spend, money=True))]
    n = a['result']
    if kind == 'sales':
        t += [("購買", compact(n)), ("ROAS", f"{a['roas']:.2f}" if a['roas'] else "-"),
              ("CPA", compact(spend / n, money=True) if n else "-")]
    elif kind == 'messaging':
        t += [("對話", compact(n)), ("每則", compact(spend / n, money=True) if n else "-")]
    elif kind == 'leads':
        t += [("名單", compact(n)), ("每筆", compact(spend / n, money=True) if n else "-")]
    elif kind == 'traffic':
        clicks = a['click'] or n
        t += [("點擊", compact(clicks)),
              ("CPC", compact(spend / clicks, money=True, dec=1) if clicks else "-"),
              ("CTR", f"{clicks / a['imp'] * 100:.1f}%" if a['imp'] else "-")]
    elif kind == 'engagement':
        eng = a['eng'] or n
        t += [("互動", compact(eng)),
              ("觸及" + ("(合計)" if a['n'] > 1 else ""), compact(a['reach'])),
              ("CPE", compact(spend / eng, money=True, dec=2) if eng else "-")]
    else:
        t += [("成果", compact(n)), ("每個", compact(spend / n, money=True) if n else "-")]
    return t


def tile_rows(tiles):
    n = len(tiles)
    per = 2 if n == 4 else 3
    rows = []
    for i in range(0, n, per):
        cells = [{"type": "box", "layout": "vertical", "flex": 1, "contents": [
            {"type": "text", "text": lb, "size": "xxs", "color": INK_SOFT},
            {"type": "text", "text": val, "size": "sm", "weight": "bold", "color": INK}]}
            for lb, val in tiles[i:i + per]]
        while len(cells) < per:
            cells.append({"type": "box", "layout": "vertical", "flex": 1, "contents": [{"type": "filler"}]})
        rows.append({"type": "box", "layout": "horizontal", "spacing": "sm",
                     "margin": "md" if rows else "sm", "contents": cells})
    return rows


def budget_block(pct, time_pct, spent, budget, state):
    """標題列（大百分比＋狀態）→ 進度條 → 細節小字，外面包白框跟其他資訊分開"""
    fill, track = STATE[state]
    w = max(2, min(100, int(round(pct))))
    head = {"type": "box", "layout": "baseline", "contents": [
        {"type": "text", "text": "預算執行", "size": "xs", "color": INK_SOFT, "flex": 0},
        {"type": "text", "text": f"  {pct:.0f}%", "size": "lg", "weight": "bold", "color": INK, "flex": 0},
        {"type": "text", "text": STATE_LABEL[state], "size": "xs", "weight": "bold",
         "color": fill, "align": "end"}]}
    bar = {"type": "box", "layout": "vertical", "height": "10px", "backgroundColor": track,
           "cornerRadius": "5px", "margin": "md", "contents": [
               {"type": "box", "layout": "vertical", "width": f"{w}%", "height": "10px",
                "backgroundColor": fill, "cornerRadius": "5px", "contents": [{"type": "filler"}]}]}
    foot = {"type": "text", "text": f"時間過 {time_pct:.0f}%　{NTD}{spent:,.0f} / {NTD}{budget:,.0f}",
            "size": "xxs", "color": INK_SOFT, "margin": "sm"}
    return {"type": "box", "layout": "vertical", "margin": "lg", "backgroundColor": "#FFFFFF",
            "cornerRadius": "8px", "paddingAll": "12px", "contents": [head, bar, foot]}


def chip(text):
    return {"type": "box", "layout": "horizontal", "margin": "md", "contents": [
        {"type": "box", "layout": "vertical", "flex": 0, "backgroundColor": "#EDE7F8",
         "cornerRadius": "4px", "paddingAll": "3px", "paddingStart": "10px", "paddingEnd": "10px",
         "contents": [{"type": "text", "text": text, "size": "xxs", "color": "#6B4FA8",
                       "weight": "bold"}]},
        {"type": "filler"}]}


def camp_label(name, c):
    """活動名稱拿掉開頭的客戶名與結尾的 _YYMMDD-YYMMDD（雲端 campLabel 同一套）"""
    s = re.sub(r'_\d{6}-\d{6}$', '', str(name or ''))
    for p in [x for x in (c.get('name'), c.get('short')) if x]:
        if s.startswith(p):
            s = re.sub(r'^[_\s-]+', '', s[len(p):])
            break
    return s or name


def client_card(label, emoji, spend_total, run_line, budget, groups, always_chip=False):
    head = {"type": "box", "layout": "horizontal", "contents": [
        {"type": "text", "text": f"{emoji} {label}", "weight": "bold", "size": "md",
         "color": "#3D3357", "wrap": True, "flex": 4},
        {"type": "text", "text": spend_total, "weight": "bold", "size": "md",
         "color": "#6B4FA8", "align": "end", "flex": 3}]}
    contents = [head]
    if run_line:
        contents.append({"type": "text", "text": run_line, "size": "xxs", "color": INK_SOFT,
                         "wrap": True, "margin": "sm"})
    if budget:
        contents.append(budget)
    for gname, tiles in groups:
        if always_chip and gname:
            # 活動名稱可能很長，標籤框不會換行，改用一行可換行的粗體字，上面隔一條細線
            contents.append({"type": "separator", "margin": "lg", "color": "#E5DDF5"})
            contents.append({"type": "text", "text": gname, "size": "xs", "weight": "bold",
                             "color": "#6B4FA8", "wrap": True, "margin": "md"})
        elif len(groups) > 1 and gname:
            contents.append(chip(gname))
        contents.extend(tile_rows(tiles))
    return {"type": "box", "layout": "vertical", "margin": "md", "backgroundColor": CARD_BG,
            "cornerRadius": "10px", "paddingAll": "14px", "contents": contents}


def spend_block(total, passed):
    """沒有固定預算的客戶（打多少算多少）：不畫進度條，改顯示走期累計＋平均每天"""
    head = {"type": "box", "layout": "baseline", "contents": [
        {"type": "text", "text": "走期累計", "size": "xs", "color": INK_SOFT, "flex": 0},
        {"type": "text", "text": f"  {NTD}{total:,.0f}", "size": "lg", "weight": "bold", "color": INK,
         "flex": 0}]}
    foot = {"type": "text", "text": f"已跑 {passed} 天　平均每天 {NTD}{total / max(1, passed):,.0f}",
            "size": "xxs", "color": INK_SOFT, "margin": "sm"}
    return {"type": "box", "layout": "vertical", "margin": "lg", "backgroundColor": "#FFFFFF",
            "cornerRadius": "8px", "paddingAll": "12px", "contents": [head, foot]}


def bubble(body_boxes, rd_str, suffix="", footer=True, alert=False, title="廣告日報"):
    # 異常提醒版換成橘紅底＋不一樣的標題，她才不會把它當成例行日報滑掉
    b = {"type": "bubble",
         "header": {"type": "box", "layout": "vertical",
                    "backgroundColor": "#C2603F" if alert else "#9C88CC",
                    "paddingAll": "20px", "contents": [
                        {"type": "text",
                         "text": (f"⚠️ 廣告要注意{suffix}" if alert else f"📊 {title}{suffix}"),
                         "weight": "bold",
                         "size": "xl", "color": "#FFFFFF", "align": "center"},
                        {"type": "text", "text": rd_str, "size": "sm",
                         "color": "#F6E7E1" if alert else "#EDE7F6",
                         "align": "center", "margin": "sm"}]},
         "body": {"type": "box", "layout": "vertical", "spacing": "none", "paddingAll": "16px",
                  "contents": body_boxes}}
    if footer:
        foot = [{"type": "text", "text": f"⚠️ {w}", "size": "xxs", "color": "#CC3333",
                 "wrap": True, "align": "center"} for w in warnings]
        foot.append({"type": "text", "text": "廣告穩穩跑，成效天天好！", "size": "xs",
                     "color": "#7C5CBF", "align": "center", "margin": "sm" if warnings else "none"})
        b["footer"] = {"type": "box", "layout": "vertical", "backgroundColor": "#F0EBF8",
                       "paddingAll": "12px", "contents": foot}
    return b


def line_push(messages):
    body = json.dumps({'to': CFG['LINE_USER_ID'], 'messages': messages}, ensure_ascii=False).encode()
    req = Request('https://api.line.me/v2/bot/message/push', data=body, method='POST',
                  headers={'Content-Type': 'application/json',
                           'Authorization': f"Bearer {CFG['LINE_PUSH_TOKEN']}"})
    with urlopen(req, timeout=25) as r:
        return r.read().decode()


def main():
    # 晚上這個時段先順手檢查早上那則有沒有完全沒送出，沒有就先補送（見函式說明）
    maybe_catchup_morning()
    global MARK
    if ALL_CLIENTS:
        jobs = [('sent', _main)]
    elif token_alive():
        # 2026-10-23 起 Feebees 也由雲端送（她把帳戶指派給系統使用者了），token 還有效 Mac 就什麼都不用送
        print("SKIP: token 有效，日報（含客戶帳戶）都由雲端送")
        return
    else:
        # 雲端 token 失效：Mac 接手，客戶帳戶那則＋完整日報都用 Claude 抓（2026-10-21 加，見 token_alive）
        jobs = [('sent', _main_own), ('full.sent', _main)]
    # 已經送過的（前面某次快速嘗試撞成功）直接跳過，不重複推播
    if not DRY:
        todo = []
        for mark, fn in jobs:
            MARK = mark
            if already_sent():
                print(f"SKIP: {SLOT} 這一則（{mark}）今天已經送過了")
            else:
                todo.append((mark, fn))
        jobs = todo
        if not jobs:
            return
    # 上一次嘗試還在跑（例如撞到 last-try 正在等 Claude 備援），這次先讓路
    if not DRY and not acquire_lock():
        print("SKIP: 上一次嘗試還在跑，這次先跳過")
        return
    try:
        for mark, fn in jobs:
            MARK = mark
            try:
                fn()
            except Exception as e:
                # 一則出錯不要拖累另一則
                print(f"Error: {fn.__name__} 失敗：{e}", file=sys.stderr)
    finally:
        if not DRY:
            release_lock()


def own_kind(r):
    """成果類型**以活動目標為準**（跟 Graph 那條一樣），Meta 給的成果指標只當備用。
    例：互動活動的成果指標可能是「影片看完」，照指標分會掉進「成果」那組"""
    obj = r.get('objective') or ''
    if obj in ('OUTCOME_SALES', 'CONVERSIONS', 'PRODUCT_CATALOG_SALES'):
        return 'sales'
    if obj in ('OUTCOME_LEADS', 'LEAD_GENERATION'):
        return 'leads'
    if obj in ('LINK_CLICKS', 'OUTCOME_TRAFFIC'):
        return 'traffic'
    kind = kind_of(r.get('result_indicator'))
    if obj in ('OUTCOME_ENGAGEMENT', 'POST_ENGAGEMENT', 'MESSAGES'):
        return 'messaging' if kind == 'messaging' or obj == 'MESSAGES' else 'engagement'
    return kind


def _main_own():
    """只送客戶自有帳戶的那幾家（工作台有填 adAcc、今天在走期內）"""
    clients = fetch_clients()
    if not ws_ok:
        if IS_LAST_TRY and not DRY:
            line_push([{"type": "text", "text": f"⚠️ 客戶帳戶日報（{report_date} {report_label}）讀不到工作台，這次沒送"}])
            mark_sent()
        print("SKIP: 讀不到工作台")
        return
    targets = []
    for c in clients:
        acc = str(c.get('adAcc') or '').strip()
        run = current_run(c, today_str)
        if acc and run and run.get('start'):
            targets.append((acc, run['start'], c, run))
    if not targets:
        print("NO_DATA: 沒有走期內、有填 adAcc 的客戶")
        if not DRY:
            mark_sent()
        return
    names = "、".join(c.get('short') or c.get('name') for _, _, c, _ in targets)

    # 每一次都得叫 Claude（約 1 分鐘、吃額度），所以一個時段最多叫兩次：
    # 第一次撞到就試，失敗了中間幾次安靜跳過，最後一次（:35）再試一次，還失敗才推通知
    tried = _state_path('claude-tried')
    if not IS_LAST_TRY and os.path.exists(tried) and not DRY:
        print("SKIP: 這個時段已經叫過一次 Claude，留給最後一次再試")
        return
    if not DRY:
        open(tried, 'w').close()
    try:
        data = fetch_own_via_claude([(acc, st) for acc, st, _, _ in targets])
    except Exception as e:
        err = str(e)[:200]
        print(f"Warning: fetch own accounts failed: {err}", file=sys.stderr)
        if not IS_LAST_TRY:
            print("SKIP: 這次抓不到，等最後一次重試")
            return
        msg = f"⚠️ {names} 今天沒抓到數字（{report_date} {report_label}）\n{err}"
        print(msg)
        if not DRY:
            line_push([{"type": "text", "text": msg}])
            mark_sent()
        return

    if RAW:
        print(json.dumps(data, ensure_ascii=False, indent=2))

    boxes, idle = [], []
    for acc, st, c, run in targets:
        label = c.get('short') or c.get('name')
        d = data.get(acc) or {}
        kinds = {}
        for r in d.get('day') or []:
            spend = float(r.get('spend') or 0)
            if spend <= 0:
                continue
            # 2026-10-07 她要求：照行銷活動一個一個列，不要同類型合在一起
            # （同名活動才會併成一組；成果類型仍照活動目標決定要看哪些數字）
            name = (r.get('name') or '（未命名活動）').strip()
            a = kinds.setdefault(name, {'kind': own_kind(r), 'spend': 0.0, 'result': 0.0, 'reach': 0.0,
                                        'imp': 0.0, 'click': 0.0, 'eng': 0.0, 'roas': 0.0, 'rev': 0.0, 'n': 0})
            a['n'] += 1
            for k, f in (('spend', 'spend'), ('result', 'result_value'), ('reach', 'reach'),
                         ('imp', 'impressions'), ('click', 'link_click'), ('eng', 'post_engagement')):
                a[k] += float(r.get(f) or 0)
            # ROAS 照總營收÷總花費算（同名活動合併時才不會只取最高那個）
            a['rev'] += float(r.get('roas') or 0) * spend
            a['roas'] = a['rev'] / a['spend'] if a['spend'] else 0.0
        if not kinds:
            idle.append(label)
            continue
        day_spend = sum(k['spend'] for k in kinds.values())
        main_kind = max(kinds.values(), key=lambda a: a['spend'])['kind']
        emoji = BRAND_EMOJI.get(label, KIND_EMOJI.get(main_kind, '📌'))
        sd = datetime.fromisoformat(st)
        passed = max(1, (datetime.fromisoformat(report_date) - sd).days + 1)
        run_line = f"第{run.get('no', '?')}期 {sd.strftime('%m/%d')}–"
        if run.get('end'):
            ed = datetime.fromisoformat(run['end'])
            run_line += f"{ed.strftime('%m/%d')}　第 {passed}/{(ed - sd).days + 1} 天"
        else:
            run_line += f"　第 {passed} 天"
        total = float(d.get('range_spend') or 0)
        # 有填固定預算就照原本畫進度條；沒有（打多少算多少）就只寫累計與平均
        budget = parse_budget(c.get('budget'))
        if budget > 0 and run.get('end'):
            time_pct = min(100.0, passed / ((ed - sd).days + 1) * 100)
            pct = total / budget * 100
            gap = pct - time_pct
            state = 'over' if total > budget else ('fast' if gap > 10 else ('slow' if gap < -10 else 'ok'))
            block = budget_block(pct, time_pct, total, budget, state)
        else:
            block = spend_block(total, passed)
        groups = [(f"{KIND_EMOJI.get(a['kind'], '📌')} {name}", metric_tiles(a['kind'], a))
                  for name, a in sorted(kinds.items(), key=lambda x: -x[1]['spend'])]
        boxes.append(client_card(label, emoji, compact(day_spend, money=True), run_line, block, groups,
                                 always_chip=True))

    if idle:
        warnings.append("走期內但這天沒有花費：" + "、".join(idle))
    if not boxes:
        msg = f"📊 {names}（{report_date} {report_label}）這天沒有花費"
        print(msg)
        if not DRY:
            line_push([{"type": "text", "text": msg}])
            mark_sent()
        return

    rd = datetime.fromisoformat(report_date)
    days_zh = {0: "週一", 1: "週二", 2: "週三", 3: "週四", 4: "週五", 5: "週六", 6: "週日"}
    rd_str = f"{rd.strftime('%Y/%m/%d')}（{days_zh[rd.weekday()]}）{report_label}"
    title = f"{names} 日報" if len(targets) == 1 else "客戶帳戶日報"
    messages = [{"type": "flex", "altText": f"{title} {report_date} {report_label}",
                 "contents": bubble(boxes, rd_str, title=title)}]
    if DRY:
        print(json.dumps({'messages': messages}, ensure_ascii=False))
    else:
        print(line_push(messages))
        print(f"LINE sent: own-account report ({len(boxes)} clients)")
        mark_sent()


def _main():
    # 同一次執行可能先跑過客戶帳戶那則，它留下的提醒不要混進這一則
    global ws_ok
    warnings.clear()
    alerts.clear()
    ws_ok = True
    clients = fetch_clients()
    keys, skipped = build_matcher(clients)

    # 抓數字的起日＝最早的走期起日（最多回看 120 天），走期累計與當日數字都從這裡切
    starts = [r['start'] for c in clients for r in runs_of(c) if r.get('start') and r['start'] <= report_date]
    floor = (datetime.fromisoformat(report_date) - timedelta(days=120)).strftime("%Y-%m-%d")
    since = max(min(starts), floor) if starts else report_date
    # Claude 那條按起日分組查累計，起日早於回看下限的一律從下限算
    global RANGE_STARTS
    cur = [(current_run(c, today_str) or {}).get('start') for c in clients]
    RANGE_STARTS = sorted({max(s, since) for s in cur if s and s <= report_date} | {since})

    # 先用她自己的 token（快、不吃 Claude 額度），失敗才叫 Claude 抓（慢、吃額度）。
    # 2026-08-31 改：這個時段（9:00-9:35／17:00-17:35）會被排程叫很多次，
    # 前面幾次求快——只試 token、間隔縮短，不叫慢的 Claude 備援，失敗就安靜結束等下一次
    # （反正 Power Nap 給的清醒時間本來就短，硬等 60 秒、再叫 10 分鐘的 Claude 只會被系統打斷）。
    # 只有最後一次（IS_LAST_TRY）才動用完整版：token 3 次＋Claude 備援，這時還失敗才真的推失敗通知。
    if not ALL_CLIENTS and not token_alive():
        # 2026-10-21 加：已經確定 token 失效（雲端也停了），不用再試 token，直接叫 Claude。
        # 跟客戶帳戶那則一樣，一個時段最多叫兩次：第一次撞到就試，失敗等 :35 最後一次
        tried = _state_path('full.claude-tried')
        if not IS_LAST_TRY and os.path.exists(tried) and not DRY:
            print("SKIP: 完整日報這個時段已經叫過一次 Claude，留給最後一次再試")
            return
        if not DRY:
            open(tried, 'w').close()
        plan = (('Claude', fetch_via_claude, 1, 0),)
    elif IS_LAST_TRY:
        plan = (('token', fetch_via_graph, 3, 60), ('Claude', fetch_via_claude, 1, 0))
    else:
        plan = (('token', fetch_via_graph, 2, 10),)

    day_rows = range_rows = None
    errs = []
    for how, fn, tries, backoff in plan:
        for t in range(tries):
            try:
                day_rows, range_rows = fn(since)
                if how == 'Claude':
                    warnings.append("token 失效，這次是用 Claude 抓的")
                break
            except Exception as e:
                last = f"{how}：{str(e)[:150]}"
                print(f"Warning: fetch via {how} failed ({t+1}/{tries}): {e}", file=sys.stderr)
                if t + 1 < tries:
                    time.sleep(backoff)
        if day_rows is not None:
            break
        errs.append(last)
    if day_rows is None:
        if not IS_LAST_TRY:
            print(f"SKIP: 這次抓不到數字（{errs[-1] if errs else ''}），等下一次重試")
            return
        msg = f"⚠️ 廣告日報抓不到數字（{report_date} {report_label}）\n" + "\n".join(errs)
        print(msg)
        if not DRY:
            line_push([{"type": "text", "text": msg}])
            mark_sent()
        return

    if RAW:
        print(json.dumps({'day': day_rows[:5], 'range': range_rows[:5]}, ensure_ascii=False, indent=2))

    # 走期累計：**每一家照自己的走期起日切**。
    # 抓數字是從所有客戶最早的那天開始抓的，不切的話走期晚開始的那家會被多算好幾天
    spent_by_client = {}
    for r in range_rows:
        c = match_client(r.get('name'), keys)
        if not c:
            continue
        run = current_run(c, today_str)
        st = (run or {}).get('start')
        if 'since' in r:
            # Claude 那條：每個起日一組整段加總，只取這一家自己起日那組
            if r['since'] != max(st or since, since):
                continue
        else:
            d = r.get('date')
            if st and d and d < st:
                continue
        cid = c.get('id') or (c.get('short') or c.get('name'))
        spent_by_client[cid] = spent_by_client.get(cid, 0.0) + float(r.get('spend') or 0)

    # 當日數字，照客戶 → 成果類型分組
    by_client = {}
    for r in day_rows:
        if float(r.get('spend') or 0) <= 0:
            continue
        c = match_client(r.get('name'), keys)
        if not c:
            continue
        cid = c.get('id') or (c.get('short') or c.get('name'))
        d = by_client.setdefault(cid, {'c': c, 'kinds': {}, 'n': 0})
        d['n'] += 1
        kind = kind_of(r.get('result_indicator'))
        # byCamp：照行銷活動一個一個列（2026-12-11 議蘆會館要求，兩支訊息廣告要分開看）
        gkey = f"{kind}|{r.get('name') or ''}" if c.get('byCamp') else kind
        a = d['kinds'].setdefault(gkey, {'spend': 0.0, 'result': 0.0, 'reach': 0.0, 'imp': 0.0,
                                         'click': 0.0, 'eng': 0.0, 'roas': 0.0, 'n': 0})
        a['n'] += 1
        for k, f in (('spend', 'spend'), ('result', 'result_value'), ('reach', 'reach'),
                     ('imp', 'impressions'), ('click', 'link_click'), ('eng', 'post_engagement')):
            a[k] += float(r.get(f) or 0)
        a['roas'] = max(a['roas'], float(r.get('roas') or 0))

    boxes, listed = [], set()
    for cid, d in sorted(by_client.items(), key=lambda x: -sum(k['spend'] for k in x[1]['kinds'].values())):
        c = d['c']
        run = current_run(c, today_str)
        # 走期＝她自己在跑的專案。沒填走期的是別人的案子（屬於花藝、卡威、MISO…），不列
        if not run:
            continue
        label = c.get('short') or c.get('name') or '（未命名客戶）'
        kinds = d['kinds']
        day_spend = sum(k['spend'] for k in kinds.values())
        main_kind = max(kinds.items(), key=lambda x: x[1]['spend'])[0].split('|')[0]
        emoji = BRAND_EMOJI.get(label, KIND_EMOJI.get(main_kind, '📌'))

        run_line, budget_ui = "", None
        if run.get('start') and run.get('end'):
            try:
                sd, ed = datetime.fromisoformat(run['start']), datetime.fromisoformat(run['end'])
                total_days = (ed - sd).days + 1
                passed = max(1, (datetime.fromisoformat(report_date) - sd).days + 1)
                time_pct = min(100.0, passed / total_days * 100)
                run_line = (f"第{run.get('no', '?')}期 {sd.strftime('%m/%d')}–{ed.strftime('%m/%d')}"
                            f"　第 {passed}/{total_days} 天")
                budget = parse_budget(c.get('budget'))
                if budget > 0:
                    spent = spent_by_client.get(cid, 0.0)
                    pct = spent / budget * 100
                    gap = pct - time_pct
                    # 花超過預算一律算超支，優先於快慢判斷
                    # （2026-09-30：走期尾端時間也過了九成多，只比差距的話超支會被判成正常）
                    if spent > budget:
                        state = 'over'
                    else:
                        state = 'fast' if gap > 10 else ('slow' if gap < -10 else 'ok')
                    budget_ui = budget_block(pct, time_pct, spent, budget, state)
                    # 什麼算「要注意」：超支、燒太快，或走期快收了預算還剩一大截
                    if state == 'over':
                        msg = f"{label} 已超支 {NTD}{spent - budget:,.0f}（{pct:.0f}%）"
                        warnings.append(msg)
                        alerts.append(msg)
                    elif state == 'fast':
                        alerts.append(f"{label} 預算燒太快（已花 {pct:.0f}%、時間才過 {time_pct:.0f}%）")
                    elif time_pct >= 90 and pct < 80:
                        alerts.append(f"{label} 走期剩 {total_days - passed} 天，預算還有 {100 - pct:.0f}% 沒花")
            except Exception:
                run_line, budget_ui = "", None

        ordered = sorted(kinds.items(), key=lambda x: -x[1]['spend'])
        if c.get('byCamp'):
            groups = [(camp_label(k.split('|', 1)[1], c), metric_tiles(k.split('|', 1)[0], a)) for k, a in ordered]
        else:
            groups = [(KIND_NAME.get(k, k), metric_tiles(k, a)) for k, a in ordered]
        boxes.append(client_card(label, emoji, compact(day_spend, money=True), run_line, budget_ui, groups,
                                 always_chip=bool(c.get('byCamp'))))
        listed.add(cid)

    # 走期內、之前有跑量、今天卻沒花費 → 底部提醒一行（北元、高賀那種永遠抓不到的不會出現）
    silent = [c.get('short') or c.get('name') for c in clients
              if (c.get('id') or c.get('short') or c.get('name')) not in listed
              and current_run(c, today_str)
              and spent_by_client.get(c.get('id') or c.get('short') or c.get('name'))]
    if silent:
        warnings.append("走期內但今天沒跑量：" + "、".join(silent[:6]))
        alerts.append("走期內但今天沒跑量：" + "、".join(silent[:6]))
    if skipped:
        warnings.append("關鍵字「" + "、".join(sorted(set(k for k, _ in skipped))) + "」只有一個字，沒採用")

    if not boxes:
        print("NO_DATA")
        if not DRY:
            mark_sent()
        return

    # 17:00 那則平常不推，只有出事才響。
    # 2026-08-25 改：她的開發人員帳號停權沒解開，8/30 token 死掉之後只剩 claude.ai
    # 連接器那條路，而那條吃 Claude 額度（跟 LINE 廣告回報同一個池子，8/23 撞過上限）。
    # 早上那則是回顧昨天、照推；下午這則的用途本來就是盯場，沒事不用響。
    is_evening = report_label == "今日截至目前"
    quiet = EVENING_QUIET and is_evening and not alerts and not FULL
    if quiet:
        print("QUIET: 今日截至目前沒有異常，不推播（要看完整版加 --full）")
        if not DRY:
            mark_sent()
        return

    rd = datetime.fromisoformat(report_date)
    days_zh = {0: "週一", 1: "週二", 2: "週三", 3: "週四", 4: "週五", 5: "週六", 6: "週日"}
    rd_str = f"{rd.strftime('%Y/%m/%d')}（{days_zh[rd.weekday()]}）{report_label}"
    alert_mode = EVENING_QUIET and is_evening and bool(alerts)
    if alert_mode:
        # 把觸發原因放在最前面，不用捲到底才知道為什麼響
        warnings[:0] = [a for a in alerts if a not in warnings]

    chunks = [boxes]
    if len(json.dumps(bubble(boxes, rd_str), ensure_ascii=False).encode()) > 9000 and len(boxes) > 1:
        half = max(1, len(boxes) // 2)
        chunks = [boxes[:half], boxes[half:]]

    alt = ("廣告要注意 " if alert_mode else "廣告日報 ") + f"{report_date} {report_label}"
    messages = [{"type": "flex", "altText": alt,
                 "contents": bubble(ch, rd_str, f"（{i + 1}/{len(chunks)}）" if len(chunks) > 1 else "",
                                    footer=(i == len(chunks) - 1), alert=alert_mode)}
                for i, ch in enumerate(chunks)]

    if DRY:
        print(json.dumps({'messages': messages}, ensure_ascii=False))
    else:
        print(line_push(messages))
        kind = "ALERT" if alert_mode else "daily"
        print(f"LINE sent: ads {kind} report ({len(boxes)} clients, {len(chunks)} msg)")
        mark_sent()


if __name__ == '__main__':
    main()
