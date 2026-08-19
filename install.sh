#!/usr/bin/env bash
# ai-engineering-brain 一键安装 (Linux/macOS)
set -euo pipefail
cd "$(dirname "$0")"

echo "==> 检查依赖"
command -v docker >/dev/null || { echo "错误: 未安装 docker"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "错误: docker compose 不可用"; exit 1; }

if [ ! -f .env ]; then cp .env.example .env; fi
gen() { openssl rand -hex 24 2>/dev/null || head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
gen_fernet() { python3 - <<'PY'
import base64, secrets
print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())
PY
}
set_env() {
  if grep -q "^$1=$" .env 2>/dev/null; then
    sed -i.bak "s|^$1=$|$1=$2|" .env && rm -f .env.bak
  elif ! grep -q "^$1=" .env 2>/dev/null; then
    echo "$1=$2" >> .env
  fi
}
set_env_force() {
  if grep -q "^$1=" .env 2>/dev/null; then
    sed -i.bak "s|^$1=.*|$1=$2|" .env && rm -f .env.bak
  else
    echo "$1=$2" >> .env
  fi
}
get_env() { grep -E "^$1=" .env 2>/dev/null | head -n1 | cut -d= -f2-; }

set_env POSTGRES_PASSWORD "$(gen)"
set_env ADMIN_KEY "$(gen)"
set_env API_KEYS "$(gen):admin"

if [ -n "$(get_env MCP_KEY_ENCRYPTION_KEY)" ]; then
  echo "MCP Key 加密密钥已存在，保持不变。"
else
  read -r -p "请输入 MCP Key 加密密钥（直接回车自动随机生成）: " supplied_fernet
  supplied_fernet=${supplied_fernet:-$(gen_fernet)}
  set_env MCP_KEY_ENCRYPTION_KEY "$supplied_fernet"
  unset supplied_fernet
fi

bootstrap_user=$(get_env ADMIN_BOOTSTRAP_USER)
bootstrap_user=${bootstrap_user:-admin}
if [ -z "$(get_env ADMIN_BOOTSTRAP_PASSWORD)" ]; then
  read -r -p "Admin 初始用户名（直接回车使用 ${bootstrap_user}）: " input_user
  bootstrap_user=${input_user:-$bootstrap_user}
  read -r -s -p "Admin 初始密码（直接回车自动随机生成）: " bootstrap_password
  echo
  if [ -z "$bootstrap_password" ]; then bootstrap_password=$(gen); generated_password=1; else generated_password=0; fi
  set_env_force ADMIN_BOOTSTRAP_USER "$bootstrap_user"
  set_env_force ADMIN_BOOTSTRAP_PASSWORD "$bootstrap_password"
else
  generated_password=0
fi

cat <<'NOTICE'

首次启动提示：
- 将下载 embedding/BM25 模型，首次启动可能需要较长时间和较大磁盘空间。
- 如果无法访问 Hugging Face，请在 .env 填写 KB_HTTP_PROXY / KB_HTTPS_PROXY。
- bge-reranker 模型较大，可设置 RERANKER_ENABLED=0，使用 RRF fallback。
NOTICE

echo "==> 构建并启动服务"
docker compose up -d --build

echo "==> 等待 gateway 和知识库就绪"
for i in $(seq 1 90); do
  gateway_ok=0; kb_ok=0
  curl -sf http://localhost:8000/healthz >/dev/null 2>&1 && gateway_ok=1 || true
  docker compose ps --status running --services | grep -qx kb-mcp && kb_ok=1 || true
  [ "$gateway_ok" = 1 ] && [ "$kb_ok" = 1 ] && break
  sleep 2
done
curl -sf http://localhost:8000/healthz >/dev/null || { echo "错误: gateway 未就绪，查看: docker compose logs gateway"; exit 1; }

LAN_IP=$(hostname -I 2>/dev/null | awk '{print $1}')
LAN_IP=${LAN_IP:-127.0.0.1}
echo
if [ "${generated_password:-0}" = 1 ]; then
  echo "Admin 初始账户已生成："
  echo "  用户名: $bootstrap_user"
  echo "  密码:   $bootstrap_password"
  echo "请立即登录 Admin 并保存/修改密码。"
fi
echo "Admin 页面: http://${LAN_IP}:9001/"
echo "MCP 地址:   http://${LAN_IP}:8000/mcp"
echo "请登录 Admin → MCP 密钥 创建账户归属的 MCP Key。"
echo "模型状态可查看: docker compose logs -f kb-mcp"
