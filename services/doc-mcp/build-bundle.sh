#!/bin/bash
# doc-mcp Stdio MCP Bundle（Python/uv）：read_url 工具（原 parse_document，2026-12-11 按动作命名规范改名）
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
description = "Read and parse content from external URLs (read_url)"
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
  "description": "读取外部网址内容（read_url，原 parse_document）",
  "server": {
    "type": "uv",
    "entry_point": "stdio.py"
  },
  "tools": [
    {
      "name": "read_url",
      "description": "读取外部网址的内容并解析成纯文本（网页 html 及文档型 URL）。平台附件/产物用 read_attachment，勿用本工具。"
    }
  ]
}
EOF

cd "$WORK"
zip -q -r doc-parser-bundle.zip manifest.json pyproject.toml uv.lock stdio.py ssrf.py document_parsing/
mv -f doc-parser-bundle.zip "$REPO/dist/"
echo "✅ dist/doc-parser-bundle.zip（$(du -h $REPO/dist/doc-parser-bundle.zip | cut -f1)）"
