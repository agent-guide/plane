#!/bin/bash
# 打 Stdio MCP Bundle（2026-12 工具本地化）：dist/stdio.mjs + manifest.json → dist/url-reader-bundle.zip
# 产物上传管理端「租户→工具→本地工具包(StdioMCP)」，网关按 stdio 拉起。
# manifest 契约：agwmngr lib/mcp-bundle.ts（server.type=node + entry_point 包内文件）。
set -euo pipefail
cd "$(dirname "$0")"

npx esbuild stdio.ts --bundle --platform=node --target=node20 --format=esm --outfile=dist/stdio.mjs >/dev/null

REPO="$PWD"  # cd WORK 前固定（之后 $0 相对路径失效）
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cp dist/stdio.mjs "$WORK/stdio.mjs"
cat > "$WORK/manifest.json" <<'EOF'
{
  "manifest_version": "1.0",
  "name": "url-reader",
  "description": "读取网页正文（url_reader 工具）——agent 按消息中的 http/https 链接调用",
  "server": {
    "type": "node",
    "entry_point": "stdio.mjs"
  },
  "tools": [
    {
      "name": "url_reader",
      "description": "读取一个 http/https 网页的文本内容（HTML 会抽正文、去脚本样式）。仅当用户消息里明确给出了 http/https 链接地址时才调用；用户上传的附件内容已解析注入消息，直接使用，不要对附件调用本工具。内网地址会被安全策略拒绝。"
    }
  ]
}
EOF

cd "$WORK"
zip -q url-reader-bundle.zip manifest.json stdio.mjs

mv -f url-reader-bundle.zip "$REPO/dist/"
echo "✅ dist/url-reader-bundle.zip（$(unzip -l "$REPO/dist/url-reader-bundle.zip" | tail -1 | awk '{print $1}') bytes）"
