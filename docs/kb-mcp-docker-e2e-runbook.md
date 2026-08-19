# Docker 部署与 kb-mcp 端到端实测记录

> 更新时间：2026-08-14  
> 环境：Windows + WSL2 + Docker Engine/Docker Compose + FlClash  
> 目的：记录从首次执行 `install.sh` 到知识库文档可检索的完整过程，包含现象、原因、处理方法和验证命令，供后续部署与故障查询。

## 1. 最终结果

本轮已完成知识库从部署到检索的端到端验证：

```text
Admin 上传文档
  → kb_docs 共享卷保存原文
  → kb-mcp 解析 Markdown
  → 结构感知父子分块
  → multilingual-e5-large dense 向量
  → Qdrant/bm25 sparse 向量
  → Qdrant dense+sparse 双路索引
  → RRF 融合召回
  → reranker 可用时重排、不可用时降级返回 RRF
  → Gateway MCP
  → Claude Code 检索并返回引用
```

最终运行状态：

- `gateway`：宿主机 `8000`，正常
- `admin`：宿主机 `9001` → 容器 `8001`，正常
- `kb-mcp`：healthy
- `qdrant`：healthy
- `postgres`：healthy
- `proxy-relay`：正常
- `code-mcp` / `mem-mcp`：当前骨架服务正常运行

最终文档状态：

| 文档 | 状态 | 子分块数 |
|---|---|---:|
| 项目总文档.md | indexed | 271 |
| 数据结构文档.md | indexed | 33 |

Qdrant 最终状态：

```text
collection       = kb_chunks
points_count     = 304
indexed_vectors  = 304
status           = green
```

实际检索已经验证成功，例如查询 `Spring Boot 项目技术栈和系统架构` 能召回 `项目总文档.md` 中的技术栈、依赖组件和架构章节，并返回 `文档名#章节路径` 引用。

---

## 2. 本轮落盘的代码与配置修改

### 2.1 Markdown GFM 链接解析依赖

文件：`services/kb-mcp/requirements.txt`

新增：

```text
linkify-it-py>=2.0
```

原因：`MarkdownIt("gfm-like")` 会启用 linkify；只有 `markdown-it-py` 而没有 `linkify-it-py` 时，Markdown 摄入报：

```text
Linkify enabled but not installed.
```

### 2.2 Markdown 表格解析修复

文件：`services/kb-mcp/app/parsing.py`

原实现从 `table_close` token 读取 `map[1]`：

```python
end = tokens[j - 1].map[1]
```

但 `table_close.map` 为 `None`，导致：

```text
TypeError: 'NoneType' object is not subscriptable
```

修复为直接使用 `table_open` token 的完整原文范围：

```python
if t.map is None:
    i += 1
    continue
start, end = t.map
```

实测修复后：

```text
项目总文档.md blocks=538
数据结构文档.md blocks=58
```

### 2.3 Admin `/docs` 路由冲突修复

文件：`services/admin/app/main.py`

FastAPI 默认使用 `/docs` 提供 Swagger UI，业务代码又定义了 `GET /docs` 作为文档文件列表，实际访问时 Swagger 优先返回 HTML。

将业务接口改为：

```text
GET /documents
```

当前路由：

| 路径 | 用途 |
|---|---|
| `GET /healthz` | Admin 健康检查 |
| `GET /docs` | FastAPI Swagger UI |
| `POST /docs/upload` | 上传并触发摄入 |
| `GET /documents` | 查看共享卷中的文件名列表 |

注意：`GET /documents` 目前只列文件名。完整摄入状态应通过 kb MCP 的 `list_documents` 工具或查询 Postgres `kb_documents` 表查看。

### 2.4 FlClash 到 Docker 的代理转发

新增：

```text
services/proxy-relay/Dockerfile
services/proxy-relay/relay.py
```

Compose 新增 `proxy-relay` 服务：

```yaml
proxy-relay:
  build: ./services/proxy-relay
  restart: unless-stopped
  network_mode: host
  environment:
    LISTEN_HOST: 172.18.0.1
    LISTEN_PORT: 17890
    UPSTREAM_HOST: 127.0.0.1
    UPSTREAM_PORT: 7890
```

