"""Read-only work grouping for legacy, file-oriented library indexes."""

from collections import defaultdict
from functools import lru_cache
import hashlib
from pathlib import Path

from . import metadata_audit as audit
from . import metadata_fix


@lru_cache(maxsize=1024)
def _digest(path: Path, size: int, modified: int, changed: int) -> bytes:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def annotate_works(entries: list[dict], read_head) -> None:
    """Annotate API rows without modifying legacy entries or their edit sessions."""
    buckets = defaultdict(list)
    anchors = {e["work_id"] for e in entries if e.get("work_id")}
    for e in entries:
        e["work_id"] = e.get("work_id") or e["id"]
        key = audit.title_key(e.get("title", ""))
        if len(key) >= 3:
            buckets[key].append(e)

    for versions in buckets.values():
        if len(versions) < 2:
            continue
        by_size = defaultdict(list)
        for e in versions:
            if e.get("saved_current"):
                path = Path(e["output_path"])
                try:
                    stat = path.stat()
                except OSError:
                    continue
                if stat.st_size:
                    by_size[(stat.st_size, e.get("out_format"))].append((e, path, stat))
        for same_size in by_size.values():
            if len(same_size) < 2:
                continue
            identical = defaultdict(list)
            for e, path, stat in same_size:
                try:
                    digest = _digest(path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                except OSError:
                    continue
                identical[digest].append(e)
            for peers in identical.values():
                fixed = {e["work_id"] for e in peers if e["work_id"] in anchors}
                if len(fixed) > 1:
                    continue
                work_id = next(iter(fixed), min(e["id"] for e in peers))
                for e in peers:
                    e["work_id"] = work_id

        if len({e["work_id"] for e in versions}) < 2:
            continue
        inputs = []
        for e in versions:
            head = read_head(e)
            inputs.append(audit.AuditBookInput(
                book_id=e["id"], title=e.get("title", ""), author=e.get("author", ""),
                fmt=e.get("out_format", ""), text_head=head.get("text_head", ""),
                cover_sha=head.get("cover_sha", ""),
            ))
        for i, left in enumerate(inputs):
            for j in range(i + 1, len(inputs)):
                right = inputs[j]
                if versions[i]["work_id"] == versions[j]["work_id"]:
                    continue
                reasons = audit.duplicate_reasons(left, right)
                known_authors = not any(metadata_fix.blank_author(b.author) for b in (left, right))
                if reasons and (known_authors or "text" in reasons or "cover" in reasons):
                    versions[i].setdefault("work_candidate_ids", []).append(right.book_id)
                    versions[j].setdefault("work_candidate_ids", []).append(left.book_id)
