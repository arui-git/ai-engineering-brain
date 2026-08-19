# 项目实施与故障排查总记录

> 更新时间：2026-08-17  
> 项目：ai-engineering-brain  
> 环境：Windows + WSL2 + Docker Compose + FlClash  
> 用途：记录已完成能力、部署过程、所有关键问题的现象—原因—解决方法、验证命令和后续迁移注意事项。

## 1. 当前总体状态

当前项目已从最初的 MCP/知识库骨架，推进到可运行的局域网知识库服务，并具备 Admin 文档管理页面、文档删除、EASTCOM 品牌和账户认证基础。

核心链路：

```text
Claude Code
  → Gateway :8000/mcp（唯一对外 MCP、Bearer API key、工具聚合）
  → Gateway 内部桥接
      → kb-mcp :8100/mcp
      → code-mcp :8101/mcp
      → mem-mcp :8102/mcp

Admin :9001（宿主机 → 容器 :8001）
  → 账户登录/权限
  → 文档上传/状态/重试/删除
  → kb-mcp
  → Postgres + Qdrant + kb_docs
```

当前 Compose 服务：

> 对外 MCP 只开放 Gateway `8000/mcp`。`kb-mcp`、`code-mcp`、`mem-mcp` 的 8100/8101/8102 仅用于 Compose 内部桥接，不应配置为客户端 MCP 地址。

| 服务 | 当前状态/端口 | 作用 |
|---|---|---|
| `gateway` | 宿主机 `8000` | MCP 网关、Bearer API key、路由 |
| `admin` | 宿主机 `9001` → 容器 `8001` | EASTCOM Admin 页面与 API |
| `kb-mcp` | 内部 `8100`，healthy | 解析、索引、混合检索、删除协调 |
| `code-mcp` | 内部 `8101` | 代码仓库能力骨架 |
| `mem-mcp` | 内部 `8102` | 记忆层骨架 |
| `postgres` | 内部 `5432`，healthy | 文档元数据、schema、Admin 账户 |
| `qdrant` | 内部 `6333`，healthy | dense+sparse 向量索引 |
| `proxy-relay` | host network | WSL/Docker 到 FlClash 的代理转发 |

当前正式知识库文档均保持 indexed，文档和 Qdrant 数据未因 Admin/账户改造而被重建或删除。

---

## 2. 已完成能力清单

### 2.1 知识库摄入

已实现：

- `.md` / `.markdown` Markdown 解析；
- `.txt` 文本解析；
- `.docx` 保序解析；
- Markdown GFM 表格；
- 标题层级与 heading path；
- 嵌套列表保留；
- 代码块/表格不拆分；
- 父子分块；
- SHA256 判重；
- 同文件锁；
- Postgres 摄入状态；
- Qdrant dense+sparse 写入；
- 稳定 UUID5 point id。

### 2.2 混合检索

当前检索流程：

```text
query
→ multilingual-e5-large dense embedding
→ Qdrant/bm25 sparse embedding
→ Qdrant 双路 prefetch
→ Qdrant 内置 RRF
→ bge-reranker-base（ready 时）
→ reranker 不可用时 RRF fallback
→ top_k + parent_text + citation
```

检索已实际验证可返回：

- Spring Boot 技术栈；
- 项目架构；
- Kafka 组件；
- 文档章节引用；
- `项目总文档.md#章节路径` 格式 citation。

### 2.3 版本与 schema 稳定性

当前固定版本：

```text
Qdrant Server  1.12.4
qdrant-client  1.12.1
fastembed      0.8.0
```

已验证 `qdrant-client==1.12.1` 支持当前使用的：

- `query_points`；
- `Prefetch`；
- `FusionQuery`；
- `Fusion.RRF`；
- named dense/sparse vector；
- `SparseVector`；
- `FilterSelector`。

现有 dense schema：

```text
model          intfloat/multilingual-e5-large
dimension      1024
distance       Cosine
pooling        mean
query prefix   none
passage prefix none
```

