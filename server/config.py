from __future__ import annotations

import copy
import secrets
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parent.parent

DEFAULTS: dict = {
    "server": {"host": "127.0.0.1", "port": 8765},
    "auth": {"header": "X-Bridge-Token", "token": None, "extension_id": None},
    "terminal": {
        "shell": "auto",
        "cols": 110,
        "rows": 30,
        "cwd": None,
        "ready_timeout": 15,
        "quiet_timeout": 3.0,
        "hard_timeout": 900,
    },
    "output": {"tail_lines": 40, "chat_max_chars": 1500, "chat_head_chars": 700},    
    "paths": {"log_dir": "logs"},
}


def _deep_merge(base: dict, overlay: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (overlay or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out
    

def resolve_token(cfg: dict) -> str:
    """Токен моста: явное значение в app.yaml (если задано) побеждает; иначе —
    персистентный секрет в config/token.secret, создаётся один раз со случайным
    содержимым и переиспользуется при перезапусках. Не 'dev-token-1' и не новый
    случайный токен на каждый рестарт — второе сломало бы и авто-подхват через
    /api/boot для не-браузерных локальных обращений, и любую внешнюю
    автоматизацию, читающую токен из файла напрямую."""
    if cfg["auth"].get("token"):
        return cfg["auth"]["token"]
    token_path = ROOT / "config" / "token.secret"
    if token_path.exists():
        existing = token_path.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    new_token = secrets.token_hex(24)
    token_path.write_text(new_token, encoding="utf-8")
    return new_token    


def load_config(path: Path | None = None) -> dict:
    cfg_path = path or ROOT / "config" / "app.yaml"
    user: dict = {}
    if cfg_path.exists():
        user = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    cfg = _deep_merge(DEFAULTS, user)
    # log_dir в конфиге относителен корня проекта, а не текущего CWD:
    # иначе запуск из другого каталога создаёт логи в неожиданном месте.
    log_dir = Path(cfg["paths"]["log_dir"])
    if not log_dir.is_absolute():
        log_dir = ROOT / log_dir
    cfg["paths"]["log_dir"] = str(log_dir)
    cfg["_root"] = str(ROOT)
    return cfg
    
def load_yaml(path) -> dict:
    p = Path(path)
    if not p.exists():
        return {}
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}