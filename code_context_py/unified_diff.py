from __future__ import annotations

from code_context_py.models import ChangedFile, DiffHunk


def parse_unified_diff(diff_text: str) -> list[ChangedFile]:
    files: list[ChangedFile] = []
    current_old: str | None = None
    current_new: str | None = None
    current_hunks: list[DiffHunk] = []
    is_deleted = False
    is_new = False
    is_renamed = False

    lines = diff_text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith("diff --git "):
            if current_old or current_new or current_hunks:
                files.append(
                    ChangedFile(current_old, current_new, tuple(current_hunks), is_deleted, is_new, is_renamed)
                )
            current_old, current_new = _paths_from_diff_header(line)
            current_hunks = []
            is_deleted = False
            is_new = False
            is_renamed = False
        elif line.startswith("deleted file mode"):
            is_deleted = True
        elif line.startswith("new file mode"):
            is_new = True
        elif line.startswith("rename from "):
            is_renamed = True
            current_old = line.removeprefix("rename from ").strip()
        elif line.startswith("rename to "):
            is_renamed = True
            current_new = line.removeprefix("rename to ").strip()
        elif line.startswith("--- "):
            value = _clean_patch_path(line[4:])
            current_old = None if value == "/dev/null" else value
        elif line.startswith("+++ "):
            value = _clean_patch_path(line[4:])
            current_new = None if value == "/dev/null" else value
        elif line.startswith("@@ "):
            hunk, index = _parse_hunk(lines, index)
            current_hunks.append(hunk)
            continue
        index += 1

    if current_old or current_new or current_hunks:
        files.append(ChangedFile(current_old, current_new, tuple(current_hunks), is_deleted, is_new, is_renamed))
    return files


def _parse_hunk(lines: list[str], header_index: int) -> tuple[DiffHunk, int]:
    header = lines[header_index]
    old_start, old_count, new_start, new_count = _parse_hunk_header(header)
    changed: list[int] = []
    old_line = old_start
    new_line = new_start
    index = header_index + 1
    while index < len(lines):
        line = lines[index]
        if line.startswith("diff --git ") or line.startswith("@@ "):
            break
        if line.startswith("+") and not line.startswith("+++"):
            changed.append(new_line)
            new_line += 1
        elif line.startswith("-") and not line.startswith("---"):
            old_line += 1
        else:
            old_line += 1
            new_line += 1
        index += 1
    return DiffHunk(old_start, old_count, new_start, new_count, tuple(changed)), index


def _parse_hunk_header(header: str) -> tuple[int, int, int, int]:
    body = header.split("@@", 2)[1].strip()
    old_part, new_part = body.split(" ")[:2]
    old_start, old_count = _range_part(old_part)
    new_start, new_count = _range_part(new_part)
    return old_start, old_count, new_start, new_count


def _range_part(value: str) -> tuple[int, int]:
    value = value[1:]
    if "," not in value:
        return int(value), 1
    start, count = value.split(",", 1)
    return int(start), int(count)


def _paths_from_diff_header(line: str) -> tuple[str | None, str | None]:
    parts = line.split()
    if len(parts) < 4:
        return None, None
    return _clean_patch_path(parts[2]), _clean_patch_path(parts[3])


def _clean_patch_path(value: str) -> str:
    value = value.strip().strip('"')
    if value.startswith("a/") or value.startswith("b/"):
        return value[2:]
    return value