已新增 `kb_index_schemas`，记录 schema id。现有非空 collection 已通过一次 legacy adoption 登记，未重建 Qdrant collection。

### 2.4 模型缓存与代理

FastEmbed 使用持久缓存：

```text
/root/.cache/fastembed
```

Compose：

```yaml
FASTEMBED_CACHE_PATH: /root/.cache/fastembed
```

模型挂载在 `model_cache` volume 中，重建 `kb-mcp` 不会自动丢失 dense/BM25/reranker 缓存。

FlClash 代理链路：

```text
kb-mcp
  → 172.18.0.1:17890
  → proxy-relay
  → WSL 127.0.0.1:7890
  → FlClash
  → Hugging Face
```

### 2.5 Admin 文档管理页面

页面地址：

```text
http://127.0.0.1:9001/
```

已实现：

- EASTCOM Logo 与品牌配色；
- 用户名/密码登录界面基础；
- 文档拖拽上传；
- 多文件队列；
- XHR 上传进度；
- 格式/大小校验；
- 同名覆盖确认；
- 文档状态列表；
- indexed/ingesting/failed/unregistered/missing_file 状态；
- 搜索与筛选；
- 摄入中自动轮询；
- 错误展示和重试；
- 删除文档的两道确认；
- 桌面端/移动端响应式布局；
- CSP、X-Frame-Options、nosniff 等安全头；
- 账户管理区域基础 UI；
- 账户表单水平对齐修复；
- 登录页用户名/密码字段统一布局；
- 账户列表支持启用/停用和二次确认删除；

### 2.6 EASTCOM 品牌

Logo 来源：

```text
logo.png
```

部署静态副本：

```text
services/admin/app/static/images/eastcom-logo.png
```

页面使用：

```text
EASTCOM · AI ENGINEERING BRAIN
EASTCOM KNOWLEDGE OPERATIONS
EASTCOM Internal Knowledge Platform
```

### 2.7 文档删除

删除由 kb-mcp 统一协调，不由 Admin 分别删除三个资源。

删除顺序：

```text
验证 doc_id/hash/revision
→ Postgres 状态 deleting
→ Qdrant wait=True 删除 points
→ 删除共享源文件
→ Postgres 状态 deleted
```

保护机制：

- doc_id 身份校验；
- content_hash/revision stale protection；
- deleted tombstone；
- 删除失败保留 deleting；
- 重试友好；
- 已删除重复请求返回 already_deleted；
- 页面第一道 checkbox 确认；
- 页面第二道完整文件名输入确认。

已经用临时文档完成真实 E2E 删除验收，正式文档未被误删，Qdrant exact count 恢复正常。

### 2.8 Admin 账户认证基础

已开始从共享 Admin Key 迁移到数据库账户：

新增 Postgres 表：

```text
admin_users
admin_sessions
admin_audit_events
```

当前认证技术：

- Argon2id password hash；
- HttpOnly session cookie；
- session TTL / idle TTL；
- CSRF token；
- 角色：admin/operator/read-only；
- `ADMIN_KEY_COMPAT` 临时兼容旧 key；
- Admin 账户与 Gateway `API_KEYS` 分离；
- 文档仍是全局共享，不做 owner 隔离。

当前账户管理 API 基础：

```text
POST /api/auth/login
GET  /api/auth/session
POST /api/auth/bootstrap
POST /api/auth/logout
GET  /api/admin-users
POST /api/admin-users
PATCH /api/admin-users/{id}
DELETE /api/admin-users/{id}
```

首次 admin 账户需要通过 bootstrap 初始化。当前认证迁移仍需继续完善：改密、session revoke、完整测试和安装器迁移尚未全部完成。账户停用/启用与删除已接入 Admin-only API，删除需要前端输入完整用户名二次确认；后端禁止自停用、自删除，并保护最后一个启用中的管理员。

---

## 3. 问题—原因—解决方法

### 3.1 Docker socket 权限不足

