from __future__ import annotations

from pathlib import PurePosixPath
from typing import Protocol

from code_context_py.models import SymbolReference


class LanguageAdapter(Protocol):
    name: str

    def supports(self, path: str, content: str) -> bool:
        ...

    def enclosing_range(self, lines: list[str], line_number: int, max_lines: int | None = None) -> tuple[int, int]:
        ...

    def related_range(self, lines: list[str], line_number: int, max_lines: int | None = None) -> tuple[int, int]:
        ...

    def extract_symbols(self, path: str, lines: list[str]) -> list[SymbolReference]:
        ...

    def extract_import_literals(self, path: str, lines: list[str]) -> list[str]:
        ...

    def tokens(self, text: str) -> list[str]:
        ...


class AdapterRegistry:
    def __init__(self, adapters: list[LanguageAdapter] | None = None):
        self.adapters = adapters or [WordPressAdapter()]
        self.generic = GenericAdapter()

    def register(self, adapter: LanguageAdapter) -> None:
        self.adapters.insert(0, adapter)

    def adapter_for(self, path: str, content: str) -> LanguageAdapter:
        for adapter in self.adapters:
            if adapter.supports(path, content):
                return adapter
        return self.generic


class GenericAdapter:
    name = "generic"

    def supports(self, path: str, content: str) -> bool:
        return True

    def enclosing_range(self, lines: list[str], line_number: int, max_lines: int | None = None) -> tuple[int, int]:
        if _brace_density(lines) > 0.015:
            return _brace_range(lines, line_number, max_lines)
        return _indent_range(lines, line_number, max_lines)

    def related_range(self, lines: list[str], line_number: int, max_lines: int | None = None) -> tuple[int, int]:
        return self.enclosing_range(lines, line_number, max_lines)

    def extract_symbols(self, path: str, lines: list[str]) -> list[SymbolReference]:
        symbols: list[SymbolReference] = []
        for index, line in enumerate(lines, 1):
            kind, name = _definition_signature(line)
            if kind and name:
                symbols.append(SymbolReference(name=name, kind=kind, file_path=path, line=index, score=1.0))
        return symbols

    def extract_import_literals(self, path: str, lines: list[str]) -> list[str]:
        values: list[str] = []
        for line in lines[:240]:
            stripped = line.strip()
            if not _looks_like_import_line(stripped):
                continue
            values.extend(_string_literals(stripped))
            values.extend(_module_imports(stripped))
        return values

    def tokens(self, text: str) -> list[str]:
        return scan_tokens(text)


class WordPressAdapter(GenericAdapter):
    name = "wordpress"

    def supports(self, path: str, content: str) -> bool:
        lowered_path = path.lower()
        if not lowered_path.endswith((".php", ".css", ".js", ".scss", ".sass", ".less")):
            return False
        markers = (
            "wp-content/",
            "wp-includes/",
            "wp-admin/",
            "functions.php",
            "template-parts/",
            "woocommerce/",
        )
        content_markers = (
            "add_action",
            "add_filter",
            "register_post_type",
            "register_taxonomy",
            "add_shortcode",
            "wp_enqueue_script",
            "wp_enqueue_style",
            "get_template_part",
            "locate_template",
        )
        lowered_content = content.lower()
        return any(marker in lowered_path for marker in markers) or any(marker in lowered_content for marker in content_markers)

    def enclosing_range(self, lines: list[str], line_number: int, max_lines: int | None = None) -> tuple[int, int]:
        return _brace_range(lines, line_number, max_lines)

    def related_range(self, lines: list[str], line_number: int, max_lines: int | None = None) -> tuple[int, int]:
        return _brace_range(lines, line_number, max_lines)

    def extract_symbols(self, path: str, lines: list[str]) -> list[SymbolReference]:
        symbols = super().extract_symbols(path, lines)
        for index, line in enumerate(lines, 1):
            lowered = line.lower()
            literals = _string_literals(line)
            if not literals:
                continue
            if "add_action" in lowered:
                symbols.append(SymbolReference(f"action:{literals[0]}", "wordpress_hook", path, index, 2.0))
            if "add_filter" in lowered:
                symbols.append(SymbolReference(f"filter:{literals[0]}", "wordpress_hook", path, index, 2.0))
            if "register_post_type" in lowered:
                symbols.append(SymbolReference(f"cpt:{literals[0]}", "wordpress_cpt", path, index, 2.0))
            if "register_taxonomy" in lowered:
                symbols.append(SymbolReference(f"taxonomy:{literals[0]}", "wordpress_taxonomy", path, index, 2.0))
            if "add_shortcode" in lowered:
                symbols.append(SymbolReference(f"shortcode:{literals[0]}", "wordpress_shortcode", path, index, 2.0))
            if "wp_enqueue_script" in lowered or "wp_enqueue_style" in lowered:
                symbols.append(SymbolReference(f"asset:{literals[0]}", "wordpress_asset", path, index, 1.5))
            if "get_template_part" in lowered or "locate_template" in lowered:
                symbols.append(SymbolReference(f"template:{literals[0]}", "wordpress_template", path, index, 1.5))
        return symbols

    def extract_import_literals(self, path: str, lines: list[str]) -> list[str]:
        if not path.lower().endswith((".php", ".blade.php")):
            return super().extract_import_literals(path, lines)
        values: list[str] = []
        for line in lines[:400]:
            stripped = line.strip()
            lowered = stripped.lower()
            literals = _string_literals(line)
            if _looks_like_php_use_line(stripped):
                values.extend(_module_imports(stripped))
            if not literals:
                continue
            if "get_template_part" in lowered:
                values.extend(_wordpress_template_candidates(literals))
            if "locate_template" in lowered:
                values.extend(literals)
            if _looks_like_php_include_line(stripped):
                values.extend(literals)
        return values


