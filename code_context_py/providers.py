from __future__ import annotations

import base64
import json
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Protocol


class FileProvider(Protocol):
    def get_file(self, path: str) -> str | None:
        ...

    def list_files(self) -> list[str]:
        ...


class CallbackFileProvider:
    def __init__(self, loader: Callable[[str], str | None], file_lister: Callable[[], list[str]] | None = None):
        self.loader = loader
        self.file_lister = file_lister

    def get_file(self, path: str) -> str | None:
        return self.loader(path)

    def list_files(self) -> list[str]:
        return self.file_lister() if self.file_lister else []


class LocalGitFileProvider:
    def __init__(self, repository_path: str | Path, ref: str):
        self.repository_path = Path(repository_path)
        self.ref = ref

    def get_file(self, path: str) -> str | None:
        safe_directory = str(self.repository_path).replace("\\", "/")
        try:
            completed = subprocess.run(
                ["git", "-c", f"safe.directory={safe_directory}", "show", f"{self.ref}:{path}"],
                cwd=self.repository_path,
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            return completed.stdout
        except (subprocess.SubprocessError, OSError):
            candidate = self.repository_path / path
            if candidate.is_file():
                return candidate.read_text(encoding="utf-8", errors="replace")
        return None

    def list_files(self) -> list[str]:
        safe_directory = str(self.repository_path).replace("\\", "/")
        try:
            completed = subprocess.run(
                ["git", "-c", f"safe.directory={safe_directory}", "ls-tree", "-r", "--name-only", self.ref],
                cwd=self.repository_path,
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            return [line.strip() for line in completed.stdout.splitlines() if line.strip()]
        except (subprocess.SubprocessError, OSError):
            return [
                str(path.relative_to(self.repository_path)).replace("\\", "/")
                for path in self.repository_path.rglob("*")
                if path.is_file()
            ]


class GitHubFileProvider:
    def __init__(
        self,
        repository: str,
        ref: str,
        *,
        token: str | None = None,
        api_base_url: str = "https://api.github.com",
    ):
        self.repository = repository
        self.ref = ref
        self.token = token
        self.api_base_url = api_base_url.rstrip("/")

    def get_file(self, path: str) -> str | None:
        safe_path = urllib.parse.quote(path, safe="/")
        safe_ref = urllib.parse.quote(self.ref)
        url = f"{self.api_base_url}/repos/{self.repository}/contents/{safe_path}?ref={safe_ref}"
        request = urllib.request.Request(url, headers=self._headers())
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                data = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            return None
        if not isinstance(data, dict) or data.get("type") != "file":
            return None
        content = str(data.get("content") or "")
        if data.get("encoding") == "base64":
            try:
                return base64.b64decode(content).decode("utf-8", errors="replace")
            except (ValueError, OSError):
                return None
        return content

    def list_files(self) -> list[str]:
        url = f"{self.api_base_url}/repos/{self.repository}/git/trees/{urllib.parse.quote(self.ref)}?recursive=1"
        request = urllib.request.Request(url, headers=self._headers())
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                data = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            return []
        tree = data.get("tree") if isinstance(data, dict) else None
        if not isinstance(tree, list):
            return []
        return [
            str(item.get("path"))
            for item in tree
            if isinstance(item, dict) and item.get("type") == "blob" and item.get("path")
        ]

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "code-context-py",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers
