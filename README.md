# code-context-py

`code-context-py` extracts the code context involved in a Git/GitHub diff and returns it in a shape that is useful for LLM agents, documentation assistants and code review tools.

It is intentionally independent from DriveBot Doc. DriveBot Doc can consume it, but this package is public and does not contain private documentation logic.

## What It Extracts

- Changed files and changed line numbers from unified diffs.
- Full enclosing blocks around changed lines.
- Exact file patch excerpts, including removed lines.
- Related blocks in the same file based on changed identifiers.
- Local dependency context from relative imports/includes/templates.
- Repository-wide references to changed symbols/tokens when the provider can list files.
- A lightweight context graph with files, symbols and dependency edges.
- Debug JSON explaining why each block was included.
- Full prompt output by default, plus optional compact LLM packs.

The default engine is language-agnostic and works across Python, JavaScript, TypeScript, PHP, WordPress, Vue, React, Astro, Java and similar codebases. Optional parser adapters can be registered later for deeper per-language analysis without replacing the generic fallback.

## Install Locally

From the private app while this package is still being developed:

```powershell
pip install -e ./diff_context_kit
```

After publishing:

```powershell
pip install code-context-py
```

## Python API

```python
from code_context_py import CallbackFileProvider, ExtractionOptions, build_context_from_diff

provider = CallbackFileProvider(lambda path: load_file_at_commit(path))
report = build_context_from_diff(
    diff_text,
    provider,
    options=ExtractionOptions(debug=True),
)

full_prompt = report.to_prompt()
small_prompt = report.to_llm_pack(max_chars=30000)
```

With `debug=True`, the library creates `code-context-debug/{diff_hash}.json` automatically. You can customize it:

```python
ExtractionOptions(debug=True, debug_dir="debug/code-context")
ExtractionOptions(debug=True, debug_path="debug/context.json")
```

## Testing From DriveBot Doc

While developing inside DriveBot Doc, keep this package installed locally:

```powershell
pip install -e ./diff_context_kit
```

Enable library debug in code when you want it:

```python
build_context_from_diff(diff_text, provider, options=ExtractionOptions(debug=True))
```

The DriveBot Doc app uses `to_llm_pack(max_chars=70000, max_block_chars=14000)` for commit context, so the model receives a prioritized pack instead of the full debug report.

## Local Git

```python
from code_context_py import LocalGitFileProvider, build_context_from_diff

provider = LocalGitFileProvider("/path/to/repo", "commit-sha")
report = build_context_from_diff(diff_text, provider)
```

## GitHub

```python
from code_context_py import build_context_from_github_commit

prompt = build_context_from_github_commit(
    "owner/repo",
    "commit-sha",
    token="github-token",
)
```

## CLI

```powershell
code-context-py --diff change.patch --repo-path C:\repo --ref commit-sha
code-context-py --diff github --github-repo owner/repo --github-ref commit-sha --github-token $env:GITHUB_TOKEN
code-context-py --diff github --github-repo owner/repo --github-ref commit-sha --debug-path debug/context.json
```

Use `--max-chars` only when the target LLM has a strict context window. Without it, the prompt output includes the full extracted report.

## Design Notes

Perfect semantic analysis for every language is not realistic with one dependency-free parser. The package is built in layers:

1. A strong generic extractor that works everywhere.
2. A resolver for relative imports and common project aliases.
3. A graph/report model that keeps reasoning metadata.
4. Optional parser adapters, so projects can add tree-sitter or native analyzers later.

That gives useful context today and a clean path to deeper precision.