def language_hint(path: str) -> str:
    suffixes = PurePosixPath(path).suffixes
    if not suffixes:
        return ""
    if suffixes[-2:] == [".d", ".ts"]:
        return "d.ts"
    if suffixes[-2:] == [".blade", ".php"]:
        return "blade.php"
    return suffixes[-1].lstrip(".")


def scan_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    current: list[str] = []
    for char in text:
        if char.isalnum() or char in {"_", "$"}:
            current.append(char)
        elif current:
            tokens.append("".join(current))
            current = []
    if current:
        tokens.append("".join(current))
    return tokens


def _definition_signature(line: str) -> tuple[str | None, str | None]:
    stripped = line.strip()
    tokens = scan_tokens(stripped)
    if not tokens:
        return None, None
    lowered = [token.lower() for token in tokens]
    if lowered[0] in {"def", "function", "class", "interface", "trait", "enum"} and len(tokens) > 1:
        return lowered[0], tokens[1]
    if lowered[0] in {"export", "public", "private", "protected", "static", "async"}:
        for marker in ("function", "class", "interface", "type", "const", "let", "var"):
            if marker in lowered:
                index = lowered.index(marker)
                if index + 1 < len(tokens):
                    return marker, tokens[index + 1]
    if lowered[0] in {"const", "let", "var", "type"} and len(tokens) > 1:
        return lowered[0], tokens[1]
    return None, None


def _looks_like_import_line(line: str) -> bool:
    lowered = line.lower()
    signals = ("import", "from", "require", "include", "template", "component", "use ", "extends")
    return any(signal in lowered for signal in signals)


def _string_literals(line: str) -> list[str]:
    values: list[str] = []
    quote: str | None = None
    current: list[str] = []
    escaped = False
    for char in line:
        if quote:
            if escaped:
                current.append(char)
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                values.append("".join(current))
                quote = None
                current = []
            else:
                current.append(char)
        elif char in {"'", '"'}:
            quote = char
    return values


def _module_imports(line: str) -> list[str]:
    stripped = line.strip().rstrip(";")
    lowered_line = stripped.lower()
    if lowered_line.startswith("from ") and " import " in lowered_line:
        module = stripped[5 : lowered_line.index(" import ")].strip()
        if module:
            return [module.replace("\\", "/").replace(".", "/")]
    if lowered_line.startswith("import "):
        raw_modules = stripped[7:].split(",")
        values = []
        for raw_module in raw_modules:
            module = raw_module.strip().split()[0] if raw_module.strip() else ""
            if module:
                values.append(module.replace("\\", "/").replace(".", "/"))
        if values:
            return values[:8]
    cleaned = line.replace(";", " ").replace(",", " ")
    tokens = scan_tokens(cleaned)
    if not tokens:
        return []
    lowered = [token.lower() for token in tokens]
    values: list[str] = []
    if lowered[0] == "from" and len(tokens) > 1:
        values.append(tokens[1].replace("_", "/"))
    if lowered[0] == "import" and len(tokens) > 1:
        for token in tokens[1:]:
            if token.lower() in {"as", "from", "type"}:
                break
            values.append(token.replace("_", "/"))
    if lowered[0] == "use" and len(tokens) > 1:
        values.append("/".join(tokens[1:]))
    return values[:8]