链路：

```text
kb-mcp
  → http://172.18.0.1:17890
  → WSL 127.0.0.1:7890
  → Windows FlClash
  → Hugging Face
```

`kb-mcp` 当前代理环境变量由 `.env` 提供：

```dotenv
KB_HTTP_PROXY=http://172.18.0.1:17890
KB_HTTPS_PROXY=http://172.18.0.1:17890
```

Compose 中同时下发大小写代理变量，以兼容不同 Python/HTTP 库；`NO_PROXY` 排除内部服务：

```yaml
NO_PROXY: localhost,127.0.0.1,qdrant,postgres,kb-mcp
```

还设置了：

```yaml
HF_HUB_DISABLE_XET: "1"
```

避免 Hugging Face Xet/CAS 大文件链路经过代理时发生响应体重建错误。

### 2.5 FastEmbed 模型缓存持久化

FastEmbed 0.8.0 默认缓存目录是：

```text
/tmp/fastembed_cache
```

但 Compose 原来挂载的是：

```yaml
model_cache:/root/.cache
```

因此容器重建后模型会丢失。已将临时缓存复制到：

```text
/root/.cache/fastembed
```

并在 `kb-mcp.environment` 中加入：

```yaml
FASTEMBED_CACHE_PATH: /root/.cache/fastembed
```

验证：重新创建 `kb-mcp` 后 dense 模型无需重新下载：

```text
cache exists=True
dense model present=True
load_seconds=1.81
embed_seconds=0.05
dimensions=1024
```

### 2.6 Reranker 失败时降级返回 RRF

文件：`services/kb-mcp/app/retrieve.py`

原问题：Qdrant 已正常召回 20 条，但 `BAAI/bge-reranker-base` 首次下载时连接被重置；外层异常捕获让整次搜索直接返回 `[]`。这会造成“文档 indexed，但检索为空”的假象。

现在重排阶段单独容错：

```python
try:
    scores = list(get_reranker().rerank(query, child_texts))
    ranked = sorted(zip(points, scores), key=lambda item: item[1], reverse=True)
except Exception:
    ranked = [(point, point.score or 0.0) for point in points]
```

行为：

- reranker 正常：使用 cross-encoder 重排；
- reranker 下载或推理失败：保留 Qdrant RRF 的排序与分数；
- 不再因可选的重排阶段失败而丢弃有效召回结果。

---

## 3. 问题—原因—解决方法

### 3.1 Docker socket 权限不足

**现象**

```text
permission denied while trying to connect to the docker API
at unix:///var/run/docker.sock
```

**原因**

当前用户不在 `docker` 组，或者执行 `usermod` 后当前 shell/Claude Code 进程仍持有旧组信息。

**解决**

```bash
sudo usermod -aG docker "$USER"
newgrp docker
id
docker ps
```

若仍未生效，退出 WSL，在 PowerShell 执行：

```powershell
wsl --shutdown
```

重新打开 WSL，并从新 shell 启动 Claude Code。

**验证**

`id` 中包含 `docker`，且 `docker ps` 不需要 `sudo`。

---

### 3.2 Docker 镜像拉取 TLS handshake timeout

**现象**

```text
image-mirror.r2.daocloud.vip
TLS handshake timeout
```

**原因**

Docker 使用的 DaoCloud mirror 临时超时或网络不稳定。

**解决**

先重试：

```bash
docker compose up -d --build
```

必要时检查/删除 Docker Desktop `Settings → Docker Engine` 中不可用的 `registry-mirrors`，重启 Docker Desktop，再单独验证：

```bash
docker pull postgres:16-alpine
docker pull qdrant/qdrant:v1.12.4
docker pull python:3.12-slim
```

---

### 3.3 `python:3.12-slim: not found`

**现象**

```text
failed to resolve source metadata
python:3.12-slim: not found
```

**原因**

镜像加速器未同步标签或错误返回 404，而不是官方标签不存在。

**解决**

修复/移除 mirror 后：

