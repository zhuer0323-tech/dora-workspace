#!/usr/bin/env python3
"""禾言圖卡做圖前檢查（2026-12-25）：文字有沒有超出卡片、單行的字有沒有被擠成兩行、角色有沒有蓋到字、每頁有沒有角色。
用法：python3 scripts/heyen-card-check.py [html 路徑]；沒問題印 OK（回傳 0），有問題逐條列出（回傳 1）。
不改任何檔案、不連網（圖檔網址換成本機的來量）。"""
import glob, html, json, os, re, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CARDS = os.path.join(ROOT, '100_Todo', 'projects', 'heyen-cards')
BASE = 'https://zhuer0323-tech.github.io/dora-workspace/heyen-cards/'

JS = r"""
window.addEventListener('load', async () => {
  await document.fonts.ready;
  const out = [], cards = [...document.querySelectorAll('.card')];
  const rects = el => { const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT), a = [];   // 只量文字本身，不量區塊
    while (w.nextNode()) { if (!w.currentNode.data.trim()) continue;
      const r = document.createRange(); r.selectNodeContents(w.currentNode); a.push(...r.getClientRects()); }
    return a.filter(x => x.width > 2 && x.height > 2); };
  const lines = el => { const ys = []; rects(el).forEach(r => { const m = (r.top + r.bottom) / 2;
    if (!ys.some(y => Math.abs(y - m) < r.height * .5)) ys.push(m); }); return ys.length; };
  if (cards.length !== 1 && (cards.length < 5 || cards.length > 6)) out.push(`共 ${cards.length} 頁，輪播應該是 5～6 頁`);
  cards.forEach((c, i) => {
    const n = 'P' + (i + 1), paper = c.querySelector('.paper'), box = paper.getBoundingClientRect();
    if (c.dataset.documentRole !== 'page') out.push(n + ' 少了 data-document-role="page"');
    if (paper.scrollHeight > paper.clientHeight + 2) out.push(n + ' 內容超出卡片下緣，字太多');
    const text = [...paper.querySelectorAll('h1,h2,.big,.quote,.sub,.t,.d,.foot,.readmore,.l1,.l2')];
    text.forEach(el => {
      const s = el.textContent.trim().replace(/\s+/g, ' ').slice(0, 20);
      if (rects(el).some(r => r.right > box.right - 20 || r.bottom > box.bottom || r.left < box.left)) out.push(`${n}「${s}」超出卡片`);
      if (el.matches('h1,h2,.big')) {
        const want = el.querySelectorAll('br').length + 1;
        if (lines(el) > want) out.push(`${n} 主標「${s}」被擠成 ${lines(el)} 行，字級調小或自己斷行`);
      } else if (el.matches('.t,.d,.foot,.readmore,.l1,.l2') && lines(el) > 1) out.push(`${n}「${s}」被擠成兩行`);
    });
    c.querySelectorAll('.flag,.bpill').forEach(el => { if (lines(el) > 1) out.push(`${n}「${el.textContent.trim()}」被擠成兩行`); });
    const pics = [...c.querySelectorAll('.pic img')];
    if (!pics.length) out.push(n + ' 沒有角色');
    pics.forEach(im => {
      if (!im.naturalWidth) return out.push(`${n} 角色圖檔找不到：${im.getAttribute('src').split('/').pop()}`);
      const b = im.getBoundingClientRect(), cv = document.createElement('canvas');
      if (b.top < c.getBoundingClientRect().top || b.right > c.getBoundingClientRect().right || b.bottom > box.bottom + 2) out.push(n + ' 角色超出卡片');
      [...text, ...c.querySelectorAll('.flag,.bpill,.sticker')].forEach(el => {
        const pad = b.width * .06;
        if (rects(el).some(r => r.right > b.left + pad && r.left < b.right - pad && r.bottom > b.top + 6 && r.top < b.bottom - 6))
          out.push(`${n} 角色蓋到「${el.textContent.trim().replace(/\s+/g, ' ').slice(0, 14)}」`);
      });
    });
  });
  const pre = document.createElement('pre'); pre.id = 'ckout'; pre.textContent = JSON.stringify(out); document.body.append(pre);
});
"""


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(CARDS, 'index.html')
    src = open(path, encoding='utf-8').read()
    probs = [f'圖片要用絕對網址：{s}' for s in re.findall(r'<img[^>]+src="([^"]+)"', src) if not s.startswith('https://')]
    chars = re.findall(r'chars/((?:host|mascot)[\w-]*)\.png', src)
    probs += [f'同一篇重複用了角色 {c}，換一個動作' for c in sorted(set(chars)) if chars.count(c) > 1]
    local = src.replace(BASE, 'file://' + CARDS + '/')
    local = local.replace('<head>', f'<head><base href="file://{CARDS}/"><script>{JS}</script>', 1)
    chrome = (['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'] + sorted(glob.glob(os.path.expanduser(
        '~/Library/Caches/ms-playwright/chromium-*/chrome-mac-arm64/*.app/Contents/MacOS/*')), reverse=True))
    chrome = next((c for c in chrome if os.path.exists(c)), None)
    if not chrome:
        print('找不到 Chrome，這次沒有檢查'); return 2
    with tempfile.TemporaryDirectory() as tmp:
        fp = os.path.join(tmp, 'check.html')
        with open(fp, 'w', encoding='utf-8') as f:
            f.write(local)
        out = subprocess.run([chrome, '--headless', '--disable-gpu', '--allow-file-access-from-files', '--no-first-run',
                              f'--user-data-dir={tmp}/p', '--window-size=1080,1350', '--virtual-time-budget=10000',
                              '--dump-dom', 'file://' + fp], capture_output=True, text=True, timeout=90).stdout
    m = re.search(r'<pre id="ckout">(.*?)</pre>', out, re.S)
    if not m:
        print('檢查程式沒有跑完，這次沒有結果'); return 2
    probs += json.loads(html.unescape(m.group(1)))
    print('\n'.join(['有 %d 個問題：' % len(probs)] + ['- ' + p for p in probs]) if probs else 'OK')
    return 1 if probs else 0


if __name__ == '__main__':
    sys.exit(main())
