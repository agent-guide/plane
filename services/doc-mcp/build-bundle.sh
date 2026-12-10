#!/bin/bash
# doc-mcp Stdio MCP Bundle（Python 预打包）：parse_document 工具
# 依赖以 manylinux 轮子预打包进 bundle（vendor/），网关部署时不再现场下载。
# 对比旧 uv 方案：uv 现场装依赖 → 现在 build 期一次下载、打成轮子随 bundle 上传。
#
# 目标平台须与网关一致（Ubuntu x86_64 + Python 3.14），否则 .so 不匹配起不来。
# 可用环境变量覆盖：DOC_PARSER_PY_VER / DOC_PARSER_PLATFORM。
set -euo pipefail
cd "$(dirname "$0")"
REPO="$PWD"

PY_VER="${DOC_PARSER_PY_VER:-3.14}"
PLATFORM="${DOC_PARSER_PLATFORM:-x86_64-unknown-linux-gnu}"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# 源文件（document_parsing 单一权威源，ssrf 防护）
cp stdio.py "$WORK/stdio.py"
cp ssrf.py "$WORK/ssrf.py"
cp -r ../../packages/document-parsing/document_parsing "$WORK/document_parsing"

# 依赖预打包：manylinux 轮子解包进 vendor/（python 类型用 PYTHONPATH 指向它）
# --only-binary :all: 只取预编译轮子（原生依赖 lxml/pillow 不现场源码构建）
uv pip install --target "$WORK/vendor" \
  --python-platform "$PLATFORM" \
  --python-version "$PY_VER" \
  --only-binary :all: \
  "pypdf==7.0.1" "python-docx==1.2.0" "openpyxl==3.1.2" "python-pptx==1.0.2" "olefile==0.47"

# manifest.json（python 类型：网关系统 python 跑 stdio.py，PYTHONPATH 指向 vendor）
cat > "$WORK/manifest.json" << 'EOF'
{
  "manifest_version": "1.0",
  "name": "doc-parser",
  "description": "文档解析工具（pdf/docx/xlsx/pptx 等）",
  "server": {
    "type": "python",
    "entry_point": "stdio.py",
    "mcp_config": {
      "env": {
        "PYTHONPATH": "${__dirname}/vendor"
      }
    }
  },
  "tools": [
    {
      "name": "parse_document",
      "description": "解析文档内容（pdf/docx/xlsx/pptx/txt 等），返回提取的文本。支持 base64 文件内容或公网 URL 两种输入方式。"
    }
  ]
}
EOF

cd "$WORK"
zip -q -r doc-parser-bundle.zip manifest.json stdio.py ssrf.py document_parsing/ vendor/
mv -f doc-parser-bundle.zip "$REPO/dist/"
echo "✅ dist/doc-parser-bundle.zip（$(du -h "$REPO/dist/doc-parser-bundle.zip" | cut -f1)）"
