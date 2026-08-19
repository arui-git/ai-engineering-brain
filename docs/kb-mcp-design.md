# kb-mcp 内部知识库方案细节

> 面向内部读者的设计文档：讲清"做了什么、为什么这么做、跑起来需要什么"。
> 状态：已于 2026-08-14 完成 Docker 端到端实测；部署、代理、摄入与检索故障记录见 [kb-mcp-docker-e2e-runbook.md](kb-mcp-docker-e2e-runbook.md)。

## 1. 一句话概述

给 Claude Code 挂一个"公司内部图书馆"：文档经摄入流水线切成带出处的小卡片存入检索引擎；提问时由 kb-mcp（而非大模型）完成确定性检索，把最相关的几段原文连同引用递给大模型作答。检索质量不依赖大模型，可测试、可调优。

## 2. 两条主链路

### 摄入链路（admin 上传 → 自动建索引）

```
admin :8001 /docs/upload (校验 Admin Key, 防路径穿越)
  → 文件落 kb_docs 共享卷
  → POST kb-mcp:8100/ingest {"filename": ...} (urllib, 5s 超时, 失败不阻断上传)
  → kb-mcp 起后台 daemon 线程跑 ingest_file(), 立即返回 202
  → 摄入状态可在 Postgres kb_documents 表 / list_documents 工具中查询
```

### 查询链路（提问 → 带引用的答案）

```
Claude Code 调 search 工具 → gateway 鉴权+注入 user_id → kb-mcp search
  → retrieve.py hybrid_search(): 双路召回 → RRF 融合 → 重排 → 组装引用
  → 返回 top_k 条 {text(父块原文), citation, score, ...}
  → Claude 按 CLAUDE.md 规则作答并标注来源
```

## 3. 摄入流水线详解

四步，对应 `ingest.py` 编排：

**① 解析 (`parsing.py`)** — 把文档拆成结构化 Block 流（kind: heading/paragraph/table/list/code)：
- `.docx`：python-docx 按 `document.element.body` 顺序遍历（段落表格不错序）；标题兼容英文 `Heading N` 与中文 `标题 N` 样式，回退读 outlineLvl；表格转 markdown 文本，合并单元格按 `cell._tc` id 去重
- `.md/.markdown`:markdown-it-py 的 **gfm-like** preset（默认 commonmark 无表格规则，是踩过的坑）；表格用 token.map 从原文整块切回；嵌套列表按深度缩进保留（子项不丢）
- `.txt`：按空行分段

**② 父子分块 (`chunking.py`)** — 主流方案里的实用档（同 LlamaIndex Parent Document / LangChain ParentDocumentRetriever 思路）：
- 维护标题栈生成 `heading_path`（如 `安装/前置条件`)
- 同一标题分支聚合为父块，超 `PARENT_MAX_CHARS=1500` 在块边界再切；**表格/代码块不拆**
- 子块为父块文本的滑窗切片（`CHILD_CHARS=400`, overlap `CHILD_OVERLAP=80`)
- 子块负责"被搜到"（小才精准），父块负责"看得懂"（上下文完整）

**③ 双路向量化 (`models.py`, fastembed 0.8.0 / ONNX 本地推理）**：
- dense: `intfloat/multilingual-e5-large`（1024 维）。当前 304 个已索引向量的固定 schema 是 **mean pooling、应用层不添加 query/passage 前缀、fastembed 0.8.0 默认 normalization 行为**
- sparse: `Qdrant/bm25`（BM25 词频向量，保障术语/错误码/型号等字面精确匹配）
- schema ID 与 Qdrant geometry 登记在 Postgres `kb_index_schemas`；pooling、前缀、normalization、模型或维度变化必须使用新 schema 并全量重建，禁止在同一 dense vector 中混用
- dense/sparse 独立懒加载锁；reranker 后台单次预热，查询仅使用已 ready 实例，不等待下载

**④ 落库 (`store.py`)** — 双存储各司其职：
- Qdrant 集合 `kb_chunks`：命名向量 `dense`(1024, cosine)+ `sparse`;payload 带 doc_id/doc_name/parent_id/chunk_index/heading_path/child_text/parent_text/format
- Postgres 表 `kb_documents`:doc_id/filename(唯一）/content_hash/format/status(ingesting→indexed|failed)/chunk_count/error/时间戳
- 点 id = `uuid5(NAMESPACE_URL, "aeb-kb:{doc_id}:{parent_id}:{chunk_index}")`，稳定可幂等 upsert

**幂等与并发**:sha256 判重，未变更跳过；重摄入先按 doc_id 删旧点再写新点（不残留）；同一 filename 的摄入按文件锁串行化。

## 4. 检索链路详解（谁干什么）

| 步骤 | 执行者 | 说明 |
|---|---|---|
| 决定"要不要查" | Claude Code（大模型） | 按 CLAUDE.md 检索优先级规则 |
| ① 混合召回 | kb-mcp 算向量 → Qdrant 执行 | 两路 prefetch 各取 `max(20, top_k*4)` 条 |
| ② RRF 融合 | **Qdrant 内置** | `FusionQuery(fusion=RRF)` 按名次倒数融合，一次调用完成 |
| ③ 重排 | kb-mcp 调本地 bge-reranker-base | cross-encoder 逐条对比"问题 vs 子块原文"打分，取 top_k；只排 20 条所以快 |
| ④ 组装引用 | kb-mcp | `citation = 文档名#章节路径`，随结果返回 |
| 写答案标注来源 | Claude Code | 规则约束（CLAUDE.md) |

"强制带引用"是双保险：数据层 citation 字段随结果返回（想丢丢不掉）+ 规则层 CLAUDE.md 要求标注来源、无来源必须说不确定。

异常兜底分层处理：集合不存在或 dense/sparse/Qdrant 查询失败时返回空列表，不向工具层抛异常；reranker 下载或推理失败时保留并返回 Qdrant RRF 召回结果，避免可选重排阶段导致有效搜索变空。

## 5. 模型选型（全部本地自部署，数据不出内网）

| 角色 | 模型 | 协议 | 大小 | 选型理由 |
|---|---|---|---|---|
| dense 向量 | intfloat/multilingual-e5-large | MIT | ~2.24GB | fastembed 支持列表内唯一 MIT 多语言 1024 维；**原计划 bge-m3 但 fastembed 不支持** |
| sparse 向量 | Qdrant/bm25 | Apache-2.0 | ~0.01GB | 官方 BM25 稀疏模型，无需语料训练 |
| 重排 | BAAI/bge-reranker-base | MIT | ~1.04GB | 中英双语；jina-reranker-v2-multilingual 因 cc-by-nc 非商用被排除 |

- 推理引擎 fastembed(ONNX 运行时，无需 PyTorch)；模型首次使用下载约 3.3GB。`FASTEMBED_CACHE_PATH=/root/.cache/fastembed` 将模型写入 `model_cache:/root/.cache` 持久卷，之后可离线复用
- 向量维度 1024 与 Qdrant 集合定义绑定（`store.py` VectorParams.size)，换模型需同步改