**现象：**

```text
permission denied while trying to connect to the docker API
at unix:///var/run/docker.sock
```

**原因：**当前用户不在 docker 组，或 `usermod` 后当前 shell/Claude 进程未刷新组权限。

**解决：**

```bash
sudo usermod -aG docker "$USER"
newgrp docker
docker ps
```

仍不生效时关闭 WSL，在 PowerShell 执行：

```powershell
wsl --shutdown
```

重新打开 WSL，并从新 shell 启动 Claude Code。

### 3.2 Docker mirror TLS 超时

**现象：**

```text
TLS handshake timeout
image-mirror.r2.daocloud.vip
```

**原因：**Docker registry mirror 临时不可用或网络不稳定。

**解决：**切换/删除 Docker Desktop 的 `registry-mirrors`，重启 Docker，再验证：

```bash
docker pull python:3.12-slim
docker pull postgres:16-alpine
docker pull qdrant/qdrant:v1.12.4
```

### 3.3 `python:3.12-slim: not found`

**原因：**官方标签存在，实际是镜像加速器未同步或错误返回 404。

**解决：**修复镜像源后重新 pull，不修改 Dockerfile 标签。

### 3.4 pip 误报 `No matching distribution`

**现象：**

```text
ReadTimeoutError
Temporary failure in name resolution
No matching distribution found
```

**原因：**pip 没拿到 PyPI 版本列表，不代表依赖不存在。

**解决：**使用可用 PyPI 镜像、增加 timeout/retries，先用一次性容器验证。

### 3.5 Admin 8001 端口冲突

**现象：**

```text
address already in use
```

WSL 的 `ss` 可能没有结果，但 Windows 宿主机进程仍占用端口。

**解决：**Admin 改为：

```yaml
ports:
  - "9001:8001"
```

实际访问：

```text
http://127.0.0.1:9001/
```

### 3.6 Admin 根路径 404

**原因：**最初 Admin 只有 API，没有 `/` 页面。

**解决：**增加 Jinja 页面和静态 CSS/JS，当前 `/` 是正式管理页面。

### 3.7 `/docs` 返回 Swagger HTML

**原因：**FastAPI 默认 `/docs` 与业务文档列表接口冲突。

**解决：**业务列表改为 `/documents`，后续正式 Admin 关闭 Swagger/OpenAPI。

### 3.8 Markdown linkify 缺依赖

**现象：**

```text
Linkify enabled but not installed.
```

**原因：**`MarkdownIt("gfm-like")` 需要 `linkify-it-py`。

**解决：**在 kb-mcp requirements 增加：

```text
linkify-it-py>=2.0
```

### 3.9 Markdown 表格 `NoneType` 错误

**现象：**

```text
'NoneType' object is not subscriptable
```

**原因：**从 `table_close.map` 读取 `[1]`，但 close token 的 map 为 None。

**解决：**改用 `table_open.map` 的 start/end，并保护 map=None。

### 3.10 容器无法访问 Hugging Face

**现象：**

```text
[Errno 101] Network is unreachable
```

**原因：**宿主机 curl 通过 `127.0.0.1:7890` 代理，容器中的 127.0.0.1 指向容器自己。

**解决：**增加 `proxy-relay` 服务，容器访问 `172.18.0.1:17890`。

### 3.11 FlClash Allow LAN 后仍 Connection refused

**原因：**Windows/WSL/Docker 网络模式下，容器无法直接访问 Windows localhost；即使 FlClash 监听 `::`:7890，Docker bridge 也未必能到达。

**解决：**WSL relay：

```text
172.18.0.1:17890 → 127.0.0.1:7890
```

### 3.12 Hugging Face CAS/Xet 下载错误

**现象：**

```text
CAS Client Error: error decoding response body
```

**解决：**设置：

```yaml
HF_HUB_DISABLE_XET: "1"
```

并通过 relay 访问 Hugging Face。

### 3.13 FastEmbed cache 看起来不增长

