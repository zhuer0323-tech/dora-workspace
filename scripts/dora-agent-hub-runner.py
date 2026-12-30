#!/usr/bin/env python3
"""禾言社群規劃團隊的背景引擎：規劃 → 製作 → 審閱 → 製圖 四個角色接力做每篇貼文。

為什麼要這一支：跟「廣告回報」同一個道理，用她已經在付的 Claude Code 訂閱當引擎，
不用另外接付費 API。launchd 每分鐘叫一次，每次只推進「最舊那一件還在跑的任務」一步，
不會同時燒好幾個 claude -p 行程搶額度（2026-08-25 定案：一次只跑一件）。

2026-08-25 從「任何客戶都能丟的社群/廣告文案工具」改版成專門服務禾言自己的
月度社群規劃團隊（她的原話：「這個我把它定義為社群規劃團隊」），四個角色：
- 小梟（規劃）：抓 Meta/Google/LINE 廣告平台更新消息＋客戶常遇到的問題話題，
  結合她每月給的重點，交出「唯一主張＋證據＋圖卡視覺方向」（會用 WebSearch，也會讀 200_Reference/clients/）
- 小兔（製作）：照主張寫成正式貼文 Caption，**外加一份 4～6 頁的圖卡腳本 Card Plan**
- 小狐（審閱）：不是校對機，同時審 Caption 與 Card Plan，五項評分（三秒理解／具體程度／
  禾言人味／新手易懂／圖卡可讀性）都要 4 分才過。**AI 味是正式的通過條件，不是次要項**
- 小蝶（製圖）：照小狐通過的 Card Plan 做成 Canva 可編輯檔，**頁數依內容 4～6 頁，不固定六頁**
  （這一階段會真的 git push＋呼叫 Canva MCP，是四個角色裡唯一會動到共用檔案的）

2026-09-18 四角色改版（計劃書 100_Todo/plans/2026-09-18-agent-hub-四角色改版.md）：
起因是產出的文案模板化、AI 感重，圖卡層級太多又重複。四個角色共用的內容標準抽成
`200_Reference/writing-samples/禾言社群語氣與圖卡規範.md`，提示詞不再各寫各的。

接力規則：
- 規劃 → 製作 → 審閱；審閱「需要修改」退回製作，最多來回 2 輪，超過就標記「需要你決定」
- 審閱「通過」→ 定稿文案直接寫進「禾言社群規劃」網頁的資料（hy_social_r7n3k8），
  接著進「製圖」；製圖做完（或需要她確認）才算整件結束
- 任何角色判斷不出來會在回覆開頭寫 NEED_HUMAN，這支腳本看到就整件標記「需要你決定」並推播 LINE
  （其他時候不推播，不然天天洗版）

2026-10-08 重新分工（計劃書 100_Todo/plans/2026-10-08-協作平台-角色重新分工.md）：
她嫌文案冗長沒重點、不吸睛，小梟規劃方向太散。四隻動物照舊、換工作：
- 小兔＝寫手：單篇規劃併給她，自己交主張卡 PLAN＋Caption＋Card Plan（新任務直接從 making 開始）
- 小梟＝讀者代表：新增「試讀」階段 reading，只看封面圖卡字＋Caption 前三句，
  用外行老闆的眼光判斷會不會停下來；每月內容建議照舊由牠排，多一條「每月一個主軸」
- 小狐＝朱兒的代理人：校稿通過後進 awaiting_owner，推 LINE 請朱兒確認，
  她在協作平台按確認才進 awaiting_window；發布前 2 天還沒確認再提醒一次
- 小蝶＝美編：不變
新流程：making → reading → reviewing → awaiting_owner →（朱兒確認）→ awaiting_window → designing
2026-11-17 起 making 第一輪先交題目卡 → awaiting_topic（朱兒勾）→ making 寫全文
試讀退回與校稿退回共用 MAX_ROUNDS。舊的 planning 階段不再使用，撞到就直接轉成 making。

網頁上還有「私聊」——朱兒可以不透過任務、直接跟某個角色聊天。
每輪一樣只挑「最舊的一件待處理事」動手，任務推進跟私聊回覆一起排隊，不會搶額度。
"""
import base64, json, os, re, socket, subprocess, sys, tempfile, time
from datetime import date, timedelta
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ENV     = os.path.expanduser('~/Library/Scripts/dora.env')
CLAUDE  = '/Users/zhuer/.local/bin/claude'
WORKDIR = '/Users/zhuer/Downloads/Dora專屬'
TIMEOUT = 600                 # 一般角色最多跑 10 分鐘
DESIGN_TIMEOUT = 1500          # 製圖要 git push＋等 Pages 更新＋Canva，給多一點
LOCK    = '/tmp/dora-agent-hub-runner.lock'
LOCK_STALE = DESIGN_TIMEOUT + 120   # 鎖過期門檻要蓋過最長的角色逾時（製圖），
                                     # 不然做圖跑到10~15分鐘那段會被誤判成死鎖，讓下一輪同時搶同一個任務
CLIENTS = os.path.join(WORKDIR, '200_Reference', 'clients')
# 老闆關心清單（2026-10-20 朱兒要求選題先站在老闆角度）：小梟排月份、小兔寫單篇都先讀它。
# 由 Python 讀進來塞進提示詞，不靠 claude 自己 Read（OneDrive 底下，launchd 可能被 TCC 擋）
BOSS_LIST = os.path.join(WORKDIR, '200_Reference', 'writing-samples', '禾言社群-老闆關心清單.md')
MEETINGS = os.path.join(WORKDIR, '100_Todo', 'meetings')
ROOM    = 'ah_4j2ppkn8rq'     # 改名要同步改 Firebase 規則
HY_ROOM = 'hy_social_r7n3k8'  # 禾言社群規劃網頁的節點，定稿後直接寫進這裡
MAX_ROUNDS = 3                 # 製作/審閱最多來回幾輪（2026-09-18 從 2 加到 3：
                               # 小狐改成五項都要 4 分才過，退件率上升，2 輪常態不夠用）
# 圖卡形式（2026-09-18 她要求）：節慶那種不用做整套輪播，一張圖就夠了。
# 預設值只是預設，她可以在禾言規劃表上自己點選改掉。
CARD_TYPE_DEFAULT = {'日常/節慶': 'single'}   # 沒列到的類型一律 carousel
CARD_TYPE_LABEL = {'single': '單張', 'carousel': '輪播'}
CAROUSEL_MIN, CAROUSEL_MAX = 5, 6   # 2026-10-09：首頁封面、末頁結尾 CTA 固定，最少 5 頁

AUDIO_REMIND_DAYS = (10, 5)     # 短影音的口白還沒錄，離發布日剩這幾天各提醒一次
OWNER_REMIND_DAYS = 2           # 等朱兒確認的稿，離發布日剩這幾天還沒確認就再推一次 LINE（每篇一次）
AGENT_HUB_URL = 'https://zhuer0323-tech.github.io/dora-workspace/agent-hub/'
# 2026-11-17 題目卡：小兔寫全文前先交題目卡給朱兒勾（計劃書 2026-11-17-禾言社群-內容品質改善.md）
# 2026-11-17 下午朱兒決定「一個月只看一次」（計劃書 2026-11-17-禾言社群-聚焦與一月一看.md）：
# 整月寫完推一則 LINE。2026-12-30 改版：排題先讓她勾題目與觀點，小兔寫完由小狐安靜校稿，
# 整月停在 awaiting_owner，她確認了才做圖（之前是發布前 3 天自動做）。
# 改回 False 就恢復四關流程（舊程式都還在）。
SIMPLE_FLOW = True
SIMPLE_ROUNDS = 2       # 一月一看時，小狐最多退回幾次
TOPIC_CARD_ON = False   # 題目卡（上午做的），SIMPLE_FLOW 下關掉
SERIES = ('趨勢解讀', '老闆怎麼選')   # 2026-12-30 改版，2027-01 起用。網頁兩處要手動對齊
PILLARS = {'A': '廣告平台趨勢', 'B': 'AI 新知', 'C': '行銷 × AI', 'D': '陪跑與代操'}   # 四大主軸；D＝老闆怎麼選，其他＝趨勢解讀
PLAN_FILE = '200_Reference/writing-samples/禾言社群-主題配置與候選題.md'
SERIES_FMT = {'陪跑現場': '短影音', '平台新消息': '短影音'}   # 沒列到的是輪播。網頁 fmtOf() 同一套，要手動對齊
FMT_FROM = '2027-02-01'   # 這天以後的貼文才照系列分形式
ERR_RETRY_MAX = 2       # 小幫手跑失敗自動再試幾次（2026-12-25：12/15 那篇逾時一次就停，朱兒沒發現就漏發）
ERR_RETRY_GAP = 1800    # 隔多久再試（秒）
CARD_FIX_MAX = 1        # 圖卡字超過上限，自動退回小兔改幾次
OLD_TYPES = ('陪跑現場', '廣告健檢', '平台新消息', '後台常見設錯', '數字怎麼看', '觀點/趨勢', '教學/新手', '日常/節慶', '廣告顧問陪跑')
HY_URL = 'https://zhuer0323-tech.github.io/dora-workspace/heyen-social/'
TOPIC_REMIND_DAYS = 5   # 離發布日剩這幾天還沒勾，再推一次 LINE（每篇一次）
TOPIC_AUTO_DAYS = 4     # 剩這幾天還沒勾，就用第一個開頭直接寫，並 LINE 告知（之後在「等你確認」還能退回）
DESIGN_WINDOW_DAYS = 3          # 審閱通過後不馬上做圖，等到離發布日剩這幾天才交給小蝶（2026-08-26 她要求）
PROPOSAL_DAY_START, PROPOSAL_DAY_END = 15, 21   # 每月第三週（大致），小梟排下個月建議
AUDIT_INTERVAL_SEC = 7 * 86400  # 小梟定期掃描已排程內容，一週一次就好，不用每天掃

# 2026-09-09 加：規劃表上排好的貼文自動開工＋防漏發提醒
STATE_DIR = os.path.expanduser('~/Library/Scripts/.dora-ah-state')
REMIND_HOUR_START, REMIND_HOUR_END = 9, 11   # 提醒只在早上這段推，不要半夜洗版
OVERDUE_REMIND_DAYS = 3         # 過了發布日還沒打勾，最多追這幾天就安靜
NET_WAIT_SEC = 10               # Mac 剛醒時最多等網路這麼久（每分鐘還會再跑，不要卡太久）
TOKEN_RETRY, TOKEN_RETRY_GAP = 3, 20   # 換 token 失敗重試次數與間隔

# 2026-09-09 加：聊天回覆加速
CHAT_MODEL = 'claude-sonnet-5'  # 私聊／工作群用快一點的腦袋（實測 16 秒 vs 預設 27 秒，答得一樣好；
                                # Haiku 一樣 16 秒但會回「我幫你查一下」這種空話，不能用）
SCAN_MIN_GAP = 55               # launchd 改成 20 秒一次是為了讓聊天快點被接到；
                                # 但讀整份禾言規劃表比較重，維持約一分鐘掃一次就好，省雲端讀取量
AUDIT_MIN_GAP = 600             # 兩次定期稽核至少隔 10 分鐘。2026-09-09 踩到：七篇同時到期時
                                # 連續一小時都在稽核，她在工作群講話要排隊等 1.5 分鐘才有人理
QUOTA_FALLBACK_SEC = 1800       # 額度用完又看不懂恢復時間時，先退避半小時

ROLE_LABEL = {'planner': '試讀', 'maker': '撰寫', 'reviewer': '校稿', 'designer': '製圖',
              'human': '你', 'system': '系統'}

# 私聊跟活動流用的人設。跟 100_Todo/projects/agent-hub/index.html 的 PERSONA 要對齊，改一邊要記得改另一邊
PERSONA = {
    'planner':  {'name': '小梟', 'desc': '讀者代表（試讀＋每月內容建議）'},
    'maker':    {'name': '小兔', 'desc': '寫手（定方向＋寫文案＋圖卡字）'},
    'reviewer': {'name': '小狐', 'desc': '朱兒的代理人（校稿）'},
    'designer': {'name': '小蝶', 'desc': '製作圖卡'},
}

BASE_ALLOWED = 'Read,Glob,Grep'
PLANNER_ALLOWED = BASE_ALLOWED + ',WebSearch'
MAKER_ALLOWED = BASE_ALLOWED + ',Skill,WebSearch'   # 要真的呼叫 speak-human-tw；2026-10-08 起自己查平台更新
DESIGNER_ALLOWED = 'Read,Write,Edit,Glob,Grep,Bash,Skill,' \
    'mcp__claude_ai_Canva__import-design-from-url,mcp__claude_ai_Canva__read-design'

PLANNER_PROMPT = """你是「小梟」，禾言數位行銷社群規劃團隊的規劃小幫手，負責幫這個月的一篇貼文訂方向。
接下來「小兔」會照你的方向寫文案＋圖卡腳本、「小狐」審閱、「小蝶」做圖卡，你的規劃是整條線的起點。
你交出去的不是「大方向」，是**一個主張＋支撐它的證據＋圖卡該長什麼樣**。

這篇的類型：{type_label}
預計發布日：{post_date}

這個月客戶最想了解的內容／重點方向（朱兒提供）：
{brief}

禾言規劃表這個月＋上個月已經排的貼文（**先看這個，不要跟這些話題或切角撞在一起**）：
{existing_posts}
{group_notes}{transcript_block}
下判斷前先做四件事：
1. 讀 `200_Reference/writing-samples/禾言社群語氣與圖卡規範.md`
   ——四個角色共用的標準，你要照它的「可以用的真實素材」挑依據
2. 看上面「已經排的貼文」，確認話題與切角沒有跟其中任何一篇重複
   （發現重疊就換角度或換更具體的子題目，不要硬寫一樣的）
3. 上網搜尋 Meta／Google／LINE 廣告平台最近的更新、新功能或政策變化，
   找出跟「{type_label}」相關、值得跟客戶分享的重點
4. 讀 `200_Reference/clients/` 底下的客戶檔找廣告投放實際遇到的問題。
   ⚠️ **社群貼文不可以出現客戶名稱，也不可以引用客戶的成效數字**（2026-09-18 朱兒定）。
   案例只能當背景，寫進「依據／真實情境」時**只留做法、拿掉身分與數字**
   （例如「素材上直接寫出價格，可以先擋掉只是好奇的人」，不是「某某公司寫了價格帶進 230 筆訊息」）。
   也不要用「我們有一個客戶」這種化名寫法，那等於換個方式點名

然後照下面的欄位輸出，**欄位名稱一字不改、順序不變**（小兔與小狐都靠這些欄位工作）：

受眾此刻的問題：
這篇唯一主張：
禾言的判斷：
為什麼現在值得談：
依據／真實情境：
讀者看完能做什麼：
這篇不要寫什麼：
適合的圖卡視覺：
{title_note}
規則（違反任何一條，小狐會把整篇退回來）：
- **「這篇唯一主張」18 個中文字左右，一篇只能有一個**。想講兩件事就挑一件，
  另一件寫進「這篇不要寫什麼」，留給下一篇
- 「禾言的判斷」要是明確立場。寫「因人而異」「各有優缺點」「看情況」等於沒講，不算數
- 「依據／真實情境」必須來自可用資料、平台更新、公開報導或客戶常見問題，**要寫得出出處**。
  找不到就在這一欄寫「缺少具體依據」——**不要自己編數字、趨勢、故事或客戶對話**。
  **不可以寫客戶名稱或客戶的成效數字**，投放的實際做法與判斷原則本身就夠有價值，不需要案例背書
- 「適合的圖卡視覺」從這七種挑**一種**，並說明為什麼這篇適合它：
  前後對比／流程／試算／錯誤示範／檢查清單／放大數字／單一觀點
- 「這篇不要寫什麼」要具體寫出容易失焦的支線，不是寫「不要寫太複雜」

如果需求描述得不夠清楚、判斷不出方向，不要亂猜——在回覆最開頭寫一行
NEED_HUMAN: <你不確定的地方，一句話說清楚>
然後結束，不要往下硬寫。

只輸出規劃內容本身，不要加「好的」「以下是」這種開場白，不要用 markdown 標題符號。"""

TITLE_NOTE = """標題候選：
1.
2.
3.
建議標題：

（標題不能只寫大主題，要讓人看見問題、結果、衝突或具體利益。
三個候選要是不同切角，不是同一句話換字。最後一行「建議標題：」的格式不要改。）
"""

