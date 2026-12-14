#!/bin/bash
# 共用 LINE 推播腳本：把文字檔內容推播到朱兒的 LINE（Dora賺錢小能手）
# 用法：dora-line-push.sh <文字檔路徑> [對象ID]
# 對象ID 不給就推給朱兒本人；給群組編號（C 開頭）就推進那個群組（機器人要先被邀進群組）
# 第三個參數給 userId（U 開頭，多個用逗號隔開）：訊息最前面 @ 這些人（群組才有效）
# 憑證：LINE_PUSH_TOKEN、LINE_USER_ID 讀環境變數（存於 ~/.claude/settings.json env 區塊）

set -euo pipefail

FILE="${1:?用法: dora-line-push.sh <文字檔路徑> [對象ID] [要@的userId]}"
[ -f "$FILE" ] || { echo "找不到檔案：$FILE" >&2; exit 1; }
: "${LINE_PUSH_TOKEN:?缺少 LINE_PUSH_TOKEN 環境變數}"
: "${LINE_USER_ID:?缺少 LINE_USER_ID 環境變數}"
TO="${2:-$LINE_USER_ID}"

MENTION="${3:-}"
# 有要 @ 人就改用 textV2：開頭放 {m0} {m1}…，內文裡的大括號要改成兩個才不會被當成代號
MSG_JSON=$(python3 -c '
import json, sys
text = open(sys.argv[1]).read()
ids = [u for u in sys.argv[2].split(",") if u.strip()]
if not ids:
    print(json.dumps({"type": "text", "text": text}, ensure_ascii=False)); sys.exit()
body = text.replace("{", "{{").replace("}", "}}")
head = " ".join("{m%d}" % i for i in range(len(ids)))
sub = {"m%d" % i: {"type": "mention", "mentionee": {"type": "user", "userId": u.strip()}} for i, u in enumerate(ids)}
print(json.dumps({"type": "textV2", "text": head + "\n" + body, "substitution": sub}, ensure_ascii=False))
' "$FILE" "$MENTION")

HTTP_CODE=$(curl -s -o /tmp/dora_line_push_resp.txt -w "%{http_code}" -X POST 'https://api.line.me/v2/bot/message/push' \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $LINE_PUSH_TOKEN" \
  -d "{\"to\":\"$TO\",\"messages\":[$MSG_JSON]}")

if [ "$HTTP_CODE" = "200" ]; then
  echo "推播成功"
else
  echo "推播失敗（HTTP ${HTTP_CODE}）：$(cat /tmp/dora_line_push_resp.txt)" >&2
  exit 1
fi
