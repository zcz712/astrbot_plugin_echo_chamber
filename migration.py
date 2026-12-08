"""旧版 ``echo_cave.json`` 迁移与归档。

v1.4.2 的 ``echo_cave.json`` 同时包含 ``users`` 与 ``echoes``：

- 积分插件首次启动读取 ``users`` 写入 ``points.json``；
- 回声洞插件首次启动读取 ``echoes`` 写入 ``echoes.json``；
- 两边的新文件都存在后，任意一方都可以把旧文件改名为
  ``echo_cave.json.migrated-<时间戳>`` 归档。

迁移只读旧文件，不覆盖、不删除；幂等标记是「自己的新文件是否已经存在」。
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from astrbot.api import logger

try:
    from .echo_store import LEGACY_DATA_DIR_NAME
except ImportError:  # pragma: no cover - 以顶层模块加载时（单元测试）
    from echo_store import LEGACY_DATA_DIR_NAME

LEGACY_FILE_NAME = "echo_cave.json"
ARCHIVE_PREFIX = f"{LEGACY_FILE_NAME}.migrated-"
POINTS_PLUGIN_NAME = "astrbot_plugin_points"


def echoes_file_path(data_dir: Path) -> Path:
    return Path(data_dir) / "echoes.json"


def points_file_path(data_dir: Path) -> Path:
    return Path(data_dir).parent / POINTS_PLUGIN_NAME / "points.json"


def legacy_data_dirs(data_dir: Path) -> list[Path]:
    """新数据目录优先，其次旧插件名目录。"""
    current = Path(data_dir)
    old = current.parent / LEGACY_DATA_DIR_NAME
    return [current] if old == current else [current, old]


def legacy_files(data_dir: Path) -> list[Path]:
    """返回新旧目录下所有旧版 ``echo_cave.json``（含已归档文件）。"""
    candidates: list[Path] = []
    for directory in legacy_data_dirs(data_dir):
        main_file = directory / LEGACY_FILE_NAME
        if main_file.exists():
            candidates.append(main_file)
        candidates.extend(
            sorted(directory.glob(f"{ARCHIVE_PREFIX}*"), reverse=True)
        )
    return candidates


def find_existing_echoes(data_dir: Path) -> Path | None:
    """查找可迁移的旧 ``echoes.json``（优先旧插件目录）。"""
    current = Path(data_dir)
    for directory in legacy_data_dirs(current):
        candidate = directory / "echoes.json"
        if candidate.exists() and candidate != echoes_file_path(current):
            return candidate
    return None


def _copy_atomic(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f"{target.name}.migrating")
    try:
        shutil.copy2(source, tmp_path)
        os.replace(tmp_path, target)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                logger.warning("回声洞：清理迁移临时文件失败：%s", tmp_path)


def _quarantine_broken(path: Path) -> Path:
    target = path.with_name(
        f"{path.name}.broken-{datetime.now().strftime('%Y%m%d%H%M%S')}"
    )
    try:
        os.replace(path, target)
    except OSError:
        logger.exception("回声洞：备份损坏的旧数据文件失败：%s", path)
        return path
    logger.error("回声洞：旧数据文件已损坏，已备份为 %s，迁移中止。", target)
    return target


def read_legacy(path: Path) -> dict[str, Any] | None:
    """读取旧数据文件；损坏时隔离并返回 ``None``。"""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        logger.exception("回声洞：读取旧数据文件失败：%s", path)
        return None
    except json.JSONDecodeError:
        _quarantine_broken(path)
        return None
    return raw if isinstance(raw, dict) else None


async def migrate_existing_echoes(store: Any, data_dir: Path) -> int:
    """把旧插件目录里的 ``echoes.json`` 复制到新数据目录。

    只在新数据目录还没有 ``echoes.json`` 时执行；旧目录保留作为备份。
    """
    if store.path.exists():
        return 0
    source = find_existing_echoes(data_dir)
    if source is None:
        return 0
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.exception("回声洞：读取旧目录 echoes.json 失败：%s", source)
        return 0
    if not isinstance(raw, dict) or not isinstance(raw.get("echoes"), dict):
        return 0
    try:
        _copy_atomic(source, store.path)
    except OSError:
        logger.exception("回声洞：复制旧 echoes.json 失败：%s", source)
        return 0
    migrated = len(raw["echoes"])
    logger.info(
        "回声洞：已从旧数据目录迁移 %s 条回声到 %s。", migrated, store.path
    )
    return migrated


async def migrate_legacy_echoes(store: Any, data_dir: Path) -> int:
    """把旧文件的 ``echoes`` 迁移进 ``echoes.json``。

    会依次查找新目录、旧插件目录下的 ``echo_cave.json`` 及其
    ``.migrated-*`` 归档文件。

    Returns:
        迁移的回声条数；未迁移（新文件已存在 / 旧文件不存在或损坏）时返回 0。
    """
    if store.path.exists():
        return 0
    raw: dict[str, Any] | None = None
    for candidate in legacy_files(data_dir):
        parsed = read_legacy(candidate)
        if parsed is not None and isinstance(parsed.get("echoes"), dict):
            raw = parsed
            break
    if raw is None:
        return 0
    echoes = raw.get("echoes")
    if not isinstance(echoes, dict):
        return 0

    migrated = 0
    async with store.transaction() as data:
        for key, item in echoes.items():
            if not isinstance(item, dict):
                continue
            try:
                echo_id = int(key)
            except (TypeError, ValueError):
                continue
            echo = dict(item)
            echo.setdefault("mode", "anonymous")
            echo.setdefault("nickname", "")
            echo["id"] = echo_id
            # 历史投稿不追溯扣分，统一按免费处理
            echo["payment"] = {"mode": "free", "status": "none"}
            data["echoes"][str(echo_id)] = echo
            migrated += 1
        try:
            old_next = int(raw.get("next_id", 1))
        except (TypeError, ValueError):
            old_next = 1
        data["next_id"] = max(int(data.get("next_id", 1)), old_next)

    if migrated:
        logger.info("回声洞：已从旧数据迁移 %s 条回声。", migrated)
    return migrated


def archive_legacy_file(data_dir: Path) -> Path | None:
    """当 ``points.json`` 与新 ``echoes.json`` 同时存在时归档旧文件。

    会归档新数据目录与旧插件目录下的 ``echo_cave.json``；旧目录保留为备份，
    已归档的 ``.migrated-*`` 文件不会重复处理。

    Returns:
        最后归档的路径；未满足条件或旧文件已不存在时返回 ``None``。
    """
    data_dir = Path(data_dir)
    if not echoes_file_path(data_dir).exists():
        return None
    if not points_file_path(data_dir).exists():
        return None

    archived: Path | None = None
    for old_path in legacy_files(data_dir):
        if old_path.name != LEGACY_FILE_NAME:
            continue
        target = old_path.with_name(
            f"{ARCHIVE_PREFIX}{datetime.now().strftime('%Y%m%d%H%M%S')}"
        )
        try:
            os.replace(old_path, target)
        except FileNotFoundError:  # pragma: no cover - 并发归档视为已完成
            continue
        except OSError:
            logger.exception("回声洞：归档旧数据文件失败：%s", old_path)
            continue
        logger.info("回声洞：旧数据文件已归档为 %s。", target.name)
        archived = target
    return archived
