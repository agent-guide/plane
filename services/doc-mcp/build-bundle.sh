#!/bin/bash
# doc-mcp Stdio MCP Bundle（Python/uv）：parse_document 工具
# 产出 dist/doc-parser-bundle.zip（含 pyproject.toml + stdio.py + document_parsing + ssrf）
set -euo pipefail
cd "$(dirname "$0")"
REPO="$PWD"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# 源文件
cp stdio.py "$WORK/stdio.py"
cp ssrf.py "$WORK/ssrf.py"
cp -r ../../packages/document-parsing/document_parsing "$WORK/document_parsing"
rm -rf "$WORK/document_parsing/__pycache__"

# pyproject.toml（uv 运行时必须；依赖对齐 requirements.txt）
cat > "$WORK/pyproject.toml" << 'EOF'
[project]
name = "doc-mcp-bundle"
version = "0.1.0"
description = "Document parsing MCP tool (parse_document)"
requires-python = ">=3.12"
dependencies = [
    "pypdf==7.0.1",
    "python-docx==1.2.0",
    "openpyxl==3.1.2",
    "python-pptx==1.0.2",
    "olefile==0.47",
]
EOF

# 生成 uv.lock（锁定依赖 → agwmngr preinstall:"uv" 预热生效；否则 uv run 运行时现装超时）
cd "$WORK"
uv lock

# manifest.json
cat > "$WORK/manifest.json" << 'EOF'
{
  "manifest_version": "1.0",
  "name": "doc-parser",
  "description": "文档解析工具（pdf/docx/xlsx/pptx 等）",
  "server": {
    "type": "uv",
    "entry_point": "stdio.py"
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
zip -q -r doc-parser-bundle.zip manifest.json pyproject.toml uv.lock stdio.py ssrf.py document_parsing/
mv -f doc-parser-bundle.zip "$REPO/dist/"
echo "✅ dist/doc-parser-bundle.zip（$(du -h $REPO/dist/doc-parser-bundle.zip | cut -f1)）"
