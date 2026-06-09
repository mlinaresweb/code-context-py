from __future__ import annotations

import argparse
import os
import sys

from code_context_py import (
    ExtractionOptions,
    GitHubFileProvider,
    LocalGitFileProvider,
    build_context_from_diff,
    build_context_from_github_commit,
    build_context_from_github_compare,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="code-context-py")
    parser.add_argument("--diff", required=True, help="Patch file, '-' for stdin, 'github', or 'github-compare'.")
    parser.add_argument("--repo-path", help="Local git repository path.")
    parser.add_argument("--ref", help="Local git ref used to read files.")
    parser.add_argument("--github-repo", help="GitHub repository in owner/name format.")
    parser.add_argument("--github-ref", help="GitHub commit/ref.")
    parser.add_argument("--github-base", help="GitHub compare base ref.")
    parser.add_argument("--github-head", help="GitHub compare head ref.")
    parser.add_argument("--github-token", default=os.getenv("GITHUB_TOKEN"), help="GitHub token.")
    parser.add_argument("--github-api", default="https://api.github.com", help="GitHub API base URL.")
    parser.add_argument("--max-chars", type=int, help="Optional max prompt characters.")
    parser.add_argument("--max-block-chars", type=int, help="Optional max characters per block.")
    parser.add_argument("--max-changed-files", type=int, default=50)
    parser.add_argument("--max-blocks-per-file", type=int, default=8)
    parser.add_argument("--max-enclosing-lines", type=int)
    parser.add_argument("--max-related-lines", type=int, default=500)
    parser.add_argument("--dependency-depth", type=int, default=2)
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--debug-path")
    parser.add_argument("--debug-dir", default="code-context-debug")
    parser.add_argument("--llm-pack-max-chars", type=int, default=70000)
    parser.add_argument("--llm-pack-max-block-chars", type=int, default=14000)
    args = parser.parse_args(argv)

    options = ExtractionOptions(
        max_changed_files=args.max_changed_files,
        max_blocks_per_file=args.max_blocks_per_file,
        max_enclosing_lines=args.max_enclosing_lines,
        max_related_lines=args.max_related_lines,
        dependency_depth=args.dependency_depth,
        debug=args.debug,
        debug_path=args.debug_path,
        debug_dir=args.debug_dir,
        llm_pack_max_chars=args.llm_pack_max_chars,
        llm_pack_max_block_chars=args.llm_pack_max_block_chars,
    )

    if args.diff == "github":
        if not args.github_repo or not args.github_ref:
            raise SystemExit("--github-repo and --github-ref are required")
        output = build_context_from_github_commit(
            args.github_repo,
            args.github_ref,
            token=args.github_token,
            api_base_url=args.github_api,
            options=options,
            max_chars=args.max_chars,
            max_block_chars=args.max_block_chars,
        )
        if output is None:
            raise SystemExit("Could not fetch GitHub commit context")
        sys.stdout.write(output)
        return 0

    if args.diff == "github-compare":
        if not args.github_repo or not args.github_base or not args.github_head:
            raise SystemExit("--github-repo, --github-base and --github-head are required")
        output = build_context_from_github_compare(
            args.github_repo,
            args.github_base,
            args.github_head,
            token=args.github_token,
            api_base_url=args.github_api,
            options=options,
            max_chars=args.max_chars,
            max_block_chars=args.max_block_chars,
        )
        if output is None:
            raise SystemExit("Could not fetch GitHub compare context")
        sys.stdout.write(output)
        return 0

    diff_text = _read_text(args.diff)
    provider = _provider_from_args(args)
    report = build_context_from_diff(diff_text, provider, options=options)
    if args.max_chars is None and args.max_block_chars is None:
        sys.stdout.write(report.to_prompt())
    else:
        sys.stdout.write(report.to_llm_pack(max_chars=args.max_chars, max_block_chars=args.max_block_chars))
    return 0


def _read_text(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    with open(path, encoding="utf-8", errors="replace") as file:
        return file.read()


def _provider_from_args(args: argparse.Namespace):
    if args.github_repo:
        if not args.github_ref:
            raise SystemExit("--github-ref is required with --github-repo")
        return GitHubFileProvider(args.github_repo, args.github_ref, token=args.github_token, api_base_url=args.github_api)
    if not args.repo_path or not args.ref:
        raise SystemExit("Use either --repo-path/--ref or --github-repo/--github-ref")
    return LocalGitFileProvider(args.repo_path, args.ref)


if __name__ == "__main__":
    raise SystemExit(main())
