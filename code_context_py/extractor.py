from __future__ import annotations

from code_context_py.adapters import AdapterRegistry, language_hint
from code_context_py.models import CodeContextReport, ContextBlock, ContextEdge, ExtractionOptions, FileContext
from code_context_py.providers import FileProvider
from code_context_py.resolver import ProjectResolver
from code_context_py.unified_diff import parse_unified_diff


def build_context_from_diff(
    diff_text: str,
    provider: FileProvider,
    *,
    options: ExtractionOptions | None = None,
    adapters: AdapterRegistry | None = None,
    aliases: dict[str, str] | None = None,
    debug: bool | None = None,
    debug_path: str | None = None,
) -> CodeContextReport:
    options = _merge_options(options, debug=debug, debug_path=debug_path)
    adapters = adapters or AdapterRegistry()
    resolver = ProjectResolver(provider, aliases=aliases)
    contexts: list[FileContext] = []
    edges: list[ContextEdge] = []
    warnings: list[str] = []

    for changed_file in parse_unified_diff(diff_text)[: options.max_changed_files]:
        path = changed_file.path
        if not path or changed_file.is_deleted:
            continue
        content = provider.get_file(path)
        if content is None:
            warnings.append(f"Could not load changed file: {path}")
            continue
        lines = content.splitlines()
        changed_lines = tuple(sorted({line for hunk in changed_file.hunks for line in hunk.changed_new_lines if line > 0}))
        if not changed_lines:
            continue
        adapter = adapters.adapter_for(path, content)
        imports = adapter.extract_import_literals(path, lines)
        resolved_imports = resolver.resolve_imports(path, imports) if options.follow_dependencies else []
        primary = _primary_blocks(path, lines, changed_lines, adapter, options)
        related = _related_blocks(path, lines, changed_lines, primary, adapter, options)
        symbols = tuple(adapter.extract_symbols(path, lines)) if options.include_symbols else ()
        dependency_blocks = []
        if options.follow_dependencies:
            dependency_blocks = _dependency_blocks(
                path,
                lines,
                changed_lines,
                resolved_imports,
                provider,
                resolver,
                adapters,
                options,
                edges,
                visited={path},
                depth=options.dependency_depth,
            )
        contexts.append(
            FileContext(
                path=path,
                language_hint=language_hint(path),
                changed_lines=changed_lines,
                prelude=_prelude(lines, options.prelude_lines),
                symbols=symbols,
                primary_blocks=tuple(primary),
                related_blocks=tuple(related),
                dependency_blocks=tuple(dependency_blocks),
                imports=tuple(resolved_imports),
            )
        )
        if options.include_graph:
            for import_path in resolved_imports:
                edges.append(ContextEdge(path, import_path, "imports", "local import resolved", 1.0))
            for symbol in symbols:
                if any(block.start_line <= symbol.line <= block.end_line for block in primary):
                    edges.append(ContextEdge(path, f"{path}:{symbol.name}", "defines", "symbol inside changed block", 1.0))

    report = CodeContextReport(tuple(contexts), tuple(edges), tuple(warnings))
    target = debug_path or options.debug_path or (options.debug_filename if options.debug else None)
    if target:
        report.write_debug(target)
    return report


def _merge_options(options: ExtractionOptions | None, **overrides) -> ExtractionOptions:
    base = options or ExtractionOptions()
    values = {
        "max_changed_files": base.max_changed_files,
        "max_blocks_per_file": base.max_blocks_per_file,
        "max_enclosing_lines": base.max_enclosing_lines,
        "max_related_lines": base.max_related_lines,
        "prelude_lines": base.prelude_lines,
        "follow_dependencies": base.follow_dependencies,
        "dependency_depth": base.dependency_depth,
        "max_dependency_files": base.max_dependency_files,
        "include_symbols": base.include_symbols,
        "include_graph": base.include_graph,
        "debug": base.debug,
        "debug_path": base.debug_path,
        "debug_filename": base.debug_filename,
    }
    for key, value in overrides.items():
        if value is not None:
            values[key] = value
    return ExtractionOptions(**values)


def _primary_blocks(path, lines, changed_lines, adapter, options) -> list[ContextBlock]:
    ranges = [adapter.enclosing_range(lines, line, options.max_enclosing_lines) for line in changed_lines]
    return _blocks_from_ranges(path, lines, _merge_ranges(ranges), "changed enclosing block", "changed-line-enclosing-block", 10.0, options.max_blocks_per_file)


