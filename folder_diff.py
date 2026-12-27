"""Compare local directory trees by relative path, using one bounded scan."""

from pathlib import Path

from project_core import checked_path, scan
from project_io import changes

PARTIAL_WARNING = (
    "Обход неполный. Показаны только изменённые файлы с совпадающими путями. "
    "Добавления, удаления и переименования скрыты."
)


def _relative_files(files, root):
    result = []
    for row in files:
        path = Path(row["path"])
        if path == root:
            raise ValueError("Во время чтения папка была заменена файлом.")
        if path.is_relative_to(root):
            result.append({**row, "path": str(path.relative_to(root))})
    return result


def compare_folders(left, right, progress=None) -> dict:
    """Compare the two roots without writing snapshots or including file contents."""
    left, right = checked_path(left), checked_path(right)
    if not left.is_dir() or not right.is_dir():
        raise ValueError("Для сравнения выберите две локальные папки.")

    # One traversal keeps the total limits intact and reads shared files only once.
    result = scan([str(left), str(right)], progress)
    before = _relative_files(result["files"], left)
    after = _relative_files(result["files"], right)
    partial = bool(result["errors"] or result["truncated"])
    delta = changes(before, after)
    # A missing or newly seen path in an incomplete tree may simply be unreadable.
    visible = [
        row for row in delta if row["status"] != "unchanged" and (not partial or row["status"] == "changed")
    ]
    return {
        "changes": visible,
        "errors": result["errors"],
        "partial": partial,
        "left_count": len(before),
        "right_count": len(after),
        "left_bytes": sum(row["size"] for row in before),
        "right_bytes": sum(row["size"] for row in after),
        "unchanged": sum(row["status"] == "unchanged" for row in delta),
    }