```bash
docker pull python:3.12-slim
docker compose up -d --build
```

---

### 3.4 pip 报 `No matching distribution found for fastmcp>=2.10`

**现象**

错误之前反复出现：

```text
ReadTimeoutError
Temporary failure in name resolution
```

最后显示：

```text
No matching distribution found for fastmcp>=2.10
```

**原因**

pip 无法获取 PyPI 版本列表；不是 `fastmcp>=2.10` 不存在。

**解决**

使用可访问的 PyPI 镜像并增大 timeout/retry，例如：

```dockerfile
RUN pip install --no-cache-dir \
    --index-url https://pypi.tuna.tsinghua.edu.cn/simple \
    --timeout 120 \
    --retries 5 \
    -r requirements.txt
```

先用单独容器验证镜像源后再改项目配置。

---

### 3.5 Admin 端口冲突与 HTTP/0.9 错觉

**现象**

```text
curl: (1) Received HTTP/0.9 when not allowed
```

随后启动 Admin 报：

```text
failed to bind host port 0.0.0.0:8001/tcp
address already in use
```

**原因**

Windows 宿主机的 `8001` 已被其他程序占用。WSL 的 `ss`/`lsof` 无输出不能排除 Windows 进程占用。此前访问到的是其他服务，不是 Admin。

**解决**

在 Windows PowerShell 检查：

```powershell
Get-NetTCPConnection -LocalPort 8001 -State Listen
Get-Process -Id <PID>
```

本项目将 Admin 映射改为：

```yaml
ports:
  - "9001:8001"
```

访问：

```text
http://127.0.0.1:9001/healthz
http://127.0.0.1:9001/docs
```

---

### 3.6 Admin 根路径返回 Not Found

**现象**

访问：

```text
http://127.0.0.1:9001/
```

返回 `Not Found`。

**原因**

当前 Admin 是 API 骨架，没有定义 `/` 页面。

**解决/判断**

使用健康接口和 Swagger：

```text
GET /healthz
GET /docs
```

`/healthz` 返回 `200 {"ok":true}` 即服务正常。

---

### 3.7 `/docs` 返回 Swagger HTML 而非文档 JSON

**原因**

FastAPI 默认 Swagger 路由 `/docs` 与业务 `GET /docs` 冲突。

**解决**

业务列表接口改为 `GET /documents`。完整摄入状态通过 `list_documents` MCP 工具或 Postgres 查询。

---

### 3.8 Markdown 摄入报 `Linkify enabled but not installed.`

**原因**

使用 `MarkdownIt("gfm-like")` 但缺少 `linkify-it-py`。

**解决**

在 `services/kb-mcp/requirements.txt` 添加：

```text
linkify-it-py>=2.0
```

重建 `kb-mcp` 后重新触发失败文档的摄入。

---

### 3.9 Markdown 摄入报 `'NoneType' object is not subscriptable`

**原因**

代码从 `table_close.map` 读取结束行，而关闭 token 的 `map` 为 `None`。

**定位方法**

```bash
docker compose exec -T -w /app/app kb-mcp python - <<'PY'
import traceback
from pathlib import Path
from parsing import parse_document

for name in ["项目总文档.md", "数据结构文档.md"]:
    try:
        print(name, len(parse_document(Path('/data/docs') / name)))
    except Exception:
        traceback.print_exc()
PY
```

**解决**

从 `table_open.map` 一次取得 `start,end`，并对 `map is None` 做保护。

---

### 3.10 文档解析成功但向量化报 `Network is unreachable`

**现象**

```text
{'status': 'failed', 'error': '[Errno 101] Network is unreachable'}
```

**原因**

宿主机 `curl` 能访问 Hugging Face，是因为它使用：

```text
HTTP_PROXY=http://127.0.0.1:7890
HTTPS_PROXY=http://127.0.0.1:7890
```

容器没有继承这些变量；容器内的 `127.0.0.1` 又指向容器自身。

**排查命令**

```bash
env | grep -i proxy
docker compose exec -T kb-mcp python -c \
  "import os; print({k:v for k,v in os.environ.items() if 'proxy' in k.lower()})"
```

**解决**

增加 Compose 管理的 `proxy-relay`，并让 `kb-mcp` 使用 `172.18.0.1:17890`。

---

### 3.11 FlClash 开启 Allow LAN 后容器仍连接拒绝

**现象**

Windows 已监听：

```text
:: 7890
```

Windows 本机连接正常，但 WSL/Docker 访问 Windows/网关地址仍 `Connection refused`。

**原因**

当前 WSL/企业网络模式下，Windows 与 WSL 地址、localhost 转发和 Docker bridge 之间不能直接互通；`host.docker.internal` 解析到 `172.17.0.1`，但 FlClash 不在该地址监听。

**解决**

使用仅绑定 Docker bridge 的 WSL relay：

```text
172.18.0.1:17890 → 127.0.0.1:7890
```

实测容器通过 relay 访问 Hugging Face 返回 `200`。

**注意**

当前 `LISTEN_HOST: 172.18.0.1` 与本 Compose 网络地址绑定。如果 Compose 网络被删除重建后网段变化，应先执行：

```bash
ip -4 addr show | grep 'br-'
docker network inspect ai-engineering-brain_default
```

确认 bridge gateway；必要时同步修改 `LISTEN_HOST` 和 `.env` 中代理地址。

---

### 3.12 Hugging Face `CAS Client Error: error decoding response body`

**原因**

大文件通过 Xet/CAS 分片下载时，代理链路中断或响应重建失败。

**解决**

设置：

```yaml
HF_HUB_DISABLE_XET: "1"
```

让 Hugging Face Hub 改走普通 HTTP 文件下载。重新创建容器后生效。

---

### 3.13 模型下载 100%，但 `/root/.cache` 一直不增长

**原因**

FastEmbed 0.8.0 默认缓存目录是：

```text
/tmp/fastembed_cache
```

不是 `/root/.cache`。

**定位**

```bash
docker compose exec -T kb-mcp sh -lc \
  'du -sh /tmp/fastembed_cache /root/.cache 2>/dev/null'
```

当时实际下载约：

```text
/tmp/fastembed_cache = 2.1G
```

**解决**

将已有缓存复制进持久卷：

```bash
docker compose exec -T kb-mcp sh -lc '
mkdir -p /root/.cache/fastembed
cp -a /tmp/fastembed_cache/. /root/.cache/fastembed/
du -sh /root/.cache/fastembed
'
```

Compose 设置：

```yaml
FASTEMBED_CACHE_PATH: /root/.cache/fastembed
```

---

### 3.14 文档显示 indexed，但知识库检索始终返回空

**初始误判**

看起来像“只登记了文档，没有写向量索引”。

**实际验证**

```text
points_count=304
indexed_vectors_count=304
status=green
```

Dense、Sparse 和 Qdrant RRF 都正常，单次查询能召回 20 条。

**真正原因**

reranker 模型首次下载发生：

```text
httpx.ReadError: [Errno 104] Connection reset by peer
```

原 `hybrid_search()` 最外层统一捕获异常并返回 `[]`，因此可选重排失败掩盖了有效 RRF 召回。

**解决**

将重排单独包裹在 `try/except` 中；重排失败时返回 RRF 排序。

**验证**

```text
系统总体架构 count=5
Spring Boot     count=5
架构            count=5
```

MCP 实际查询也能返回技术栈和架构章节及引用。

---

## 4. 日常操作与验证命令

### 4.0 文档导入管理页面

当前 Admin 已提供正式同源前端，不再需要使用 Swagger 上传：

```text
http://127.0.0.1:9001/
```

功能：

- Admin Key 会话门禁（可选存入 `sessionStorage`，不写入 URL/HTML）；
- 拖拽或多选上传，真实上传百分比；
- 支持 `.md`、`.markdown`、`.txt`、`.docx`，默认单文件最大 25 MiB；
- 同名文件默认拒绝，用户确认后原子覆盖并重新摄入；
- 文档状态、分块数、更新时间、失败错误和重试；
- ingesting 自动轮询；
- KB schema/reranker ready 或 degraded 状态提示。