**原因：**FastEmbed 0.8.0 默认下载到：

```text
/tmp/fastembed_cache
```

不是原来监控的 `/root/.cache`。

**解决：**迁移模型并设置：

```yaml
FASTEMBED_CACHE_PATH: /root/.cache/fastembed
```

### 3.14 文档 indexed 但检索为空

**原因：**Qdrant RRF 已召回，但 reranker 首次下载失败被外层异常吞掉，整个搜索返回 `[]`。

**解决：**reranker 单独容错，失败时保留 RRF 结果。

### 3.15 kb-mcp 内存暴涨

**现象：**`python app/main.py` 进程 RSS 达到约 8.8 GiB。

**原因：**模型常驻内存 + ONNX Runtime memory pool + 文档摄入一次性对全部 texts 执行：

```python
list(get_dense().passage_embed(texts))
list(get_sparse().embed(texts))
```

**解决：**重启 kb-mcp 立即释放内存：

```bash
docker compose restart kb-mcp
```

重启后降到约 122 MiB；首次查询/摄入后模型会再次加载。后续应把摄入改成 16～32 个 chunk 分批向量化和 upsert，避免大文档一次性占用过多内存。

### 3.16 reranker unavailable / warming

**现象：**

```json
"state":"unavailable"
```

或：

```json
"state":"warming"
```

**原因：**`BAAI/bge-reranker-base` 的 `onnx/model.onnx` 约 1.11 GB，经过 FlClash CDN 下载时读取超时或连接重置；目录有 17 MB 不代表完整。

**解决：**

- 确认容器访问 Hugging Face 返回 200；
- Compose 必须重新创建容器，`restart` 不会读取新增环境变量；
- 增加并确保进入容器：

```yaml
HF_HUB_DOWNLOAD_TIMEOUT: 600
HF_HUB_ETAG_TIMEOUT: 60
```

- 监控：

```bash
docker compose logs -f kb-mcp
docker compose exec -T kb-mcp sh -lc 'du -sh /root/.cache/fastembed/models--BAAI--bge-reranker-base'
```

- reranker 不可用时系统自动 RRF fallback，不影响核心检索。

### 3.17 登录后登录页仍显示在下方

**原因：**HTML 使用 `hidden`，但 `.login-shell {display:grid}` 覆盖浏览器默认 hidden 行为。

**解决：**增加：

```css
[hidden]{display:none!important}
```

### 3.18 EASTCOM Logo 不显示

**原因：**根目录 Logo 不在 Admin Docker build context；Dockerfile 只 COPY `app`。

**解决：**复制到：

```text
services/admin/app/static/images/eastcom-logo.png
```

并通过 `/static/images/eastcom-logo.png` 加载。

### 3.19 用户名/临时密码/角色表单不对齐

**原因：**label 内容高度由浏览器自然布局决定，不同控件默认 margin/height 不一致。

**解决：**账户表单固定：

```css
grid-template-rows:20px 43px;
```

输入框、select、按钮统一 `height/min-height:43px` 和 `margin:0`。

### 3.20 删除接口第一次测试 500

**现象：**

```text
TypeError: delete_document() missing 1 required positional argument: 'request'
```

**原因：**FastMCP custom route handler 的参数绑定未按 Starlette route handler 方式提供 request。

**解决：**改为：

```python
async def delete_document(request: Request):
    doc_id = request.path_params.get("doc_id", "")
```

并重新部署。临时删除 E2E 最终成功。

### 3.21 账户认证首次部署 NameError

**现象：**Admin 启动报：

```text
NameError: name 'Response' is not defined
```

**原因：**认证登录 handler 类型注解使用 `Response`，但 main.py 未导入。

**解决：**补充：

```python
from fastapi.responses import Response
```

重新构建 Admin 后正常启动。

---

## 4. 当前验证命令

### 服务状态

```bash
docker compose ps
```

### Admin 页面

```bash
curl -i http://127.0.0.1:9001/
```

### 知识库状态

