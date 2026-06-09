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
        values = super().extract_import_literals(path, lines)
        for line in lines[:400]:
            lowered = line.lower()
            literals = _string_literals(line)
            if not literals:
                continue
            if "get_template_part" in lowered:
                values.extend(_wordpress_template_candidates(literals))
            if "locate_template" in lowered:
                values.extend(literals)
            if "require" in lowered or "include" in lowered:
                values.extend(literals)
            if "wp_enqueue_script" in lowered or "wp_enqueue_style" in lowered:
                values.extend(literal for literal in literals if "/" in literal or "." in literal)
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
    depths = _brace_depths(lines)
    target_depth = depths[target - 1] if depths else 0
    start = target
    while start > 1:
        if depths[start - 2] < target_depth and _is_boundary_line(lines[start - 2]):
            break
        start -= 1
        if max_lines is not None and target - start > max_lines // 2:
            break
    end = target
    while end < len(lines):
        if depths[end - 1] < target_depth and end > target:
            break
        end += 1
        if max_lines is not None and end - target > max_lines // 2:
            break
    return max(1, start), min(len(lines), end)


def _brace_depths(lines: list[str]) -> list[int]:
    depths: list[int] = []
    depth = 0
    for line in lines:
        depth += line.count("{")
        depths.append(depth)
        depth = max(0, depth - line.count("}"))
    return depths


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