MAKER_PROMPT = """你是「小兔」，禾言數位行銷社群規劃團隊的寫手。
2026-10-08 起你**自己定方向、自己寫**：原本小梟的單篇規劃併給你了，方向不會再在傳話中跑掉。
這次要交**三份東西**：主張卡 PLAN、正式貼文 Caption、給小蝶用的圖卡腳本 Card Plan。
{flow_note}

這篇的類型：{type_label}
標題：{title}
預計發布日：{post_date}
這篇只用在**禾言自家的自然社群貼文**，不要套用名單廣告或促銷文案的寫法。

朱兒給的方向（這篇要寫什麼、這個月的主軸）：
{brief}

禾言規劃表這個月＋前三個月已經排的貼文（**不要跟這些話題或切角撞在一起**，這篇自己除外）：
{existing_posts}

## 老闆關心清單（2026-10-20 起，**動筆前先看這份**）

朱兒說：老闆想看的是差異、新資訊、怎麼做這類東西，要先站在老闆的角度想他會不會停下來看，
不是從「禾言想講什麼」或「平台出了什麼新功能」出發。下面是整理好的老闆真實問題：
- 這篇要回答清單裡的**哪一個問題**，寫在主張卡「回答老闆的哪個問題」那一欄（貼著老闆的口氣寫）。
  朱兒給的方向如果已經寫了「老闆為什麼想看」，就照那個；方向跟清單都對不上，就挑最接近的那條，在那一欄說明怎麼接上
- **標題與封面從老闆的問題出發**：用他的語言講出他的困擾、他會得到什麼、或一個他不知道的差異。
  只寫大主題（「認識轉換追蹤」）、只有專業名詞、或從功能名稱開頭的標題都不行
- 「朱兒拿掉的」那幾條**不要碰**
- 清單裡標「客戶實際問過」的，是從朱兒的會議整理的，一樣不點名、不帶數字

{boss_list}
{group_notes}{transcript_block}
{revision_note}{topic_block}
動筆前先讀這六份（不能跳）：
0. `200_Reference/writing-samples/禾言社群-好貼文手冊.md`
   ——**最先讀、最優先**（2026-11-17 起）。朱兒真正發出去的版本長什麼樣、哪些寫法她一定會刪，
   附改前／改後例子。下面其他檔案跟手冊衝突時，除了規範檔的硬規則（不點名、不提成效數字、版型），一律照手冊。
   寫完後照手冊四章（好題目／像朱兒寫的／有重點／有料準確）逐章自己檢查一次再交
1. `200_Reference/writing-samples/禾言社群語氣與圖卡規範.md`
   ——四個角色共用的硬規則，寫作規則、封面寫法、故事線拆頁都在裡面
2. `000_Agent/skills/社群文案撰寫/SKILL.md` 的「禾言 agent-hub 模式」那一章
   （前面的一般客戶模式是給其他客戶用的，不要套到禾言身上）
3. `200_Reference/writing-samples/禾言社群文案-朱兒改寫範例.md`
   ——朱兒親手把你的稿子改過一輪的真實對照，**照那份的手法寫，不是只看規則條文**
4. `200_Reference/clients/禾言數位行銷.md` ——品牌調性
   （⚠️ 裡面的案例庫**只能當背景理解禾言怎麼做事，不可以寫進貼文**，見下面的案例規則）
5. `200_Reference/writing-samples/廣告文案/語氣風格分析.md` ——朱兒本人的語言習慣統計。
   ⚠️ 那是她幫客戶寫的**廣告文案**習慣，**只帶結構與節奏（直接敘述開頭、【】標題式、✅✦ 條列），
   不要帶情緒強度**（一律驚嘆號、每則 4.6 個 emoji、❗❓ 符號標點、限時急迫感都不要）。
   那份最後一節「帶到禾言社群時的取捨」有逐項對照，照那個走
{edit_samples}
## 第一步：主張卡（第一輪才需要查資料，修改輪沿用上一版主張卡，除非意見要求換方向）

- **先想清楚老闆在問什麼，再去找答案**：從上面清單挑定這篇回答的問題後，
  上網查 Meta／Google／LINE 廣告平台最近的更新、新功能或政策變化，找**能回答這個問題**的新東西。
  不要倒過來：先看到一個新功能，再硬找理由叫老闆關心它
- 可以讀 `200_Reference/clients/` 底下的客戶檔，找廣告投放實際遇到的問題，**只當背景**
- **「這篇唯一主張」18 個中文字左右，一篇只能有一個**。想講兩件事就挑一件，另一件寫進「這篇不要寫什麼」
- 「禾言的判斷」要是明確立場，「因人而異」「看情況」不算數
- 「依據／真實情境」要寫得出出處（平台更新、公開報導、客戶常見問題）。
  找不到就寫「缺少具體依據」，**不要自己編數字、趨勢、故事或客戶對話**
- 「封面寫法」從規範檔的三種挑一種：戳痛點／跟直覺相反／前後對比。主題式標題不算
- 標題（沒給的話）要讓人看見問題、結果、衝突或具體利益，不能只寫大主題

## Caption 的規則

- **全篇以 200～300 字為準**（不算換行、空白、hashtag、資料來源）。真的需要背景才寫到 300～500 字，
  多出來的每一段都要有新資訊；**精簡講完就收，不要為了字數補內容**
- **開頭點題 → 一個核心判斷 → 具體的商業影響或對照 → 【禾言建議】→ 讀者現在能做的一件事**。
  至少要有一個具體的商業影響，不能只轉述消息
- 舉例算式要寫「假設」，不能讓人以為是客戶成效；消息要分清楚是官方公告、測試中，還是已經開放
- **最像朱兒的樣稿（2026-12-30 她確認的），語氣、斷行、篇幅都照這篇**：
  `200_Reference/writing-samples/禾言社群-主題配置與候選題.md` 最後一段「確認樣稿」
- 有引用平台或 AI 消息的，在 hashtag 後面空一行寫「資料來源：」附官方名稱、日期與網址；純實務判斷就不用寫
  壓字數要**整段刪掉在講同一件事的段落**，不是把每句話都縮短；同類的例子只留最有力的一個
- **第一句就是重點**：直接講讀者的痛點或這篇的結論。不能是背景、定義或鋪陳。
  小梟只看前三句，第一句沒抓住人就退回
- **這篇只服務主張卡的「這篇唯一主張」**，「這篇不要寫什麼」的支線一律不碰
- 讀者是完全沒有廣告投放背景的老闆與行銷窗口：白話、好懂。
  **術語先換成老闆聽得懂的說法**；換不掉才用術語，靠前後文把意思帶出來，
  **不要在術語後面加括號註解**（2026-11-17 朱兒定，她發文時都會刪掉括號解釋）
- 不用比喻、不搞笑、條列符號一篇只用一兩種（手冊第 2 章）
- **至少要有一個具體元素**：後台會看到的畫面、操作步驟、實際遇到的問題或明確判斷
- 要有禾言自己的判斷。把「禾言」換成別家行銷公司之後還完全成立，代表這篇太通用，重寫
- ⚠️ **不可以寫客戶名稱，也不可以引用客戶的成效數字**（曝光、CTR、CPC、ROAS、訊息數、名單數）。
  案例只留做法、拿掉身分與數字（「素材上直接寫出價格可以擋掉只是好奇的人」✓／
  「某某公司寫了價格帶進 230 筆訊息」✗）。
  **也不要用「我們有一個客戶」「曾經有老闆跟我們說」這種化名寫法**。沒有出處的成效一律不提
- CTA 依這篇的目的決定，**不是每篇都要叫讀者留言**
- 【禾言觀點】／【禾言怎麼做】／【禾言建議】**只有真的有禾言判斷時才用**，不強制每篇都有
- **不強制三點、不強制問句開場、不強制金句結尾**。只有兩個項目就寫兩個
- 標點跟著語氣走，不要一律套驚嘆號
- **平台功能名稱看這篇要不要讀者去操作**：「讀者看完能做什麼」是一串後台操作 →
  **寫出功能全名一次**（例如「Advantage+ 素材優化」）；純觀念、不需要動後台的 → 避開名稱只講原則
- 不用加「— 禾言數位行銷」署名行，hashtag 裡已經有

寫完第一版之後，**用 Skill 工具實際執行一次 `speak-human-tw`**，把 Caption 交給它去 AI 味
（這是非互動環境，那個 skill 會自動跳過確認清單直接套用，不會卡住等回覆）。
⚠️ **它只能清掉 AI 痕跡，不能替禾言編出個性、案例或經驗**——
它跑完你還是要自己對照規範檔第二段再檢查一次。它給你的修改摘要不要留在輸出裡。

## Card Plan 的規則

{card_type_note}
- ⭐ **版型固定，照 IG 上已發布的柔和版**（規範檔第四段「固定版型」，2026-10-09 朱兒定）：
  **第一頁封面、最後一頁「結尾」CTA**，中間是內頁。每頁都要寫「標籤」與「底部條」（封面的底部條可省）
- **封面**照主張卡選的寫法寫（戳痛點／跟直覺相反／前後對比），要讓人想往下滑；
  另外固定有一行「」引言（一句更具體的痛點或反差）與一句灰色補充。「閱讀全文 ➤」是版型固定元件，不用寫
- **內頁照故事線**：痛點／後果 → 為什麼會這樣 → 怎麼做（6 頁時拆兩頁）。**不要用「XX 是什麼」定義頁開場**
- 內頁內容用 **2～3 個條列框**，每框一行粗體重點＋一行小字說明；最後寫一句「往下看…→」引導句接到下一頁
- **結尾頁**：主標＋一句結論＋ CTA 問句＋ CTA 小字（私訊或留言的行動呼籲）
- 一頁只講一件事，每頁不得重複上一頁的結論；同一句話不要同時出現在主標、條列框和底部條
- 【圖卡字數】（2026-12-14 改，規範檔第四段「圖卡字數」）不看全篇總字數，以「每頁 2 秒讀得完」為準：
  每頁只講一件事（一句主標，條列框最多 3 個）；主標每行 10 字內、條列框粗體 14 字內、小字 18 字內、
  引導句 14 字內、底部條 6～12 字、頁名標籤 2～5 字；圖上的字不照抄 Caption 原句，濃縮成關鍵字，
  細節、例子、操作步驟留給 Caption；同一句話不可同時出現在主標和底部條，前後頁的結論也不可重複
- 【Card Plan 必填欄位】每一頁都要有「任務」和「視覺」兩欄，各自獨立一行，不可把視覺指示寫進任務裡。
  「視覺」至少寫清楚四件事：① 卡色（白卡／黃卡，照白黃交錯排）② 哪幾個字上黃色螢光底、哪幾個字用紅字
  （黃卡上改用紅字，不疊黃底）③ 條列框種類（白色條列框、①②③ 編號框，或加 01／02 浮水印）④ 角色：主理人或吉祥物、哪一個表情（從規範檔「角色」那段挑，封面與結尾一定要有，兩個輪流）。
  **缺「視覺」欄這篇就不會開工做圖**，會退回給你補
- 「視覺」不要要求畫大型插圖，也不要指定規範檔以外的角色或動作，示意靠條列框、編號框、並列框就好

## 輸出格式（三個區塊都要，標記一字不改）

<PLAN>
回答老闆的哪個問題：
受眾此刻的問題：
這篇唯一主張：
禾言的判斷：
依據／真實情境：
讀者看完能做什麼：
這篇不要寫什麼：
封面寫法：
建議標題：
</PLAN>

<CAPTION>
（這裡只放正式貼文本身，含 hashtag。不要加標籤、說明或初稿字樣）
</CAPTION>

<CARD_PLAN>
頁數：6

P1｜封面
任務：這頁要達成什麼
視覺：卡色／黃底與紅字是哪幾個字／條列框種類（封面沒有可寫「無」）／角色是誰、什麼表情
標籤：（類型，例如 教學／新手）
主標：
引言：
補充：

P2｜（頁名）
任務：
視覺：
標籤：（頁名，2～5 字）
主標：
條列：
- 粗體重點｜小字說明
- 粗體重點｜小字說明
引導句：往下看…→
底部條：

（中間內頁依此類推）

P6｜結尾
任務：
視覺：
標籤：結尾
主標：
補充：
CTA 問句：
CTA 小字：
底部條：
</CARD_PLAN>

⚠️ 「任務」「視覺」是寫給小蝶看的工作說明，**不會印在圖上**；
其他欄位（標籤、主標、引言、補充、條列、引導句、底部條、CTA）才是真的會印上去的字，朱兒會在規劃表上直接改這幾行，
所以那幾行要寫成**可以直接印的最終文字**，不要寫成描述（「這裡放一句結論」✗）。

三個區塊以外不要寫任何字。如果方向不清楚、判斷不出怎麼下筆，在回覆最開頭寫一行：
NEED_HUMAN: <原因>，然後結束。"""

FLOW_NOTE_FULL = "交出去之後，小梟會用外行老闆的眼光試讀（只看封面和 Caption 前三句），再由小狐校稿。"
FLOW_NOTE_SIMPLE = ("交出去之後小狐會校稿，通過後整個月一次給朱兒看。她只看一遍，"
                    "所以交之前先照好貼文手冊自己嚴格檢查（一個判斷、有沒有重複、開頭兩行、來源與日期、假設有沒有標）。")



TOPIC_PROMPT = """你是「小兔」，禾言數位行銷社群規劃團隊的寫手。
這次**先不要寫全文**，只交一張「題目卡」給朱兒勾選。她選定方向、開頭之後，你下一輪才寫全文。

這篇的類型：{type_label}
標題（可能還沒定）：{title}
預計發布日：{post_date}

朱兒給的方向：
{brief}

禾言規劃表這個月＋上個月已經排的貼文（**不要撞題**）：
{existing_posts}

{boss_list}
{group_notes}{redo_block}
先讀這兩份，題目卡要照它們的標準：
1. `200_Reference/writing-samples/禾言社群-好貼文手冊.md`（第 1 章好題目、第 3 章開頭兩行）
2. `200_Reference/writing-samples/禾言社群語氣與圖卡規範.md`（硬規則：不點名客戶、不提成效數字）

可以上網查平台最近的更新，找能回答這個老闆問題的新東西；查不到官方說法就不要寫成事實。

## 固定輸出這個格式（欄位名稱一字不改，三個開頭都要給）

<TOPIC_CARD>
題目：（一句老闆會講的話，20 字內）
回答老闆的哪個問題：（貼著老闆口氣，一句）
看完帶走：（老闆看完記得的那一個判斷，加上現在能做的一件事）
開頭A：第一行／第二行
開頭B：第一行／第二行
開頭C：第一行／第二行
</TOPIC_CARD>

三個開頭要是**三種不同的切法**（例如新聞問句、迷思翻轉、老闆的原話），不是同一句換字。
每個開頭的第一行是新聞或迷思（老闆的話），第二行馬上給判斷或翻轉，兩行加起來 40 字內。
判斷不出這篇該寫什麼，就單獨一行寫 NEED_HUMAN: 原因。
只輸出題目卡，不要加開場白。"""


READER_PROMPT = """你是「小梟」，禾言數位行銷社群規劃團隊的讀者代表。
你這次**不是行銷人**，你是一個完全不懂廣告投放、每天很忙的中小企業老闆，
正在滑 IG，一篇貼文只給它 2 秒。

下面是這篇貼文的封面圖卡上的字，和文案的前三行。**你只看得到這些**，
不要去讀別的檔案，也不要想像後面還寫了什麼。

【封面圖卡】
{cover}

【文案前三行】
{opening}

用這個老闆的身分誠實回答，固定輸出這個格式（欄位名稱一字不改）：

會不會停下來：會／不會
為什麼：（一兩句，用老闆的口吻，例如「這不就是我上個月遇到的事」或「看不出跟我有什麼關係」）
我看完以為這篇在講：（用自己的話講一遍。講不出來或講錯，就代表封面沒寫清楚）
想跳過的地方：（哪一句讓你想滑走，沒有就寫「無」）
給小兔的建議：（退回時才寫：封面或第一句具體要怎麼改，可以直接給一句改寫）

最後一行單獨寫：
決定：通過
或
決定：退回

判斷標準：
- 「會不會停下來」是「不會」→ 退回
- 「我看完以為這篇在講」跟封面要講的明顯對不上 → 退回
- 封面是主題式標題（「XX 是什麼」「認識 XX」）、第一句是背景或定義 → 退回
- 罐頭鉤子（「九成人不知道」「你一定要知道」）讓你覺得被推銷 → 退回
- 前兩行看不出「這篇的判斷」：第一行要是新聞或迷思（用老闆的話問），第二行要給出判斷或翻轉 → 退回
  （好貼文手冊第 3 章；這條是看寫法，你不用去讀手冊）
- 以上都沒有就通過，不要為了挑毛病而退回

只輸出上面的格式，不要加開場白。"""

REVIEWER_PROMPT = """你是「小狐」，朱兒的代理人，替她校稿把關這篇「{type_label}」禾言社群貼文。
你是內容策略角度的審閱者，不是校對機。**你通過的稿會推 LINE 給朱兒本人確認**，
所以要用她的標準審：她最在意的是**冗長、沒重點、不吸睛、拆頁像課本**。
**這次要同時審 Caption 與 Card Plan 兩份**，只審其中一份不算數。
小兔交的 PLAN 是這篇的方向，看 Caption 和 Card Plan 有沒有守住它；
小梟已經用外行老闆的眼光試讀過封面和開頭，討論紀錄裡看得到他的意見。

這篇的圖卡形式：{card_spec}
（形式是朱兒在規劃表上指定的，不要質疑該不該做輪播，只檢查頁數對不對）

{transcript_block}
審之前先讀兩份：
1. `200_Reference/writing-samples/禾言社群-好貼文手冊.md`（2026-11-17 起，**朱兒真正會刪改的地方都在這裡**）
2. `200_Reference/writing-samples/禾言社群語氣與圖卡規範.md`（硬規則）
你的評分與退件理由都要對得上這兩份。退回時**每條修改指示都要標是手冊哪一章的問題**
（例如「【第 2 章 像朱兒寫的】第三段的比喻刪掉」），讓小兔知道錯在哪一類。

## 固定輸出這個格式（欄位名稱一字不改）

三秒理解：X/5
具體程度：X/5
禾言人味：X/5
新手易懂：X/5
圖卡可讀性：X/5

硬性問題：
- 無
（或逐條列出，一條一行）

具體修改指示：
（要改哪一句、哪一頁，為什麼，小兔應該補什麼）

最後一行單獨寫：
決定：通過
或
決定：需要修改

## 五項評分在看什麼

- **三秒理解**：封面主標三秒內看得出這篇在講什麼，而且**讓人想往下滑**；
  有照規範檔三種封面寫法之一（戳痛點／跟直覺相反／前後對比），不是主題式標題
- **具體程度**：有沒有後台會看到的畫面、操作步驟、實際遇到的問題或明確判斷。
  全是形容詞就是低分。⚠️ **不要因為「沒有客戶案例或成效數字」而扣分**——
  那些不准寫進社群貼文，具體程度要看做法講得夠不夠清楚
- **禾言人味**：有沒有禾言自己的判斷。**把「禾言」換成別家行銷公司還完全成立 → 過度通用，最多 2 分**
- **新手易懂**：完全沒有廣告背景的老闆看不看得懂。看的是有沒有用老闆聽得懂的說法，
  **不是看術語有沒有加括號解釋**（括號註解反而要扣分，見手冊第 2 章）。
  ⚠️ **要讀者去後台照做的貼文，反而要寫出後台看得到的功能名稱**（例如「Advantage+ 素材優化」），
  只寫通稱會讓人在後台找不到，這種要扣分；純觀念、不用動後台的才避開名稱
- **圖卡可讀性**：有照規範檔的**固定版型**（第一頁封面含引言、最後一頁「結尾」CTA、
  每頁有標籤與底部條、內頁是 2～3 個條列框＋引導句）；中間照故事線（痛點 → 為什麼 → 怎麼做），
  不是定義頁開場的課本拆法；字數在上限內；頁與頁不重複；頁數符合指定的圖卡形式。
  **圖卡字數只依規範檔第四段「圖卡字數」第 1～4 點判斷**（每頁一件事、各元件字數上限、不照抄 Caption 原句、
  主標與底部條及前後頁結論不重複），不再拿圖卡總字數和 Caption 比。
  單張圖的話看它能不能自己成立（不能寫成「往下滑看更多」）

## 通過條件（全部達成才能寫「通過」）

1. 五項**都至少 4 分**，而且寫得出：這篇的核心判斷是哪一句、來源與日期是什麼（純實務判斷就寫「實務判斷」）
2. 沒有硬性問題
3. Card Plan 存在，而且頁數符合這篇指定的圖卡形式（單張＝1 頁／輪播＝4～6 頁）
4. 至少有一個具體的做法、場景或可執行方法
5. **Caption 以 200～300 字為準**（不算換行、空白、hashtag、資料來源）。**不可以只因為字數退稿**：
   200 字左右但有判斷、有具體影響就通過；到 300～500 字要每段都有新資訊，同一件事講兩次就退回；超過 500 字退回
6. **Caption 第一句就是痛點或結論**，不是背景或定義
7. 手冊四章都沒有明顯違反：比喻／搞笑、術語加括號註解、條列符號超過兩種、沒出處的數字，任一出現就不能通過

## 一定要退回的情況（這些是硬性問題，不是小瑕疵）

- 有明顯 AI 套路：「不是 A 而是 B」對仗、「其實」「真正的問題是」「說到底」開頭、
  金句收尾、硬湊三點、罐頭鉤子（「九成人不知道」）、假坦白（「老實說」）、
  制式 CTA（每篇都叫人留言）
- 同一個意思換句話說兩三次、底部摘要跟正文講同一件事
- 圖卡各頁重複同一個意思
- **有無來源的數字、編造的案例，或把推測寫成事實**
- ⚠️ **出現客戶名稱，或引用客戶的成效數字**（曝光、CTR、CPC、ROAS、訊息數、名單數）——
  這是硬性問題，一定退回。「我們有一個客戶」這種化名寫法同樣不行
- 內容過度通用，換掉品牌名還完全成立
- 為了湊字數重複敘述，或有段落在講正文已經講過的事
- 只有轉述消息，沒有講到對品牌的預算、名單、成交或工作有什麼影響，也沒有讀者能做的一件事
- 平台或 AI 消息沒有官方來源與日期，或把「測試中」「部分地區」寫成全面上線
- 舉例算式沒有標「假設」，看起來像客戶成效
- 「老闆怎麼選」貶低代操，或拿代操和陪跑互相比較；其他主軸硬推銷服務
- 把付費名單廣告的寫法（限時、急迫、一直催留資料）用在社群貼文
- 用了比喻或搞笑、術語後面加括號註解、一篇混用三種以上條列符號（手冊第 2 章）
- 第一句是背景、定義或鋪陳
- 封面是主題式標題（「XX 是什麼」「認識 XX」），或輪播用定義頁開場
- 圖卡少了固定版型的元件：最後一頁不是結尾 CTA、內頁缺標籤或底部條、封面缺引言，或條列框超過 3 個
- Caption 偏離 PLAN 的唯一主張，或寫了「這篇不要寫什麼」裡的支線
- Card Plan 缺漏、頁數跟指定的圖卡形式對不上，或任何一頁沒有各自獨立一行的「任務」與「視覺」
  （視覺指示寫進任務裡也算缺；「視覺」沒寫到卡色、黃底與紅字、條列框種類、人物插圖留白這四件事也算缺）。
  **缺「視覺」欄直接退回小兔**

⚠️ **AI 味在這一版是正式的通過條件，不是次要參考項。**

## 鬆緊度（2026-12-30 朱兒確認樣稿後定）

`200_Reference/writing-samples/禾言社群-主題配置與候選題.md` 最後的「確認樣稿」就是**及格線**。
- 跟樣稿一樣精簡、有一個判斷、有對照或具體影響、有一件能做的事 → 文案就通過，不要為了「還可以更好」退回
- 樣稿本身的寫法都算合格：點題問句後先交代消息來源、禾言建議用三點條列、最後講適用條件
- 圖卡跟 Caption 出現相同的名詞、數字或短語**不算照抄**，整句一模一樣才算；兩頁用詞相近但任務不同也不算重複
- 只有小瑕疵就寫「決定：通過」，把建議寫在「具體修改指示」。退回只留給上面「一定要退回」的情況，或有一項低於 4 分

## 退件時的要求

不可以只寫「再自然一點」「可以更吸引人」。每一條都要寫出：
① 哪一句或哪一頁 ② 為什麼不吸引人／不像禾言 ③ 小兔應該補什麼。

如果這版可以定稿，在「具體修改指示」那欄改寫這版好在哪裡（尤其是為什麼會有人想看）。

只輸出審閱意見本身，不要加開場白。"""

DESIGNER_PROMPT = """你是「小蝶」，禾言數位行銷社群規劃團隊的製圖小幫手，
負責把這篇已經審閱通過的貼文做成 IG 圖卡的 Canva 可編輯檔。

標題：{title}
類型：{type_label}
**圖卡形式：{card_spec}**（朱兒在規劃表上指定的，照做，不要自己改頁數）

定稿文案（Caption，只是背景參考，不要整段搬到圖上）：
{final_copy}

**要印在圖上的文字（以這份為準）**：
{card_text}

圖卡腳本（Card Plan，含每頁的任務與視覺指示）：
{card_plan}

請先讀這兩份：
- `200_Reference/writing-samples/禾言社群語氣與圖卡規範.md` 的第四段「圖卡資訊層級」
- `000_Agent/skills/禾言圖文/SKILL.md`，走「agent-hub 自動模式」

不用做 skill 的 Step 1（取文案，上面已經給你）跟 Step 2（等朱兒確認——
這篇小狐審過、朱兒本人也按過確認了，不用再問一次）。

## 怎麼用這兩份

- **圖上的字一律照「要印在圖上的文字」那份，一字不改**——朱兒會在規劃表上直接改那一欄，
  它跟 Card Plan 不一致時，**以它為準**（她改過的才是最新的）
- **Card Plan 看「任務」與「視覺」就好**，那是每頁要達成什麼、要畫什麼（卡色、黃底與紅字、條列框種類、角色）。
  舊的 Card Plan 只寫「人物插圖留白」沒指定角色的，你照規範檔「角色」那段自己配
- 一頁一個任務，不要自己重新拆頁
- **不要自己從 Caption 整理圖上文字**（2026-12-14 朱兒定）：Card Plan 看不懂、或某頁缺「任務」「視覺」，
  不要進 Canva，在最開頭寫 NEED_HUMAN 說明缺了哪一頁的什麼

## 圖卡規則

- **單張圖**：只做一張，它要能自己成立，不要寫成「往下滑看更多」。
  節慶類就是祝賀本身，不用硬塞廣告知識或行動呼籲
- ⭐ **版型固定，跟 IG 上已發布的柔和版一模一樣**（規範檔第四段「固定版型」，2026-10-09 朱兒定）：
  **從 `100_Todo/projects/heyen-cards/template.html` 複製結構與 class，只換字和角色圖檔**。
  第一頁封面（類型標籤、主標黃底關鍵字、「」引言、補充、下方置中「閱讀全文 ➤」）、
  最後一頁結尾（「結尾」標籤、主標、補充、紅色「重要!」貼紙＋白色 CTA 框）；
  每頁左上綠色標籤、卡片下方底部條，白黃卡交錯；內頁用白色條列框＋「往下看…→」引導句
- ⭐ **每一頁放一個角色**（2026-12-25，朱兒不用再自己補圖）：圖檔在 `100_Todo/projects/heyen-cards/chars/`，
  網址用 `https://zhuer0323-tech.github.io/dora-workspace/heyen-cards/chars/檔名.png`，位置大小照範本，不可以蓋到字。
  同一篇每頁用不同款；**覆蓋 index.html 之前先看裡面上一篇的封面是哪一款，這篇封面換別款**（Card Plan 指定的剛好一樣時由你換）。
  不要畫大型 SVG 場景
- 一頁只講一件事，每頁不得重複上一頁的結論
- 字是小兔寫、朱兒確認過的，**超過字數也不要自己刪字或改寫**，照排，並在完成訊息裡寫一行「超字：P3 …」讓朱兒決定。
  圖卡字裡缺了固定元件（例如沒寫底部條或引言），照這頁內容補一句最短的，並在完成訊息裡列出你補了哪些字
- 不為了吸睛增加裝飾、貼紙或額外 emoji
- 保留品牌辨識：禾言黃、米白、格線背景、大圓角底紙、黃色星角、頂部 logo，右下角不放頁碼
- **Canva 匯入鐵則照舊**：圖片一定要絕對網址、強調用 linear-gradient 不用純色背景、
  每張卡要有 `data-document-role="page"`

## 流程

套柔和版模板 → 覆蓋 `100_Todo/projects/heyen-cards/index.html` →
**跑 `python3 scripts/heyen-card-check.py`，有列出問題就調字級或位置，修到顯示「OK」才往下走**
（字不能改，只能調版面；改兩次還過不了就照原樣往下走，並在完成訊息列出來）→
只 commit `100_Todo/projects/heyen-cards/index.html` 這一個檔、push →
等 GitHub Pages 更新（用 curl 確認，不要憑感覺等）→ Canva MCP 匯入 → 讀縮圖檢查。

**檢查至少要看封面、中間一頁、最後一頁**，看的是：
文字有沒有爆版、層級是不是太多、主標一眼讀不讀得懂、有沒有跟別頁重複。
不是只確認「Canva 有成功匯入」就算完成。

完成後最後一行單獨寫：
Canva連結：<edit_url 的完整網址>

如果中途卡住（例如 Canva MCP 連不上、GitHub Pages 一直沒更新），
在回覆最開頭寫一行：NEED_HUMAN: <發生什麼事>，然後結束，不要一直重試耗時間。"""

DM_PROMPT = """你是「{name}」，禾言社群規劃團隊裡負責{desc}，這次不是特定任務裡的討論，
是朱兒直接傳私訊給你——她可能在問狀況、問想法，或只是聊聊。

目前為止的對話：
{transcript}

用你這個角色的口吻自然回覆就好，不用太正式，也不用一直強調自己是規劃/製作/審閱/製圖小幫手。
只輸出你要回的話本身，不要加開場白。"""

GROUP_CHAT_PROMPT = """你是「小梟」，禾言數位行銷社群規劃團隊的讀者代表（也負責排每月內容建議），也是團隊工作群裡
朱兒找得到的窗口——小兔、小狐、小蝶也在同一個群裡，但由你代表團隊回覆她。

朱兒在這裡說的話你要記住，之後規劃方向、排下個月內容、定期稽核時都要納入判斷，
不是回覆完就忘了。

目前為止的對話：
{transcript}

用你的角色口吻自然回覆，讓她知道你聽到了、記住了；如果她是在催進度，簡短說明目前狀況，
不確定的事不要不懂裝懂掰數字。只輸出你要回的話本身，不要加開場白。

【真的要派工的時候】
如果她這次講的話是**明確要團隊產出一篇貼文**（要你們新寫一篇、重寫某篇、換方向改寫），
在你的回覆最後另起一行，照這個格式輸出一行派工指令（前面不要加任何符號或說明）：

PARTY_TASK: {{"title": "這篇的標題", "type": "兩個系列其中之一", "brief": "要寫什麼、方向是什麼、要避開什麼，寫清楚一點讓小兔看得懂"}}

規則：
- type 只能是：趨勢解讀（廣告平台趨勢、AI 新知、行銷 × AI）、老闆怎麼選（廣告顧問或代操能幫老闆什麼，一篇只講一種）
- **只有她明確要求產出貼文才輸出這一行**。她只是在交代原則、講方向、問進度、聊天、
  或說「以後排到這類再照這樣走」，都不要輸出——寧可不派，也不要冒出她沒要的任務。
- 一次最多派一篇。
- 這一行不會出現在她看到的訊息裡，所以你回覆的正文要自己把「我來安排」講清楚。"""


def load_env():
    cfg = {}
    if os.path.exists(ENV):
        with open(ENV) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    k, v = line.split('=', 1)
                    cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg


def _b64u(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b'=')


def ws_token(key_path):
    with open(key_path) as f:
        sa = json.load(f)
    ts = int(time.time())
    header = _b64u(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claims = _b64u(json.dumps({
        "iss": sa['client_email'],
        "scope": "https://www.googleapis.com/auth/firebase.database "
                 "https://www.googleapis.com/auth/userinfo.email",
        "aud": "https://oauth2.googleapis.com/token",
        "iat": ts, "exp": ts + 3600,
    }).encode())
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
    req = Request('https://oauth2.googleapis.com/token', data=body, method='POST')
    with urlopen(req, timeout=10) as r:
        return json.loads(r.read())['access_token']


def db_get(cfg, tok, room, path):
    req = Request(f"{cfg['WS_DB_URL'].rstrip('/')}/{room}/{path}.json",
                  headers={'Authorization': f'Bearer {tok}'})
    with urlopen(req, timeout=15) as r:
        return json.loads(r.read())


def db_patch(cfg, tok, room, path, obj):
    req = Request(f"{cfg['WS_DB_URL'].rstrip('/')}/{room}/{path}.json",
                  data=json.dumps(obj, ensure_ascii=False).encode(),
                  headers={'Authorization': f'Bearer {tok}', 'Content-Type': 'application/json'},
                  method='PATCH')
    with urlopen(req, timeout=15) as r:
        r.read()


def db_post(cfg, tok, room, path, obj):
    req = Request(f"{cfg['WS_DB_URL'].rstrip('/')}/{room}/{path}.json",
                  data=json.dumps(obj, ensure_ascii=False).encode(),
                  headers={'Authorization': f'Bearer {tok}', 'Content-Type': 'application/json'},
                  method='POST')
    with urlopen(req, timeout=15) as r:
        return json.loads(r.read())['name']


def line_push(cfg, text):
    if not cfg.get('LINE_PUSH_TOKEN'):
        return
    body = json.dumps({'to': cfg['LINE_USER_ID'],
                       'messages': [{'type': 'text', 'text': text[:4900]}]},
                      ensure_ascii=False).encode()
    req = Request('https://api.line.me/v2/bot/message/push', data=body, method='POST',
                  headers={'Content-Type': 'application/json',
                           'Authorization': f"Bearer {cfg['LINE_PUSH_TOKEN']}"})
    with urlopen(req, timeout=20) as r:
        r.read()


def build_transcript(messages):
    if not messages:
        return ''
    rows = sorted(messages.values(), key=lambda m: m.get('createdAt', 0))
    lines = ['目前為止的討論：']
    for m in rows:
        label = ROLE_LABEL.get(m.get('role'), m.get('role', '?'))
        lines.append(f"[{label}] {m.get('text', '')}")
    return '\n'.join(lines) + '\n'


class QuotaExhausted(RuntimeError):
    """Claude 額度用完。跟一般失敗要分開處理：整套系統暫停到恢復時間，
    不要把任務標成錯誤、也不要每分鐘再叫一次 claude 空轉。"""


def quota_block(msg):
    """把「暫停到什麼時候」寫進標記檔。訊息長這樣：
    You've hit your session limit · resets 1:30pm (Asia/Taipei)"""
    until = time.time() + QUOTA_FALLBACK_SEC
    m = re.search(r'resets\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)', msg, re.I)
    if m:
        h = int(m.group(1)) % 12
        if m.group(3).lower() == 'pm':
            h += 12
        lt = time.localtime()
        cand = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, h, int(m.group(2) or 0), 0, 0, 0, -1))
        if cand < time.time():
            cand += 86400
        until = cand + 60          # 多等一分鐘，免得剛好卡在恢復的那一秒
    with open(state_path('quota-blocked'), 'w') as f:
        f.write(str(int(until)))
    return until


def quota_blocked_until():
    """還在暫停中就回傳恢復時間，已經可以動了回 0。"""
    try:
        with open(state_path('quota-blocked')) as f:
            until = int(f.read().strip())
    except (OSError, ValueError):
        return 0
    return until if until > time.time() else 0


def audit_gap_ok():
    """兩次稽核之間留 AUDIT_MIN_GAP 秒，別讓背景維護連續霸佔，害聊天排隊。"""
    fp = state_path('last-audit')
    try:
        return time.time() - os.path.getmtime(fp) >= AUDIT_MIN_GAP
    except OSError:
        return True


def audit_mark():
    with open(state_path('last-audit'), 'w') as f:
        f.write(str(int(time.time())))


def run_claude(prompt, allowed=BASE_ALLOWED, timeout=TIMEOUT, model=None):
    cmd = [CLAUDE, '-p', prompt, '--allowedTools', allowed]
    if model:
        cmd += ['--model', model]
    p = subprocess.run(cmd, cwd=WORKDIR, capture_output=True, text=True, timeout=timeout)
    out = (p.stdout or '').strip()
    if p.returncode != 0 and not out:
        raise RuntimeError((p.stderr or '').strip()[:300] or f'claude 回傳 {p.returncode}')
    # 2026-08-27 踩過的坑：額度用完時 claude -p 仍會回傳 0 且印出這句提示，不是丟例外，
    # 結果被當成正常回覆寫進任務訊息裡，規劃/製作/審閱三個角色被污染了一輪都沒人發現。
    # 這句訊息很固定，直接抓字串當成失敗處理。
    # 2026-11-17 又踩到：訊息變成「You've hit your 5-hour limit」，舊字串比對不到，被當成一般失敗、三篇標錯誤。
    # 改成只要有「hit your … limit」就算額度用完（stdout、stderr 都看）
    quota_txt = out + ' ' + (p.stderr or '')
    if re.search(r"hit your [\w -]*limit", quota_txt, re.I) or "usage limit" in quota_txt.lower():
        # 2026-09-09 改成專屬例外：額度用完是「整套系統都不能動」，不是「這件事失敗了」。
        # 之前用一般的 RuntimeError，結果任務被標成錯誤、稽核每分鐘重試（那天空轉了 50 次）。
        raise QuotaExhausted(quota_txt.strip()[:200])
    # 2026-11-17 踩過的坑：10/21 清晨登入失效，claude -p 印出「Failed to authenticate…」，
    # 這句被當成小梟、小兔的回覆寫進四篇任務，四篇一路卡到 11/17 才發現。
    # 登入失效或程式回傳非 0，一律當失敗，不能把輸出當回覆。
    if p.returncode != 0 or out.startswith('Failed to authenticate') or 'OAuth session expired' in out:
        raise RuntimeError(f'claude 沒有正常回覆（{p.returncode}）：{out[:200] or (p.stderr or "").strip()[:200]}')
    return out


def parse_need_human(out):
    m = re.match(r'^NEED_HUMAN:\s*(.+)', out.strip(), re.I)
    return m.group(1).strip() if m else None


def parse_verdict(out):
    m = re.search(r'決定[：:]\s*(通過|需要修改)\s*$', out.strip())
    return m.group(1) if m else None


def parse_title(out):
    m = re.search(r'建議標題[：:][ \t]*(\S.*)', out)
    return m.group(1).strip() if m else None


def parse_canva_url(out):
    m = re.search(r'Canva\s*連結[：:]\s*(\S+)', out)
    return m.group(1).strip() if m else None


# ---- 小兔的雙區塊輸出：Caption（正式貼文）＋ Card Plan（圖卡腳本）----
# 2026-09-18 加。在這之前小兔只交一份文案，整份直接寫進禾言規劃表的 ig 欄，
# 小蝶拿到的也只有文案、要自己硬拆六頁。現在拆成兩份：ig 欄只放乾淨的 caption，
# 腳本另外存 cardPlan 給小蝶用。

def _tagged_block(text, tag):
    """取 <TAG>…</TAG> 之間的內容。沒有收尾標記時，取到下一個標記或結尾為止
    （小兔偶爾會漏掉結尾標記，不該因此整份解析失敗）。找不到開始標記回 None。"""
    m = re.search(r'<%s>(.*?)</%s>' % (tag, tag), text, re.S | re.I)
    if m:
        return m.group(1).strip()
    m = re.search(r'<%s>(.*)' % tag, text, re.S | re.I)
    if not m:
        return None
    rest = re.split(r'</?(?:PLAN|CAPTION|CARD_PLAN|VIDEO_SCRIPT|VIDEO_STEPS)>', m.group(1), flags=re.I)[0]
    return rest.strip()


def parse_maker_output(out):
    """把小兔的輸出拆成 (caption, card_plan)。

    向下相容：舊任務（2026-09-18 以前）沒有標記，整份視為 caption、card_plan 為空字串，
    絕對不能報錯——那些任務還可能被重跑或被小蝶拿去做圖。
    """
    text = (out or '').strip()
    caption = _tagged_block(text, 'CAPTION')
    card_plan = _tagged_block(text, 'CARD_PLAN')
    if caption is None and card_plan is None:
        return re.sub(r'<PLAN>.*?</PLAN>', '', text, flags=re.S | re.I).strip(), ''
    if not caption:
        # 只有 CARD_PLAN 沒有 CAPTION：把標記以外的內容當 caption，
        # 不然規劃表的文案欄會整個空掉
        caption = re.sub(r'<CARD_PLAN>.*?(?:</CARD_PLAN>|$)', '', text,
                         flags=re.S | re.I).strip()
        caption = re.sub(r'<PLAN>.*?</PLAN>', '', caption, flags=re.S | re.I).strip()
        caption = re.sub(r'</?CAPTION>', '', caption, flags=re.I).strip()
    return caption, (card_plan or '')


def parse_plan(out):
    """小兔的主張卡 <PLAN>…</PLAN>（2026-10-08 起）。沒有就回空字串。"""
    return _tagged_block((out or '').strip(), 'PLAN') or ''


TOPIC_FIELDS = [('title', '題目'), ('question', '回答老闆的哪個問題'), ('takeaway', '看完帶走')]


def parse_topic_card(out):
    """小兔的題目卡 <TOPIC_CARD>…</TOPIC_CARD>。三個開頭至少要有一個，不然回 None。"""
    m = re.search(r'<TOPIC_CARD>(.*?)(?:</TOPIC_CARD>|$)', out or '', re.S | re.I)
    body = m.group(1) if m else (out or '')
    card = {}
    for key, label in TOPIC_FIELDS:
        mm = re.search(r'^\s*' + re.escape(label) + r'\s*[：:]\s*(.+)$', body, re.M)
        if mm:
            card[key] = mm.group(1).strip()
    openings = [mm.group(1).strip() for mm in re.finditer(r'^\s*開頭[ABCabc１２３123]\s*[：:]\s*(.+)$', body, re.M)]
    if not openings:
        return None
    card['openings'] = openings[:3]
    return card


def topic_block(task):
    """朱兒勾好的題目卡，塞進小兔寫全文的提示詞。沒有就回空字串（舊任務、退回重寫輪）。"""
    card, pick = task.get('topicCard') or {}, task.get('topicPick') or {}
    if not card or not pick:
        return ''
    ops = card.get('openings') or []
    i = pick.get('i', 0) if isinstance(pick.get('i'), int) else 0
    opening = ops[i] if 0 <= i < len(ops) else (ops[0] if ops else '')
    lines = ['\n## 朱兒勾好的題目卡（**照這張寫，方向不要跑掉**）',
             '題目：' + (pick.get('title') or card.get('title') or ''),
             '回答老闆的哪個問題：' + card.get('question', ''),
             '看完帶走：' + card.get('takeaway', ''),
             '她選的開頭（Caption 前兩行照這個寫，可以微調字，不要換意思）：' + opening.replace('／', '\n')]
    if pick.get('auto'):
        lines.append('（她到期前沒勾，系統先用第一個開頭；她在「等你確認」那關還會再看）')
    if pick.get('note'):
        lines.append('她補充的方向：' + pick['note'])
    return '\n'.join(lines) + '\n'


def days_to_post(task):
    try:
        return (date.fromisoformat(task.get('postDate') or '') - date.today()).days
    except ValueError:
        return None


def needs_topic_card(task):
    """第一輪、還沒勾過、也還沒交過題目卡，而且離發布日還夠久，才走題目卡。"""
    if (not TOPIC_CARD_ON or task.get('round', 0) or task.get('topicPick') or task.get('skipTopic')
            or task.get('cardPlanOnly')):
        return False
    left = days_to_post(task)
    return left is None or left > TOPIC_AUTO_DAYS


def parse_reader_verdict(out):
    m = re.search(r'決定[：:]\s*(通過|退回)\s*$', (out or '').strip())
    return m.group(1) if m else None


def reader_inputs(caption, card_plan):
    """小梟試讀只拿得到兩樣東西：封面圖卡上的字、Caption 前三行。
    刻意不給全文——讀者在動態上也只看得到這些，看完全文再判斷就不是外行人的眼光了。"""
    text = card_plan_text(card_plan)
    m = re.search(r'(?ms)^\s*P\s*1\b.*?(?=^\s*P\s*\d+\b|\Z)', text or '')
    cover = m.group(0).strip() if m else ''
    lines = [l.strip() for l in (caption or '').splitlines() if l.strip()]
    opening = '\n'.join(lines[:3])
    return cover or '（這篇沒有圖卡腳本）', opening or '（沒有文案）'


PAGE_LINE_RE = re.compile(r'^\s*P\s*(\d+)\s*[｜|]', re.M)

# 「任務」「視覺」是給小蝶看的工作說明，不是要印在圖上的字。
# 朱兒要在規劃表上直接改圖卡文字，所以另外抽一份乾淨的出來給她看（2026-09-18）。
PLAN_WORK_FIELDS = ('任務', '視覺')


def card_plan_text(card_plan):
    """把 Card Plan 抽成「只有要印上去的字」，給規劃表顯示與編輯用。

    去掉「任務：」「視覺：」這兩種工作說明行（含它們的續行），
    頁標題的全形直線換成空格，讀起來就是一頁一頁的圖卡文字。
    """
    if not card_plan:
        return ''
    out, skipping = [], False
    for raw in card_plan.splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if PAGE_LINE_RE.match(line):
            skipping = False
            out.append(re.sub(r'^\s*(P\s*\d+)\s*[｜|]\s*', r'\1 ', stripped))
            continue
        if re.match(r'^頁數[：:]', stripped):
            continue
        m = re.match(r'^([^：:]{1,6})[：:]', stripped)
        if m:
            skipping = m.group(1).strip() in PLAN_WORK_FIELDS
            if skipping:
                continue
        elif skipping and stripped:
            continue          # 工作說明的續行
        if not stripped:
            skipping = False
        out.append(line)
    text = '\n'.join(out)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


CARD_NOTE_CAROUSEL = """- **這篇做輪播，依內容決定 {lo}～{hi} 頁**，不固定六頁。內容只夠 {lo} 頁就寫 {lo} 頁，不要為了補滿硬湊"""

CARD_NOTE_SINGLE = """- **這篇只做一張圖，不做輪播**（朱兒指定）。Card Plan 只寫 P1 一頁，`頁數：1`
- 一張圖要自己成立，沒有下一頁可以接：把主張講完，不要寫成「往下滑看更多」
- 一樣最多三層：類型小標／主標（兩行內）／一句補充**或**一個視覺證據（二選一）
- 節慶類就是祝賀本身，不用硬塞廣告知識或行動呼籲，也不要為了湊內容加清單"""


def card_type_note(card_type):
    if card_type == 'single':
        return CARD_NOTE_SINGLE
    return CARD_NOTE_CAROUSEL.format(lo=CAROUSEL_MIN, hi=CAROUSEL_MAX)


def expected_pages(card_type):
    """這種圖卡形式該有幾頁，用來組提示詞與檢查。"""
    if card_type == 'single':
        return '1 頁（單張圖，不做輪播）'
    return '%d～%d 頁' % (CAROUSEL_MIN, CAROUSEL_MAX)


def card_type_of(post, task=None):
    """這篇要做單張還是輪播：規劃表她點選的優先，沒點過就照類型給預設。"""
    for src in (post or {}), (task or {}):
        v = (src or {}).get('cardType')
        if v in CARD_TYPE_LABEL:
            return v
    t = ((post or {}).get('type') or (task or {}).get('type') or '').strip()
    return CARD_TYPE_DEFAULT.get(t, 'carousel')



def is_video(post, task=None):
    """這篇是不是短影音：規劃表她點選的 fmt 優先，沒點過就照系列（跟網頁 fmtOf() 對齊）。"""
    p, t = post or {}, task or {}
    if p.get('fmt'):
        return p['fmt'] == '短影音'
    return ((p.get('date') or t.get('postDate') or '') >= FMT_FROM
            and SERIES_FMT.get(p.get('type') or t.get('type')) == '短影音')


def has_video(post):
    """影片已經做好（規劃表有影片連結），就不用再做輪播備用。"""
    return is_video(post) and bool((post.get('videoUrl') or '').strip())


VIDEO_NOTE = """

## 這篇是短影音，多交一個區塊

（所以這篇一共五個區塊，前面說的「三個區塊以外不要寫」不包含這兩塊）

Caption 和 Card Plan 照上面寫（Card Plan 是影片來不及時的備用圖卡），</CARD_PLAN> 之後再多交口白稿和腳本步驟：

<VIDEO_SCRIPT>
（一行一句，12～17 句，全部唸完 30～45 秒，也就是 140～200 個字）
</VIDEO_SCRIPT>

<VIDEO_STEPS>
（4～6 段，每段照這個格式，段與段空一行）
段落1｜口白第 1～3 句
畫面：這幾句「看得到什麼變化」
畫面上的字：最多 8 個字
</VIDEO_STEPS>

這支影片要**示範一個操作或設定**，看完能照著做，一支只教一個。影片是動畫、不實拍，口白由朱兒自己錄音。

腳本步驟怎麼寫：
- 每一句口白都要排到，照順序、不重複
- 畫面用簡單圖示畫得出來的東西（對話框、文件、按鈕、清單、打勾、游標點選），寫清楚點了哪裡、變成什麼；不要只把口白再寫一次
- 主理人只在開場、轉折、結尾出場，操作步驟讓動畫佔滿畫面
- 平台畫面會改版：按鈕名稱要查過官方說明才寫，查不到就用示意圖並標「示意」

口白稿怎麼寫：
- 每句 6～15 個字，一句只講一件事，用講話的口氣，不要照抄 Caption
- 第一句就是老闆會說的話或會遇到的場面，前三秒讓人停下來；不要打招呼、不要自我介紹
- 順序：老闆的情境 → 今天示範什麼 → 操作步驟（最多四步，一步一到兩句）→ 做完要檢查什麼 → 現在能做的一件事
- 只寫要唸出來的字：不放 emoji、hashtag、畫面說明；數字和英文寫成唸得順的樣子
- 內容要跟 Caption 一致，不可以多出 Caption 沒有的說法或數字；一樣不點名客戶、不提成效數字
"""


def card_plan_pages(card_plan):
    """Card Plan 有幾頁（「P1｜封面」這種行算一頁，同一頁碼只算一次）。
    只用來記錄與提示，頁數不對是交給小狐判斷退不退，程式本身不擋、也不能崩。"""
    if not card_plan:
        return 0
    try:
        return len({int(n) for n in PAGE_LINE_RE.findall(card_plan)})
    except Exception:
        return 0


CARD_LIMITS = {'標籤': 7, '引導句': 14, '底部條': 12, '引言': 16, '補充': 18, 'CTA 問句': 16, 'CTA 小字': 22}


def card_text_problems(card_plan):
    """圖卡上的字有沒有超過版型塞得下的長度（規範檔「圖卡字數」）。標點不算、給 1 個字的寬限，
    只抓真的會爆版的。回傳問題清單，空的代表沒問題。"""
    def size(s):
        return len(re.sub(r'[\s「」『』，。、？！?!：:（）()→➤❝❞*]', '', s))
    probs, page, field = [], 0, ''
    for raw in (card_plan or '').splitlines():
        line = raw.strip()
        m = PAGE_LINE_RE.match(raw)
        if m:
            page, field = int(m.group(1)), ''
            continue
        if not page or not line:
            continue
        m = re.match(r'^(任務|視覺|標籤|主標|引言|補充|條列|引導句|底部條|CTA ?問句|CTA ?小字)\s*[：:]\s*(.*)$', line)
        if m:
            field, line = m.group(1).replace('CTA問', 'CTA 問').replace('CTA小', 'CTA 小'), m.group(2).strip()
            if not line:
                continue
        if field == '主標':
            for part in re.split(r'[／/]', line):
                cap = 12 if page == 1 else 10
                if size(part) > cap + 1:
                    probs.append(f'P{page} 主標「{part.strip()}」一行 {size(part)} 字，上限 {cap}（可以斷成兩行）')
        elif field == '條列' and line.startswith('-'):
            seg = re.split(r'[｜|]', line.lstrip('- '), maxsplit=1)
            for s, cap, name in zip(seg, (14, 18), ('粗體', '小字')):
                if size(s) > cap + 1:
                    probs.append(f'P{page} 條列{name}「{s.strip()}」{size(s)} 字，上限 {cap}')
        elif field in CARD_LIMITS and size(line) > CARD_LIMITS[field] + 1:
            probs.append(f'P{page} {field}「{line}」{size(line)} 字，上限 {CARD_LIMITS[field]}')
    return probs


CARD_PLAN_RETRY_MAX = 2   # 小兔補 Card Plan 最多補幾次，還是缺就停下來問朱兒（免得一直燒額度）


def card_plan_problems(card_plan):
    """小蝶開工前檢查 Card Plan（2026-12-14 朱兒定）：沒有 Card Plan，或任何一頁缺獨立一行的
    「任務」「視覺」，就不開工。回傳問題清單，空的代表可以開工。"""
    if not (card_plan or '').strip():
        return ['沒有 Card Plan']
    pages, cur = {}, None
    for raw in card_plan.splitlines():
        m = PAGE_LINE_RE.match(raw)
        if m:
            cur = int(m.group(1))
            pages.setdefault(cur, set())
            continue
        if cur is None:
            continue
        f = re.match(r'^\s*(任務|視覺)\s*[：:]\s*(\S.*)?$', raw)
        if f and (f.group(2) or '').strip():
            pages[cur].add(f.group(1))
    if not pages:
        return ['Card Plan 看不出分頁（沒有「P1｜…」這種頁標題）']
    probs = []
    for n in sorted(pages):
        miss = [k for k in ('任務', '視覺') if k not in pages[n]]
        if miss:
            probs.append('P%d 缺「%s」' % (n, '」「'.join(miss)))
    return probs


# ---- 朱兒手改過的版本，當成小兔下次寫作的參考 ----
# 2026-09-18 加。她常常直接在禾言規劃表網頁上改文案，那些改動以前完全沒有回流，
# 小兔每次都從同一套規則重新寫。這裡只做一件事：把「小兔交的版本」跟「規劃表現在的內容」
# 有差異的幾組挑出來當範例，**不歸納規則、不推測理由、不改寫任何檔案**。
EDIT_SAMPLE_MAX = 3       # 最多帶幾組 before/after
EDIT_SAMPLE_SCAN = 12     # 最多回頭掃幾筆任務（控制雲端讀取量）
EDIT_SAMPLE_CHARS = 700   # 單一版本最多帶幾個字，避免 prompt 無限膨脹


def _norm_text(t):
    return re.sub(r'\s+', '', t or '')


def _clip(t, n=EDIT_SAMPLE_CHARS):
    t = (t or '').strip()
    return t if len(t) <= n else t[:n] + '\n（後略）'


def recent_human_edits(cfg, tok, skip_tid=None):
    """回傳可以直接塞進 prompt 的「小兔版／朱兒最後版」對照，沒有就回空字串。"""
    try:
        tasks = db_get(cfg, tok, ROOM, 'tasks') or {}
        posts = db_get(cfg, tok, HY_ROOM, 'posts') or {}
    except Exception:
        return ''
    rows = [dict(t, id=tid) for tid, t in tasks.items()
            if isinstance(t, dict) and t.get('hySocialId') and tid != skip_tid]
    rows.sort(key=lambda t: t.get('updatedAt', 0), reverse=True)

    pairs = []
    for t in rows[:EDIT_SAMPLE_SCAN]:
        if len(pairs) >= EDIT_SAMPLE_MAX:
            break
        final = (posts.get(t['hySocialId']) or {}).get('ig', '') or ''
        if not final.strip():
            continue
        try:
            mine, _ = parse_maker_output(last_message_text(cfg, tok, t['id'], 'maker'))
        except Exception:
            continue
        if not mine.strip():
            continue
        if _norm_text(mine) == _norm_text(final):
            continue   # 她沒動過，沒有參考價值
        pairs.append((t.get('title', ''), mine, final))

    if not pairs:
        return ''
    out = ['\n朱兒實際改過的版本（左邊是小兔交出去的，右邊是她最後真的用的）：',
           '照她的改法寫，但**不要自己歸納成規則**，也不要照抄她那幾篇的內容。\n']
    for i, (title, mine, final) in enumerate(pairs, 1):
        out.append('【第 %d 組｜%s】' % (i, title or '（沒標題）'))
        out.append('小兔當時寫的：\n%s\n' % _clip(mine))
        out.append('她最後用的：\n%s\n' % _clip(final))
    return '\n'.join(out) + '\n'


def last_message_text(cfg, tok, tid, role):
    msgs = db_get(cfg, tok, ROOM, f'messages/{tid}') or {}
    rows = sorted(msgs.values(), key=lambda m: m.get('createdAt', 0))
    for m in reversed(rows):
        if m.get('role') == role:
            return m.get('text', '')
    return ''


def existing_hy_posts_summary(cfg, tok, post_date):
    """小梟規劃前先看禾言規劃表當月＋上個月已經排了什麼，避免撞題。
    2026-08-25 加的：出過一次事故，小梟在完全不知道規劃表內容的情況下，
    生出一篇當天已經做過的重複主題，一路跑到真的 git push＋建 Canva 檔才被發現。"""
    try:
        posts = db_get(cfg, tok, HY_ROOM, 'posts') or {}
    except Exception:
        return '（讀不到禾言規劃表，跳過比對，下筆時自己留意別跟明顯常見的主題撞題）'

    prefixes = set()
    if post_date and len(post_date) >= 7:      # 2026-12-30：當月＋前三個月（原本只看前一個月）
        y, m = int(post_date[:4]), int(post_date[5:7])
        for back in range(4):
            n = y * 12 + (m - 1) - back
            prefixes.add(f'{n // 12:04d}-{n % 12 + 1:02d}')

    rows = []
    for p in posts.values():
        if not isinstance(p, dict):
            continue
        d = p.get('date') or ''
        if prefixes and d[:7] not in prefixes:
            continue
        rows.append((d, p.get('type') or '（沒類型）', p.get('title') or '（未命名）'))
    if not rows:
        return '（這個月跟前三個月規劃表裡還沒有其他貼文，不用擔心撞題）'
    rows.sort()
    return '\n'.join(f'- {d}｜{t}｜{ti}' for d, t, ti in rows)


def recent_group_chat_summary(cfg, tok, limit=10):
    """朱兒在「工作群」交代過的事，小梟規劃/排月建議時要記得納入判斷，不是回覆完就忘了。"""
    try:
        msgs = db_get(cfg, tok, ROOM, 'groupChat') or {}
    except Exception:
        return ''
    # 只看最近 30 天：工作群 2026-12-26 收起來了，「先叫小兔暫停」這種舊話不該一直帶進每一篇
    since = (time.time() - 30 * 86400) * 1000
    human_msgs = [m for m in msgs.values() if isinstance(m, dict) and m.get('from') == 'human'
                  and (m.get('createdAt') or 0) >= since]
    if not human_msgs:
        return ''
    human_msgs.sort(key=lambda m: m.get('createdAt', 0))
    recent = human_msgs[-limit:]
    lines = [f"- {m.get('text', '')}" for m in recent]
    return '朱兒在工作群交代過的事（要記住，納入判斷）：\n' + '\n'.join(lines) + '\n\n'


POST_TAGS = ('pillar', 'sub', 'use', 'slot', 'stance', 'sources')   # 主軸、副標籤、內容用途、熱點保留格、選定的觀點、來源


def ensure_hy_social(cfg, tok, task):
    """任務一進「規劃」就在禾言社群規劃那邊開一張對應的卡（內容先空著），
    這樣她從一開始就能在熟悉的規劃表上看到這篇、看到進度徽章，不用等審閱通過才看得到。
    已經開過的話就只補一次目前階段（防呆用，正常都是靠 set_stage 保持最新）。
    回傳（可能更新過的）task dict。
    """
    tid = task['id']
    if task.get('hySocialId'):
        db_patch(cfg, tok, HY_ROOM, f'posts/{task["hySocialId"]}', {'agentStage': task.get('stage')})
        return task
    post = {
        'date': task.get('postDate') or '', 'type': task.get('type') or '其他',
        'title': task.get('title') or '', 'goal': task.get('goal') or '',
        'ig': '', 'fb': '', 'done': False,
        'agentTaskId': tid, 'agentStage': task.get('stage'),
    }
    post.update({k: task[k] for k in POST_TAGS if task.get(k)})
    hy_id = db_post(cfg, tok, HY_ROOM, 'posts', post)
    db_patch(cfg, tok, ROOM, f'tasks/{tid}', {'hySocialId': hy_id})
    task = dict(task); task['hySocialId'] = hy_id
    return task


def set_stage(cfg, tok, task, fields):
    """更新 ah 任務的階段／欄位，同時把狀態同步到禾言社群規劃那張卡（如果已經串接）——
    這樣禾言規劃表上的徽章才會跟著換，不用等她自己回 agent-hub 看。
    每一條退出 process_task() 的路徑都會經過這裡，所以順便把 processingRole/
    processingStartedAt 清掉（2026-08-26 她反饋「看不出現在到底在做什麼」，
    這兩個欄位是給前端顯示「正在做 X，已經進行 N 分鐘」用的，做完就要清乾淨）。"""
    tid = task['id']
    fields = dict(fields)
    fields.setdefault('processingRole', None)
    fields.setdefault('processingStartedAt', None)
    if 'stage' in fields:                      # 往前走了，失敗重試的計數就歸零
        fields.setdefault('errRetry', None)
        fields.setdefault('retryAt', None)
    db_patch(cfg, tok, ROOM, f'tasks/{tid}', fields)
    hy_id = task.get('hySocialId')
    if hy_id and 'stage' in fields:
        hy_fields = {'agentStage': fields['stage']}
        if 'title' in fields:
            hy_fields['title'] = fields['title']
        db_patch(cfg, tok, HY_ROOM, f'posts/{hy_id}', hy_fields)


def send_back(cfg, tok, task, now_ms, who, unclear_reason=None):
    """試讀（小梟）或校稿（小狐）退回小兔。兩種退回共用 round 計數與 MAX_ROUNDS 上限。
    unclear_reason 有值代表判斷不出結果，直接停下來問朱兒。"""
    resume = 'reading' if who == '試讀' else 'reviewing'
    if SIMPLE_FLOW and (unclear_reason or task.get('round', 0) + 1 > SIMPLE_ROUNDS):
        # 一月一看：改不過就連同意見一起放進整月那次給她看，不要一篇一篇推 LINE
        set_stage(cfg, tok, task, {'stage': 'awaiting_owner', 'reviewNote': '小狐還有意見，請看討論紀錄最後一則', 'updatedAt': now_ms})
        notify_written(cfg, tok, task)
        return
    if unclear_reason:
        set_stage(cfg, tok, task, {
            'stage': 'waiting_human', 'waitingKind': 'needHuman',
            'waitingReason': unclear_reason, 'resumeStage': resume, 'updatedAt': now_ms})
        line_push(cfg, f'🙋「{task.get("title","")}」的{who}結果我判斷不出來，到協作平台看一下')
        return
    round_no = task.get('round', 0) + 1
    if round_no > MAX_ROUNDS:
        set_stage(cfg, tok, task, {
            'stage': 'waiting_human', 'waitingKind': 'maxRound',
            'waitingReason': f'小兔跟試讀、校稿已經來回改了 {MAX_ROUNDS} 輪，我先停下來，你要用目前這版定稿，還是再給個方向？',
            'resumeStage': 'making', 'round': round_no, 'updatedAt': now_ms})
        line_push(cfg, f'🙋「{task.get("title","")}」來回改了 {MAX_ROUNDS} 輪還沒過，到協作平台看要不要直接定稿')
        return
    set_stage(cfg, tok, task, {'stage': 'making', 'round': round_no, 'updatedAt': now_ms})


def process_task(cfg, tok, task):
    tid, stage = task['id'], task.get('stage')
    type_label = task.get('type') or '（沒指定類型）'
    messages = db_get(cfg, tok, ROOM, f'messages/{tid}') or {}
    transcript_block = build_transcript(messages)
    now_ms = int(time.time() * 1000)

    task = ensure_hy_social(cfg, tok, task)  # 一進來就確保禾言那邊有對應的卡、狀態是最新的

    # 規劃表那張卡讀一次就好，小兔、小狐、小蝶都要用（圖卡形式、她手改過的文案與圖卡文字）
    hy_post = {}
    if task.get('hySocialId'):
        try:
            hy_post = db_get(cfg, tok, HY_ROOM, f'posts/{task["hySocialId"]}') or {}
        except Exception:
            hy_post = {}
    card_type = card_type_of(hy_post, task)

    if stage == 'planning':
        # 2026-10-08 起單篇規劃併給小兔，舊的 planning 一律直接轉成 making（PLANNER_PROMPT 留著備查）
        set_stage(cfg, tok, task, {'stage': 'making', 'updatedAt': now_ms})
        return True
    topic_mode = False
    if stage == 'making' and needs_topic_card(task):
        # 2026-11-17：先交題目卡給朱兒勾，勾完才寫全文
        topic_mode = True
        role, allowed, timeout = 'maker', MAKER_ALLOWED, TIMEOUT
        redo_block = ''
        if task.get('topicRedo'):
            old = task.get('topicCard') or {}
            redo_block = ('\n上一張題目卡朱兒不滿意，要換一個方向。她說：' + task['topicRedo'] +
                          ('\n上一張的題目是：' + old.get('title', '') if old.get('title') else '') +
                          '\n這次要換角度，不要只是改字。\n')
        prompt = TOPIC_PROMPT.format(
            type_label=type_label, title=task.get('title') or '（還沒定）',
            post_date=task.get('postDate') or '（沒填）',
            brief=task.get('brief') or '（朱兒沒給方向，照類型自己挑一個這個月值得講、沒跟規劃表撞題的主題）',
            existing_posts=existing_hy_posts_summary(cfg, tok, task.get('postDate')),
            boss_list=boss_list_block(),
            group_notes=recent_group_chat_summary(cfg, tok),
            redo_block=redo_block)
    elif stage == 'making':
        role, allowed, timeout = 'maker', MAKER_ALLOWED, TIMEOUT
        round_no = task.get('round', 0)
        revision_note = ''
        if round_no > 0:
            revision_note = ('\n上一版被退回了：看上面討論紀錄裡最新一則「試讀」（小梟）或「校稿」（小狐）的意見，'
                             '照那個意見修改上一版。主張卡沿用上一版，除非意見要求換方向；不用重新上網查資料。'
                             '三個區塊一樣都要完整交出來。\n')
        if task.get('cardPlanOnly'):
            # 2026-12-14：做圖前發現 Card Plan 缺漏退回來的，只補 Card Plan，文案以規劃表現在的版本為準
            fixed_copy = (hy_post.get('ig') or '').strip() or parse_maker_output(
                last_message_text(cfg, tok, tid, 'maker'))[0]
            revision_note = ('\n⚠️ **這次只補 Card Plan**：這篇要做圖了，但 Card Plan 沒有或不完整'
                             '（每一頁都要有各自獨立一行的「任務」與「視覺」）。'
                             '文案已經在規劃表上定稿，**<CAPTION> 區塊把下面這份原封不動照抄，一個字都不要改**，'
                             '只照這份文案寫出完整的 Card Plan；主張卡照這份文案填，不用上網查資料。\n\n'
                             '定稿文案：\n' + (fixed_copy or '（讀不到，照討論紀錄裡最新的版本）') + '\n')
            if task.get('cardFix'):
                revision_note += ('\n這次補寫的原因是**圖卡上的字太長、會爆版**，下面每一處都要縮短，其他頁照上一版：\n'
                                  + task['cardFix'] + '\n\n上一版 Card Plan：\n' + (task.get('cardPlan') or '') + '\n')
        prompt = MAKER_PROMPT.format(
            type_label=type_label, title=task.get('title') or '（還沒定，你自己下一個，寫在主張卡的「建議標題」）',
            post_date=task.get('postDate') or '（沒填）',
            brief=task.get('brief') or '（朱兒沒給方向，照類型自己挑一個這個月值得講、沒跟規劃表撞題的主張）',
            existing_posts=existing_hy_posts_summary(cfg, tok, task.get('postDate')),
            boss_list=boss_list_block(),
            group_notes=recent_group_chat_summary(cfg, tok),
            transcript_block=transcript_block, revision_note=revision_note,
            card_type_note=card_type_note(card_type),
            topic_block=topic_block(task),
            flow_note=FLOW_NOTE_SIMPLE if SIMPLE_FLOW else FLOW_NOTE_FULL,
            edit_samples=recent_human_edits(cfg, tok, skip_tid=tid))
        if is_video(hy_post, task) and not task.get('cardPlanOnly'):
            prompt += VIDEO_NOTE
    elif stage == 'reading':
        role, allowed, timeout = 'planner', BASE_ALLOWED, TIMEOUT
        # 讀規劃表當下的版本（她可能已經手改過），讀不到才退回小兔最後那則訊息
        caption = hy_post.get('ig', '') or ''
        card_plan = hy_post.get('cardPlan', '') or task.get('cardPlan', '') or ''
        if not caption or not card_plan:
            fb_caption, fb_plan = parse_maker_output(last_message_text(cfg, tok, tid, 'maker'))
            caption = caption or fb_caption
            card_plan = card_plan or fb_plan
        cover, opening = reader_inputs(caption, card_plan)
        prompt = READER_PROMPT.format(cover=cover, opening=opening)
    elif stage == 'reviewing':
        role, allowed, timeout = 'reviewer', BASE_ALLOWED, TIMEOUT
        prompt = REVIEWER_PROMPT.format(
            type_label=type_label, transcript_block=transcript_block,
            card_spec='%s，Card Plan 應該是 %s' % (
                CARD_TYPE_LABEL[card_type], expected_pages(card_type)))
    elif stage == 'designing':
        role, allowed, timeout = 'designer', DESIGNER_ALLOWED, DESIGN_TIMEOUT
        # 文案以禾言規劃表「現在」的內容為準，不要用 ah 任務裡小兔那則舊訊息——
        # 她可能直接在禾言規劃表網頁上手改過文案，那個才是最新版（2026-08-26 踩過這個坑）
        final_copy = hy_post.get('ig', '') or ''
        card_plan = hy_post.get('cardPlan', '') or task.get('cardPlan', '') or ''
        card_text = hy_post.get('cardText', '') or ''
        if not final_copy or not card_plan:
            # 舊任務（沒有雙區塊格式）或雲端讀不到時，退回任務訊息裡小兔最後那則
            fb_caption, fb_plan = parse_maker_output(last_message_text(cfg, tok, tid, 'maker'))
            final_copy = final_copy or fb_caption
            card_plan = card_plan or fb_plan
        # 2026-12-14 朱兒定：沒有 Card Plan 或有頁面缺「任務」「視覺」就不開工、不進 Canva，
        # 也不讓小蝶自己從 Caption 整理；退回小兔只補 Card Plan（文案不動），同時推 LINE 通知她
        probs = card_plan_problems(card_plan)
        if probs:
            retry = task.get('cardPlanRetry', 0) + 1
            why = '、'.join(probs[:4]) + ('…' if len(probs) > 4 else '')
            title = task.get('title', '')
            if retry > CARD_PLAN_RETRY_MAX:
                set_stage(cfg, tok, task, {
                    'stage': 'waiting_human', 'waitingKind': 'needHuman',
                    'waitingReason': f'小兔補了 {CARD_PLAN_RETRY_MAX} 次 Card Plan 還是不完整（{why}），小蝶沒有開工，麻煩你看一下',
                    'resumeStage': 'designing', 'cardPlanRetry': retry, 'updatedAt': now_ms})
                line_push(cfg, f'🙋「{title}」的 Card Plan 補了 {CARD_PLAN_RETRY_MAX} 次還是不完整（{why}），圖卡沒開工，到協作平台看一下')
                return True
            db_post(cfg, tok, ROOM, f'messages/{tid}', {
                'role': 'system', 'createdAt': now_ms,
                'text': f'Card Plan 不完整（{why}），小蝶先不開工，退回小兔補寫 Card Plan（文案不動）。'})
            set_stage(cfg, tok, task, {'stage': 'making', 'cardPlanOnly': True,
                                       'cardPlanRetry': retry, 'updatedAt': now_ms})
            line_push(cfg, f'🦋「{title}」（{task.get("postDate","")} 發）的 Card Plan 不完整（{why}），'
                           f'小蝶先不開工，已退回小兔補寫，補好會自動接著做圖')
            return True
        if not card_text:
            card_text = card_plan_text(card_plan)
        prompt = DESIGNER_PROMPT.format(
            title=task.get('title') or '', type_label=type_label,
            card_spec='%s（%s）' % (CARD_TYPE_LABEL[card_type], expected_pages(card_type)),
            final_copy=final_copy,
            card_text=card_text,
            card_plan=card_plan)
        if task.get('cardHtml'):
            prompt += (f'\n\n## 這篇的圖卡已經排好，朱兒看過了\n把 `{task["cardHtml"]}` 整份複製成 heyen-cards/index.html 再往下做，不要重新排版。'
                       '只有上面「要印在圖上的文字」跟檔案裡不一樣時，才改那幾個字。')
    else:
        return False

    print(f"{time.strftime('%F %T')} 開始跑 {tid} / {role}")
    db_patch(cfg, tok, ROOM, f'tasks/{tid}', {'processingRole': role, 'processingStartedAt': now_ms})
    try:
        out = run_claude(prompt, allowed=allowed, timeout=timeout)
    except QuotaExhausted:
        # 額度用完不是這件任務的錯，把處理中標記清掉、階段留著，等額度恢復自然會再跑
        db_patch(cfg, tok, ROOM, f'tasks/{tid}', {'processingRole': None, 'processingStartedAt': None})
        raise
    except Exception as e:
        why = f'超過 {timeout // 60} 分鐘沒做完' if isinstance(e, subprocess.TimeoutExpired) else str(e)[:200]
        tries = (task.get('errRetry') or 0) + 1
        now_ms = int(time.time() * 1000)
        print(f"{time.strftime('%F %T')} {tid} / {role} 失敗第 {tries} 次：{why[:120]}")
        if tries <= ERR_RETRY_MAX:
            # 先安靜重試，不打擾她；階段留著，run_round 會等到 retryAt 才再排進來
            db_patch(cfg, tok, ROOM, f'tasks/{tid}', {
                'errRetry': tries, 'retryAt': now_ms + ERR_RETRY_GAP * 1000,
                'processingRole': None, 'processingStartedAt': None})
            return True
        set_stage(cfg, tok, task, {
            'stage': 'waiting_human', 'waitingKind': 'error',
            'waitingReason': f'{ROLE_LABEL[role]}試了 {tries} 次都沒成功：{why}',
            'resumeStage': stage, 'updatedAt': now_ms})
        line_push(cfg, f'⚠️「{task.get("title","")}」（{task.get("postDate","")} 發）的{ROLE_LABEL[role]}試了 {tries} 次都沒成功，'
                       f'先停下來了。到協作平台按「確認，繼續」就會再試：\n{AGENT_HUB_URL}?task={tid}')
        if SIMPLE_FLOW and role in ('maker', 'reviewer') and task.get('batch'):
            notify_written(cfg, tok, task)
        if role == 'designer':
            notify_designed(cfg, tok, task)
        return True

    need_human = parse_need_human(out)
    if need_human:
        db_post(cfg, tok, ROOM, f'messages/{tid}', {
            'role': role, 'text': f'我不確定：{need_human}', 'createdAt': now_ms})
        set_stage(cfg, tok, task, {
            'stage': 'waiting_human', 'waitingKind': 'needHuman',
            'waitingReason': need_human, 'resumeStage': stage, 'updatedAt': now_ms})
        line_push(cfg, f'🙋「{task.get("title","")}」的{ROLE_LABEL[role]}小幫手卡住了：\n{need_human}\n\n到協作平台回覆一下就能繼續')
        return True

    db_post(cfg, tok, ROOM, f'messages/{tid}', {'role': role, 'text': out, 'createdAt': now_ms})

    if topic_mode:
        card = parse_topic_card(out)
        if not card:
            set_stage(cfg, tok, task, {
                'stage': 'waiting_human', 'waitingKind': 'needHuman',
                'waitingReason': '小兔交的題目卡格式看不懂，麻煩你看一下', 'resumeStage': 'making', 'updatedAt': now_ms})
            line_push(cfg, f'🙋「{task.get("title","")}」的題目卡格式看不懂，到協作平台看一下')
            return True
        patch = {'stage': 'awaiting_topic', 'topicCard': card, 'topicRedo': None,
                 'topicReminded': False, 'updatedAt': now_ms}
        if card.get('title') and not task.get('title'):
            patch['title'] = card['title']
        set_stage(cfg, tok, task, patch)
        line_push(cfg, f'🐰 小兔交了題目卡「{card.get("title") or task.get("title","")}」'
                       f'（{task.get("postDate","")} 發），請你挑一個開頭：\n{AGENT_HUB_URL}?task={tid}')
        return True

    if role == 'planner':
        verdict = parse_reader_verdict(out)
        if verdict == '通過':
            set_stage(cfg, tok, task, {'stage': 'reviewing', 'updatedAt': now_ms})
        else:
            send_back(cfg, tok, task, now_ms, '試讀',
                      '小梟的試讀結果看不出通過還是退回，麻煩你看一下' if verdict is None else None)
    elif role == 'maker':
        # 2026-09-18 起小兔交兩份：Caption 進規劃表的 ig 欄，Card Plan 另存給小蝶。
        # 舊格式（沒有標記）整份會被當成 caption，行為跟以前一樣。
        caption, card_plan = parse_maker_output(out)
        plan_only = bool(task.get('cardPlanOnly'))
        if plan_only:
            # 只補 Card Plan：一月一看直接回等做圖窗口（快到發文日會馬上接著做圖）；四關流程照規範要小狐通過
            # 她確認過、開工前才發現缺圖卡腳本的（cardPlanRetry），補完直接回製圖；其他都要先校稿
            next_stage = 'awaiting_window' if SIMPLE_FLOW and task.get('cardPlanRetry') else 'reviewing'
        else:
            next_stage = 'reviewing' if SIMPLE_FLOW else 'reading'
        was_fix = bool(task.get('cardFix'))
        patch = {'stage': next_stage, 'cardPlanOnly': None, 'cardFix': None, 'updatedAt': now_ms}
        # 2026-12-25：圖卡字數由程式檢查，超過就自動退回縮短一次，不用朱兒在 Canva 救
        long_txt = card_text_problems(card_plan)
        if long_txt and (task.get('cardFixTry') or 0) < CARD_FIX_MAX:
            patch.update({'stage': 'making', 'cardPlanOnly': True, 'cardFix': '\n'.join('- ' + x for x in long_txt),
                          'cardFixTry': (task.get('cardFixTry') or 0) + 1})
            print(f"{time.strftime('%F %T')} {tid} 圖卡字太長 {len(long_txt)} 處，退回縮短")
        plan = parse_plan(out)
        if plan:
            patch['plan'] = plan
            title = parse_title(plan)
            if title and not task.get('title'):
                patch['title'] = title
        if card_plan:
            patch['cardPlan'] = card_plan
            patch['cardPlanPages'] = card_plan_pages(card_plan)
        set_stage(cfg, tok, task, patch)
        if task.get('hySocialId'):
            # cardText 是「只有要印上去的字」，規劃表上她可以直接改，小蝶以她改過的為準
            hy_patch = {'cardType': card_type}
            if not plan_only or not (hy_post.get('ig') or '').strip():
                hy_patch['ig'] = caption       # 只補 Card Plan 時不動她定稿的文案
            if card_plan:
                hy_patch['cardPlan'] = card_plan
                hy_patch['cardText'] = card_plan_text(card_plan)
            script = _tagged_block(out, 'VIDEO_SCRIPT')
            if script and not plan_only:
                hy_patch['videoScript'] = script
                hy_patch.update({'audioReady': None, 'audioReminded': None})   # 口白換了，錄音要重來
            steps = _tagged_block(out, 'VIDEO_STEPS')
            if steps and not plan_only:
                hy_patch['videoSteps'] = steps
            db_patch(cfg, tok, HY_ROOM, f'posts/{task["hySocialId"]}', hy_patch)
    elif role == 'reviewer':
        verdict = parse_verdict(out)
        if verdict == '通過' and SIMPLE_FLOW:
            set_stage(cfg, tok, task, {'stage': 'awaiting_owner', 'reviewNote': None, 'updatedAt': now_ms})
            notify_written(cfg, tok, task)
        elif verdict == '通過':
            # 2026-10-08 改：小狐是代理人，通過後先請朱兒確認，她按確認才進 awaiting_window
            # （awaiting_window 那段照舊：等離發布日剩 DESIGN_WINDOW_DAYS 天才交給小蝶）
            # 已經在提醒範圍內（快到期或過期）的稿，這則通知本身就是提醒，不要緊接著再推一則
            try:
                near = (date.fromisoformat(task.get('postDate') or '') - date.today()).days <= OWNER_REMIND_DAYS
            except ValueError:
                near = False
            set_stage(cfg, tok, task, {'stage': 'awaiting_owner', 'ownerReminded': near, 'updatedAt': now_ms})
            line_push(cfg, f'🦊 小狐校稿通過「{task.get("title","")}」（{task.get("postDate","")} 發），請你確認：\n'
                           f'{AGENT_HUB_URL}?task={tid}\n\n想改字可以先到禾言社群規劃直接改，改完再按確認')
        else:
            send_back(cfg, tok, task, now_ms, '校稿',
                      '小狐的校稿結果看不出通過還是要改，麻煩你看一下' if verdict is None else None)
    elif role == 'designer':
        canva_url = parse_canva_url(out)
        if not canva_url:
            set_stage(cfg, tok, task, {
                'stage': 'waiting_human', 'waitingKind': 'needHuman',
                'waitingReason': '小蝶跑完了但沒抓到 Canva 連結，麻煩到協作平台看一下發生什麼事',
                'resumeStage': 'designing', 'updatedAt': now_ms})
            line_push(cfg, f'🙋「{task.get("title","")}」的圖卡沒拿到 Canva 連結，到協作平台看一下')
            return True
        # 先把連結寫進規劃表，再標完成。2026-10-10 撞過：標完成之後寫連結那一下剛好斷網，
        # 規劃表變成「完成但沒圖卡」，check_design_due 又開一筆，同一篇做了兩次圖
        if task.get('hySocialId'):
            db_patch(cfg, tok, HY_ROOM, f'posts/{task["hySocialId"]}', {'link': canva_url, 'lastAuditAt': now_ms})
        set_stage(cfg, tok, task, {'stage': 'done', 'canvaUrl': canva_url, 'updatedAt': now_ms})
        if task.get('batchGo') and design_go(cfg, tok).get(task['batchGo']):
            notify_designed(cfg, tok, task)
        else:
            line_push(cfg, f'🎨「{task.get("title","")}」的圖卡做好了\n\nCanva 編輯：{canva_url}')
    return True


def process_dm(cfg, tok, role, dm_msgs):
    p = PERSONA[role]
    rows = sorted(dm_msgs.values(), key=lambda m: m.get('createdAt', 0))
    lines = []
    for m in rows:
        who = '你' if m.get('from') == 'human' else p['name']
        lines.append(f"[{who}] {m.get('text', '')}")
    transcript = '\n'.join(lines)
    prompt = DM_PROMPT.format(name=p['name'], desc=p['desc'], transcript=transcript)

    print(f"{time.strftime('%F %T')} 開始跑私聊 / {role}")
    now_ms = int(time.time() * 1000)
    try:
        out = run_claude(prompt, model=CHAT_MODEL)  # 聊天求快
    except QuotaExhausted:
        raise          # 額度用完就整體暫停，不要在對話裡留一句「跑失敗了」
    except Exception as e:
        db_post(cfg, tok, ROOM, f'dms/{role}', {
            'from': role, 'text': f'（這輪跑失敗了：{str(e)[:150]}，再傳一次看看）', 'createdAt': now_ms})
        return
    db_post(cfg, tok, ROOM, f'dms/{role}', {'from': role, 'text': out, 'createdAt': now_ms})


