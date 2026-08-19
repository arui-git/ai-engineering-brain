
## 8. 2026-08-14 稳定性修复：版本、schema、reranker 与日志

### 8.1 固定兼容矩阵

当前固定：

```text
Qdrant Server  1.12.4
qdrant-client  1.12.1
fastembed      0.8.0
```

`qdrant-client 1.12.1` 已在一次性容器验证支持当前使用的 `Prefetch`、`FusionQuery(RRF)`、`query_points`、命名 dense/sparse 和过滤删除 API。`kb-mcp`、`code-mcp`、`mem-mcp` 镜像均固定到 1.12.1，启动后不再出现 1.19.0/1.12.4 兼容 warning。

### 8.2 现有 embedding schema

现有 `kb_chunks` 304 points 保持不动，登记的 schema 为：

```text
fastembed              0.8.0
model                  intfloat/multilingual-e5-large
dimension              1024
distance               Cosine
pooling                mean
application query prefix   none
application passage prefix none
normalization          fastembed-0.8.0 default
```

首次升级通过：

```dotenv
KB_ALLOW_LEGACY_SCHEMA_ADOPTION=1
```

验证 geometry 后只在 Postgres `kb_index_schemas` 登记 schema，不重建 collection、不修改 point。登记完成后已恢复：

```dotenv
KB_ALLOW_LEGACY_SCHEMA_ADOPTION=0
```

查看：

```bash
docker compose exec -T postgres psql -U aeb -d aeb \
  -c 'SELECT collection_name,schema_id,adopted_at FROM kb_index_schemas;'
```

未来更改 pooling、前缀、normalization、模型、FastEmbed 向量行为或维度，必须建立新 schema 并全量重建，不能与现有 dense 向量混用。

### 8.3 Reranker 非阻塞预热

启动参数：

```dotenv
RERANKER_ENABLED=1
RERANKER_PREWARM=1
```

服务启动后后台单次下载/加载 `BAAI/bge-reranker-base`；用户查询不会触发或等待下载。查询只读取已验证为 `ready` 的实例，否则立即使用 Qdrant RRF。

状态接口：

```bash
docker compose exec -T kb-mcp python - <<'PY'
import urllib.request
print(urllib.request.urlopen('http://127.0.0.1:8100/status').read().decode())
PY
```

状态：

- `ready`：使用 reranker；
- `warming`：后台下载/加载，查询使用 RRF；
- `unavailable`：预热失败，查询使用 RRF；
- `disabled`：人工关闭，查询使用 RRF。

当前实测 FlClash 7890 监听停止后，预热返回 `ReadError`，`/status` 为 degraded，但 MCP 检索仍正常。这证明可选 reranker 不再影响核心可用性。恢复 FlClash 后重新创建 `kb-mcp` 会再次预热：

```bash
docker compose up -d --force-recreate kb-mcp
```

缓存完成后，可在容器内执行 local-only 验证：

```bash
docker compose exec -T -w /app/app kb-mcp python - <<'PY'
from models import verify_reranker_offline
print(verify_reranker_offline())
PY
```

### 8.4 结构化检索日志

`kb-mcp` 为检索输出单行 JSON：

```json
{"level":"INFO","event":"retrieval.completed","retrieval_id":"...","duration_ms":78.0,"candidate_count":20,"result_count":3,"used_reranker":false,"fallback":"rrf"}
```

日志只记录阶段、耗时、数量、状态和异常类名，不记录 query、文档内容、filename/citation、payload、代理、数据库 URL 或凭据。

查看：

```bash
docker compose logs --tail=100 kb-mcp | grep 'retrieval\.'
```

默认：

```dotenv
KB_LOG_LEVEL=INFO
```

需要阶段级耗时时临时设为 `DEBUG` 后重建 kb-mcp。Compose 对 kb-mcp 使用 `local` driver，单文件 10MB、最多 3 个，防止日志无限增长。

### 8.5 自动测试

测试依赖与生产依赖分离：

```text
services/kb-mcp/requirements-test.txt
```

运行：

```bash
docker run --rm \
  -v "$PWD/services/kb-mcp:/workspace" \
  -w /workspace ai-engineering-brain-kb-mcp \
  sh -lc 'pip install -q -r requirements-test.txt && PYTHONPATH=app pytest -q'
```

当前结果：

```text
9 passed
```

覆盖 schema geometry、reranker single-flight、预热中非阻塞 RRF、合法重排、NaN 降级和敏感日志排除。