def _wordpress_template_candidates(literals: list[str]) -> list[str]:
    if not literals:
        return []
    candidates = [literals[0]]
    if len(literals) > 1:
        candidates.append(f"{literals[0]}-{literals[1]}")
    result: list[str] = []
    for candidate in candidates:
        result.append(candidate)
        result.append(candidate + ".php")
    return result


def _brace_density(lines: list[str]) -> float:
    chars = sum(len(line) for line in lines) or 1
    braces = sum(line.count("{") + line.count("}") for line in lines)
    return braces / chars


def _brace_range(lines: list[str], line_number: int, max_lines: int | None) -> tuple[int, int]:
    target = min(max(line_number, 1), len(lines))
    block_start = _nearest_open_brace_line(lines, target)
    if block_start is None:
        return _indent_range(lines, line_number, max_lines)
    block_end = _matching_close_brace_line(lines, block_start) or target
    start = _expand_call_context_start(lines, block_start)
    end = max(block_end, target)
    if start < block_start and "{" in _code_chars(lines[start - 1]):
        end = max(end, _matching_close_brace_line(lines, start) or end)
    if max_lines is not None and end - start + 1 > max_lines:
        half = max(max_lines // 2, 1)
        start = max(1, target - half)
        end = min(len(lines), start + max_lines - 1)
    return max(1, start), min(len(lines), end)


def _nearest_open_brace_line(lines: list[str], target: int) -> int | None:
    stack: list[int] = []
    closing_owner: int | None = None
    for index, line in enumerate(lines[:target], 1):
        for char in _code_chars(line):
            if char == "{":
                stack.append(index)
            elif char == "}" and stack:
                if index == target and closing_owner is None:
                    closing_owner = stack[-1]
                stack.pop()
    if closing_owner is not None:
        return closing_owner
    if stack:
        return stack[-1]
    return None


def _matching_close_brace_line(lines: list[str], start_line: int) -> int | None:
    depth = 0
    opened = False
    for index, line in enumerate(lines[start_line - 1 :], start_line):
        for char in _code_chars(line):
            if char == "{":
                depth += 1
                opened = True
            elif char == "}" and opened:
                depth -= 1
                if depth <= 0:
                    return index
    return None


def _code_chars(line: str) -> str:
    result: list[str] = []
    quote: str | None = None
    escaped = False
    index = 0
    while index < len(line):
        char = line[index]
        next_char = line[index + 1] if index + 1 < len(line) else ""
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            result.append(" ")
        elif char in {"'", '"', "`"}:
            quote = char
            result.append(" ")
        elif char == "/" and next_char == "/":
            break
        elif char == "#":
            break
        else:
            result.append(char)
        index += 1
    return "".join(result)


def _expand_call_context_start(lines: list[str], block_start: int) -> int:
    start = block_start
    for candidate in range(block_start - 1, max(block_start - 7, 0), -1):
        stripped = lines[candidate - 1].strip()
        if not stripped:
            break
        if stripped.startswith(("}", "return ")):
            break
        if stripped.endswith(";") or stripped.endswith(");"):
            break
        start = candidate
    return start


def _indent_range(lines: list[str], line_number: int, max_lines: int | None) -> tuple[int, int]:
    target = min(max(line_number, 1), len(lines))
    target_indent = _indent(lines[target - 1])
    start = target
    while start > 1:
        previous = lines[start - 2]
        if previous.strip() and _indent(previous) < target_indent:
            break
        start -= 1
        if max_lines is not None and target - start > max_lines // 2:
            break
    end = target
    while end < len(lines):
        current = lines[end]
        if current.strip() and _indent(current) < target_indent and end > target:
            break
        end += 1
        if max_lines is not None and end - target > max_lines // 2:
            break
    return max(1, start), min(len(lines), end)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def _is_boundary_line(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and not stripped.startswith("//") and not stripped.startswith("*")


def _looks_like_php_use_line(line: str) -> bool:
    lowered = line.lower()
    return lowered.startswith("use ") and lowered.endswith(";")


def _looks_like_php_include_line(line: str) -> bool:
    lowered = line.lower()
    return lowered.startswith(("require ", "require(", "require_once ", "require_once(", "include ", "include(", "include_once ", "include_once("))
