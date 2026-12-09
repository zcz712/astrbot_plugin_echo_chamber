"""回声洞数据存储（``echoes.json``）。

v2.0.0 起积分数据拆到 ``astrbot_plugin_points``，本文件只保存回声。

数据结构::

    {
        "schema_version": 3,
        "next_id": 12,
        "echoes": {
            "11": {
                "id": 11,
                "content": "...",
                "mode": "anonymous",
                "nickname": "",
                "author_key": "aiocqhttp:10001",
                "author_id": "10001",
                "author_name": "小明",
                "platform": "aiocqhttp",
                "source_umo": "aiocqhttp:FriendMessage:10001",
                "status": "pending",
                "created_at": "2026-12-07T10:00:00+08:00",
                "reviewed_at": "",
                "reviewed_by": "",
                "reject_reason": "",
                "payment": {"mode": "free", "status": "none"}
            }
        }
    }

``payment.mode``：``free``（未收费）或 ``points``（预留/结算）。
``payment.status``：``none | held | settled | failed | released | commit_failed``。
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from astrbot.api import logger

SCHEMA_VERSION = 3
DATA_FILE_NAME = "echoes.json"
PLUGIN_NAME = "astrbot_plugin_echo_chamber"
# 数据目录必须与插件名一致（data/plugin_data/<plugin_name>）。
# v2.1.x 首次启动会把旧目录 astrbot_plugin_echo_cave 里的数据自动迁移过来。
DATA_DIR_NAME = "astrbot_plugin_echo_chamber"
LEGACY_DATA_DIR_NAME = "astrbot_plugin_echo_cave"

STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"
MODE_ANONYMOUS = "anonymous"
MODE_PUBLIC = "public"

PAYMENT_FREE = "free"
PAYMENT_POINTS = "points"
PAYMENT_STATUSES = frozenset(
    {"none", "held", "settled", "failed", "released", "commit_failed"}
)


def resolve_data_dir() -> Path:
    """返回插件数据目录 ``data/plugin_data/astrbot_plugin_echo_chamber``。

    首次启动时由 :mod:`migration` 从旧目录
    ``data/plugin_data/astrbot_plugin_echo_cave`` 迁移已有数据。
    """
    try:
        from astrbot.core.utils.astrbot_path import get_astrbot_data_path
    except ImportError:  # pragma: no cover - 仅用于脱离 AstrBot 的单元测试
        root = Path("data")
    else:
        root = Path(get_astrbot_data_path())
    return root / "plugin_data" / DATA_DIR_NAME


def default_payment() -> dict[str, Any]:
    return {"mode": PAYMENT_FREE, "status": "none"}


def sanitize_content(text: str) -> str:
    """清理投稿内容中的控制字符，避免破坏消息结构。"""
    kept = []
    for char in text:
        if char in ("\n", "\t"):
            kept.append(char)
        elif char == "\u200b" or char == "\ufeff" or ord(char) < 32 or ord(char) == 127:
            continue
        else:
            kept.append(char)
    return "".join(kept).strip()


def sanitize_nickname(text: str) -> str:
    """清洗昵称/理由类单行文本：去控制字符、压平空白。"""
    cleaned = sanitize_content(str(text or "")).replace("\n", " ")
    return " ".join(cleaned.split())


def normalize_payment(raw: Any) -> dict[str, Any]:
    """把任意 ``payment`` 值规范化为合法字典。"""
    if not isinstance(raw, Mapping):
        return default_payment()
    mode = str(raw.get("mode") or PAYMENT_FREE)
    if mode not in (PAYMENT_FREE, PAYMENT_POINTS):
        mode = PAYMENT_FREE
    status = str(raw.get("status") or "none")
    if status not in PAYMENT_STATUSES:
        status = "none"
    payment: dict[str, Any] = {"mode": mode, "status": status}
    for key in ("reservation_id", "amount", "settled_at"):
        if key in raw:
            payment[key] = raw[key]
    return payment


class EchoCaveStore:
    """回声洞 JSON 数据仓库（无内存缓存，原子写 + 锁）。"""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._lock = asyncio.Lock()

    @property
    def path(self) -> Path:
        return self._path

    @staticmethod
    def _empty() -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "next_id": 1,
            "echoes": {},
        }

    def _normalize(self, raw: Any) -> dict[str, Any]:
        data = dict(raw) if isinstance(raw, dict) else self._empty()

        echoes = data.get("echoes")
        if not isinstance(echoes, dict):
            echoes = {}
        cleaned: dict[str, Any] = {}
        for key, item in echoes.items():
            if not isinstance(item, dict):
                continue
            item.setdefault("mode", MODE_ANONYMOUS)
            item.setdefault("nickname", "")
            item["payment"] = normalize_payment(item.get("payment"))
            cleaned[str(key)] = item
        data["echoes"] = cleaned

        try:
            next_id = int(data.get("next_id", 1))
        except (TypeError, ValueError):
            next_id = 1

        max_id = 0
        for key in cleaned:
            try:
                max_id = max(max_id, int(key))
            except (TypeError, ValueError):
                continue

        data["next_id"] = max(1, next_id, max_id + 1)
        data["schema_version"] = SCHEMA_VERSION
        return data

    def _quarantine_sync(self) -> None:
        target = self._path.with_name(
            f"{self._path.name}.broken-{datetime.now().strftime('%Y%m%d%H%M%S')}"
        )
        try:
            os.replace(self._path, target)
        except OSError:
            logger.exception("回声洞：备份损坏的数据文件失败：%s", self._path)
            return
        logger.error("回声洞：数据文件已损坏，已备份为 %s，将使用空数据启动。", target)

    def _load_sync(self) -> dict[str, Any]:
        """读取数据文件；文件不存在返回空数据，读取失败时上抛。

        把「读不到」当空数据会被后续事务原样写回，覆盖真实文件；因此只有
        「文件不存在」视为空数据，其余 ``OSError``（文件被占用、权限不足等）
        一律抛出让事务中止。
        """
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return self._empty()
        except OSError:
            logger.exception("回声洞：读取数据文件失败：%s", self._path)
            raise
        if not text.strip():
            return self._empty()
        try:
            raw = json.loads(text)
        except json.JSONDecodeError:
            self._quarantine_sync()
            return self._empty()
        return self._normalize(raw)

    def _save_sync(self, data: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        tmp_path = self._path.with_name(f"{self._path.name}.{os.getpid()}.tmp")
        try:
            with tmp_path.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self._path)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    logger.warning("回声洞：清理临时文件失败：%s", tmp_path)

    async def read(self) -> dict[str, Any]:
        async with self._lock:
            return await asyncio.to_thread(self._load_sync)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[dict[str, Any]]:
        """读-改-写事务：正常退出时原子落盘，异常时放弃修改。"""
        async with self._lock:
            data = await asyncio.to_thread(self._load_sync)
            yield data
            await asyncio.to_thread(self._save_sync, data)

    # ------------------------------------------------------------------
    # 便捷写入
    # ------------------------------------------------------------------
    async def create_echo(
        self,
        fields: dict[str, Any],
        payment: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """新建一条回声并返回完整记录。"""
        created = await self.create_echoes([(fields, payment)])
        return created[0]

    async def create_echoes(
        self,
        records: list[tuple[dict[str, Any], dict[str, Any] | None]],
    ) -> list[dict[str, Any]]:
        """在单个事务里批量新建回声，返回完整记录列表。

        任一条写入异常时整个事务放弃，保证批次原子性。
        """
        created: list[dict[str, Any]] = []
        async with self.transaction() as data:
            for fields, payment in records:
                echo_id = int(data["next_id"])
                data["next_id"] = echo_id + 1
                echo = {
                    "id": echo_id,
                    "content": "",
                    "mode": MODE_ANONYMOUS,
                    "nickname": "",
                    "author_key": "",
                    "author_id": "",
                    "author_name": "",
                    "platform": "",
                    "source_umo": "",
                    "status": STATUS_PENDING,
                    "created_at": "",
                    "reviewed_at": "",
                    "reviewed_by": "",
                    "reject_reason": "",
                }
                echo.update(fields)
                echo["id"] = echo_id
                echo["payment"] = normalize_payment(payment)
                data["echoes"][str(echo_id)] = echo
                created.append(dict(echo))
        return created

    async def update_echo(self, echo_id: int | str, **fields: Any) -> dict | None:
        """更新回声的普通字段；记录不存在时返回 ``None``。"""
        async with self.transaction() as data:
            echo = data["echoes"].get(str(echo_id))
            if not isinstance(echo, dict):
                return None
            echo.update(fields)
            return dict(echo)

    async def update_payment(
        self, echo_id: int | str, **payment_updates: Any
    ) -> dict | None:
        """合并更新 ``payment`` 字段。"""
        async with self.transaction() as data:
            echo = data["echoes"].get(str(echo_id))
            if not isinstance(echo, dict):
                return None
            payment = normalize_payment(echo.get("payment"))
            payment.update(payment_updates)
            echo["payment"] = normalize_payment(payment)
            return dict(echo)

    async def delete_echo(self, echo_id: int | str) -> dict | None:
        async with self.transaction() as data:
            return data["echoes"].pop(str(echo_id), None)