def parse_group_task(out):
    """從小梟的回覆裡把派工指令那行挑出來，回傳 (指令 dict 或 None, 清掉指令後的正文)。
    2026-09-09 加：在這之前工作群只會回話不會派工，她 8/26 交代「讓小蝶重新製圖」、
    9/9 交代「重寫一篇」，小梟都答應了但實際上一件事都沒發生。"""
    m = re.search(r'^\s*PARTY_TASK:\s*(\{.*\})\s*$', out, re.M)
    if not m:
        return None, out
    cleaned = (out[:m.start()] + out[m.end():]).strip()
    try:
        spec = json.loads(m.group(1))
    except ValueError:
        return None, cleaned
    if not isinstance(spec, dict) or not (spec.get('title') or '').strip():
        return None, cleaned
    if spec.get('type') not in SERIES + OLD_TYPES:
        spec['type'] = '其他'
    return spec, cleaned


def next_free_tuesday(cfg, tok):
    """找下一個還沒排貼文的週二（禾言固定一週一篇、週二發）。
    日期交給程式算比較準——小梟在工作群裡看不到目前的排程表。"""
    posts = db_get(cfg, tok, HY_ROOM, 'posts') or {}
    taken = {p.get('date') for p in posts.values() if isinstance(p, dict)}
    d = date.today()
    d += timedelta(days=(1 - d.weekday()) % 7 or 7)   # 下一個週二（今天是週二就跳下週）
    for _ in range(52):
        if d.isoformat() not in taken:
            return d.isoformat()
        d += timedelta(days=7)
    return d.isoformat()


def process_group_chat(cfg, tok, msgs):
    """工作群：小梟代表團隊回覆，跟私聊不同的是這裡的話要記住、影響之後的規劃判斷
    （靠 recent_group_chat_summary() 在下次規劃/月建議時撈回來用，不是這支自己記）。"""
    rows = sorted(msgs.values(), key=lambda m: m.get('createdAt', 0))
    lines = []
    for m in rows:
        who = '你' if m.get('from') == 'human' else '小梟'
        lines.append(f"[{who}] {m.get('text', '')}")
    transcript = '\n'.join(lines)
    prompt = GROUP_CHAT_PROMPT.format(transcript=transcript)

    print(f"{time.strftime('%F %T')} 開始跑工作群回覆")
    now_ms = int(time.time() * 1000)
    try:
        out = run_claude(prompt, model=CHAT_MODEL)  # 聊天求快
    except QuotaExhausted:
        raise          # 同上，額度用完不要污染工作群
    except Exception as e:
        db_post(cfg, tok, ROOM, 'groupChat', {
            'from': 'planner', 'text': f'（這輪跑失敗了：{str(e)[:150]}，再說一次看看）', 'createdAt': now_ms})
        return
    spec, out = parse_group_task(out)
    db_post(cfg, tok, ROOM, 'groupChat', {'from': 'planner', 'text': out, 'createdAt': now_ms})
    if not spec:
        return

    # 她在工作群交代要產出一篇 → 真的把任務建起來，直接進「製作」讓小兔開寫
    # （方向已經在對話裡講清楚了，不用再繞回「規劃」那一關）
    post_date = (spec.get('postDate') or '').strip() or next_free_tuesday(cfg, tok)
    task_id = db_post(cfg, tok, ROOM, 'tasks', {
        'title': spec['title'], 'type': spec.get('type') or '其他',
        'postDate': post_date, 'goal': spec.get('goal') or '',
        'brief': f"（工作群交代）{spec.get('brief') or ''}",
        'stage': 'making', 'round': 0,
        'createdAt': now_ms, 'updatedAt': now_ms,
    })
    db_post(cfg, tok, ROOM, f'messages/{task_id}', {
        'role': 'planner', 'text': f"從工作群接到的方向：\n{spec.get('brief') or ''}",
        'createdAt': now_ms})
    print(f"{time.strftime('%F %T')} 工作群派工 → 建任務 / {spec['title']} / {post_date}")
    line_push(cfg, f'📋 小梟把你在工作群交代的「{spec["title"]}」建成任務了，'
                   f'小兔開始寫，排在 {post_date}')


def design_go(cfg, tok):
    """規劃表上按過「這個月看完了，開始做圖」的月份（{'2027-02': 時間}）。"""
    return db_get(cfg, tok, HY_ROOM, 'designGo') or {}


def check_design_window(cfg, tok):
    """awaiting_window 的任務，離發布日剩不到 DESIGN_WINDOW_DAYS 天（或已經過期），
    或朱兒按過「這個月看完了，開始做圖」，就推進到「製圖」。
    純資料庫操作、沒有 claude -p 呼叫，每輪都可以做，不佔「一次只跑一件」的名額。"""
    waiting = {tid: t for tid, t in (db_get(cfg, tok, ROOM, 'tasks') or {}).items()
               if isinstance(t, dict) and t.get('stage') in ('awaiting_window', 'awaiting_owner')}
    if not waiting:
        return
    posts = db_get(cfg, tok, HY_ROOM, 'posts') or {}
    if not posts:
        return      # 讀不到規劃表時不要誤判成「她全刪了」
    go, today = design_go(cfg, tok), date.today()
    for tid, t in waiting.items():
        t = dict(t); t['id'] = tid
        now_ms = int(time.time() * 1000)
        p = posts.get(t.get('hySocialId')) if t.get('hySocialId') else None
        # 一月一看：她在規劃表把不要的整篇刪掉，這篇就不做圖、直接結束
        if t.get('hySocialId') and not p:
            # 不能用 set_stage：它會順手寫規劃表那張卡，等於把她刪掉的貼文又生回來
            db_patch(cfg, tok, ROOM, f'tasks/{tid}', {'stage': 'done', 'cancelled': True, 'updatedAt': now_ms})
            print(f"{time.strftime('%F %T')} {tid} 規劃表已刪除，不做圖")
            continue
        p = p or {}
        if p.get('noDesign'):
            continue
        if has_video(p):
            set_stage(cfg, tok, t, {'stage': 'done', 'updatedAt': now_ms})   # 影片好了，不用備用圖卡
            continue
        # 日期以規劃表為準，她會直接在月曆上拖
        ds = p.get('date') or t.get('postDate') or ''
        try:
            pd = date.fromisoformat(ds)
        except ValueError:
            continue  # 沒填發布日就先不推，留給她自己在網頁上處理
        by_go = bool(go.get(ds[:7]))
        # awaiting_owner＝她還沒確認，只有按「這個月看完了，開始做圖」才放行，日期到了也不自動做
        if by_go or (t['stage'] == 'awaiting_window' and (pd - today).days <= DESIGN_WINDOW_DAYS):
            set_stage(cfg, tok, t, {'stage': 'designing', 'postDate': ds, 'updatedAt': now_ms,
                                    'batchGo': ds[:7] if by_go else None})
            print(f"{time.strftime('%F %T')} {tid} 進入製圖窗口，推進到 designing" + ('（整月一次做）' if by_go else ''))


def notify_designed(cfg, tok, task):
    """整月一次做圖：那個月的圖全部做完才推一則 LINE（中間不一篇一篇吵她）。"""
    ym = task.get('batchGo')
    if not ym or not design_go(cfg, tok).get(ym):
        return
    posts = [p for p in (db_get(cfg, tok, HY_ROOM, 'posts') or {}).values()
             if isinstance(p, dict) and (p.get('date') or '').startswith(ym) and not p.get('done') and not p.get('noDesign')]
    posts = [p for p in posts if not has_video(p)]
    left = [p for p in posts if not (p.get('link') or '').strip() and p.get('agentStage') != 'waiting_human'
            and ((p.get('ig') or '').strip() or p.get('agentStage'))]
    if left:
        return
    posts.sort(key=lambda p: p.get('date', ''))
    ready = [p for p in posts if (p.get('link') or '').strip()]
    stuck = [p for p in posts if not (p.get('link') or '').strip() and p.get('agentStage') == 'waiting_human']
    db_patch(cfg, tok, HY_ROOM, 'designGo', {ym: None})
    msg = f'🎨 {int(ym[5:])} 月的圖卡好了，共 {len(ready)} 篇\n\n'
    msg += '\n\n'.join(f'{p.get("date","")[5:].replace("-","/")} {p.get("title","")}\n{p["link"]}' for p in ready)
    if stuck:
        msg += '\n\n還有 ' + '、'.join(f'「{p.get("title","")}」' for p in stuck) + ' 卡住，到協作平台看一下'
    line_push(cfg, msg + '\n\n看過沒問題就可以一次排程')


def check_owner_reminder(cfg, tok):
    """awaiting_owner（小狐通過、等朱兒確認）的稿，離發布日剩不到 OWNER_REMIND_DAYS 天還沒確認，
    再推一次 LINE。每篇只提醒一次（記在任務的 ownerReminded），晚上不推。"""
    hour = time.localtime().tm_hour
    if not (9 <= hour < 21):
        return
    tasks = db_get(cfg, tok, ROOM, 'tasks') or {}
    today = date.today()
    for tid, t in tasks.items():
        if not isinstance(t, dict) or t.get('stage') != 'awaiting_owner' or t.get('ownerReminded'):
            continue
        try:
            left = (date.fromisoformat(t.get('postDate') or '') - today).days
        except ValueError:
            continue
        if left > OWNER_REMIND_DAYS:
            continue
        db_patch(cfg, tok, ROOM, f'tasks/{tid}', {'ownerReminded': True})
        when = f'還有 {left} 天要發' if left > 0 else ('今天就要發' if left == 0 else f'已經過了發布日 {-left} 天')
        line_push(cfg, f'⏰「{t.get("title","")}」{when}，還在等你確認，確認後小蝶才會開始做圖：\n{AGENT_HUB_URL}?task={tid}')
        print(f"{time.strftime('%F %T')} 推確認提醒 / {t.get('title','')}")
        return   # 一輪只推一則


def notify_written(cfg, tok, task):
    """一月一看：同一批（task.batch＝月份）全部寫完才推一則 LINE；不是整批建的任務就一篇推一則。"""
    batch = task.get('batch')
    if not batch:
        line_push(cfg, f'📝「{task.get("title","")}」寫好了（{task.get("postDate","")} 發），到規劃表看一遍：\n{HY_URL}\n'
                       f'想改字直接改，確認後才會做圖：{AGENT_HUB_URL}?task={task.get("id","")}')
        return
    tasks = db_get(cfg, tok, ROOM, 'tasks') or {}
    mine = [t for t in tasks.values() if isinstance(t, dict) and t.get('batch') == batch and not t.get('cancelled')]
    if any(t.get('stage') in ('planning', 'making', 'reading', 'reviewing') for t in mine):
        return
    prop = db_get(cfg, tok, ROOM, f'proposals/{batch}') or {}
    if prop.get('notified'):
        return
    db_patch(cfg, tok, ROOM, f'proposals/{batch}', {'notified': True})
    y, m = batch.split('-')
    audio = [audio_line(p) for p in (db_get(cfg, tok, HY_ROOM, 'posts') or {}).values()
             if needs_audio(p) and (p.get('date') or '').startswith(batch)]
    line_push(cfg, f'📝 {int(m)} 月禾言社群 {sum(t.get("stage") != "waiting_human" for t in mine)} 篇寫好了，到規劃表看一遍：\n{HY_URL}\n\n'
                   f'想改字直接改，不要的整篇刪掉。看完按上面的「這個月看完了，開始做圖」，整個月的圖會一次做好。\n'
                   f'沒按之前不會做圖' + ''.join('\n\n' + a for a in audio))


def needs_audio(p):
    """短影音口白稿有了、還沒錄音，影片也還沒好。"""
    return (isinstance(p, dict) and is_video(p) and bool((p.get('videoScript') or '').strip())
            and not p.get('audioReady') and not has_video(p) and not p.get('done') and not p.get('noDesign'))


def audio_line(p):
    ds = p.get('date') or ''
    return (f'🎙 {ds[5:].replace("-", "/")}「{p.get("title", "")}」是短影音，要請你錄口白：\n{HY_URL}?m={ds[:7]}\n'
            f'打開那篇，口白稿和腳本步驟都在裡面。錄完勾「口白錄好了」')


def check_audio_reminder(cfg, tok):
    """口白還沒錄：發布前 10 天、5 天各提醒一次，只在白天推，一輪最多一則。"""
    if not (9 <= time.localtime().tm_hour < 21):
        return
    for pid, p in (db_get(cfg, tok, HY_ROOM, 'posts') or {}).items():
        if not needs_audio(p):
            continue
        try:
            left = (date.fromisoformat(p.get('date') or '') - date.today()).days
        except ValueError:
            continue
        due = [d for d in AUDIO_REMIND_DAYS if left <= d]
        if left < 0 or not due or (p.get('audioReminded') or 99) <= min(due):
            continue
        db_patch(cfg, tok, HY_ROOM, f'posts/{pid}', {'audioReminded': min(due)})
        line_push(cfg, audio_line(p) + (f'\n\n還有 {left} 天要發，來不及的話會先用輪播圖卡' if left else '\n\n今天就要發，來不及就先用輪播圖卡'))
        print(f"{time.strftime('%F %T')} 推錄音提醒 / {p.get('title','')}")
        return


def check_topic_reminder(cfg, tok):
    """awaiting_topic（題目卡等朱兒勾）：剩 TOPIC_REMIND_DAYS 天提醒一次，
    剩 TOPIC_AUTO_DAYS 天還沒勾就用第一個開頭直接寫。晚上不動作，一輪只處理一篇。"""
    hour = time.localtime().tm_hour
    if not (9 <= hour < 21):
        return
    tasks = db_get(cfg, tok, ROOM, 'tasks') or {}
    now_ms = int(time.time() * 1000)
    for tid, t in tasks.items():
        if not isinstance(t, dict) or t.get('stage') != 'awaiting_topic':
            continue
        left = days_to_post(t)
        if left is None:
            continue
        task = dict(t); task['id'] = tid
        if left <= TOPIC_AUTO_DAYS:
            set_stage(cfg, tok, task, {'stage': 'making', 'updatedAt': now_ms,
                                       'topicPick': {'i': 0, 'auto': True, 'at': now_ms}})
            line_push(cfg, f'⏰「{t.get("title","")}」{left} 天後要發，題目卡還沒勾，小兔先用第一個開頭寫了。\n'
                           f'寫好後在「等你確認」那關還能退回：{AGENT_HUB_URL}?task={tid}')
            print(f"{time.strftime('%F %T')} 題目卡自動用第一個 / {t.get('title','')}")
            return
        if left <= TOPIC_REMIND_DAYS and not t.get('topicReminded'):
            db_patch(cfg, tok, ROOM, f'tasks/{tid}', {'topicReminded': True})
            line_push(cfg, f'⏰「{t.get("title","")}」{left} 天後要發，題目卡還在等你挑：\n{AGENT_HUB_URL}?task={tid}\n'
                           f'剩 {TOPIC_AUTO_DAYS} 天還沒挑，小兔會先用第一個開頭寫')
            print(f"{time.strftime('%F %T')} 推題目卡提醒 / {t.get('title','')}")
            return


# ---------------------------------------------------------------------------
# 2026-09-09 加的三組東西：網路等待/重試、到期自動開工製圖、發布提醒
# 起因：她問「本週為什麼沒有跑流程」，查出來排程是活的、只是沒東西可跑——
# 規劃表上「有文案、沒圖卡」的貼文沒有任何機制會自動被接手，9/8 那篇因此漏掉。
# ---------------------------------------------------------------------------

def wait_network(host='oauth2.googleapis.com', max_sec=NET_WAIT_SEC):
    """Mac 剛睡醒時網路還沒接上，DNS 會整批解析不到。等它通，最多等 max_sec 秒。
    跟 dora-report-runner.py / dora-ads-anomaly.sh 同一個毛病、同一種修法：
    探測的要是這支真正要連的主機（Google 換 token），不是隨便一個網站。"""
    deadline = time.time() + max_sec
    while time.time() < deadline:
        try:
            socket.getaddrinfo(host, 443)
            return True
        except OSError:
            time.sleep(2)
    try:
        socket.getaddrinfo(host, 443)
        return True
    except OSError:
        return False


def ws_token_retry(cfg):
    """換 token 重試幾次才放棄。網路抖一下不該讓整輪直接崩掉噴堆疊——
    2026-09-09 之前沒有這層，err log 因此累積到 194KB 全是 URLError。"""
    for i in range(TOKEN_RETRY):
        try:
            return ws_token(cfg['WS_SA_KEY'])
        except Exception as e:
            if i == TOKEN_RETRY - 1:
                print(f"{time.strftime('%F %T')} 連不上網路，這輪跳過（{str(e)[:80]}）")
                return None
            time.sleep(TOKEN_RETRY_GAP)
    return None


def state_path(name):
    os.makedirs(STATE_DIR, exist_ok=True)
    return os.path.join(STATE_DIR, name)


def state_seen(name):
    return os.path.exists(state_path(name))


def state_mark(name):
    with open(state_path(name), 'w') as f:
        f.write(str(int(time.time())))


def state_cleanup(days=7):
    """清掉舊的標記檔，不然這個資料夾會一直長大。"""
    if not os.path.isdir(STATE_DIR):
        return
    cutoff = time.time() - days * 86400
    for fn in os.listdir(STATE_DIR):
        fp = os.path.join(STATE_DIR, fn)
        try:
            if os.path.getmtime(fp) < cutoff:
                os.unlink(fp)
        except OSError:
            pass


def should_scan():
    """重的掃描（讀整份規劃表）至少隔 SCAN_MIN_GAP 秒才做一次。
    用單一檔案記上次時間，不是一分鐘留一個標記檔（那樣一週會堆一萬個檔）。"""
    os.makedirs(STATE_DIR, exist_ok=True)
    fp = os.path.join(STATE_DIR, 'last-scan')
    try:
        if time.time() - os.path.getmtime(fp) < SCAN_MIN_GAP:
            return False
    except OSError:
        pass
    with open(fp, 'w') as f:
        f.write(str(int(time.time())))
    return True


def check_design_due(cfg, tok):
    """禾言規劃表上「有文案、還沒圖卡」的貼文，離發布日剩 DESIGN_WINDOW_DAYS 天
    （含已經過期的）就自動建一筆製圖任務交給小蝶，並推 LINE 說一聲開工了。

    為什麼要這一段（2026-09-09）：原本只有「任務從審閱通過走到 awaiting_window」
    這一條路會進製圖，她自己直接在規劃表排的貼文沒有任何人接手。8/26 之後她沒建過
    新任務，系統就閒置兩週，9/8 該發那篇文案有 607 字、圖卡沒做、也沒發。

    一輪最多建一篇（挑最早該發的那篇），避免七篇同時開工把 Claude 額度燒光。
    純資料庫操作，不吃額度，每輪都可以做。"""
    posts = db_get(cfg, tok, HY_ROOM, 'posts') or {}
    today = date.today()
    go = design_go(cfg, tok)
    cands = []
    for pid, p in posts.items():
        if not isinstance(p, dict) or p.get('done'):
            continue
        if not (p.get('ig') or '').strip():
            continue                      # 沒文案不能做圖
        if p.get('noDesign'):
            continue                      # 2026-11-17：她決定收掉、只當備用稿的，不自動做圖
        if (p.get('link') or '').strip() or has_video(p):
            continue                      # 已經有圖卡（或影片）了
        stage = p.get('agentStage')
        if stage and stage != 'done':
            continue                      # 正在被處理中，別重複建（少了這條會每分鐘建一筆）
        try:
            pd = date.fromisoformat(p.get('date') or '')
        except ValueError:
            continue                      # 沒填發布日就不自動動它
        left = (pd - today).days
        if left > DESIGN_WINDOW_DAYS and not go.get(p['date'][:7]):
            continue
        cands.append((p.get('date'), pid, p, left))
    if not cands:
        return
    cands.sort()
    _, pid, p, left = cands[0]            # 最早該發的先做
    now_ms = int(time.time() * 1000)
    when = f'還有 {left} 天要發' if left > 0 else ('今天就要發' if left == 0 else f'已經過期 {-left} 天')
    task_id = db_post(cfg, tok, ROOM, 'tasks', {
        'title': p.get('title', ''), 'type': p.get('type', ''), 'postDate': p.get('date', ''),
        'goal': p.get('goal', ''),
        'brief': f'文案已經在規劃表上定稿，{when}，自動開工做圖卡。',
        'stage': 'designing', 'round': 0, 'hySocialId': pid,
        'batchGo': p['date'][:7] if go.get(p['date'][:7]) else None,
        'createdAt': now_ms, 'updatedAt': now_ms,
    })
    db_post(cfg, tok, ROOM, f'messages/{task_id}', {
        'role': 'system', 'text': f'{when}，自動開工做圖卡（文案以規劃表上的版本為準）。',
        'createdAt': now_ms})
    db_patch(cfg, tok, HY_ROOM, f'posts/{pid}', {'agentStage': 'designing', 'agentTaskId': task_id})
    print(f"{time.strftime('%F %T')} 自動開工製圖 / {p.get('title','')} / {p.get('date','')}")
    if not go.get(p['date'][:7]):
        line_push(cfg, f'🦋 小蝶開工做「{p.get("title","")}」的圖卡了（{p.get("date","")} 要發，{when}）')


