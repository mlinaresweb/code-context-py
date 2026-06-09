from __future__ import annotations

import base64
import json
import os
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
        self.token = token or os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
        self.api_base_url = api_base_url.rstrip("/")
        self.last_error: str | None = None
        self._tree_sha: str | None = None

    def get_file(self, path: str) -> str | None:
        safe_path = urllib.parse.quote(path, safe="/")
        safe_ref = urllib.parse.quote(self.ref)
        raw_url = f"{self.api_base_url}/repos/{self.repository}/contents/{safe_path}?ref={safe_ref}"
        raw_request = urllib.request.Request(raw_url, headers=self._headers(accept="application/vnd.github.raw"))
        try:
            with urllib.request.urlopen(raw_request, timeout=30) as response:
                return response.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, TimeoutError, UnicodeDecodeError) as error:
            self.last_error = f"raw file fetch failed for {path}: {error}"

        url = f"{self.api_base_url}/repos/{self.repository}/contents/{safe_path}?ref={safe_ref}"
        request = urllib.request.Request(url, headers=self._headers())
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                data = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
            self.last_error = f"file fetch failed for {path}: {error}"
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
        tree_sha = self._resolve_tree_sha() or self.ref
        url = f"{self.api_base_url}/repos/{self.repository}/git/trees/{urllib.parse.quote(tree_sha)}?recursive=1"
        request = urllib.request.Request(url, headers=self._headers())
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                data = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
            self.last_error = f"tree fetch failed for {self.ref}: {error}"
            return []
        tree = data.get("tree") if isinstance(data, dict) else None
        if not isinstance(tree, list):
            return []
        return [
            str(item.get("path"))
            for item in tree
            if isinstance(item, dict) and item.get("type") == "blob" and item.get("path")
        ]

    def _resolve_tree_sha(self) -> str | None:
        if self._tree_sha:
            return self._tree_sha
        url = f"{self.api_base_url}/repos/{self.repository}/commits/{urllib.parse.quote(self.ref)}"
        request = urllib.request.Request(url, headers=self._headers())
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                data = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
            self.last_error = f"commit metadata fetch failed for {self.ref}: {error}"
            return None
        commit = data.get("commit") if isinstance(data, dict) else None
        tree = commit.get("tree") if isinstance(commit, dict) else None
        sha = tree.get("sha") if isinstance(tree, dict) else None
        self._tree_sha = str(sha) if sha else None
        return self._tree_sha

    def _headers(self, accept: str = "application/vnd.github+json") -> dict[str, str]:
        headers = {
            "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "code-context-py",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers
