from __future__ import annotations

import hashlib
from pathlib import Path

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
    patch_excerpts = _patch_excerpts(diff_text)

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
        reference_blocks = []
        if options.include_repo_references:
            reference_blocks = _repository_reference_blocks(
                path,
                lines,
                changed_lines,
                provider,
                adapters,
                options,
                edges,
                excluded={path, *resolved_imports},
            )
        contexts.append(
            FileContext(
                path=path,
                language_hint=language_hint(path),
                changed_lines=changed_lines,
                diff_excerpt=patch_excerpts.get(path),
                prelude=_prelude(lines, options.prelude_lines),
                symbols=symbols,
                primary_blocks=tuple(primary),
                related_blocks=tuple(related),
                dependency_blocks=tuple(dependency_blocks),
                reference_blocks=tuple(reference_blocks),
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
    target = _debug_target(diff_text, options, debug_path)
    if target:
        report.write_debug(
            target,
            llm_pack=report.to_llm_pack(
                max_chars=options.llm_pack_max_chars,
                max_block_chars=options.llm_pack_max_block_chars,
            ),
        )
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
        "include_repo_references": base.include_repo_references,
        "max_scan_files": base.max_scan_files,
        "max_reference_files": base.max_reference_files,
        "max_reference_blocks": base.max_reference_blocks,
        "ignored_path_parts": base.ignored_path_parts,
        "debug": base.debug,
        "debug_path": base.debug_path,
        "debug_dir": base.debug_dir,
        "debug_filename": base.debug_filename,
        "llm_pack_max_chars": base.llm_pack_max_chars,
        "llm_pack_max_block_chars": base.llm_pack_max_block_chars,
    }
    for key, value in overrides.items():
        if value is not None:
            values[key] = value
    return ExtractionOptions(**values)


def _debug_target(diff_text: str, options: ExtractionOptions, debug_path: str | None) -> str | None:
    if debug_path:
        return debug_path
    if options.debug_path:
        return options.debug_path
    if not options.debug:
        return None
    filename = options.debug_filename or f"{_diff_hash(diff_text)}.json"
    return str(Path(options.debug_dir) / filename)


def _diff_hash(diff_text: str) -> str:
    return hashlib.sha256(diff_text.encode("utf-8", errors="replace")).hexdigest()[:16]


def _patch_excerpts(diff_text: str) -> dict[str, str]:
    excerpts: dict[str, str] = {}
    current_path: str | None = None
    current_lines: list[str] = []
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            if current_path and current_lines:
                excerpts[current_path] = "\n".join(current_lines)
            current_path = _path_from_diff_header(line)
            current_lines = [line]
            continue
        if current_path:
            current_lines.append(line)
    if current_path and current_lines:
        excerpts[current_path] = "\n".join(current_lines)
    return excerpts


def _path_from_diff_header(line: str) -> str | None:
    parts = line.split()
    if len(parts) < 4:
        return None
    value = parts[3].strip().strip('"')
    if value.startswith("b/"):
        return value[2:]
    return value


def _primary_blocks(path, lines, changed_lines, adapter, options) -> list[ContextBlock]:
    ranges = [adapter.enclosing_range(lines, line, options.max_enclosing_lines) for line in changed_lines]
    return _blocks_from_ranges(path, lines, _merge_ranges(ranges), "changed enclosing block", "changed-line-enclosing-block", 10.0, options.max_blocks_per_file)


def _related_blocks(path, lines, changed_lines, primary, adapter, options) -> list[ContextBlock]:
    tokens = _changed_tokens(lines, changed_lines, adapter)
    call_tokens = _changed_call_tokens(lines, changed_lines)
    strong_tokens = _strong_context_tokens(tokens + call_tokens)
    if not tokens and not call_tokens:
        return []
    occupied = [(block.start_line, block.end_line) for block in primary]
    ranges: list[tuple[int, int, float]] = []
    symbols = adapter.extract_symbols(path, lines)
    changed_symbol_tokens = tuple(
        symbol.name
        for symbol in symbols
        if _inside_any(symbol.line, occupied) and _is_useful_reference_token(symbol.name, min_length=4)
    )
    for symbol in symbols:
        if _inside_any(symbol.line, occupied):
            continue
        if _symbol_matches_context(symbol.name, strong_tokens):
            start, end = adapter.related_range(lines, symbol.line, options.max_related_lines)
            ranges.append((start, end, 8.0 + symbol.score))
    for index, line in enumerate(lines, 1):
        if _inside_any(index, occupied):
            continue
        call_score = _call_token_score(line, changed_symbol_tokens)
        if call_score >= 1:
            start, end = adapter.related_range(lines, index, options.max_related_lines)
            ranges.append((start, end, float(call_score * 4)))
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
    adapter = adapters.adapter_for(path, "\n".join(lines))
    tokens = _strong_context_tokens(_changed_tokens(lines, changed_lines, adapter) + _changed_call_tokens(lines, changed_lines))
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


def _repository_reference_blocks(
    path,
    lines,
    changed_lines,
    provider,
    adapters,
    options,
    edges,
    excluded,
) -> list[ContextBlock]:
    file_lister = getattr(provider, "list_files", None)
    if not callable(file_lister):
        return []
    adapter = adapters.adapter_for(path, "\n".join(lines))
    tokens, strong_tokens = _reference_token_sets(path, lines, changed_lines, adapter)
    if not tokens:
        return []
    blocks: list[ContextBlock] = []
    scanned = 0
    referenced_files = 0
    for candidate in file_lister():
        if len(blocks) >= options.max_reference_blocks:
            break
        if scanned >= options.max_scan_files or referenced_files >= options.max_reference_files:
            break
        if candidate in excluded or not _is_candidate_source(candidate, options):
            continue
        scanned += 1
        content = provider.get_file(candidate)
        if content is None:
            continue
        candidate_lines = content.splitlines()
        candidate_adapter = adapters.adapter_for(candidate, content)
        ranges: list[tuple[int, int, float]] = []
        for index, line in enumerate(candidate_lines, 1):
            score = _token_score(line, tokens, candidate_adapter)
            strong_score = _token_score(line, strong_tokens, candidate_adapter)
            if strong_score >= 1 or score >= 2:
                start, end = candidate_adapter.related_range(candidate_lines, index, options.max_related_lines)
                ranges.append((start, end, float(score + strong_score)))
        if not ranges:
            continue
        referenced_files += 1
        sorted_ranges = sorted(ranges, key=lambda item: item[2], reverse=True)
        merged_ranges = _merge_scored_ranges(sorted_ranges)[:2]
        for start, end, score in merged_ranges:
            blocks.append(
                ContextBlock(
                    f"{candidate} repository reference",
                    start,
                    end,
                    _slice_text(candidate_lines, start, end),
                    "repository-wide-token-reference",
                    score,
                )
            )
            edges.append(ContextEdge(candidate, path, "references", "repository-wide token reference", min(1.0, score / 4)))
            if len(blocks) >= options.max_reference_blocks:
                break
    return blocks


def _reference_token_sets(path, lines, changed_lines, adapter) -> tuple[tuple[str, ...], tuple[str, ...]]:
    changed = set(_changed_tokens(lines, changed_lines, adapter, limit=32))
    nearby_symbols = {
        symbol.name
        for symbol in adapter.extract_symbols(path, lines)
        if any(abs(symbol.line - line) <= 25 for line in changed_lines)
    }
    symbol_parts = {_symbol_tail(symbol) for symbol in nearby_symbols}
    compound_changed = {
        token
        for token in changed
        if ("_" in token or "$" in token or any(char.isupper() for char in token[1:]))
    }
    strong = {
        token
        for token in nearby_symbols | symbol_parts | compound_changed
        if _is_useful_reference_token(token, min_length=4)
    }
    regular = {
        token
        for token in changed | strong
        if _is_useful_reference_token(token, min_length=4)
    }
    tokens = tuple(sorted(regular, key=lambda item: (-len(item), item))[:32])
    strong_tokens = tuple(sorted(strong, key=lambda item: (-len(item), item))[:24])
    return tokens, strong_tokens


def _symbol_tail(symbol: str) -> str:
    return symbol.rsplit(":", 1)[-1]


def _is_useful_reference_token(token: str, min_length: int = 3) -> bool:
    lowered = token.lower().strip("_$")
    if len(lowered) < min_length or lowered in _COMMON_TOKENS:
        return False
    if lowered.isdigit():
        return False
    return True


def _is_candidate_source(path: str, options: ExtractionOptions) -> bool:
    normalized = path.replace("\\", "/")
    parts = set(normalized.split("/"))
    if any(part in parts for part in options.ignored_path_parts):
        return False
    lowered = normalized.lower()
    blocked_suffixes = (
        ".avif",
        ".gif",
        ".ico",
        ".jpg",
        ".jpeg",
        ".lock",
        ".map",
        ".min.js",
        ".pdf",
        ".png",
        ".svg",
        ".webp",
        ".zip",
    )
    if lowered.endswith(blocked_suffixes):
        return False
    source_suffixes = (
        ".astro",
        ".blade.php",
        ".c",
        ".cc",
        ".cpp",
        ".cs",
        ".css",
        ".go",
        ".h",
        ".hpp",
        ".html",
        ".java",
        ".js",
        ".jsx",
        ".kt",
        ".less",
        ".mjs",
        ".php",
        ".py",
        ".rb",
        ".rs",
        ".sass",
        ".scss",
        ".swift",
        ".ts",
        ".tsx",
        ".twig",
        ".vue",
        ".xml",
    )
    return lowered.endswith(source_suffixes)


def _changed_tokens(lines, changed_lines, adapter, limit: int = 24) -> tuple[str, ...]:
    counts: dict[str, int] = {}
    for line_number in changed_lines:
        if 1 <= line_number <= len(lines):
            for token in adapter.tokens(lines[line_number - 1]):
                lowered = token.lower()
                if not _is_useful_reference_token(token):
                    continue
                counts[token] = counts.get(token, 0) + 1
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return tuple(token for token, _ in ranked[:limit])


def _changed_call_tokens(lines, changed_lines, limit: int = 24) -> tuple[str, ...]:
    counts: dict[str, int] = {}
    for line_number in changed_lines:
        if 1 <= line_number <= len(lines):
            for token in _call_like_tokens(lines[line_number - 1]):
                if not _is_useful_reference_token(token, min_length=4):
                    continue
                counts[token] = counts.get(token, 0) + 1
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return tuple(token for token, _ in ranked[:limit])


def _call_like_tokens(line: str) -> tuple[str, ...]:
    tokens: list[str] = []
    index = 0
    while index < len(line):
        char = line[index]
        if char.isalpha() or char in {"_", "$"}:
            start = index
            index += 1
            while index < len(line) and (line[index].isalnum() or line[index] in {"_", "$"}):
                index += 1
            token = line[start:index].lstrip("$")
            lookahead = index
            while lookahead < len(line) and line[lookahead].isspace():
                lookahead += 1
            if lookahead < len(line) and line[lookahead] == "(":
                tokens.append(token)
            continue
        index += 1
    return tuple(tokens)


def _strong_context_tokens(tokens: tuple[str, ...]) -> tuple[str, ...]:
    strong = []
    seen: set[str] = set()
    for token in tokens:
        lowered = token.lower().strip("_$")
        if token in seen or not _is_useful_reference_token(token, min_length=4):
            continue
        if "_" in token or "$" in token or any(char.isupper() for char in token[1:]) or len(lowered) >= 8:
            strong.append(token)
            seen.add(token)
    return tuple(strong[:32])


def _symbol_matches_context(symbol_name: str, tokens: tuple[str, ...]) -> bool:
    if not tokens:
        return False
    tail = _symbol_tail(symbol_name)
    return symbol_name in tokens or tail in tokens


def _call_token_score(line: str, tokens: tuple[str, ...]) -> int:
    calls = set(_call_like_tokens(line))
    return sum(1 for token in tokens if token in calls)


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
        if start <= last_end + 2:
            merged[-1] = (last_start, max(last_end, end))
        else:
            merged.append((start, end))
    return merged


def _merge_scored_ranges(ranges: list[tuple[int, int, float]]) -> list[tuple[int, int, float]]:
    if not ranges:
        return []
    ordered = sorted(ranges, key=lambda item: (item[0], item[1]))
    merged = [ordered[0]]
    for start, end, score in ordered[1:]:
        last_start, last_end, last_score = merged[-1]
        if start <= last_end + 2:
            merged[-1] = (last_start, max(last_end, end), max(last_score, score))
        else:
            merged.append((start, end, score))
    return sorted(merged, key=lambda item: item[2], reverse=True)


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
    "article",
    "button",
    "class",
    "count",
    "data",
    "echo",
    "import",
    "from",
    "html",
    "php",
    "section",
    "span",
    "total",
    "value",
}
