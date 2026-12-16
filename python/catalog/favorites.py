"""serve で開いたカタログの★を保存し、次の作曲のために傾向を集計する。"""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import threading
from collections import defaultdict
from pathlib import Path

import settings


def _write_json(path: Path, value: object) -> None:
    """Replace a JSON file atomically so an interrupted write keeps the old one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def cue_index(content: dict) -> dict[str, dict]:
    """Map cue keys to cues with their batch's agent and category label."""
    index = {}
    for b in content["batches"]:
        labels = {c["id"]: c["label"] for c in b.get("categories", [])}
        for c in b["cues"]:
            index[c["key"]] = {
                **c,
                "author": b.get("agent") or "不明",
                "category_label": labels.get(c["category"], c["category"]),
            }
    return index


class FavoriteStore:
    """★を付けた曲のキーを data/reviews/favorites.json に持つ。"""

    def __init__(
        self, directory: Path | None = None, project_lists: Path | None = None
    ):
        self.path = Path(directory or settings.REVIEWS) / "favorites.json"
        self.project_lists = Path(project_lists or settings.PROJECT_LISTS)
        self.lock = threading.RLock()

    def read(self, index: dict[str, dict]) -> list[str]:
        """Load starred keys, seeding them from the latest project list once."""
        with self.lock:
            if not self.path.exists():
                keys = []
                latest = self.project_lists / "latest.json"
                if latest.exists():
                    from catalog.project_list import _items

                    items = _items(
                        json.loads(latest.read_text(encoding="utf-8-sig"))
                    )
                    keys = [f"{i['batch']}/{i['id']}" for i in items]
                self._save([k for k in keys if k in index])
            return json.loads(self.path.read_text(encoding="utf-8"))[
                "favorites"
            ]

    def _save(self, keys: list[str]) -> None:
        _write_json(self.path, {"favorites": keys})

    def set(self, body: object, index: dict[str, dict]) -> list[str]:
        """Star or unstar one cue and return all starred keys."""
        if not isinstance(body, dict) or set(body) != {"key", "on"}:
            raise ValueError("key と on を指定してください")
        key, on = body["key"], body["on"]
        if not isinstance(key, str) or type(on) is not bool:
            raise ValueError("key と on の型が不正です")
        # 消えたバッチの★も外せるように、存在を確かめるのは付けるときだけ。
        if on and key not in index:
            raise ValueError("曲が存在しません")
        with self.lock:
            keys = [k for k in self.read(index) if k != key]
            if on:
                keys.append(key)
            self._save(keys)
            return keys

    def export(self, content: dict, body: object) -> dict:
        """Write starred cues as the project list, optionally for one batch."""
        from reaper import profiles

        if not isinstance(body, dict) or set(body) != {"profiles", "batch"}:
            raise ValueError("profiles と batch を指定してください")
        names, batch = body["profiles"], body["batch"]
        available = {p["name"] for p in profiles.available()}
        if (
            not isinstance(names, list)
            or not names
            or any(not isinstance(n, str) or n not in available for n in names)
        ):
            raise ValueError("音源が不正です")
        with self.lock:
            index = cue_index(content)
            items = [
                {
                    k: index[key][k]
                    for k in ("key", "batch", "id", "title", "category")
                }
                for key in self.read(index)
                if key in index and batch in (None, index[key]["batch"])
            ]
            if not items:
                raise ValueError("★を付けた曲がありません")
            now = dt.datetime.now().astimezone()
            payload = {
                "format": "music-project-list/1",
                "saved_at": now.isoformat(timespec="seconds"),
                "profiles": names,
                "items": items,
            }
            name = f"project-list-{now:%Y%m%d-%H%M%S}.json"
            _write_json(self.project_lists / name, payload)
            _write_json(self.project_lists / "latest.json", payload)
            return {"count": len(items), "file": name}


def summary(
    content: dict, store: FavoriteStore, batch_id: str | None = None
) -> dict:
    """Summarize starred cues and star rates within batches that have any star.

    ★が1つもないバッチは、まだ選んでいないものとして割合の分母から外す。
    """
    index = cue_index(content)
    keys = [k for k in store.read(index) if k in index]
    if batch_id:
        keys = [k for k in keys if index[k]["batch"] == batch_id]
    chosen, batches = set(keys), {index[k]["batch"] for k in keys}
    groups: dict[str, dict] = {
        k: defaultdict(lambda: [0, 0]) for k in ("用途", "作者", "BPM帯", "主役の音色")
    }

    def voices(c: dict) -> list[str]:
        found = {
            v
            for p in c.get("parts", [])
            if p.get("role") == "lead"
            for v in p.get("voices", [])
        }
        return sorted(found) or ["不明"]

    for key, c in index.items():
        if c["batch"] not in batches:
            continue
        low = int(c["bpm"]) // 20 * 20 if c.get("bpm") else None
        for kind, values in (
            ("用途", [c["category_label"]]),
            ("作者", [c["author"]]),
            ("BPM帯", [f"{low}〜{low + 19}" if low is not None else "不明"]),
            ("主役の音色", voices(c)),
        ):
            for v in values:
                groups[kind][v][0] += key in chosen
                groups[kind][v][1] += 1
    return {
        "items": [
            {
                "key": k,
                "title": index[k]["title"],
                "category": index[k]["category_label"],
                "mood": index[k].get("mood", ""),
                "style": index[k].get("style", ""),
                "bpm": index[k].get("bpm"),
                "meter": index[k].get("meter"),
                "voices": voices(index[k]),
                "author": index[k]["author"],
            }
            for k in keys
        ],
        "trends": {
            kind: [
                {"name": n, "starred": s, "total": t}
                for n, (s, t) in sorted(rows.items())
            ]
            for kind, rows in groups.items()
        },
    }


def report(result: dict) -> None:
    """Print a summary for people and agents reading the terminal."""
    print(f"★を付けた曲（{len(result['items'])}曲）")
    for c in result["items"]:
        print(
            f"  {c['key']} {c['title']} | {c['category']} | {c['mood']} | {c['style']}"
            f" | {c['bpm']} BPM {c['meter']} | {'/'.join(c['voices'])}"
        )
    print("\n★の割合（★が1つもないバッチは除く）")
    for kind, rows in result["trends"].items():
        print(f" {kind}")
        for r in rows:
            print(f"  {r['name']}: {r['starred']}/{r['total']}曲")
