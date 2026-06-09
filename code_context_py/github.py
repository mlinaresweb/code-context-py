from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request

from code_context_py.extractor import build_context_from_diff
from code_context_py.models import ExtractionOptions
from code_context_py.providers import GitHubFileProvider


def fetch_github_commit_patch(
    repository: str,
    ref: str,
    *,
    token: str | None = None,
    api_base_url: str = "https://api.github.com",
) -> str | None:
    url = f"{api_base_url.rstrip('/')}/repos/{repository}/commits/{urllib.parse.quote(ref)}"
    return _fetch_patch(url, token)


def fetch_github_compare_patch(
    repository: str,
    base: str,
    head: str,
    *,
    token: str | None = None,
    api_base_url: str = "https://api.github.com",
) -> str | None:
    safe_base = urllib.parse.quote(base, safe="")
    safe_head = urllib.parse.quote(head, safe="")
    url = f"{api_base_url.rstrip('/')}/repos/{repository}/compare/{safe_base}...{safe_head}"
    return _fetch_patch(url, token)


def build_context_from_github_commit(
    repository: str,
    ref: str,
    *,
    token: str | None = None,
    api_base_url: str = "https://api.github.com",
    options: ExtractionOptions | None = None,
    max_chars: int | None = None,
    max_block_chars: int | None = None,
    debug: bool | None = None,
    debug_path: str | None = None,
) -> str | None:
    patch = fetch_github_commit_patch(repository, ref, token=token, api_base_url=api_base_url)
    if patch is None:
        return None
    provider = GitHubFileProvider(repository, ref, token=token, api_base_url=api_base_url)
    report = build_context_from_diff(patch, provider, options=options, debug=debug, debug_path=debug_path)
    if max_chars is None and max_block_chars is None:
        return report.to_prompt()
    return report.to_llm_pack(max_chars=max_chars, max_block_chars=max_block_chars)


def build_context_from_github_compare(
    repository: str,
    base: str,
    head: str,
    *,
    token: str | None = None,
    api_base_url: str = "https://api.github.com",
    options: ExtractionOptions | None = None,
    max_chars: int | None = None,
    max_block_chars: int | None = None,
    debug: bool | None = None,
    debug_path: str | None = None,
) -> str | None:
    patch = fetch_github_compare_patch(repository, base, head, token=token, api_base_url=api_base_url)
    if patch is None:
        return None
    provider = GitHubFileProvider(repository, head, token=token, api_base_url=api_base_url)
    report = build_context_from_diff(patch, provider, options=options, debug=debug, debug_path=debug_path)
    if max_chars is None and max_block_chars is None:
        return report.to_prompt()
    return report.to_llm_pack(max_chars=max_chars, max_block_chars=max_block_chars)


def _fetch_patch(url: str, token: str | None) -> str | None:
    headers = {
        "Accept": "application/vnd.github.v3.patch",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "code-context-py",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError):
        return None