主要 API：

```text
GET  /api/session
GET  /api/import-config
GET  /api/documents
POST /api/documents/upload
POST /api/documents/reingest
GET  /api/kb/status
```

所有 API 使用 `X-Admin-Key`。旧 `/docs/upload` 与 `/documents` 暂时保留兼容；Swagger/OpenAPI 已关闭。第一版暂不开放删除和强制重建索引，避免跨文件/Postgres/Qdrant 的部分操作造成不一致。

安全注意：Admin 当前通过局域网普通 HTTP 暴露，生产使用时应放在 TLS 反向代理、VPN 或主机防火墙之后。

### 4.1 查看服务状态

```bash
docker compose ps
```

### 4.2 健康检查

```bash
curl -i http://127.0.0.1:8000/healthz
curl -i http://127.0.0.1:9001/healthz
```

### 4.3 查看 Swagger

```text
http://127.0.0.1:9001/docs
```

### 4.4 上传文档

```bash
curl -X POST \
  -H "X-Admin-Key: $(grep '^ADMIN_KEY=' .env | cut -d= -f2-)" \
  -F "file=@项目总文档.md" \
  http://127.0.0.1:9001/docs/upload
```

### 4.5 查看共享卷文件列表

```bash
curl -s \
  -H "X-Admin-Key: $(grep '^ADMIN_KEY=' .env | cut -d= -f2-)" \
  http://127.0.0.1:9001/documents
```

### 4.6 查看完整摄入状态

优先使用 kb MCP 的 `list_documents` 工具，或执行：

```bash
docker compose exec -T postgres \
  psql -U aeb -d aeb \
  -c 'SELECT filename,status,chunk_count,error,updated_at FROM kb_documents ORDER BY updated_at DESC;'
```

状态含义：

| status | 含义 |
|---|---|
| ingesting | 正在解析、下载/加载模型、向量化或写库 |
| indexed | 摄入与索引成功 |
| failed | 失败，查看 error |
| skipped | 同名文件 hash 未变化，跳过重复摄入（函数返回状态，不一定写入表） |

### 4.7 查看 Qdrant 索引

```bash
docker compose exec -T -w /app/app kb-mcp python - <<'PY'
from store import get_qdrant
from config import COLLECTION
info = get_qdrant().get_collection(COLLECTION)
print('points_count=', info.points_count)
print('indexed_vectors_count=', info.indexed_vectors_count)
print('status=', info.status)
PY
```

文档 `chunk_count` 总和应与 Qdrant point 数一致；当前为 `271+33=304`。

### 4.8 容器内直接测试检索

```bash
docker compose exec -T -w /app/app kb-mcp python - <<'PY'
from retrieve import hybrid_search
for query in ['系统总体架构', 'Spring Boot', '架构']:
    results = hybrid_search(query, 5)
    print(query, len(results))
    for result in results[:2]:
        print(result['citation'], result['child_text'][:120])
PY
```

### 4.9 测试 Hugging Face 代理

```bash
docker compose exec -T kb-mcp python -c \
  "import urllib.request; print(urllib.request.urlopen('https://huggingface.co', timeout=30).status)"
```

预期：

```text
200
```

### 4.10 查看模型缓存

```bash
docker compose exec -T kb-mcp sh -lc \
  'du -sh /root/.cache/fastembed; find /root/.cache/fastembed -maxdepth 1 -type d -name "models--*" -printf "%f\n"'
```

### 4.11 查看日志

```bash
docker compose logs --tail=200 kb-mcp
docker compose logs -f kb-mcp
docker compose logs --tail=100 proxy-relay
```

---

## 5. Claude Code MCP 接入

按当前设计应注册 3 个 MCP：

| 名称 | 地址 | 用途 |
|---|---|---|
| `kb` | `http://<服务器IP>:8000/kb/mcp` | 文档知识库 |
| `code` | `http://<服务器IP>:8000/code/mcp` | 代码与 Git 历史（当前仍待实现完整能力） |
| `mem` | `http://<服务器IP>:8000/mem/mcp` | 记忆层（当前仍是骨架） |

