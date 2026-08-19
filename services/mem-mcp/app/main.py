"""mem-mcp: 记忆层 MCP 服务 (骨架)。

规划:
- 基于 mem0 自部署, 存储全本地 (Qdrant 向量 + Postgres 元数据)
- 用户隔离: 从 gateway 注入的 x-user-id 请求头取 user_id
- 记忆条目带引用指针 (知识库文档 / 代码 commit), 支持溯源
- 配合 Claude Code hooks: SessionEnd 自动抽取, SessionStart 自动注入
当前为占位实现, 仅验证 MCP 链路连通。
"""
from fastmcp import FastMCP

mcp = FastMCP("aeb-memory")


@mcp.tool()
def save_memory(content: str, reference: str = "") -> dict:
    """保存一条记忆。reference 可选, 指向来源(KB文档名或commit id)。"""
    # TODO: mem0 集成, user_id 取自 x-user-id 请求头
    return {"note": "mem-mcp 骨架运行中, mem0 集成待实现", "content": content}


@mcp.tool()
def search_memory(query: str, top_k: int = 5) -> list[dict]:
    """检索当前用户的相关记忆。"""
    # TODO: mem0 search with user_id 隔离
    return []


if __name__ == "__main__":
    mcp.run(transport="http", host="0.0.0.0", port=8102, path="/mcp")