## 6. 关键取舍记录

- **自写流水线而非 RAGFlow**：解析→结构分块→双路→RRF→重排是公开主流公式，自写可控每一环（表格不拆、引用格式、错误路径）,RAGFlow 仅作 doc 解析不达标时的备选引擎
- **切块选"结构感知+父子"档**：傻切质量差；语义切块贵且收益不稳；父子档是工业界验证过的平衡点。参数集中在 `config.py` 可调
- **选 Qdrant**：单容器、开源、数据本地，且原生支持"一条记录 dense+sparse 双向量"与 RRF 融合查询，省去自建融合层
- **检索是确定性代码，不经大模型**：结果可复现、可单测、可调参

## 7. 运行与资源

- **无 GPU 要求**。建议 4 核 CPU + 8G 内存（模型常驻约 2~4G）；ONNX 自动吃多核，并发摄入/查询靠核数
- 本轮 CPU/Docker 实测：dense 模型从持久缓存加载约 1.81 秒，单条查询 embedding 约 0.05 秒；271+33 个子块成功摄入。该数据只反映本机一次样本，不作为 SLA
- 调优入口：`config.py`(PARENT_MAX_CHARS / CHILD_CHARS / CHILD_OVERLAP / 模型名）
- 首次摄入触发模型下载；后续启动读 `model_cache` 卷

## 8. 代码地图

```
services/kb-mcp/app/
├── config.py     # 全部常量: 目录/模型名/分块参数/集合名
├── models.py     # e5 / bm25 / bge-reranker 懒加载单例 (加锁)
├── parsing.py    # md/docx/txt → Block 流
├── chunking.py   # Block 流 → 父子块
├── store.py      # Postgres 元数据 CRUD + Qdrant 集合管理
├── ingest.py     # 摄入编排: 判重/解析/分块/向量化/写库/状态机
├── retrieve.py   # hybrid_search: 双路召回+RRF+重排+引用
└── main.py       # FastMCP: search / list_documents 工具; /healthz /ingest 路由; :8100/mcp
services/admin/app/main.py  # 上传落卷 + 触发 /ingest (5s 超时, 失败不阻断)
```

## 9. 当前状态与下一步

- [x] 代码落盘；py_compile + 跨模块符号静态审查通过；7 项审查发现已闭环
- [x] Docker 端到端实测：上传、解析、分块、dense+sparse 向量化、Qdrant 索引、MCP 检索与引用均已打通
- [x] 两份实测文档成功索引：`项目总文档.md` 271 块、`数据结构文档.md` 33 块；Qdrant 304 points、green
- [x] 模型缓存持久化与 FlClash/WSL/Docker 代理链路已落地；详细过程见 [Docker E2E 实测记录](kb-mcp-docker-e2e-runbook.md)
- [x] 关键运行版本固定：Qdrant Server 1.12.4 + qdrant-client 1.12.1；fastembed 0.8.0
- [x] embedding schema guard 已登记现有 304 points，collection geometry/schema 不匹配时拒绝向量操作且不清空数据
- [x] reranker 改为非阻塞后台预热；未 ready 或输出非法时立即使用 RRF；`/status` 报告 ready/degraded 状态
- [x] 检索输出安全单行 JSON 日志：阶段耗时、候选/结果数、fallback/error code，不记录 query、文档或凭据
- [ ] 当前网络下 reranker 下载仍可能 `ReadError`；核心检索已验证在 degraded/RRF 模式正常。FlClash 恢复后预热会在后续容器启动重试
- [ ] 实测调参：分块参数、召回条数、重排阈值
- [ ] 后续候选：`.doc` 老格式、payload 索引、检索缓存、自定义 Admin UI
