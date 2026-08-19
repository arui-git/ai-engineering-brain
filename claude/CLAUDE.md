# 检索行为规则 (ai-engineering-brain)

本项目已接入内部扩展系统, 通过唯一的 `aeb` MCP 接口提供 kb(知识库) / code(代码仓库) / mem(记忆) 三类能力。

对外 MCP 地址：`http://<服务器IP>:8000/mcp`。
Gateway 内部使用 `kb_*`、`code_*`、`mem_*` 命名空间区分工具。

## 检索优先级

1. **内部知识问题**: 优先调用 `kb_search`; 确认内部无结果后才使用联网搜索, 并在答案中标注来源类型(内部/网络)
2. **代码实现类问题**: 先用 `code_grep_code` 精确查找; 概念性查询("XX 是怎么实现的")用 `code_search_code`
3. **版本/历史类问题**(如"某项目从哪个版本开始接入某依赖"): 必须用 `code_query_git_history`, **禁止凭训练记忆猜测版本号**; 需要细节时用 `code_get_commit_diff` / `code_get_file_at_version`
4. **记忆回顾**: 涉及"之前讨论过/我记得"类问题, 用 `mem_search_memory`; 重要结论用 `mem_save_memory` 保存并附 reference 来源

## 引用要求

所有引用外部知识的回答必须标注来源:
- 知识库: `来源: 文档名#章节`
- 代码: `来源: 仓库名 文件路径@版本/commit`
- 无可靠来源时明确说明"不确定", 不得编造
