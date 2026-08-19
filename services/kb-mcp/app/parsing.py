"""文档解析: 按后缀把 md/txt/docx 解析为统一 Block 流。"""
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Block:
    kind: str  # heading/paragraph/table/list/code
    text: str
    level: int = 0  # 仅 heading 用 (1-6)


def parse_document(path: Path) -> list[Block]:
    suffix = path.suffix.lower()
    if suffix in (".md", ".markdown"):
        return _parse_markdown(path)
    if suffix == ".txt":
        return _parse_txt(path)
    if suffix == ".docx":
        return _parse_docx(path)
    raise ValueError("unsupported document format: %s" % suffix)


def _parse_txt(path: Path) -> list:
    text = path.read_text(encoding="utf-8", errors="replace")
    blocks = []
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if para:
            blocks.append(Block(kind="paragraph", text=para))
    return blocks


_HEADING_STYLE_RE = re.compile(r"^(?:Heading|标题)\s*(\d+)$")


def _docx_heading_level(paragraph):
    name = paragraph.style.name or ""
    m = _HEADING_STYLE_RE.match(name)
    if m:
        return int(m.group(1))
    pPr = paragraph._p.pPr
    if pPr is not None and pPr.outlineLvl is not None:
        return int(pPr.outlineLvl.val) + 1
    return None


def _docx_iter_block_items(document):
    from docx.document import Document as _Document
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    if not isinstance(document, _Document):
        raise ValueError("unsupported parent")
    for child in document.element.body.iterchildren():
        if isinstance(child, CT_P):
            yield Paragraph(child, document)
        elif isinstance(child, CT_Tbl):
            yield Table(child, document)


def _docx_table_to_markdown(table) -> str:
    lines = []
    for i, row in enumerate(table.rows):
        seen, cells = set(), []
        for cell in row.cells:
            key = id(cell._tc)  # 合并单元格按 _tc 去重
            if key not in seen:
                seen.add(key)
                cells.append(cell.text.replace("\n", " ").replace("|", "\\|").strip())
        lines.append("| " + " | ".join(cells) + " |")
        if i == 0:
            lines.append("| " + " | ".join(["---"] * len(cells)) + " |")
    return "\n".join(lines)


def _parse_docx(path: Path) -> list:
    from docx import Document
    from docx.table import Table

    document = Document(str(path))
    blocks = []
    for item in _docx_iter_block_items(document):
        if isinstance(item, Table):
            blocks.append(Block(kind="table", text=_docx_table_to_markdown(item)))
            continue
        text = item.text.strip()
        if not text:
            continue
        level = _docx_heading_level(item)
        if level is not None:
            blocks.append(Block(kind="heading", text=text, level=min(max(level, 1), 6)))
        else:
            style_name = item.style.name or ""
            kind = "list" if style_name.startswith("List") else "paragraph"
            blocks.append(Block(kind=kind, text=text))
    return blocks


def _parse_markdown(path: Path) -> list:
    from markdown_it import MarkdownIt

    text = path.read_text(encoding="utf-8", errors="replace")
    md = MarkdownIt("gfm-like")  # commonmark 默认 preset 不含 table 规则, 需显式启用 GFM
    tokens = md.parse(text)
    src_lines = text.splitlines()
    blocks, i = [], 0
    while i < len(tokens):
        t = tokens[i]
        if t.type == "heading_open":
            level = int(t.tag[1])
            blocks.append(Block(kind="heading", text=tokens[i + 1].content.strip(), level=level))
            i += 3
        elif t.type in ("fence", "code_block"):
            blocks.append(Block(kind="code", text=t.content.rstrip("\n")))
            i += 1
        elif t.type == "table_open":
            if t.map is None:
                i += 1
                continue
            start, end = t.map
            depth, j = 1, i + 1
            while depth:
                if tokens[j].type == "table_open":
                    depth += 1
                elif tokens[j].type == "table_close":
                    depth -= 1
                j += 1
            blocks.append(Block(kind="table", text="\n".join(src_lines[start:end]).strip()))
            i = j
        elif t.type in ("bullet_list_open", "ordered_list_open"):
            ordered = t.type == "ordered_list_open"
            depth, j = 1, i + 1
            items = []
            while depth:
                tj = tokens[j]
                if tj.type in ("bullet_list_open", "ordered_list_open"):
                    depth += 1
                elif tj.type in ("bullet_list_close", "ordered_list_close"):
                    depth -= 1
                elif tj.type == "inline":
                    items.append((depth, tj.content.strip()))
                j += 1
            lines = []
            for n, (d, item) in enumerate(items, 1):
                prefix = "%d. " % n if (ordered and d == 1) else "- "
                lines.append("  " * (d - 1) + prefix + item)
            if lines:
                blocks.append(Block(kind="list", text="\n".join(lines)))
            i = j
        elif t.type == "paragraph_open":
            content = tokens[i + 1].content.strip()
            if content:
                blocks.append(Block(kind="paragraph", text=content))
            i += 3
        else:
            i += 1
    return blocks
