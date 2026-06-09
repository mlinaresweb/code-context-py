from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class ExtractionOptions:
    max_changed_files: int = 50
    max_blocks_per_file: int = 8
    max_enclosing_lines: int | None = None
    max_related_lines: int | None = 500
    prelude_lines: int = 120
    follow_dependencies: bool = True
    dependency_depth: int = 2
    max_dependency_files: int = 24
    include_symbols: bool = True
    include_graph: bool = True
    include_repo_references: bool = True
    max_scan_files: int = 5000
    max_reference_files: int = 24
    max_reference_blocks: int = 24
    ignored_path_parts: tuple[str, ...] = (
        ".git",
        ".next",
        ".nuxt",
        ".venv",
        "__pycache__",
        "build",
        "coverage",
        "dist",
        "node_modules",
        "vendor",
    )
    debug: bool = False
    debug_path: str | None = None
    debug_filename: str = "code-context-debug.json"


@dataclass(frozen=True)
class LlmPackOptions:
    max_chars: int | None = None
    max_block_chars: int | None = None
    include_debug_notes: bool = False


@dataclass(frozen=True)
class DiffHunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    changed_new_lines: tuple[int, ...] = ()


@dataclass(frozen=True)
class ChangedFile:
    old_path: str | None
    new_path: str | None
    hunks: tuple[DiffHunk, ...] = ()
    is_deleted: bool = False
    is_new: bool = False
    is_renamed: bool = False

    @property
    def path(self) -> str | None:
        return self.new_path or self.old_path


@dataclass(frozen=True)
class SymbolReference:
    name: str
    kind: str
    file_path: str
    line: int
    score: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ContextEdge:
    source: str
    target: str
    kind: str
    reason: str
    score: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ContextBlock:
    title: str
    start_line: int
    end_line: int
    text: str
    reason: str
    score: float = 0.0

    @property
    def line_count(self) -> int:
        return max(0, self.end_line - self.start_line + 1)

    def prompt_text(self, max_chars: int | None = None) -> str:
        return _maybe_compact(self.text, max_chars)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class FileContext:
    path: str
    language_hint: str
    changed_lines: tuple[int, ...] = ()
    diff_excerpt: str | None = None
    prelude: str | None = None
    symbols: tuple[SymbolReference, ...] = ()
    primary_blocks: tuple[ContextBlock, ...] = ()
    related_blocks: tuple[ContextBlock, ...] = ()
    dependency_blocks: tuple[ContextBlock, ...] = ()
    reference_blocks: tuple[ContextBlock, ...] = ()
    imports: tuple[str, ...] = ()

    def all_blocks(self) -> tuple[ContextBlock, ...]:
        return self.primary_blocks + self.related_blocks + self.dependency_blocks + self.reference_blocks

    def to_prompt(self, options: LlmPackOptions | None = None) -> str:
        options = options or LlmPackOptions()
        parts = [f"## File: {self.path}", f"Language hint: {self.language_hint or 'unknown'}"]
        if self.changed_lines:
            parts.append("Changed lines: " + ", ".join(str(line) for line in self.changed_lines[:120]))
        if self.diff_excerpt:
            parts.append("### File patch")
            parts.append(_fence(_maybe_compact(self.diff_excerpt, options.max_block_chars)))
        if self.imports:
            parts.append("Local imports: " + ", ".join(self.imports[:30]))
        if self.symbols:
            rendered = [f"{item.kind}:{item.name}@{item.line}" for item in self.symbols[:40]]
            parts.append("Detected symbols: " + ", ".join(rendered))
        if self.prelude:
            parts.append("### File prelude")
            parts.append(_fence(_maybe_compact(self.prelude, options.max_block_chars)))
        _append_blocks(parts, "### Changed enclosing context", self.primary_blocks, options)
        _append_blocks(parts, "### Same-file related context", self.related_blocks, options)
        _append_blocks(parts, "### Dependency context", self.dependency_blocks, options)
        _append_blocks(parts, "### Repository reference context", self.reference_blocks, options)
        return "\n\n".join(parts)

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "language_hint": self.language_hint,
            "changed_lines": list(self.changed_lines),
            "diff_excerpt": self.diff_excerpt,
            "prelude": self.prelude,
            "symbols": [symbol.to_dict() for symbol in self.symbols],
            "primary_blocks": [block.to_dict() for block in self.primary_blocks],
            "related_blocks": [block.to_dict() for block in self.related_blocks],
            "dependency_blocks": [block.to_dict() for block in self.dependency_blocks],
            "reference_blocks": [block.to_dict() for block in self.reference_blocks],
            "imports": list(self.imports),
        }


@dataclass(frozen=True)
class CodeContextReport:
    files: tuple[FileContext, ...] = field(default_factory=tuple)
    edges: tuple[ContextEdge, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = ()

    def to_prompt(self) -> str:
        return self._render(LlmPackOptions())

    def to_llm_pack(self, max_chars: int | None = None, max_block_chars: int | None = None) -> str:
        return self._render(LlmPackOptions(max_chars=max_chars, max_block_chars=max_block_chars))

    def _render(self, options: LlmPackOptions) -> str:
        header = self._header_prompt()
        parts = [header] if header else []
        used = len(header)
        truncated = False
        for file in self.files:
            file_text = file.to_prompt(options)
            separator = "\n\n" if parts else ""
            if options.max_chars is None or used + len(separator) + len(file_text) <= options.max_chars:
                parts.append(file_text)
                used += len(separator) + len(file_text)
                continue
            remaining = options.max_chars - used - len(separator) - 120
            if remaining > 600:
                parts.append(_compact(file_text, remaining))
            truncated = True
            break
        text = "\n\n".join(parts)
        if truncated:
            text = text.rstrip() + "\n\n[context truncated by code-context-py budget]"
        return text

    def _header_prompt(self) -> str:
        parts = ["# Code Context Report"]
        if self.edges:
            parts.append("## Context graph")
            for edge in self.edges[:80]:
                parts.append(f"- {edge.kind}: {edge.source} -> {edge.target} ({edge.reason})")
        if self.warnings:
            parts.append("## Warnings")
            for warning in self.warnings[:30]:
                parts.append(f"- {warning}")
        return "\n".join(parts)

    def to_debug_dict(self) -> dict:
        return {
            "files": [file.to_dict() for file in self.files],
            "edges": [edge.to_dict() for edge in self.edges],
            "warnings": list(self.warnings),
        }

    def write_debug(self, path: str) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8") as file:
            json.dump(self.to_debug_dict(), file, ensure_ascii=False, indent=2)


def _append_blocks(parts: list[str], title: str, blocks: tuple[ContextBlock, ...], options: LlmPackOptions) -> None:
    if not blocks:
        return
    parts.append(title)
    for block in blocks:
        suffix = f"{block.start_line}-{block.end_line}, score={block.score:.2f}, reason={block.reason}"
        parts.append(f"#### {block.title} ({suffix})")
        if options.include_debug_notes:
            parts.append(f"Reason: {block.reason}")
        parts.append(_fence(block.prompt_text(options.max_block_chars)))


def _fence(text: str) -> str:
    return f"```\n{text.rstrip()}\n```"


def _maybe_compact(text: str, max_chars: int | None) -> str:
    if max_chars is None:
        return text
    return _compact(text, max_chars)


def _compact(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    if max_chars <= 200:
        return text[:max_chars]
    head = max_chars // 2
    tail = max_chars - head - 80
    return text[:head].rstrip() + "\n...[snip]...\n" + text[-tail:].lstrip()
