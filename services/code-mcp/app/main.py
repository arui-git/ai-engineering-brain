"""code-mcp: 代码仓库理解 MCP 服务 (骨架)。

规划(双引擎):
A. git 元数据库 (Postgres): commits / tags / dependency_changes / file_changes
   - 版本溯源类问题(如"某项目从哪个版本开始接入某依赖")走 SQL 精确查询
B. 代码语义索引: tree-sitter AST 分块 + Qdrant 向量
   - 概念性查询; 精确查找优先用 grep_code
当前为占位实现, 仅验证 MCP 链路连通。
"""
from fastmcp import FastMCP

mcp = FastMCP("aeb-code")


@mcp.tool()
def search_code(repo: str, query: str, top_k: int = 10) -> list[dict]:
    """语义代码搜索: 按功能/概念查找代码片段。"""
    # TODO: Qdrant 向量检索 (AST 分块索引)
    return [{"note": "code-mcp 骨架运行中, 语义搜索待实现", "repo": repo, "query": query}]


@mcp.tool()
def grep_code(repo: str, pattern: str) -> list[dict]:
    """精确关键字/正则搜索代码。精确定位优先用此工具。"""
    # TODO: 在 /data/repos/<repo> 执行 ripgrep
    return []


@mcp.tool()
def query_git_history(repo: str, keyword: str) -> list[dict]:
    """结构化查询 git 历史: 提交、版本(tag)、依赖变更。
    版本溯源类问题(如"从哪个版本开始接入某依赖")必须用此工具。"""
    # TODO: 查 Postgres dependency_changes/commits/tags 表
    return []


@mcp.tool()
def get_commit_diff(repo: str, commit: str) -> str:
    """获取某次提交的完整 diff。"""
    # TODO: GitPython 读取 diff
    return ""


@mcp.tool()
def get_file_at_version(repo: str, path: str, ref: str) -> str:
    """获取某文件在指定版本(ref: tag/commit/branch)的内容。"""
    # TODO: git show <ref>:<path>
    return ""


if __name__ == "__main__":
    mcp.run(transport="http", host="0.0.0.0", port=8101, path="/mcp")
