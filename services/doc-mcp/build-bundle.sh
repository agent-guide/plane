#!/bin/bash
# doc-mcp Stdio MCP Bundle（Python/uv）：read_url 工具（原 parse_document，2026-12-11 按动作命名规范改名）
# 产出 dist/doc-parser-bundle.zip（manifest.json + pyproject.toml + stdio.py/server.py + document_parsing + ssrf）
set -euo pipefail
cd "$(dirname "$0")"
REPO="$PWD"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# 源文件（stdio.py 复用 server.py 的 handle_message/TOOLS，两个入口必须同包交付）
cp server.py "$WORK/server.py"
cp stdio.py "$WORK/stdio.py"
cp ssrf.py "$WORK/ssrf.py"
# manifest.json 是源文件（与 server.py TOOLS 由契约测试锁定，防再次漂移）
cp manifest.json "$WORK/manifest.json"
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
    "xlrd==2.0.2",
    "python-pptx==1.0.2",
    "olefile==0.47",
]
EOF

# 生成 uv.lock（锁定依赖 → agwmngr preinstall:"uv" 预热生效；否则 uv run 运行时现装超时）
cd "$WORK"
uv lock

cd "$WORK"
zip -q -r doc-parser-bundle.zip manifest.json pyproject.toml uv.lock stdio.py server.py ssrf.py document_parsing/
mv -f doc-parser-bundle.zip "$REPO/dist/"
echo "✅ dist/doc-parser-bundle.zip（$(du -h $REPO/dist/doc-parser-bundle.zip | cut -f1)）"