def _related_blocks(path, lines, changed_lines, primary, adapter, options) -> list[ContextBlock]:
    tokens = _changed_tokens(lines, changed_lines, adapter)
    if not tokens:
        return []
    occupied = [(block.start_line, block.end_line) for block in primary]
    ranges: list[tuple[int, int, float]] = []
    for index, line in enumerate(lines, 1):
        if _inside_any(index, occupied):
            continue
        score = _token_score(line, tokens, adapter)
        if score >= 2:
            start, end = adapter.related_range(lines, index, options.max_related_lines)
            ranges.append((start, end, float(score)))
        if len(ranges) >= options.max_blocks_per_file * 3:
            break
    merged = [(start, end) for start, end, _ in sorted(ranges, key=lambda item: item[2], reverse=True)]
    return _blocks_from_ranges(path, lines, _merge_ranges(merged), "same-file related block", "changed-token-reference", 4.0, options.max_blocks_per_file)


def _dependency_blocks(
    path,
    lines,
    changed_lines,
    imports,
    provider,
    resolver,
    adapters,
    options,
    edges,
    visited,
    depth,
) -> list[ContextBlock]:
    if depth <= 0 or len(visited) >= options.max_dependency_files:
        return []
    tokens = _changed_tokens(lines, changed_lines, adapters.adapter_for(path, "\n".join(lines)))
    blocks: list[ContextBlock] = []
    for import_path in imports:
        if import_path in visited or len(visited) >= options.max_dependency_files:
            continue
        visited.add(import_path)
        content = provider.get_file(import_path)
        if content is None:
            continue
        import_lines = content.splitlines()
        adapter = adapters.adapter_for(import_path, content)
        ranges: list[tuple[int, int, float]] = []
        for index, line in enumerate(import_lines, 1):
            score = _token_score(line, tokens, adapter)
            if score >= 1:
                start, end = adapter.related_range(import_lines, index, options.max_related_lines)
                ranges.append((start, end, float(score)))
        if not ranges:
            prelude = _prelude(import_lines, min(options.prelude_lines, 80))
            if prelude:
                blocks.append(ContextBlock(f"{import_path} prelude", 1, min(len(import_lines), 80), prelude, "dependency-prelude", 1.0))
        else:
            for start, end in _merge_ranges([(start, end) for start, end, _ in sorted(ranges, key=lambda item: item[2], reverse=True)])[:2]:
                blocks.append(ContextBlock(f"{import_path} referenced block", start, end, _slice_text(import_lines, start, end), "dependency-token-reference", 3.0))
        edges.append(ContextEdge(path, import_path, "depends_on", "dependency traversed", 1.0))
        nested_imports = resolver.resolve_imports(import_path, adapter.extract_import_literals(import_path, import_lines))
        if nested_imports and len(blocks) < options.max_blocks_per_file:
            blocks.extend(
                _dependency_blocks(import_path, import_lines, tuple(range(1, min(len(import_lines), 80) + 1)), nested_imports, provider, resolver, adapters, options, edges, visited, depth - 1)
            )
        if len(blocks) >= options.max_blocks_per_file:
            break
    return blocks[: options.max_blocks_per_file]


def _changed_tokens(lines, changed_lines, adapter, limit: int = 24) -> tuple[str, ...]:
    counts: dict[str, int] = {}
    for line_number in changed_lines:
        if 1 <= line_number <= len(lines):
            for token in adapter.tokens(lines[line_number - 1]):
                lowered = token.lower()
                if len(token) < 3 or lowered in _COMMON_TOKENS:
                    continue
                counts[token] = counts.get(token, 0) + 1
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return tuple(token for token, _ in ranked[:limit])


def _token_score(line: str, tokens: tuple[str, ...], adapter) -> int:
    line_tokens = set(adapter.tokens(line))
    return sum(1 for token in tokens if token in line_tokens)


def _blocks_from_ranges(path, lines, ranges, title, reason, score, limit) -> list[ContextBlock]:
    blocks: list[ContextBlock] = []
    for start, end in ranges[:limit]:
        text = _slice_text(lines, start, end)
        if text.strip():
            blocks.append(ContextBlock(title, start, end, text, reason, score))
    return blocks


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not ranges:
        return []
    sorted_ranges = sorted(ranges)
    merged = [sorted_ranges[0]]
    for start, end in sorted_ranges[1:]:
        last_start, last_end = merged[-1]
        if start <= last_end + 8:
            merged[-1] = (last_start, max(last_end, end))
        else:
            merged.append((start, end))
    return merged


def _inside_any(line_number: int, ranges: list[tuple[int, int]]) -> bool:
    return any(start <= line_number <= end for start, end in ranges)


def _slice_text(lines: list[str], start: int, end: int) -> str:
    selected = lines[max(start - 1, 0) : min(end, len(lines))]
    return "\n".join(f"{index + start}: {line}" for index, line in enumerate(selected))


def _prelude(lines: list[str], limit: int) -> str | None:
    if not lines or limit <= 0:
        return None
    return _slice_text(lines, 1, min(len(lines), limit))


_COMMON_TOKENS = {
    "the",
    "and",
    "for",
    "let",
    "var",
    "const",
    "return",
    "this",
    "true",
    "false",
    "null",
    "none",
    "class",
    "function",
    "public",
    "private",
    "static",
    "async",
    "await",
    "import",
    "from",
}