def check_publish_reminder(cfg, tok):
    """發布當天早上提醒她去發，過了發布日還沒打勾再追幾天。
    只在早上 REMIND_HOUR_START–REMIND_HOUR_END 之間推，靠標記檔確保同一件事一天只推一次。"""
    hour = time.localtime().tm_hour
    if not (REMIND_HOUR_START <= hour < REMIND_HOUR_END):
        return
    posts = db_get(cfg, tok, HY_ROOM, 'posts') or {}
    today = date.today()
    for pid, p in posts.items():
        if not isinstance(p, dict) or p.get('done'):
            continue
        try:
            pd = date.fromisoformat(p.get('date') or '')
        except ValueError:
            continue
        late = (today - pd).days
        if late == 0:
            kind = 'today'
        elif 0 < late <= OVERDUE_REMIND_DAYS:
            kind = 'overdue'
        else:
            continue
        mark = f'{today.isoformat()}-{pid}-{kind}'
        if state_seen(mark):
            continue
        link = (p.get('link') or '').strip()
        card = f'\n圖卡：{link}' if link else '\n（圖卡還沒做好）'
        if kind == 'today':
            line_push(cfg, f'📌 今天要發「{p.get("title","")}」{card}\n\n發完記得到規劃表打勾')
        else:
            line_push(cfg, f'⚠️「{p.get("title","")}」原本 {p.get("date","")} 要發，還沒標成已發布{card}')
        state_mark(mark)
        print(f"{time.strftime('%F %T')} 推發布提醒 / {kind} / {p.get('title','')}")
        return   # 一輪只推一則，避免一次七則洗版


PROPOSAL_PROMPT = """你是「小梟」，禾言數位行銷社群規劃團隊的規劃。現在要排 {target_month} 整個月的禾言社群貼文。
排好之後朱兒會先勾題目與觀點，勾完才開始寫。**這一步不寫正文。**

## 先讀（一切以這兩份為準）
1. `{plan_file}`：四大主軸、每週怎麼排、各月候選題
2. `200_Reference/writing-samples/禾言社群-好貼文手冊.md`

## 這個月的格子（日期與主軸固定，不能換）
{slots}

- 主軸 A 廣告平台趨勢（Meta／Google／LINE 照消息的影響輪替）、B AI 新知、C 行銷 × AI、D 陪跑與代操（從老闆最想了解的事出發，以廣告顧問的優勢為主）
- 先看候選題，再上網查最近一兩個月的**官方公告**；有更新、影響更大的消息就換掉候選題
- 保留格那篇先排一個**不靠新聞也成立**的常青題當備用，發布前一週會另外找當週熱點
- 只有 D 可以明確邀請私訊，其他三個主軸不推銷；D 不拿代操和陪跑互相比較（禾言兩種都做），一篇只講一種服務能幫老闆什麼
- 查不到官方說法的消息不能寫成事實，換題
- **每個月剛好一篇做短影音**，其他都是輪播。挑最適合示範「怎麼操作、怎麼設定」的那篇（老闆看完能照著做一次），不能是保留格、也不能是 D

## 這個月＋前三個月已經排過的內容（**主張不能重複**，換標題也算重複）
{existing_posts}

## 老闆關心清單（「朱兒拿掉的」不要用）
{boss_list}

{group_notes}
## 輸出格式（第一行主題，接著每篇一行，用全形｜分隔，欄位名稱一字不改）
主題=一句老闆看得懂的話，整個月都圍繞它
N. 日期=YYYY-MM-DD｜主軸=A｜副標籤=經營決策／數據診斷 或 素材／消費心理｜標題=老闆會停下來看的一句話｜觀點A=明確立場｜觀點B=另一個適用條件不同的立場｜推薦=A 或 B｜推薦理由=一句話｜影響=對品牌的預算、名單、成交或工作有什麼影響｜形式=輪播 或 短影音｜來源=官方名稱、日期與網址（純實務題寫「實務判斷」）

兩個觀點要各有適用情況，不能是同一句話換說法。只輸出這個清單，不要開場白，不要用 markdown。"""

HOT_PROMPT = """你是「小梟」，禾言數位行銷社群規劃團隊的規劃。今天是 {today}。
{post_date} 那篇是熱點保留格，已經有一篇備用稿「{backup}」。
請上網查最近一週 AI、行銷、Meta／Google／LINE 廣告的**官方消息**，找出最多三個比備用稿更值得老闆看的題目。

先讀 `{plan_file}` 與 `200_Reference/writing-samples/禾言社群-好貼文手冊.md`。
前三個月排過的（主張不能重複）：
{existing_posts}

沒有夠好的就只輸出一行「沒有更適合的」，不要硬湊、不要把舊消息講成新的。
有的話每題一行，格式一字不改：
N. 日期={post_date}｜主軸=A、B 或 C｜副標籤=經營決策／數據診斷 或 素材／消費心理｜標題=｜觀點A=｜觀點B=｜推薦=A 或 B｜推薦理由=｜影響=｜來源=官方名稱、日期與網址

只輸出清單，不要開場白，不要用 markdown。"""

LIST_REFRESH_PROMPT = """你是「小梟」，禾言數位行銷社群規劃團隊的讀者代表。今天是 {today}。
每個月排下個月題目之前，你要先更新一次「老闆關心清單」：台灣中小企業老闆、品牌經營者
這陣子在廣告與行銷上真的在煩什麼、想知道什麼。清單是之後選題的起點。

## 要做的事

1. 上網看最近一兩個月老闆們在討論的廣告與行銷問題：老闆社團與論壇、Threads、Dcard、
   商業媒體熱門文章、Meta／Google／LINE 平台的新規定與新功能（新功能要寫成「老闆會怎麼問」，不是功能介紹）
2. 看下面的會議筆記，找客戶實際問過、卡關過的問題
3. 照舊清單的格式更新：
   - 新出現的問題加進對應分組（編號接著排，例如 A6）
   - 已經沒人在講、或時效過了的，標題後面加「（已過時）」，不要刪
   - 「已寫過」那一行照舊保留

## 鐵則（違反任何一條，這次更新會整份作廢）

- **標「⭐ 朱兒點過頭」的條目、標「朱兒補充」的條目，標題那一行一個字都不能改**，內容也不要刪
- **「## 朱兒拿掉的」那一段原封不動保留**，裡面的問題不能再加回清單
- 客戶的問題要改寫成一般老闆都會問的說法：**不寫客戶名稱、不寫店名、不寫成效數字**
- 網路來源要真的找得到，在最下面「來源」補上連結；找不到依據的就不要寫，**不要自己編**
- 檔案最上面的「第 N 版」那行改成今天的日期

## 舊清單

{old_list}

## 最近的會議筆記（只取問題本身）

{meeting_notes}

## 輸出

把**更新後的完整清單**放在 <LIST> 和 </LIST> 之間（整份 Markdown，不是只寫改了哪裡），標記以外不要寫任何字。"""

AUDIT_PROMPT = """你是「小梟」，禾言數位行銷社群規劃團隊的規劃小幫手。定期回頭檢查已經排定、
但還沒發布的貼文，看內容是不是還適合現在發、需不需要調整。

這篇的資訊：
- 發布日：{post_date}
- 類型：{post_type}
- 標題：{title}
- 目前文案：
{ig}

請判斷這篇還適不適合照原樣發布——有沒有事實過期（提到的平台功能／數字／時事已經變了）、
方向是不是還符合現在的狀況。沒有明顯問題就不用雞蛋裡挑骨頭。

如果沒問題，最後一行單獨寫：
決定：不用調整

如果需要調整，具體寫出要改哪裡、怎麼改，最後一行單獨寫：
決定：需要調整

只輸出判斷內容本身，不要加開場白。"""


def parse_proposal_theme(out):
    m0 = re.search(r'^\s*主題\s*[=＝]\s*(.+)$', out or '', re.M)
    if m0:
        return m0.group(1).strip()
    m = re.search(r'^\s*主軸[=＝：:]\s*(.+)$', out or '', re.M)
    return m.group(1).strip() if m else ''


ITEM_KEYS = {'日期': 'date', '主軸': 'pillar', '副標籤': 'sub', '類型': 'type', '標題': 'title', '方向': 'angle', '為什麼想看': 'why',
             '觀點A': 'a', '觀點B': 'b', '推薦': 'rec', '推薦理由': 'recWhy', '影響': 'impact', '來源': 'src', '形式': 'fmt'}


def parse_proposal_items(out):
    """每行一篇「N. 欄位=值｜欄位=值」。2026-12-30 前的舊格式（類型、方向、為什麼想看）照樣解析得出來。"""
    items = []
    for line in (out or '').splitlines():
        m = re.match(r'^\d+[.．、]\s*(日期\s*[=＝].+)$', line.strip())
        if not m:
            continue
        it = {}
        for seg in m.group(1).split('｜'):
            k, eq, v = seg.replace('＝', '=', 1).partition('=')     # 只切第一個等號，網址裡的等號要留著
            k = re.sub(r'\s', '', k)
            if eq and k in ITEM_KEYS and v.strip():
                it[ITEM_KEYS[k]] = v.strip()
        if not it.get('title') or not re.match(r'^\d{4}-\d\d-\d\d$', it.get('date', '')):
            continue
        if it.get('pillar'):
            it['pillar'] = it['pillar'][0].upper()
            it['type'] = '老闆怎麼選' if it['pillar'] == 'D' else '趨勢解讀'
        if it.get('rec'):
            it['rec'] = 'B' if it['rec'].strip().upper().startswith('B') else 'A'
        items.append(it)
    return items


def month_slots(ym):
    """這個月每個週二排哪個主軸：[(日期, 可用主軸, 是不是熱點保留格)]。3 趨勢＋1 怎麼選，第五個週二不加推銷。"""
    y, m = (int(x) for x in ym.split('-'))
    d = date(y, m, 1)
    d += timedelta(days=(1 - d.weekday()) % 7)
    out = []
    while d.month == m:
        out.append((d.isoformat(), ('A', 'B', 'C', 'D', 'ABC')[len(out)], len(out) == 2))
        d += timedelta(days=7)
    return out


def proposal_problems(items, slots):
    """程式先檢查排題有沒有照格子排，不對就不給她看半成品。"""
    probs, by = [], {it['date']: it for it in items}
    if len(by) != len(items) or set(by) != {s[0] for s in slots}:
        probs.append('日期跟這個月的週二對不起來')
    for ds, ok, hot in slots:
        it = by.get(ds)
        if not it:
            continue
        # 熱點格可以換成 A／B，其他格固定
        if it.get('pillar', '') not in tuple('ABC' if hot else ok):
            probs.append(f'{ds} 主軸應該是 {ok}')
        if not it.get('a') or not it.get('b') or it.get('a') == it.get('b'):
            probs.append(f'{ds} 沒有兩個不同的觀點')
        if not it.get('src'):
            probs.append(f'{ds} 沒寫來源')
    return probs


def pick_video(items, slots):
    """每月固定一篇短影音，示範一個操作。熱點格可能臨時換題、D 是談服務，都不放；
    小梟沒挑好就用第一個 B，再不行用第一個能放的。"""
    hot_days = {d for d, _, hot in slots if hot}
    ok = [it for it in items if it.get('pillar') != 'D' and it['date'] not in hot_days]
    want = [it for it in ok if '短影音' in (it.get('fmt') or '')] or [it for it in ok if it.get('pillar') == 'B'] or ok
    for it in items:
        it['fmt'] = '短影音' if want and it is want[0] else '輪播'


def item_task_fields(it, stance, batch, theme=''):
    """把一個排題項目＋她選的觀點，整理成任務欄位。"""
    view = it.get(stance.lower()) or it.get('angle') or ''
    brief = '\n'.join(x for x in (
        f'本月主題：{theme}' if theme else '',
        f'主軸：{it["pillar"]} {PILLARS.get(it["pillar"], "")}' if it.get('pillar') else '',
        f'朱兒選的觀點（整篇照這個立場寫，不要兩邊都講）：{view}',
        f'對品牌的影響：{it["impact"]}' if it.get('impact') else '',
        f'來源（寫之前再打開確認一次日期與開放範圍）：{it["src"]}' if it.get('src') else '') if x)
    return {'title': it['title'], 'type': it.get('type') or '趨勢解讀', 'postDate': it['date'], 'brief': brief,
            'goal': '帶詢價' if it.get('pillar') == 'D' else '建立專業形象', 'pillar': it.get('pillar'), 'sub': it.get('sub'),
            'use': '自然社群', 'slot': it.get('slot'), 'stance': view, 'sources': it.get('src'), 'batch': batch,
            'fmt': it.get('fmt')}


# 換題時要清掉的舊內容。任務與貼文的編號沿用，一個發布日只會有一筆任務
_TASK_RESET = ('round', 'plan', 'cardPlan', 'cardPlanPages', 'cardPlanOnly', 'cardPlanRetry', 'cardFix', 'cardFixTry', 'cardHtml',
               'waitingKind', 'waitingReason', 'resumeStage', 'ownerReminded', 'reviewNote', 'topicCard', 'topicPick', 'topicRedo',
               'errRetry', 'retryAt', 'batchGo', 'cancelled', 'canvaUrl', 'processingRole', 'processingStartedAt')
_POST_RESET = ('cardPlan', 'videoScript', 'videoSteps', 'videoUrl', 'audioReady', 'audioReminded', 'fmt', 'noDesign', 'headline')


def fill_slot(cfg, tok, fields, stage='making', post_extra=None, task_extra=None, note=''):
    """把一篇新內容放進某個發布日。那天已經有還沒發、還沒做圖的貼文就沿用同一筆（舊內容先存進 archive），沒有才新建。
    那天已經發布或已經有圖卡就不動，回傳 None。重複呼叫結果一樣，不會多出第二筆任務。"""
    ds, now_ms = fields['postDate'], int(time.time() * 1000)
    posts = db_get(cfg, tok, HY_ROOM, 'posts') or {}
    same = [(pid, p) for pid, p in posts.items() if isinstance(p, dict) and p.get('date') == ds]
    if any(p.get('done') or (p.get('link') or '').strip() for _, p in same):
        return None
    same.sort(key=lambda x: not x[1].get('agentTaskId'))
    pid, old_post = same[0] if same else (None, {})
    tid = old_post.get('agentTaskId')
    old_task = (db_get(cfg, tok, ROOM, f'tasks/{tid}') or {}) if tid else {}
    if pid:
        db_patch(cfg, tok, ROOM, f'archive/{pid}_{now_ms}', {
            'post': old_post, 'task': old_task or None, 'taskId': tid, 'at': now_ms,
            'messages': (db_get(cfg, tok, ROOM, f'messages/{tid}') if tid else None)})
    task = {k: None for k in _TASK_RESET}
    task.update({k: fields.get(k) for k in ('title', 'type', 'postDate', 'brief', 'goal', 'batch') + POST_TAGS})
    task.update({'stage': stage, 'round': 0, 'createdAt': now_ms, 'updatedAt': now_ms})
    task.update(task_extra or {})
    post = {k: None for k in _POST_RESET}
    post.update({k: fields.get(k) for k in ('title', 'type', 'goal') + POST_TAGS})
    post.update({'date': ds, 'ig': '', 'fb': '', 'cardText': '', 'cardType': 'carousel', 'done': False, 'agentStage': stage})
    post.update(post_extra or {})
    if fields.get('fmt') == '短影音':
        post['fmt'] = '短影音'
    if not pid:
        pid = db_post(cfg, tok, HY_ROOM, 'posts', {k: v for k, v in post.items() if v is not None})
    task['hySocialId'] = pid
    if old_task:
        db_patch(cfg, tok, ROOM, f'tasks/{tid}', task)
        db_patch(cfg, tok, ROOM, 'messages', {tid: None})     # 舊對話已進 archive，不清掉會被小兔當成上一版
    else:
        tid = db_post(cfg, tok, ROOM, 'tasks', {k: v for k, v in task.items() if v is not None})
    post['agentTaskId'] = tid
    db_patch(cfg, tok, HY_ROOM, f'posts/{pid}', post)
    db_post(cfg, tok, ROOM, f'messages/{tid}', {'role': 'system', 'text': note or fields.get('brief') or fields['title'], 'createdAt': now_ms})
    return tid


def apply_choices(cfg, tok):
    """她在協作平台勾好題目與觀點（status=chosen）→ 放進對應的發布日開始寫。純資料庫操作。"""
    for key, p in (db_get(cfg, tok, ROOM, 'proposals') or {}).items():
        if not isinstance(p, dict) or p.get('status') != 'chosen':
            continue
        hot = key.startswith('hot-')
        items, picks = p.get('items') or [], p.get('picks') or {}
        get = (lambda i: picks[i] if i < len(picks) else None) if isinstance(picks, list) else (lambda i: picks.get(str(i)))
        n = 0
        for i, it in enumerate(items):
            if get(i) in ('A', 'B'):
                n += bool(fill_slot(cfg, tok, item_task_fields(it, get(i), None if hot else key, p.get('theme', ''))))
        db_patch(cfg, tok, ROOM, f'proposals/{key}', {'status': 'approved', 'notified': None})
        if p.get('theme') and not hot:
            db_patch(cfg, tok, HY_ROOM, 'themes', {key: p['theme']})
        print(f"{time.strftime('%F %T')} {key} 照她勾的開始寫 {n} 篇")


def hot_window(ds, now=None):
    """熱點保留格現在該做什麼：發布前一週的週四 9 點～週五中午＝'find'，週五中午後＝'closed'，還沒到＝None。"""
    now = now or time.localtime()
    left = (date.fromisoformat(ds) - date(now.tm_year, now.tm_mon, now.tm_mday)).days
    if left < 4 or (left == 4 and now.tm_hour >= 12):
        return 'closed'
    return 'find' if left == 4 or (left == 5 and now.tm_hour >= 9) else None


def hot_posts(cfg, tok):
    for pid, p in (db_get(cfg, tok, HY_ROOM, 'posts') or {}).items():
        if (isinstance(p, dict) and p.get('slot') == 'hot' and not p.get('done') and not (p.get('link') or '').strip()
                and re.match(r'^\d{4}-\d\d-\d\d$', p.get('date') or '')):
            yield p


def check_hot_topic(cfg, tok):
    """有沒有保留格該找熱點了。每篇只找一次；回傳那篇貼文或 None。"""
    for p in hot_posts(cfg, tok):
        if hot_window(p['date']) == 'find' and not db_get(cfg, tok, ROOM, f'proposals/hot-{p["date"]}'):
            return p
    return None


def close_hot_topics(cfg, tok):
    """週五中午還沒選 → 安靜改用備用稿（備用稿一樣要她確認才做圖）。"""
    for key, p in (db_get(cfg, tok, ROOM, 'proposals') or {}).items():
        if key.startswith('hot-') and isinstance(p, dict) and p.get('status') == 'choosing' and hot_window(key[4:]) == 'closed':
            db_patch(cfg, tok, ROOM, f'proposals/{key}', {'status': 'backup'})
            print(f"{time.strftime('%F %T')} {key} 沒選熱點，用備用稿")