```bash
docker compose exec -T kb-mcp python - <<'PY'
import urllib.request
print(urllib.request.urlopen('http://127.0.0.1:8100/status').read().decode())
PY
```

### 文档状态

```bash
docker compose exec -T postgres psql -U aeb -d aeb -c \
  'SELECT filename,status,chunk_count,error,revision FROM kb_documents ORDER BY updated_at DESC;'
```

### Qdrant exact count

```bash
docker compose exec -T -w /app/app kb-mcp python - <<'PY'
from store import get_qdrant
from config import COLLECTION
print(get_qdrant().count(collection_name=COLLECTION, exact=True).count)
PY
```

### Admin 账户表

```bash
docker compose exec -T postgres psql -U aeb -d aeb -c '\dt admin_*'
```

### 页面静态资源

```bash
curl -I http://127.0.0.1:9001/static/images/eastcom-logo.png
```

### Python 语法

```bash
python3 -m py_compile services/admin/app/*.py services/kb-mcp/app/*.py
```

### Compose 配置

```bash
docker compose config --quiet
```

---

## 5. 当前未完成/后续工作

### Admin 账户认证

已完成基础表、Argon2id、session cookie、CSRF、登录/初始化/账户创建 API 基础，但仍需继续完善：

- 完整前端账户管理操作：停用、改角色、重置密码、撤销 sessions；
- 完整 RBAC 覆盖所有 legacy 路由；
- 账户初始化流程的安全 secret-file/一次性流程；
- 登录失败 rate limit/lockout 的更完整测试；
- session/CSRF/账户 CRUD 测试；
- 安装脚本不再打印敏感 Admin Key；
- `ADMIN_KEY_COMPAT` 迁移完成后关闭并轮换 key；
- Admin 页面使用账号登录的完整浏览器 E2E。

### 知识库

- reranker 1.11 GB 模型在当前网络下仍可能下载失败；RRF fallback 已保证可用；
- 大文档摄入改为 16～32 chunk 批处理，降低 RSS；
- qdrant/fastembed 依赖进一步锁定 transitive versions；
- 检索阶段继续完善指标和耗时日志；
- code-mcp Git 元数据库；
- mem0 与 Claude Code hooks；
- Admin 删除失败 saga 的后台恢复/清理任务。

### 安全

- Admin 当前 LAN HTTP 仅适合内网测试；生产应加 HTTPS/VPN/防火墙；
- 调试期间曾显示过密钥，若会话或终端记录可能被他人访问，应轮换 `ADMIN_KEY`、Gateway `API_KEYS` 和 bootstrap 凭据；
- 不要执行 `docker compose down -v`，会删除 Postgres/Qdrant/model volumes。

---

## 6. 关键文件地图

```text
docker-compose.yml
install.sh / install.ps1
.env.example
README.md

services/admin/app/
├── main.py              # Admin 页面、API、headers、路由
├── auth.py              # Argon2id、session、CSRF、RBAC 基础
├── documents.py         # 上传、列表、重试、删除代理
├── templates/index.html # EASTCOM 页面和账户/删除对话框
└── static/
    ├── admin.js         # 登录、上传、状态、账户 UI、删除二次确认
    ├── admin.css        # EASTCOM 视觉、响应式、表单布局
    └── images/eastcom-logo.png

services/kb-mcp/app/
├── config.py            # 模型、schema、运行参数
├── models.py            # FastEmbed/reranker 生命周期
├── parsing.py           # md/docx/txt 解析
├── chunking.py          # 父子分块
├── ingest.py            # 摄入、revision、状态
├── retrieve.py          # dense+sparse+RRF+reranker
├── store.py             # Postgres/Qdrant、schema、删除协调
└── main.py              # MCP、health/status、ingest/delete 路由

docs/
├── kb-mcp-design.md
├── kb-mcp-docker-e2e-runbook.md
├── kb-mcp-stability-fixes.md
└── kb-mcp-project-status.md  # 本文档
```
