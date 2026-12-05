#!/bin/bash
# platform-tools-mcp Stdio MCP Bundle：两个工具（request_human_input + request_supplements）
set -euo pipefail
cd "$(dirname "$0")"
REPO="$PWD"

npx esbuild stdio.ts --bundle --platform=node --target=node20 --format=esm --outfile=dist/stdio.mjs >/dev/null

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cp dist/stdio.mjs "$WORK/stdio.mjs"
cat > "$WORK/manifest.json" << 'EOF'
{
  "manifest_version": "1.0",
  "name": "platform-tools",
  "description": "平台工具：请求人工输入（阻塞等待）+ 请求补充资料",
  "server": {
    "type": "node",
    "entry_point": "stdio.mjs"
  },
  "tools": [
    {
      "name": "request_human_input",
      "description": "向用户提出问题并阻塞等待回复。当任务缺少必要信息、需要用户确认或做出决策时调用。调用后流程会暂停等待用户回复，回复后自动继续。"
    },
    {
      "name": "request_supplements",
      "description": "请求用户补充资料（附件、说明等）。当现有信息不足以完成任务、需要额外文件或数据时调用。"
    }
  ]
}
EOF

cd "$WORK"
zip -q platform-tools-bundle.zip manifest.json stdio.mjs
mv -f platform-tools-bundle.zip "$REPO/dist/"
echo "✅ dist/platform-tools-bundle.zip"