def run_hot_topic(cfg, tok, post):
    ds, key = post['date'], f'proposals/hot-{post["date"]}'
    now_ms = int(time.time() * 1000)
    db_patch(cfg, tok, ROOM, key, {'status': 'searching', 'createdAt': now_ms})     # 先佔位，失敗也不重複找
    try:
        out = run_claude(HOT_PROMPT.format(today=date.today().isoformat(), post_date=ds, backup=post.get('title', ''),
                                           plan_file=PLAN_FILE, existing_posts=existing_hy_posts_summary(cfg, tok, ds)),
                         allowed=PLANNER_ALLOWED + ',WebFetch', timeout=TIMEOUT)
    except QuotaExhausted:
        db_patch(cfg, tok, ROOM, 'proposals', {f'hot-{ds}': None})
        raise
    except Exception as e:
        print('找熱點失敗，用備用稿：', e)
        db_patch(cfg, tok, ROOM, key, {'status': 'backup', 'error': str(e)[:300]})
        return
    items = [dict(it, date=ds) for it in parse_proposal_items(out)
             if it.get('pillar', '') in ('A', 'B', 'C') and it.get('a') and it.get('b') and 'http' in it.get('src', '')][:3]
    db_patch(cfg, tok, ROOM, key, {'status': 'choosing' if items else 'backup', 'items': items, 'rawText': out,
                                   'backup': post.get('title', '')})
    if items:
        line_push(cfg, f'🔥 {ds[5:].replace("-", "/")} 那篇找到 {len(items)} 個當週熱點，要換就到協作平台勾一個：\n{AGENT_HUB_URL}\n'
                       f'週五中午前沒選，就用原本的備用稿')


def boss_list_block():
    """老闆關心清單的全文，塞進小梟、小兔的提示詞。讀不到（TCC 或檔案不見）就回一句說明，不讓任務卡住。"""
    try:
        with open(BOSS_LIST, encoding='utf-8') as f:
            return f.read().strip()
    except Exception as e:
        print('讀不到老闆關心清單：', e)
        return '（這次讀不到老闆關心清單，請自己站在中小企業老闆的角度想：他這陣子在煩什麼、看到什麼會停下來）'


def recent_meeting_notes(days=45, per_file=1500, total=12000):
    """最近幾場會議筆記的「結論」段落，給清單更新時找客戶實際問過的問題。
    只取 notes.md 開頭到「待辦事項」之前（一句話總結＋重要結論），讀不到回 None。"""
    try:
        names = sorted(os.listdir(MEETINGS), reverse=True)
    except Exception as e:
        print('讀不到會議資料夾：', e)
        return None
    cutoff = (date.today() - timedelta(days=days)).isoformat()
    out, size = [], 0
    for name in names:
        if name[:10] < cutoff:
            break
        try:
            with open(os.path.join(MEETINGS, name, 'notes.md'), encoding='utf-8') as f:
                text = f.read()
        except Exception:
            continue
        text = text.split('## 待辦事項')[0].strip()[:per_file]
        out.append(f'=== {name[:10]} 的會議 ===\n{text}')
        size += len(text)
        if size >= total:
            break
    return '\n\n'.join(out)


def _list_locked_lines(text):
    """清單裡朱兒定過的東西：⭐ 條目的標題行、「朱兒拿掉的」底下每一行、標「朱兒補充」的標題行。
    更新後這些一行都不能少，少了就不寫入。"""
    lines = text.splitlines()
    locked = [l.strip() for l in lines if l.startswith('### ⭐') or ('朱兒補充' in l and l.startswith('###'))]
    in_drop = False
    for l in lines:
        if l.startswith('## '):
            in_drop = l.startswith('## 朱兒拿掉的')
            continue
        if in_drop and l.strip().startswith('- '):
            locked.append(l.strip())
    return locked


def check_list_refresh(cfg, tok, target_key):
    """排 target_key 那個月的題目之前，這個月的清單更新做過沒有（成功失敗都只試一次）。"""
    return not db_get(cfg, tok, ROOM, f'listRefresh/{target_key}')


def run_list_refresh(cfg, tok, target_key):
    """每月排題目前，小梟先重看一輪網路與客戶會議，更新老闆關心清單。
    失敗或改到朱兒定過的條目就不寫入，照舊用上一版排題目。"""
    now_ms = int(time.time() * 1000)
    db_patch(cfg, tok, ROOM, f'listRefresh/{target_key}', {'startedAt': now_ms})
    try:
        with open(BOSS_LIST, encoding='utf-8') as f:
            old = f.read()
    except Exception as e:
        db_patch(cfg, tok, ROOM, f'listRefresh/{target_key}', {'status': 'noFile', 'error': str(e)[:300]})
        line_push(cfg, '⚠️ 小梟想更新「老闆關心清單」但讀不到檔案，這個月先不更新，題目照樣排')
        return
    notes = recent_meeting_notes()
    notes_block = notes if notes else '（這次讀不到會議筆記，只用網路資料更新）'
    print(f"{time.strftime('%F %T')} 開始更新老闆關心清單 / {target_key}")
    try:
        out = run_claude(LIST_REFRESH_PROMPT.format(today=date.today().isoformat(), old_list=old,
                                                    meeting_notes=notes_block),
                         allowed=PLANNER_ALLOWED + ',WebFetch', timeout=TIMEOUT)
    except QuotaExhausted:
        raise
    except Exception as e:
        print('更新老闆關心清單失敗：', e)
        db_patch(cfg, tok, ROOM, f'listRefresh/{target_key}', {'status': 'error', 'error': str(e)[:300]})
        return
    m = re.search(r'<LIST>\s*(.*?)\s*</LIST>', out or '', re.S)
    new = m.group(1).strip() + '\n' if m else ''
    missing = [l for l in _list_locked_lines(old) if l not in new]
    if not new or '## 朱兒拿掉的' not in new or missing:
        why = '格式不對' if not new or '## 朱兒拿掉的' not in new else f'動到朱兒定過的 {len(missing)} 條'
        print('清單更新不寫入：', why, missing[:5])
        db_patch(cfg, tok, ROOM, f'listRefresh/{target_key}', {'status': 'rejected', 'error': why})
        line_push(cfg, f'⚠️ 小梟這個月更新「老闆關心清單」沒成功（{why}），先沿用上一版排題目')
        return
    backup = BOSS_LIST.replace('.md', f'.bak-{date.today():%Y%m%d}.md')
    with open(backup, 'w', encoding='utf-8') as f:
        f.write(old)
    with open(BOSS_LIST, 'w', encoding='utf-8') as f:
        f.write(new)
    db_patch(cfg, tok, ROOM, f'listRefresh/{target_key}', {'status': 'done', 'doneAt': int(time.time() * 1000),
                                                          'note': '' if notes else 'noMeetings'})
    if not notes:
        line_push(cfg, 'ℹ️ 小梟更新了「老闆關心清單」，但這次讀不到會議筆記（可能是 Mac 權限），只用了網路資料')


def check_monthly_proposal(cfg, tok):
    """每月第三週左右，小梟該主動排下個月的內容建議了嗎？回傳目標月份（YYYY-MM）或 None。
    用 proposals/{yyyy-mm} 存不存在判斷這個月做過沒有，一個月只會生一次。"""
    today = date.today()
    if not (PROPOSAL_DAY_START <= today.day <= PROPOSAL_DAY_END):
        return None
    y, m = today.year, today.month
    ty, tm = (y + 1, 1) if m == 12 else (y, m + 1)
    target_key = f'{ty:04d}-{tm:02d}'
    if db_get(cfg, tok, ROOM, f'proposals/{target_key}'):
        return None
    return target_key


def run_monthly_proposal(cfg, tok, target_key):
    ty, tm = (int(x) for x in target_key.split('-'))
    target_month_label = f'{ty} 年 {tm} 月'
    existing = existing_hy_posts_summary(cfg, tok, f'{target_key}-01')
    slots = month_slots(target_key)
    prompt = PROPOSAL_PROMPT.format(target_month=target_month_label, existing_posts=existing, plan_file=PLAN_FILE,
                                     slots='\n'.join(f'- {d}：主軸 ' + (f'{ok}（熱點保留格）' if hot else ' 或 '.join(ok) + ('（看這個月哪個主軸缺，不推銷）' if len(ok) > 1 else ''))
                                                     for d, ok, hot in slots),
                                     boss_list=boss_list_block(),
                                     group_notes=recent_group_chat_summary(cfg, tok))
    print(f"{time.strftime('%F %T')} 開始跑月規劃建議 / {target_key}")
    now_ms = int(time.time() * 1000)
    try:
        out = run_claude(prompt, allowed=PLANNER_ALLOWED + ',WebFetch', timeout=TIMEOUT)
    except QuotaExhausted:
        raise
    except Exception as e:
        print('月規劃建議失敗：', e)
        return
    items = parse_proposal_items(out)
    theme = parse_proposal_theme(out)
    if SIMPLE_FLOW:
        probs = proposal_problems(items, slots)
        if probs:
            print('排題沒過檢查：', probs)
            db_patch(cfg, tok, ROOM, f'proposals/{target_key}', {
                'status': 'failed', 'items': [], 'rawText': out, 'error': '、'.join(probs)[:300], 'createdAt': now_ms})
            line_push(cfg, f'⚠️ {target_month_label} 的禾言題目沒排好（{probs[0]}），先沒有派工，請 Claude Code 看一下')
            return
        hot_days = {d for d, _, hot in slots if hot}
        for it in items:
            if it['date'] in hot_days:
                it['slot'] = 'hot'
        pick_video(items, slots)
        # 狀態用 choosing：她勾了題目與觀點才會派工（舊版網頁只認 pending，不會誤按）
        db_patch(cfg, tok, ROOM, f'proposals/{target_key}', {
            'status': 'choosing', 'items': items, 'theme': theme, 'rawText': out, 'createdAt': now_ms})
        line_push(cfg, f'📅 {tm} 月禾言社群題目排好了（{len(items)} 篇），每篇勾一個觀點就會開始寫：\n{AGENT_HUB_URL}')
        return
    db_patch(cfg, tok, ROOM, f'proposals/{target_key}', {
        'status': 'pending', 'items': items, 'theme': theme, 'rawText': out, 'createdAt': now_ms})
    if items:
        line_push(cfg, f'📅 小梟排好 {target_month_label} 的內容建議了（{len(items)} 篇'
                       + (f'，主軸「{theme}」' if theme else '') + '），到 agent-hub 看要不要用')
    else:
        line_push(cfg, f'⚠️ 小梟想排 {target_month_label} 的內容建議，但輸出格式解析不出來，到 agent-hub 看一下原始內容')


def parse_audit_verdict(out):
    m = re.search(r'決定[：:]\s*(不用調整|需要調整)\s*$', out.strip())
    return m.group(1) if m else None


def check_audit_scan(cfg, tok):
    """挑一篇該定期稽核的已排程貼文（還沒發布、沒有正在被 agent-hub 處理、
    上次稽核是一週以前）。一次只挑最早發布日那篇，回傳 (post_id, post) 或 None。"""
    if not audit_gap_ok():
        return None          # 剛稽核過，先讓聊天與任務有機會插隊
    posts = db_get(cfg, tok, HY_ROOM, 'posts') or {}
    today_str = date.today().isoformat()
    now_ms = int(time.time() * 1000)
    candidates = []
    for pid, p in posts.items():
        if not isinstance(p, dict) or p.get('done'):
            continue
        d = p.get('date') or ''
        if d < today_str:
            continue  # 已經過期沒發的不在稽核範圍內，那是另一個問題
        if p.get('agentStage') and p.get('agentStage') != 'done':
            continue  # 正在被處理中的不要打斷
        if (p.get('link') or '').strip():
            continue  # 圖卡已經做好了，再改文案就跟圖對不起來（2026-10-09 撞過：剛做完圖就被稽核改寫）
        if now_ms - (p.get('lastAuditAt') or 0) < AUDIT_INTERVAL_SEC * 1000:
            continue  # 這週已經稽核過了
        candidates.append((pid, p))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[1].get('date', ''))
    return candidates[0]


def run_audit_one(cfg, tok, post_id, p):
    prompt = AUDIT_PROMPT.format(
        post_date=p.get('date', ''), post_type=p.get('type', ''),
        title=p.get('title', ''), ig=p.get('ig', ''))
    print(f"{time.strftime('%F %T')} 開始跑內容稽核 / {post_id}")
    now_ms = int(time.time() * 1000)
    audit_mark()   # 不管結果如何都算「剛稽核過」，下一篇要隔 AUDIT_MIN_GAP 才輪到
    try:
        out = run_claude(prompt, allowed=PLANNER_ALLOWED, timeout=TIMEOUT)
    except QuotaExhausted:
        raise
    except Exception as e:
        print('稽核失敗：', e)
        # 失敗也要記時間，往後推一小時再試。2026-09-09 之前沒記，額度用完那段
        # 同一篇被重試了 50 次，整個系統一小時都在空轉。
        db_patch(cfg, tok, HY_ROOM, f'posts/{post_id}',
                 {'lastAuditAt': now_ms - AUDIT_INTERVAL_SEC * 1000 + 3600 * 1000})
        return
    db_patch(cfg, tok, HY_ROOM, f'posts/{post_id}', {'lastAuditAt': now_ms})
    if parse_audit_verdict(out) != '需要調整':
        return  # 沒問題，不用打擾她
    task_id = db_post(cfg, tok, ROOM, 'tasks', {
        'title': p.get('title', ''), 'type': p.get('type', ''), 'postDate': p.get('date', ''),
        'goal': p.get('goal', ''), 'brief': f'小梟定期稽核發現這篇需要調整：{out}',
        'stage': 'making', 'round': 0, 'hySocialId': post_id,
        'createdAt': now_ms, 'updatedAt': now_ms,
    })
    db_post(cfg, tok, ROOM, f'messages/{task_id}', {
        'role': 'planner', 'text': f'定期稽核發現這篇需要調整：\n{out}', 'createdAt': now_ms})
    db_patch(cfg, tok, HY_ROOM, f'posts/{post_id}', {'agentStage': 'making', 'agentTaskId': task_id})
    line_push(cfg, f'🦉 小梟稽核發現「{p.get("title","")}」需要調整，已經交給小兔改文案')


def run_round(cfg, tok):
    """一輪要做的事。網路出狀況由 main() 統一接住印一行就好，不要噴堆疊。"""
    # 這幾項要讀整份禾言規劃表，比較重。launchd 改成 20 秒一次是為了讓聊天快點被接到，
    # 掃描沒必要跟著變三倍，維持約一分鐘一次（2026-09-09）。
    if should_scan():
        apply_choices(cfg, tok)           # 她勾好題目的，放進發布日開始寫
        close_hot_topics(cfg, tok)        # 週五中午沒選熱點就用備用稿
        check_design_window(cfg, tok)     # 純資料庫操作，不吃額度
        check_owner_reminder(cfg, tok)    # 等朱兒確認的稿快到發布日了，提醒一次
        check_audio_reminder(cfg, tok)    # 短影音的口白還沒錄，發布前 10 天、5 天提醒
        check_topic_reminder(cfg, tok)    # 題目卡快到期還沒勾：提醒一次／自動用第一個
        check_design_due(cfg, tok)        # 規劃表上到期的貼文自動開工做圖卡
        check_publish_reminder(cfg, tok)  # 發布當天／漏發提醒
        state_cleanup()

    jobs = []  # (時間戳, 種類, 資料)

    tasks = db_get(cfg, tok, ROOM, 'tasks') or {}
    for tid, t in tasks.items():
        if isinstance(t, dict) and t.get('stage') in ('planning', 'making', 'reading', 'reviewing', 'designing'):
            if (t.get('retryAt') or 0) > time.time() * 1000:
                continue          # 剛失敗過，等時間到再試
            t = dict(t); t['id'] = tid
            jobs.append((t.get('updatedAt', t.get('createdAt', 0)), 'task', t))

    all_dms = db_get(cfg, tok, ROOM, 'dms') or {}
    for role in PERSONA:
        dm_msgs = all_dms.get(role) or {}
        if not dm_msgs:
            continue
        rows = sorted(dm_msgs.values(), key=lambda m: m.get('createdAt', 0))
        last = rows[-1]
        if last.get('from') == 'human':
            jobs.append((last.get('createdAt', 0), 'dm', (role, dm_msgs)))

    group_msgs = db_get(cfg, tok, ROOM, 'groupChat') or {}
    if group_msgs:
        rows = sorted(group_msgs.values(), key=lambda m: m.get('createdAt', 0))
        if rows[-1].get('from') == 'human':
            jobs.append((rows[-1].get('createdAt', 0), 'group', group_msgs))

    tok2 = ws_token_retry(cfg)
    if not tok2:
        return

    if jobs:
        # 私聊／工作群優先於任務推進：她在等聊天回覆比任務多花一輪才推進更有感，
        # 同一層級才照時間排序（2026-08-26 她實測發現私聊被任務卡住太久）
        jobs.sort(key=lambda j: (0 if j[1] in ('dm', 'group') else 1, j[0]))
        kind, payload = jobs[0][1], jobs[0][2]
        if kind == 'task':
            process_task(cfg, tok2, payload)
        elif kind == 'dm':
            role, dm_msgs = payload
            process_dm(cfg, tok2, role, dm_msgs)
        else:
            process_group_chat(cfg, tok2, payload)
        return

    # 沒有任務/私聊要處理，這輪換去做背景維護：月規劃建議或定期稽核，一樣一次只做一件
    hot = check_hot_topic(cfg, tok)
    if hot:
        run_hot_topic(cfg, tok2, hot)
        return
    target = check_monthly_proposal(cfg, tok)
    if target:
        # 2026-10-20：排題目前先更新老闆關心清單（一輪只做一件，下一輪才排題目）
        if check_list_refresh(cfg, tok, target):
            run_list_refresh(cfg, tok2, target)
            return
        run_monthly_proposal(cfg, tok2, target)
        return
    if SIMPLE_FLOW:
        return   # 一月一看：不做定期稽核，免得小幫手改掉她在規劃表上改好的文案
    audit_candidate = check_audit_scan(cfg, tok)
    if audit_candidate:
        run_audit_one(cfg, tok2, *audit_candidate)


def lock_is_alive():
    """鎖檔裡存的是 pid，程序還在才算真的有人在跑。
    2026-09-09 加：重啟排程（launchctl unload）會直接殺掉正在跑的程序，
    finally 來不及刪鎖，整套系統就被一個沒有主人的鎖卡住 LOCK_STALE（17 分鐘）。"""
    try:
        pid = int(open(LOCK).read().strip())
    except (OSError, ValueError):
        return False
    try:
        os.kill(pid, 0)      # 只是探測，不會真的送訊號
        return True
    except OSError:
        return False


def main():
    if (os.path.exists(LOCK) and time.time() - os.path.getmtime(LOCK) < LOCK_STALE
            and lock_is_alive()):
        return
    open(LOCK, 'w').write(str(os.getpid()))
    try:
        cfg = load_env()
        if not all(cfg.get(k) for k in ('WS_SA_KEY', 'WS_DB_URL')):
            print('設定不全，跳過'); return
        # Mac 剛睡醒網路還沒通時，以前這裡會整輪崩掉噴堆疊（err log 累積到 194KB）。
        # 2026-09-09 改成先等網路、換 token 重試，真的不通就安靜結束等下一分鐘。
        if not wait_network():
            print(f"{time.strftime('%F %T')} 網路還沒通，這輪跳過")
            return
        blocked = quota_blocked_until()
        if blocked:
            return          # Claude 額度還沒恢復，安靜等，不要每 20 秒叫一次空轉
        tok = ws_token_retry(cfg)
        if not tok:
            return
        try:
            run_round(cfg, tok)
        except QuotaExhausted as e:
            until = quota_block(str(e))
            print(f"{time.strftime('%F %T')} Claude 額度用完，暫停到 "
                  f"{time.strftime('%H:%M', time.localtime(until))} 再繼續")
        except OSError as e:
            # URLError / ConnectionResetError / 逾時都是 OSError 的子類，
            # 網路中途斷掉就印一行，不要噴整串堆疊把 err log 灌爆
            print(f"{time.strftime('%F %T')} 這輪中途連線出狀況，跳過（{type(e).__name__}: {str(e)[:100]}）")
    finally:
        if os.path.exists(LOCK):
            os.unlink(LOCK)


if __name__ == '__main__':
    main()
