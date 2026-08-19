#!/usr/bin/env bash
# 在客户端机器上执行: 一键接入 ai-engineering-brain
# 用法: ./setup-claude.sh <服务器地址> <API Key>
# 例:   ./setup-claude.sh http://192.168.1.10:8000 a1b2c3...
set -euo pipefail

SERVER=${1:?用法: ./setup-claude.sh <服务器地址> <API Key>}
KEY=${2:?用法: ./setup-claude.sh <服务器地址> <API Key>}

command -v claude >/dev/null || { echo "错误: 未安装 Claude Code"; exit 1; }

claude mcp add --transport http aeb "$SERVER/mcp" --header "Authorization: Bearer $KEY"

echo "接入完成。记得把 claude/CLAUDE.md 复制到你的项目根目录。"
