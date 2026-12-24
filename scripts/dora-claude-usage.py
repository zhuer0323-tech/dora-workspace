#!/usr/bin/env python3
"""Claude Code 用量同步到工作台（AI 用量分頁＋首頁每週小卡）。

做什麼：讀這台 Mac 的 Claude Code 本機紀錄（~/.claude/projects/**/*.jsonl，只讀不改），
        把每次工作（session）的 token 加總、判斷工作類型，寫到工作台 Firebase：
        {WS_ROOM}/usage/machines/{這台電腦}
        工作台規則只認朱兒的 Google 帳號，所以只有她登入才看得到；不放 GitHub（公開）。

工作類型：影片剪輯／輪播／會議分析／簡報／其他。
        開工第一句寫【影片】【輪播】【會議】【簡報】【其他】最準，其餘靠關鍵字猜，猜不到算「其他」。

用法：
    python3 dora-claude-usage.py           # 讀紀錄＋寫進工作台
    python3 dora-claude-usage.py --dry     # 只在終端機印結果，不寫工作台
設定沿用 ~/Library/Scripts/dora.env（WS_SA_KEY / WS_DB_URL / WS_ROOM），簽章交給系統 openssl。
系統 python3 是 3.9，不裝任何套件。
"""
import base64, glob, json, os, re, socket, subprocess, sys, tempfile, time
from datetime import datetime, timedelta
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ENV = os.path.expanduser('~/Library/Scripts/dora.env')
LOG_ROOT = os.path.expanduser('~/.claude/projects')
KEEP_DAYS = 120        # 每日加總留多久
KEEP_SESSIONS = 400    # 每次工作明細最多留幾筆（最新的）
TITLE_LEN = 30

TYPES = ['影片剪輯', '輪播', '會議分析', '簡報', '其他']
TAGS = {'影片': '影片剪輯', '剪輯': '影片剪輯', '輪播': '輪播', '會議': '會議分析',
        '簡報': '簡報', '其他': '其他'}
KEYWORDS = {
    '影片剪輯': ['影片', '剪輯', '短影音', 'reels', 'reel', '動畫', '配音', '字幕', '口白',
              'ffmpeg', 'hyperframes', 'remotion', 'ai-editor', 'video', '9:16', '渲染'],
    '輪播':   ['輪播', 'carousel', '圖卡', 'heyen-cards', '貼文圖', '封面圖'],
    '會議分析': ['會議', '逐字稿', '會議記錄', '會議報告', 'meeting', 'transcribe', '錄音'],
    '簡報':   ['簡報', '提案', 'pptx', 'slides', 'keynote', 'deck', '投影片'],
}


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
    with urlopen(Request('https://oauth2.googleapis.com/token', data=body, method='POST'), timeout=15) as r:
        return json.loads(r.read())['access_token']


def local_day(ts):
    """'2026-12-24T08:31:35.381Z' → 這台電腦時區的 '2026-12-24'"""
    try:
        t = datetime.strptime(ts[:19], '%Y-%m-%dT%H:%M:%S')
    except (TypeError, ValueError):
        return None
    epoch = (t - datetime(1970, 1, 1)).total_seconds()
    return time.strftime('%Y-%m-%d', time.localtime(epoch))


def prompt_text(msg):
    """取出使用者真的打的字（跳過工具結果與系統插入的 <...> 標記）"""
    c = msg.get('content') if isinstance(msg, dict) else None
    parts = []
    if isinstance(c, str):
        parts.append(c)
    elif isinstance(c, list):
        for b in c:
            if isinstance(b, dict) and b.get('type') == 'text':
                parts.append(b.get('text', ''))
    out = []
    for p in parts:
        p = p.strip()
        if not p or p.startswith('<') or p.startswith('[Request interrupted') or p.startswith('Caveat:'):
            continue
        out.append(p)
    return '\n'.join(out)


def classify(texts, cwd):
    first = texts[0] if texts else ''
    m = re.match(r'\s*[【\[]\s*(影片|剪輯|輪播|會議|簡報|其他)\s*[】\]]', first)
    if m:
        return TAGS[m.group(1)]
    blob = ('\n'.join(texts[:3]) + '\n' + (cwd or '')).lower()
    best, score = '其他', 0
    for k in TYPES[:-1]:
        s = sum(blob.count(w.lower()) for w in KEYWORDS[k])
        if s > score:
            best, score = k, s
    return best


