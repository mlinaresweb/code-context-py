from __future__ import annotations

import json
from pathlib import PurePosixPath

from code_context_py.providers import FileProvider


class ProjectResolver:
    def __init__(self, provider: FileProvider, aliases: dict[str, str] | None = None):
        self.provider = provider
        self.aliases = aliases or {}
        self._loaded = False

    def resolve_imports(self, source_path: str, literals: list[str]) -> list[str]:
        self._load_project_aliases()
        base = PurePosixPath(source_path).parent
        candidates: list[str] = []
        for literal in literals:
            if literal.startswith("."):
                candidates.extend(_expand_path(str(base / literal)))
                continue
            candidates.extend(_expand_module_literal(literal))
            for alias, target in self.aliases.items():
                if literal == alias or literal.startswith(alias.rstrip("*").rstrip("/") + "/"):
                    suffix = literal.removeprefix(alias.rstrip("*")).lstrip("/")
                    candidates.extend(_expand_path(str(PurePosixPath(target.rstrip("*")) / suffix)))
        candidates.extend(_search_by_basename(candidates, self.provider))
        return _dedupe_existing(candidates, self.provider)

    def _load_project_aliases(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        for name in ("tsconfig.json", "jsconfig.json"):
            self._load_ts_aliases(name)
        self._load_composer_aliases("composer.json")

    def _load_ts_aliases(self, path: str) -> None:
        raw = self.provider.get_file(path)
        if not raw:
            return
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return
        options = data.get("compilerOptions") if isinstance(data, dict) else None
        if not isinstance(options, dict):
            return
        base_url = str(options.get("baseUrl") or ".").strip("./")
        paths = options.get("paths")
        if not isinstance(paths, dict):
            return
        for key, value in paths.items():
            if not isinstance(value, list) or not value:
                continue
            target = str(value[0])
            if base_url:
                target = str(PurePosixPath(base_url) / target)
            self.aliases.setdefault(str(key), target)

    def _load_composer_aliases(self, path: str) -> None:
        raw = self.provider.get_file(path)
        if not raw:
            return
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return
        autoload = data.get("autoload") if isinstance(data, dict) else None
        psr4 = autoload.get("psr-4") if isinstance(autoload, dict) else None
        if not isinstance(psr4, dict):
            return
        for key, value in psr4.items():
            if isinstance(value, str):
                self.aliases.setdefault(key.rstrip("\\"), value)


def _dedupe_existing(candidates: list[str], provider: FileProvider) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    listed_files = _listed_files(provider)
    for candidate in candidates:
        normalized = str(PurePosixPath(candidate))
        if normalized in seen:
            continue
        seen.add(normalized)
        if listed_files is not None:
            if normalized in listed_files:
                result.append(normalized)
            continue
        if provider.get_file(normalized) is not None:
            result.append(normalized)
    return result


def _listed_files(provider: FileProvider) -> set[str] | None:
    file_lister = getattr(provider, "list_files", None)
    if not callable(file_lister):
        return None
    files = file_lister()
    if not files:
        return None
    return {str(PurePosixPath(path)) for path in files}


def _expand_path(path: str) -> list[str]:
    normalized = str(PurePosixPath(path))
    if PurePosixPath(normalized).suffix:
        return [normalized]
    suffixes = [
        ".py",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".vue",
        ".php",
        ".java",
        ".astro",
        ".mjs",
        ".cjs",
        ".css",
        ".scss",
        ".sass",
        ".less",
        ".html",
        ".twig",
        ".blade.php",
        ".json",
        "/index.js",
        "/index.jsx",
        "/index.ts",
        "/index.tsx",
        "/index.vue",
        "/index.php",
    ]
    return [normalized + suffix for suffix in suffixes]


def _expand_module_literal(literal: str) -> list[str]:
    normalized = literal.replace("\\", "/").replace(".", "/").strip("/")
    if not normalized:
        return []
    bases = [normalized]
    if normalized.startswith("App/"):
        bases.append("app/" + normalized[4:])
        bases.append("src/" + normalized[4:])
    candidates: list[str] = []
    for base in bases:
        candidates.extend(_expand_path(base))
        candidates.extend(_expand_path("src/" + base))
        candidates.extend(_expand_path("app/" + base))
    return candidates


def _search_by_basename(candidates: list[str], provider: FileProvider) -> list[str]:
    file_lister = getattr(provider, "list_files", None)
    if not callable(file_lister):
        return []
    wanted = {PurePosixPath(candidate).stem.lower() for candidate in candidates if PurePosixPath(candidate).stem}
    if not wanted:
        return []
    matches: list[str] = []
    for path in file_lister():
        pure = PurePosixPath(path)
        if pure.stem.lower() in wanted:
            matches.append(str(pure))
        if len(matches) >= 80:
            break
    return matches
