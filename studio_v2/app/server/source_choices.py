"""Resolve source-version choices before a batch changes any queue item."""
import hashlib
import json
import uuid
from pathlib import Path

from app.core import author_merge, metadata_audit, metadata_fix


def choose_sources(candidates, output_format, choices, *, running=()):
    """Return the selected items and an optional prompt. Unselected files stay queued."""
    buckets = {}
    active_ids = {item["id"] for item in running}
    for item in [*running, *candidates]:
        path = Path(str(item.get("path") or ""))
        source = "fb2" if path.name.lower().endswith(".fb2.zip") else path.suffix.lower().lstrip(".")
        title = metadata_audit.title_key(item.get("book_title"))
        author = item.get("book_author")
        if source not in {"fb2", "epub"} or not title or metadata_fix.blank_author(author):
            continue
        series = str(item.get("book_series") or "").strip().casefold()
        key = (title, author_merge.alias_key(author), series, str(item.get("book_series_no") or ""))
        buckets.setdefault(key, []).append((item, source))

    prompts, groups_to_link, excluded = [], [], set()
    confirmed = []
    separate = []
    choices = choices if isinstance(choices, dict) else {}
    for key, members in buckets.items():
        if len({source for _, source in members}) < 2 or all(i["id"] in active_ids for i, _ in members):
            continue
        versions = [{"id": i["id"], "path": i["path"], "source": source,
                     "output": output_format(i), "active": i["id"] in active_ids} for i, source in members]
        same_output = len({v["output"] for v in versions}) == 1
        # Existing library sessions can have their own decisions and histories.
        can_link = all(not i.get("library_id") and i["id"] not in active_ids for i, _ in members)
        signature = json.dumps([key, versions, can_link], ensure_ascii=False, sort_keys=True)
        gid = hashlib.sha256(signature.encode()).hexdigest()
        choice = choices.get(gid)
        ids = {i["id"] for i, _ in members}
        confirmed.extend(i for i, _ in members if i["id"] not in active_ids)
        if choice == "separate":
            separate.extend(i for i, _ in members if not i.get("library_id") and i["id"] not in active_ids)
            continue
        if choice == "group" and can_link:
            groups_to_link.append(members)
        elif isinstance(choice, str) and choice in ids and same_output and not ids.intersection(active_ids):
            excluded.update(ids - {choice})
            if can_link:
                groups_to_link.append(members)
        elif choice == "active" and ids.intersection(active_ids) and same_output:
            excluded.update(ids - active_ids)
        else:
            prompts.append({"id": gid, "title": members[0][0]["book_title"], "versions": versions,
                            "same_output": same_output, "can_link": can_link})
    if prompts:
        return [], {"ok": False, "reason": "source_choices", "groups": prompts}

    for item in confirmed:
        item["_preserve_version_outputs"] = True
    for item in separate:
        item.setdefault("work_id", uuid.uuid4().hex)
    for members in groups_to_link:
        work_id = uuid.uuid4().hex
        for item, _ in members:
            item["work_id"] = work_id
    return [i for i in candidates if i["id"] not in excluded], None
