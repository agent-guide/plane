#!/bin/bash
# platform-tools-mcp Stdio MCP Bundle：三个工具
# （request_human_input + read_attachment + read_supplements + upload_file）
#
# 工具进程由网关 hostd 以 env -i 空白环境启动——进程 env 唯一来源是本
# manifest 的 server.mcp_config.env（12-07 与同事定案：按当前设计走）。
# 因此 plane 内网地址与内部令牌须在构建时注入：
#
#   PLANE_INTERNAL_BASE=http://plane-api:8000 \
#   ORCHESTRATION_INTERNAL_TOKEN=<内部令牌> \
#   bash build-bundle.sh
#
# 两值缺一构建失败（fail-loud，不打进空值产出废包）。
# 注意：ORCHESTRATION_INTERNAL_TOKEN 会固化进 zip——轮换令牌须重打重传。
set -euo pipefail
cd "$(dirname "$0")"
REPO="$PWD"

: "${PLANE_INTERNAL_BASE:?须设置 PLANE_INTERNAL_BASE（plane-api 内网地址，如 http://plane-api:8000）}"
: "${ORCHESTRATION_INTERNAL_TOKEN:?须设置 ORCHESTRATION_INTERNAL_TOKEN（与 plane-api env 同值）}"

npx esbuild stdio.ts --bundle --platform=node --target=node20 --format=esm --outfile=dist/stdio.mjs >/dev/null

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cp dist/stdio.mjs "$WORK/stdio.mjs"
cat > "$WORK/manifest.json" << EOF
{
  "manifest_version": "1.0",
  "name": "platform-tools",
  "description": "平台工具：请求人工输入（登记即返回）+ 读取附件产物 + 读取用户补充 + 上传产出文件",
  "server": {
    "type": "node",
    "entry_point": "stdio.mjs",
    "mcp_config": {
      "env": {
        "PLANE_INTERNAL_BASE": "${PLANE_INTERNAL_BASE}",
        "ORCHESTRATION_INTERNAL_TOKEN": "${ORCHESTRATION_INTERNAL_TOKEN}"
      }
    }
  },
  "tools": [
    {
      "name": "request_human_input",
      "description": "向用户提出问题并登记求助。当任务缺少必要信息、需要用户确认或做出决策时调用。调用后立即返回并结束本轮；用户答复后平台会带着答复和你的进度重新启动任务。"
    },
    {
      "name": "read_attachment",
      "description": "读取任务附件与节点产物的内容（解析后的文本）。附件清单/产物清单中的 file_id 即参数，原样复制；长文件用 offset 分段读取。仅用于平台附件/产物——外部网址请用 read_url。"
    },
    {
      "name": "read_supplements",
      "description": "读取用户在任务执行期间补充的资料快照（评论/附件）。每个主要阶段完成后调用一次；返回 hasNew=false 表示无新增，立即继续既定流程，不要轮询等待。"
    },
    {
      "name": "upload_file",
      "description": "上传生成的文件供用户下载。文本类文件（csv/txt/md/json/xml/html 等）传明文内容；需要 Excel 时传 format=xlsx、content 传 CSV 文本，平台生成真正的 Excel。上传成功后在回复中提及文件名即可，用户可在卡片附件区下载；上传失败时把内容以文本形式直接输出。"
    }
  ]
}
EOF

cd "$WORK"
zip -q platform-tools-bundle.zip manifest.json stdio.mjs
mv -f platform-tools-bundle.zip "$REPO/dist/"
echo "✅ dist/platform-tools-bundle.zip"
