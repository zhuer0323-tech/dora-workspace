#!/usr/bin/env python3
"""讀工作台「今天」的狀況（唯讀），給 /morning skill 用。

列出：拖到的、今天要做的、進行中、接下來三天、走期內的客戶、今天要廣告回報的客戶。
連線與金鑰沿用 dora-ws-clients.py（~/Library/Scripts/dora.env），不寫入任何資料。

用法：python3 scripts/dora-ws-today.py
"""
import importlib.util, json, os, sys
from datetime import date, timedelta
from urllib.request import Request, urlopen

_spec = importlib.util.spec_from_file_location(
    'wsc', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'dora-ws-clients.py'))
wsc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wsc)

PRIO = {'today': (1, '今日須完成'), 'priority': (2, '優先完成'),
        'scheduled': (3, '需在指定時間完成'), 'daily': (4, '日常任務')}


def ws_get(path, cfg, tok):
    db, room = cfg['WS_DB_URL'].rstrip('/'), cfg['WS_ROOM']
    req = Request(f'{db}/{room}/{path}.json', headers={'Authorization': f'Bearer {tok}'})
    with urlopen(req, timeout=15) as r:
        return json.loads(r.read()) or {}


def main():
    cfg = wsc.load_env()
    if not all(cfg.get(k) for k in ('WS_SA_KEY', 'WS_DB_URL', 'WS_ROOM')) \
            or not os.path.exists(cfg['WS_SA_KEY']):
        sys.exit('讀不到工作台設定（WS_SA_KEY / WS_DB_URL / WS_ROOM），請檢查 ~/Library/Scripts/dora.env')
    tok = wsc.ws_token(cfg['WS_SA_KEY'])
    tasks = ws_get('tasks', cfg, tok)
    clients = ws_get('clients', cfg, tok)

    today = date.today()
    t0, t3 = today.isoformat(), (today + timedelta(days=3)).isoformat()

    def label(cid):
        c = clients.get(cid) if cid else None
        n = ((c.get('short') or c.get('name') or '').strip()) if isinstance(c, dict) else ''
        return f'[{n}] ' if n else ''

    groups = {'overdue': [], 'today': [], 'doing': [], 'soon': []}
    for t in tasks.values():
        if not isinstance(t, dict) or not (t.get('name') or '').strip():
            continue
        if t.get('repeat') and t.get('repeat') != 'none':   # 每日例行不列，跟 8:30 早報一致
            continue
        if t.get('status') == 'done':
            continue
        due = (t.get('due') or '').strip()
        o, ptxt = PRIO.get(t.get('prio'), (9, ''))
        row = (o, due, f"{label(t.get('client'))}{t['name'].strip()}"
               + (f"（到期 {due[5:]}）" if due else '') + (f"｜{ptxt}" if ptxt else ''))
        if due and due < t0:
            groups['overdue'].append(row)
        elif due == t0:
            groups['today'].append(row)
        elif t.get('status') == 'doing':
            groups['doing'].append(row)
        elif due and due <= t3:
            groups['soon'].append(row)

    titles = {'overdue': '拖到的（到期日已過、還沒完成）', 'today': '今天到期',
              'doing': '進行中（還沒到期）', 'soon': '接下來三天到期'}
    print(f'== 工作台 {t0}（週{"一二三四五六日"[today.weekday()]}）==')
    for k, title in titles.items():
        rows = sorted(groups[k], key=lambda r: (r[0], r[1]))
        print(f'\n## {title}：{len(rows)} 件')
        for r in rows:
            print(f'- {r[2]}')

    running, report = [], []
    wd = str(today.isoweekday())
    for c in clients.values():
        if not isinstance(c, dict) or not c.get('active'):
            continue
        n = c.get('short') or c.get('name') or ''
        r = wsc.current_run(c)
        if r and (r.get('start') or '') <= t0 <= (r.get('end') or '9999'):
            running.append(f"- {n}：第 {r.get('no', '?')} 期 {r.get('start', '?')}～{r.get('end', '?')}")
        if wsc.wk_of(c) == wd:
            report.append(f'- {n}')
    print(f'\n## 走期內的客戶：{len(running)} 家')
    print('\n'.join(running))
    print(f'\n## 今天要廣告回報：{len(report)} 家')
    print('\n'.join(report))


if __name__ == '__main__':
    main()
