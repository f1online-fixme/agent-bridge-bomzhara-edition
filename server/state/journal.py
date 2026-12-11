from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path


class Journal:
    def __init__(self, log_dir: Path):
        log_dir.mkdir(parents=True, exist_ok=True)
        self.path = log_dir / "journal.jsonl"
        self._lock = threading.Lock()

    def append(self, event: dict) -> None:
        event = {**event, "ts": datetime.now(timezone.utc).isoformat()}
        # Сериализуем до открытия файла: ошибка в данных не должна оставлять
        # частичную строку, а лок исключает переплетение записей потоков.
        line = json.dumps(event, ensure_ascii=False, default=str) + "\n"
        with self._lock:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line)