本机示例：

```bash
USER_KEY=$(grep '^API_KEYS=' .env | cut -d= -f2- | cut -d: -f1)

claude mcp add --transport http kb \
  http://127.0.0.1:8000/kb/mcp \
  --header "Authorization: Bearer ${USER_KEY}"

claude mcp add --transport http code \
  http://127.0.0.1:8000/code/mcp \
  --header "Authorization: Bearer ${USER_KEY}"

claude mcp add --transport http mem \
  http://127.0.0.1:8000/mem/mcp \
  --header "Authorization: Bearer ${USER_KEY}"

claude mcp list
```

其他机器不能使用 `127.0.0.1`，需要使用服务器的局域网 IP。

---

## 6. 当前已知警告与后续工作

### 6.1 Qdrant 客户端/服务端版本不匹配

当前运行警告：

```text
qdrant-client 1.19.0 is incompatible with server 1.12.4
```

原因是 requirements 使用 `qdrant-client>=1.12`，安装时取得较新客户端，而 Compose 固定服务端 `v1.12.4`。

后续应二选一：

1. 将 Python 客户端锁定为与 Server 1.12.x 兼容的版本；或
2. 在评估迁移后升级 Qdrant Server，并验证现有卷兼容与查询 API。

不要只为消除 warning 设置 `check_compatibility=False`，那会隐藏真实兼容风险。

### 6.2 FastEmbed pooling 行为变化

警告：

```text
multilingual-e5-large now uses mean pooling instead of CLS embedding
```

当前索引与查询使用同一 FastEmbed 版本，因此链路一致，但为保证未来重建可复现，应锁定 FastEmbed 精确版本，或明确注册模型 pooling 配置。锁版本/改 pooling 后若向量行为变化，需要重建 Qdrant 集合并重新摄入。

### 6.3 Reranker 模型尚可能未完整缓存

当前搜索具备 RRF 降级，因此可用；但完整方案仍应确保 `BAAI/bge-reranker-base` 下载成功并持久化到 `/root/.cache/fastembed`。可通过首次查询观察缓存和日志。完成后应测试重排分数不再是典型 RRF 值（如 1、0.5、0.3333）。

### 6.4 检索性能

CPU 环境首次模型加载慢，后续查询明显变快。当前 dense 模型缓存加载实测约 1.81 秒，单次 embedding 约 0.05 秒（仅一次本机样本，不作为 SLA）。重排 20 条通常是主要开销。后续可：

- 启动时预热 dense/sparse/reranker；
- 将候选数从固定至少 20 调为 8～12 后评估召回质量；
- 加阶段耗时日志；
- 依据真实问题集评测后再调整分块参数。

### 6.5 Admin UI

当前 `/docs` 是 Swagger UI，不是自定义管理前端。Admin 目前支持上传和文件列表，尚缺：

- 文档状态列表与错误详情 UI；
- 删除/重新摄入按钮；
- 摄入进度；
- 检索测试面板；
- 仓库注册、用户管理页面。

### 6.6 凭据轮换

本次调试期间曾在终端/会话中显示 Gateway User Key 和 Admin Key。若该会话记录可能被非授权人员访问，应轮换 `.env` 中的 `API_KEYS` 和 `ADMIN_KEY`，然后重建 `gateway`/`admin`。文档中不记录具体密钥值。

---

## 7. 推荐下一步

1. 锁定 `fastembed`、`qdrant-client` 等关键依赖版本，建立可复现镜像。
2. 下载并验证 reranker 持久缓存，确认完整重排链路。
3. 为检索各阶段增加结构化耗时与错误日志，避免异常静默。
4. 为 Markdown 表格、嵌套列表、空 token map、reranker 降级补单元测试。
5. 实测调优父子分块、召回候选数和 top_k。
6. 实现 Admin 文档状态 API/UI。
7. 开始 code-mcp Git 元数据库：commits/tags/dependency_changes/file_changes。
8. 集成 mem0 与 Claude Code SessionEnd/SessionStart hooks。
