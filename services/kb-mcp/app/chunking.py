"""父子分块: Block 流聚合为 ParentChunk, 再滑窗切 ChildChunk。"""
import uuid
from dataclasses import dataclass, field

from config import CHILD_CHARS, CHILD_OVERLAP, PARENT_MAX_CHARS
from parsing import Block


@dataclass
class ChildChunk:
    text: str
    heading_path: str
    chunk_index: int


@dataclass
class ParentChunk:
    parent_id: str
    text: str
    heading_path: str
    children: list[ChildChunk] = field(default_factory=list)


def build_parent_child(blocks: list[Block]) -> list[ParentChunk]:
    parents = []
    heading_stack = []  # [(level, text)]
    buf = []
    buf_path = ""

    def flush():
        if not buf:
            return
        text = "\n\n".join(buf).strip()
        buf.clear()
        if text:
            parents.append(_make_parent(text, buf_path))

    for block in blocks:
        if block.kind == "heading":
            flush()
            while heading_stack and heading_stack[-1][0] >= block.level:
                heading_stack.pop()
            heading_stack.append((block.level, block.text))
            buf_path = "/".join(t for _, t in heading_stack)
            continue
        if not buf:
            buf_path = "/".join(t for _, t in heading_stack)
        # 超上限时在块边界切分; table/code 块不拆, 整块进入
        if buf and len("\n\n".join(buf)) + 2 + len(block.text) > PARENT_MAX_CHARS:
            flush()
            buf_path = "/".join(t for _, t in heading_stack)
        buf.append(block.text)
    flush()
    return parents


def _make_parent(text: str, heading_path: str) -> ParentChunk:
    parent = ParentChunk(parent_id=uuid.uuid4().hex, text=text, heading_path=heading_path)
    step = CHILD_CHARS - CHILD_OVERLAP
    if len(text) <= CHILD_CHARS:
        parent.children.append(ChildChunk(text=text, heading_path=heading_path, chunk_index=0))
        return parent
    index, start = 0, 0
    while start < len(text):
        piece = text[start:start + CHILD_CHARS].strip()
        if piece:
            parent.children.append(ChildChunk(text=piece, heading_path=heading_path, chunk_index=index))
            index += 1
        if start + CHILD_CHARS >= len(text):
            break
        start += step
    return parent