def scan():
    sessions = {}   # sid → dict
    seen = {}       # (sid, msgid) → usage 取最大值（同一則回覆會分好幾行寫，用量重複）
    files = glob.glob(os.path.join(LOG_ROOT, '**', '*.jsonl'), recursive=True)
    for path in files:
        stem = os.path.splitext(os.path.basename(path))[0]
        try:
            fh = open(path, encoding='utf-8', errors='replace')
        except OSError:
            continue
        with fh:
            for line in fh:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(e, dict):
                    continue
                sid = e.get('sessionId') or stem
                s = sessions.setdefault(sid, {'texts': [], 'summary': '', 'cwd': '', 'first': None,
                                              'model': {}, 'days': {}})
                if e.get('type') == 'summary' and e.get('summary'):
                    s['summary'] = e['summary']
                    continue
                ts = e.get('timestamp')
                if ts and (s['first'] is None or ts < s['first']):
                    s['first'] = ts
                if ts and (s.get('last') is None or ts > s['last']):
                    s['last'] = ts
                if e.get('cwd') and not s['cwd']:
                    s['cwd'] = e['cwd']
                if e.get('type') == 'user' and not e.get('isSidechain') and not e.get('isMeta'):
                    t = prompt_text(e.get('message'))
                    if t and len(s['texts']) < 3:
                        s['texts'].append(t)
                msg = e.get('message')
                if e.get('type') != 'assistant' or not isinstance(msg, dict):
                    continue
                u = msg.get('usage')
                if not isinstance(u, dict):
                    continue
                key = (sid, msg.get('id') or e.get('requestId') or e.get('uuid'))
                cur = {'i': int(u.get('input_tokens') or 0), 'o': int(u.get('output_tokens') or 0),
                       'cw': int(u.get('cache_creation_input_tokens') or 0),
                       'cr': int(u.get('cache_read_input_tokens') or 0)}
                prev = seen.get(key)
                day = local_day(ts) or local_day(s['first'] or '')
                if prev:
                    delta = {k: max(cur[k] - prev['u'][k], 0) for k in cur}
                    prev['u'] = {k: max(cur[k], prev['u'][k]) for k in cur}
                    day = prev['day']
                else:
                    delta = cur
                    seen[key] = {'u': cur, 'day': day}
                    if msg.get('model') and not msg['model'].startswith('<'):
                        s['model'][msg['model']] = s['model'].get(msg['model'], 0) + 1
                if not day:
                    continue
                d = s['days'].setdefault(day, {'i': 0, 'o': 0, 'cw': 0, 'cr': 0})
                for k in delta:
                    d[k] += delta[k]
    return sessions


def build(sessions):
    cutoff = (datetime.now() - timedelta(days=KEEP_DAYS)).strftime('%Y-%m-%d')
    days, rows = {}, []
    for sid, s in sessions.items():
        tot = {'i': 0, 'o': 0, 'cw': 0, 'cr': 0}
        for v in s['days'].values():
            for k in tot:
                tot[k] += v[k]
        if not any(tot.values()):
            continue
        kind = classify(s['texts'], s['cwd'])
        for day, v in s['days'].items():
            if day < cutoff:
                continue
            slot = days.setdefault(day, {}).setdefault(kind, {'i': 0, 'o': 0, 'cw': 0, 'cr': 0, 'n': 0})
            for k in ('i', 'o', 'cw', 'cr'):
                slot[k] += v[k]
            slot['n'] += 1
        title = (s['summary'] or (s['texts'][0] if s['texts'] else '') or os.path.basename(s['cwd'] or '') or '（沒有標題）')
        title = re.sub(r'\s+', ' ', re.sub(r'^\s*[【\[][^】\]]{1,4}[】\]]\s*', '', title)).strip()[:TITLE_LEN]
        model = max(s['model'], key=s['model'].get) if s['model'] else ''
        rows.append(dict(d=local_day(s['first'] or '') or min(s['days']),
                         l=local_day(s.get('last') or '') or max(s['days']), t=title, k=kind,
                         m=model.replace('claude-', ''), **tot))
    rows.sort(key=lambda r: r['l'], reverse=True)
    rows = [r for r in rows if r['l'] >= cutoff][:KEEP_SESSIONS]
    return {'updated': datetime.now().astimezone().isoformat(timespec='seconds'),
            'host': socket.gethostname().split('.')[0],
            'days': days,
            'sessions': {f'{i:03d}': r for i, r in enumerate(rows)}}


def machine_key():
    h = socket.gethostname().split('.')[0] or 'mac'
    return re.sub(r'[.$#\[\]/\s]', '_', h)[:40]


def main():
    dry = '--dry' in sys.argv
    if not os.path.isdir(LOG_ROOT):
        sys.exit(f'找不到 Claude Code 紀錄資料夾：{LOG_ROOT}')
    data = build(scan())
    summary = {}
    for day in data['days'].values():
        for k, v in day.items():
            summary[k] = summary.get(k, 0) + v['i'] + v['o'] + v['cw']
    print(f"{len(data['sessions'])} 次工作｜近 {KEEP_DAYS} 天新處理 token（輸入＋快取寫入＋輸出）：")
    for k in TYPES:
        print(f'  {k}：{summary.get(k, 0):,}')
    if dry:
        return
    cfg = load_env()
    key, db, room = cfg.get('WS_SA_KEY', ''), cfg.get('WS_DB_URL', '').rstrip('/'), cfg.get('WS_ROOM', '')
    if not (key and db and room and os.path.exists(key)):
        sys.exit('讀不到工作台設定（WS_SA_KEY / WS_DB_URL / WS_ROOM），請檢查 ~/Library/Scripts/dora.env')
    tok = ws_token(key)
    url = f'{db}/{room}/usage/machines/{machine_key()}.json'
    req = Request(url, data=json.dumps(data, ensure_ascii=False).encode(), method='PUT',
                  headers={'Authorization': f'Bearer {tok}', 'Content-Type': 'application/json'})
    with urlopen(req, timeout=30) as r:
        r.read()
    print('已同步到工作台（AI 用量）。')


if __name__ == '__main__':
    main()
