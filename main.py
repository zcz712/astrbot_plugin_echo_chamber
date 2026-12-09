"""回声洞插件（astrbot_plugin_echo_chamber）v2.1。

作者：涨伥子

功能概览：

- 匿名 / 公开投稿，投稿先进入审核；
- 管理员审核通过后进入回声洞，任何人都可以随机抽取；
- 用户可以查询、删除自己的投稿；管理员可以查询、删除全部投稿；
- 积分（签到、查询、加减）已拆分到 ``astrbot_plugin_points``；
- 投稿计费可选：未安装/未链接积分插件，或本插件收费开关关闭时免费；
  已链接且开启收费时，通过积分插件的「预留 → 写回声 → 结算」完成扣分。

依赖方向：回声洞 → 积分插件（单向）。未安装积分插件时本插件仍可独立运行。

关于「不破坏缓存」：
1. 提示词缓存：本插件注册普通指令处理器与一个全消息监听器（仅识别「引用审批卡片
   回复通过/拒绝」的场景，其余消息立即跳过，不产生任何回复），
   不注册 on_llm_request 等钩子，也不会修改
   system_prompt / extra_user_content_parts / 对话上下文。
2. 数据缓存：每次读写都从磁盘读取最新文件，写入使用「临时文件 + os.replace
   原子替换」，并在 asyncio.Lock 下串行执行。
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import random
import re
import uuid
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star

try:  # 正常安装时，AstrBot 以 data.plugins.<插件名>.main 的方式导入
    from .echo_admin import EchoAdminAPI
    from .echo_store import (
        DATA_FILE_NAME,
        MODE_ANONYMOUS,
        MODE_PUBLIC,
        PLUGIN_NAME,
        STATUS_APPROVED,
        STATUS_PENDING,
        STATUS_REJECTED,
        EchoCaveStore,
        resolve_data_dir,
        sanitize_content,
        sanitize_nickname,
    )
    from .migration import (
        archive_legacy_file,
        migrate_existing_echoes,
        migrate_legacy_echoes,
    )
    from .points_client import (
        InsufficientPointsError,
        PointsClient,
        PointsClientError,
        get_points_api,
    )
except ImportError:  # pragma: no cover - 以顶层模块加载时（例如单元测试）
    import sys as _sys

    _sys.path.insert(0, str(Path(__file__).resolve().parent))
    from echo_admin import EchoAdminAPI  # type: ignore[no-redef]
    from echo_store import (  # type: ignore[no-redef]
        DATA_FILE_NAME,
        MODE_ANONYMOUS,
        MODE_PUBLIC,
        PLUGIN_NAME,
        STATUS_APPROVED,
        STATUS_PENDING,
        STATUS_REJECTED,
        EchoCaveStore,
        resolve_data_dir,
        sanitize_content,
        sanitize_nickname,
    )
    from migration import (  # type: ignore[no-redef]
        archive_legacy_file,
        migrate_existing_echoes,
        migrate_legacy_echoes,
    )
    from points_client import (  # type: ignore[no-redef]
        InsufficientPointsError,
        PointsClient,
        PointsClientError,
        get_points_api,
    )

LEGACY_PLUGIN_NAME = "astrbot_plugin_echo_cave"
LEGACY_CONFIG_KEYS = (
    "admin_qq",
    "admin_group",
    "submit_cost",
    "require_points",
    "min_length",
    "max_length",
    "max_nickname_length",
    "page_size",
    "notify_submitter",
    "timezone",
)

STATUS_LABELS = {
    STATUS_PENDING: "待审核",
    STATUS_APPROVED: "已通过",
    STATUS_REJECTED: "已拒绝",
}

STATUS_FILTER_ALIASES: dict[str, str] = {
    "全部": "",
    "所有": "",
    "all": "",
    "*": "",
    "待审核": STATUS_PENDING,
    "待审": STATUS_PENDING,
    "pending": STATUS_PENDING,
    "已通过": STATUS_APPROVED,
    "通过": STATUS_APPROVED,
    "approved": STATUS_APPROVED,
    "已拒绝": STATUS_REJECTED,
    "拒绝": STATUS_REJECTED,
    "rejected": STATUS_REJECTED,
}

APPROVE_WORDS = {"通过", "同意", "批准", "approve", "pass", "ok", "yes", "y", "1"}
REJECT_WORDS = {"拒绝", "驳回", "reject", "deny", "no", "n", "0"}

# 引用审批：只认中文指令，降低英文聊天误触发概率
QUOTE_APPROVE_WORDS = ("通过", "同意", "批准")
QUOTE_REJECT_WORDS = ("拒绝", "驳回")
# 审批卡片的固定特征行（_render_review_message 输出的首行）
QUOTE_REVIEW_CARD_MARK = "收到一条回声洞投稿"
QUOTE_ECHO_ID_RE = re.compile(r"编号\s*[:：]\s*[#＃]?(\d+)")
# 群聊引用回复可能自动附带 @机器人，解析审核文本前先清理
QUOTE_CQ_CODE_RE = re.compile(r"\[CQ:[^\]]*\]")
QUOTE_AT_MENTION_RE = re.compile(r"[@＠][^@＠\s]{1,32}?[\(（]\d{1,12}[\)）]")
QUOTE_AT_DIGIT_RE = re.compile(r"[@＠]\d{1,12}")
QUOTE_AT_GENERIC_RE = re.compile(r"[@＠][^\s@＠]{1,32}")
QUOTE_REASON_SEPARATORS = "：:，,、；;－—- \t"

MAX_PREVIEW_LEN = 36

# 公开投稿时，最后一行写「昵称：xxx」即可自定义昵称
NICKNAME_LINE_RE = re.compile(
    r"^(?:昵称|nickname|nick)\s*[:：]\s*(.*)$",
    re.IGNORECASE,
)

TOGGLE_ON_WORDS = {"开", "开启", "打开", "启用", "on", "true", "1", "yes", "y"}
TOGGLE_OFF_WORDS = {"关", "关闭", "关上", "停用", "off", "false", "0", "no", "n"}


def _resolve_data_dir() -> Path:
    """返回插件数据目录；保留为模块级函数，便于测试替换。"""
    return resolve_data_dir()


def _legacy_config_path() -> Path | None:
    """旧插件名的配置文件路径（用于 v2.1.x 改名后的配置迁移）。"""
    try:
        from astrbot.core.utils.astrbot_path import get_astrbot_data_path
    except ImportError:  # pragma: no cover
        return None
    return (
        Path(get_astrbot_data_path())
        / "config"
        / f"{LEGACY_PLUGIN_NAME}_config.json"
    )


def _sanitize_content(text: str) -> str:
    """清理投稿内容中的控制字符；兼容旧引用，见 :mod:`echo_store`。"""
    return sanitize_content(text)


class EchoCavePlugin(Star):
    """回声洞插件主类。"""

    def __init__(self, context: Context, config: AstrBotConfig | None = None):
        super().__init__(context, config)
        self.config: dict[str, Any] = config if config is not None else {}
        self._data_dir = _resolve_data_dir()
        self._store = EchoCaveStore(self._data_dir / DATA_FILE_NAME)
        self._points = PointsClient(context)
        # 后台对账循环（结算失败 / 启动对账未解决时拉起）
        self._reconcile_task: asyncio.Task[None] | None = None
        # 退避间隔（秒）；测试可注入更短的间隔
        self._reconcile_delays: tuple[float, ...] = (2, 5, 10, 30)
        self._reconcile_max_rounds = 20
        # 后台管理接口（供积分中心面板调用；面板未安装时无副作用）
        self.echo_admin_api = EchoAdminAPI(self)

    @property
    def store(self) -> EchoCaveStore:
        """数据仓库（供测试与内部使用）。"""
        return self._store

    @property
    def points_api(self) -> Any | None:
        """只读代理：积分插件的 ``points_api``；未安装/未激活时为 ``None``。"""
        return self._points.resolve()

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    async def initialize(self) -> None:
        """迁移旧数据、必要时归档，并对账未完成的积分结算。"""
        self._data_dir.mkdir(parents=True, exist_ok=True)
        await self._migrate_legacy_config()
        if not self._admin_targets():
            logger.warning(
                "回声洞：尚未配置「审核 QQ」或「审核群」，投稿将无法发送给管理员审核。",
            )
        try:
            await migrate_existing_echoes(self._store, self._data_dir)
            migrated = await migrate_legacy_echoes(self._store, self._data_dir)
            if migrated:
                logger.info("回声洞：迁移了 %s 条旧回声。", migrated)
            archive_legacy_file(self._data_dir)
            await self._reconcile_payments()
        except OSError:
            # 数据文件暂时读不到时跳过启动阶段工作，不让插件加载失败；
            # 后续指令会按「暂时无法读取」提示，读取恢复后一切正常。
            logger.exception("回声洞：启动阶段读写数据文件失败，跳过迁移/对账。")
        if await self._unresolved_payments():
            self._start_reconcile_loop()
        logger.info("回声洞插件已加载，数据目录：%s", self._data_dir)

    def _config_uses_defaults(self) -> bool:
        """新配置是否仍是默认值（用于判断能否安全迁移旧配置）。"""
        return (
            not str(self.config.get("admin_qq") or "").strip()
            and not str(self.config.get("admin_group") or "").strip()
            and self._cfg_int("submit_cost", 30) == 30
            and self._require_points() is True
            and self._cfg_int("min_length", 1) == 1
            and self._cfg_int("max_length", 200) == 200
            and self._cfg_int("max_nickname_length", 12) == 12
            and self._cfg_int("page_size", 5) == 5
            and bool(self.config.get("notify_submitter", True)) is True
            and not str(self.config.get("timezone") or "").strip()
        )

    async def _migrate_legacy_config(self) -> bool:
        """v2.1.x 改名后，把旧插件名下的配置一次性迁移到新配置。

        只在旧配置文件存在、新配置仍是默认值时不覆盖用户已经设置过的新配置。
        """
        path = _legacy_config_path()
        if path is None or not path.exists():
            return False
        if not self._config_uses_defaults():
            return False
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.exception("回声洞：读取旧配置失败：%s", path)
            return False
        if not isinstance(raw, dict):
            return False

        changed: dict[str, Any] = {}
        for key in LEGACY_CONFIG_KEYS:
            if key in raw and raw[key] != self.config.get(key):
                self.config[key] = raw[key]
                changed[key] = raw[key]
        if not changed:
            return False

        saver = getattr(self.config, "save_config_async", None)
        if saver is None:
            logger.info("回声洞：已从旧配置迁移 %s 项（仅内存）。", len(changed))
            return True
        try:
            try:
                result = saver(changed)
            except TypeError:
                result = saver()
            if inspect.isawaitable(result):
                await result
        except Exception:
            logger.exception("回声洞：写回迁移后的配置失败。")
            return False
        logger.info("回声洞：已从旧配置迁移 %s 项。", len(changed))
        return True

    async def terminate(self) -> None:
        if self._reconcile_task is not None:
            self._reconcile_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reconcile_task
            self._reconcile_task = None
        logger.info("回声洞插件已卸载。")

    # ------------------------------------------------------------------
    # 后台对账
    # ------------------------------------------------------------------
    async def _unresolved_payments(self) -> int:
        """统计仍待处理的积分回款（held / commit_failed）数量。"""
        data = await self._store.read()
        return sum(
            1
            for echo in data["echoes"].values()
            if isinstance(echo, dict)
            and echo.get("status") == STATUS_PENDING
            and isinstance(echo.get("payment"), dict)
            and echo["payment"].get("mode") == "points"
            and echo["payment"].get("status") in ("held", "commit_failed")
        )

    def _start_reconcile_loop(self) -> None:
        """拉起后台对账循环；已在跑时忽略。"""
        if self._reconcile_task is not None and not self._reconcile_task.done():
            return
        self._reconcile_task = asyncio.create_task(self._reconcile_loop())

    async def _reconcile_loop(self) -> None:
        """按退避间隔反复补结算，直到没有未完成的回款。

        预留过期或被释放后，``_reconcile_payments`` 会把对应投稿标记为
        拒绝，未完成数量归零后循环自然退出。
        """
        try:
            for round_index in range(self._reconcile_max_rounds):
                delay = self._reconcile_delays[
                    min(round_index, len(self._reconcile_delays) - 1)
                ]
                await asyncio.sleep(delay)
                try:
                    await self._reconcile_payments()
                except Exception:
                    logger.exception("回声洞：后台对账失败，稍后重试。")
                    continue
                if await self._unresolved_payments() == 0:
                    return
        except asyncio.CancelledError:
            raise
        finally:
            self._reconcile_task = None

    async def _reconcile_payments(self) -> int:
        """启动对账：补结算 / 标记失败的积分预留。"""
        api = self._points.resolve()
        if api is None:
            return 0
        data = await self._store.read()
        pending = [
            echo
            for echo in data["echoes"].values()
            if isinstance(echo, dict)
            and echo.get("status") == STATUS_PENDING
            and isinstance(echo.get("payment"), dict)
            and echo["payment"].get("mode") == "points"
            and echo["payment"].get("status") in ("held", "commit_failed")
        ]
        fixed = 0
        for echo in pending:
            reservation_id = str(echo["payment"].get("reservation_id") or "")
            if not reservation_id:
                continue
            try:
                reservation = await self._points.get_reservation(reservation_id)
            except PointsClientError:
                logger.exception("回声洞：对账时读取预留 %s 失败。", reservation_id)
                continue

            if reservation is not None and reservation.status == "held":
                try:
                    await self._points.commit(reservation_id)
                except PointsClientError:
                    logger.exception("回声洞：补结算预留 %s 失败。", reservation_id)
                    # 结算失败可能因为预留恰好过期/被释放，复查后再决定
                    try:
                        latest = await self._points.get_reservation(reservation_id)
                    except PointsClientError:
                        latest = None
                    if latest is None or latest.status in ("released", "expired"):
                        await self._reject_unpaid_echo(echo)
                        fixed += 1
                    continue
                await self._store.update_payment(
                    echo["id"], status="settled", settled_at=self._timestamp()
                )
                fixed += 1
            elif reservation is not None and reservation.status == "committed":
                await self._store.update_payment(
                    echo["id"], status="settled", settled_at=self._timestamp()
                )
                fixed += 1
            elif reservation is None or reservation.status in ("released", "expired"):
                await self._reject_unpaid_echo(echo)
                fixed += 1
        if fixed:
            logger.info("回声洞：启动对账修复了 %s 条积分支付记录。", fixed)
        return fixed

    async def _reject_unpaid_echo(self, echo: dict[str, Any]) -> None:
        """把积分结算失败的待审核回声标记为拒绝，并通知投稿人。"""
        await self._store.update_payment(echo["id"], status="failed")
        updated = await self._store.update_echo(
            echo["id"],
            status=STATUS_REJECTED,
            reject_reason="积分结算失败",
            reviewed_at=self._timestamp(),
            reviewed_by="系统自动",
        )
        if updated is not None:
            await self._notify_review_result(updated)

    # ------------------------------------------------------------------
    # 配置读取
    # ------------------------------------------------------------------
    def _cfg_int(self, key: str, default: int, minimum: int = 0) -> int:
        try:
            value = int(self.config.get(key, default))
        except (TypeError, ValueError):
            value = default
        return max(minimum, value)

    def _submit_cost(self) -> int:
        return self._cfg_int("submit_cost", 30)

    def _require_points(self) -> bool:
        return bool(self.config.get("require_points", True))

    def _min_length(self) -> int:
        return self._cfg_int("min_length", 1)

    def _max_length(self) -> int:
        max_length = self._cfg_int("max_length", 200, minimum=1)
        return max(max_length, self._min_length())

    def _page_size(self) -> int:
        return min(self._cfg_int("page_size", 5, minimum=1), 20)

    def _notify_submitter(self) -> bool:
        return bool(self.config.get("notify_submitter", True))

    def _max_nickname_length(self) -> int:
        return min(self._cfg_int("max_nickname_length", 12, minimum=1), 30)

    def _resolve_platform_id(self, event: AstrMessageEvent | None = None) -> str:
        try:
            instances = self.context.platform_manager.get_insts()
        except Exception:
            instances = []
        for instance in instances:
            try:
                meta = instance.meta()
            except Exception:
                continue
            if getattr(meta, "name", "") == "aiocqhttp":
                return str(getattr(meta, "id", "") or "aiocqhttp")
        if event is not None:
            return event.get_platform_id() or event.get_platform_name()
        return "aiocqhttp"

    @staticmethod
    def _digits(value: Any) -> str:
        text = str(value or "").strip()
        return text if text.isdigit() else ""

    def _admin_config_present(self) -> bool:
        return bool(
            str(self.config.get("admin_qq") or "").strip()
            or str(self.config.get("admin_group") or "").strip()
        )

    def _admin_targets(self, event: AstrMessageEvent | None = None) -> list[str]:
        raw_qq = str(self.config.get("admin_qq") or "").strip()
        raw_group = str(self.config.get("admin_group") or "").strip()
        qq = self._digits(raw_qq)
        group = self._digits(raw_group)
        invalid = bool((raw_qq and not qq) or (raw_group and not group))
        if invalid and not getattr(self, "_admin_config_warned", False):
            self._admin_config_warned = True
            logger.warning("回声洞：审核 QQ/群号必须是纯数字，当前配置已被忽略。")
        if not qq and not group:
            return []

        platform_id = self._resolve_platform_id(event)
        # 已配置审核群时只发到群，不再向审核 QQ 私聊重复发送
        if group:
            return [f"{platform_id}:GroupMessage:{group}"]
        if qq:
            return [f"{platform_id}:FriendMessage:{qq}"]
        return []

    def _tz(self) -> tzinfo:
        name = str(self.config.get("timezone") or "").strip()
        local_tz = datetime.now().astimezone().tzinfo or timezone.utc
        if not name:
            return local_tz
        try:
            return ZoneInfo(name)
        except Exception:
            if getattr(self, "_tz_warned", None) != name:
                self._tz_warned = name
                logger.warning(
                    "回声洞：时区 %s 无法解析，已回退到系统时区。"
                    "Windows 部署可安装 tzdata 后使用 IANA 时区名。",
                    name,
                )
            return local_tz

    def _now(self) -> datetime:
        return datetime.now(self._tz())

    def _timestamp(self) -> str:
        return self._now().isoformat(timespec="seconds")

    def _command_prefix(self) -> str:
        try:
            prefixes = self.context.get_config().get("wake_prefix") or []
        except Exception:
            return "/"
        for prefix in prefixes:
            if isinstance(prefix, str) and prefix:
                return prefix
        return "/"

    # ------------------------------------------------------------------
    # 通用小工具
    # ------------------------------------------------------------------
    @staticmethod
    def _user_key(event: AstrMessageEvent) -> str:
        platform = event.get_platform_id() or event.get_platform_name()
        return f"{platform}:{event.get_sender_id()}"

    @staticmethod
    def _is_admin(event: AstrMessageEvent) -> bool:
        try:
            return bool(event.is_admin())
        except Exception:  # pragma: no cover
            return str(getattr(event, "role", "")).lower() == "admin"

    @staticmethod
    def _payload(event: AstrMessageEvent, names: tuple[str, ...]) -> str:
        text = (event.message_str or "").lstrip()
        for name in sorted(names, key=len, reverse=True):
            if text == name:
                return ""
            if text.startswith(name):
                rest = text[len(name) :]
                if rest[:1].isspace():
                    return rest.strip()
        return ""

    @staticmethod
    def _parse_id(token: str) -> int | None:
        cleaned = token.strip().lstrip("#＃").strip()
        if not cleaned.isdigit():
            return None
        value = int(cleaned)
        return value if value > 0 else None

    @staticmethod
    def _parse_page(token: str) -> int | None:
        return int(token) if token.isdigit() else None

    @staticmethod
    def _preview(text: str, limit: int = MAX_PREVIEW_LEN) -> str:
        flat = " ".join(str(text).split())
        if len(flat) <= limit:
            return flat
        return flat[: limit - 1] + "…"

    def _fmt_time(self, value: Any) -> str:
        try:
            moment = datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return str(value) if value else "未知"
        return moment.astimezone(self._tz()).strftime("%m-%d %H:%M")

    @staticmethod
    def _describe_umo(umo: str) -> str:
        parts = str(umo).split(":", 2)
        if len(parts) != 3:
            return str(umo)
        _, message_type, session_id = parts
        label = "群聊" if "Group" in message_type else "私聊"
        return f"{label} {session_id}"

    @staticmethod
    def _echo_mode_label(echo: dict[str, Any]) -> str:
        if echo.get("mode") == MODE_PUBLIC:
            nickname = echo.get("nickname") or echo.get("author_name") or "匿名"
            return f"公开·{nickname}"
        return "匿名"

    @staticmethod
    def _paginate(
        items: list[dict[str, Any]], page: int, page_size: int
    ) -> tuple[list[dict[str, Any]], int, int]:
        total_pages = max(1, (len(items) + page_size - 1) // page_size)
        page = min(max(1, page), total_pages)
        start = (page - 1) * page_size
        return items[start : start + page_size], page, total_pages

    async def _send_text(self, umo: str, text: str) -> bool:
        try:
            sent = await self.context.send_message(umo, MessageChain().message(text))
        except Exception:
            logger.exception("回声洞：向会话 %s 发送消息失败。", umo)
            return False
        if sent is False:
            logger.warning("回声洞：未找到会话 %s 对应的平台适配器。", umo)
            return False
        return True

    async def _read_store(self) -> dict[str, Any] | None:
        """读取数据快照；读失败（文件被占用等）时记日志并返回 ``None``。

        调用方拿到 ``None`` 时应向用户提示「暂时无法读取」，不要把空数据
        当作真实状态继续处理。
        """
        try:
            return await self._store.read()
        except OSError:
            logger.exception("回声洞：读取数据文件失败。")
            return None

    async def _send_to_admins(
        self, text: str, event: AstrMessageEvent | None = None
    ) -> tuple[int, int]:
        ok = 0
        failed = 0
        for umo in self._admin_targets(event):
            if await self._send_text(umo, text):
                ok += 1
            else:
                failed += 1
        return ok, failed

    # ------------------------------------------------------------------
    # 投稿（匿名 / 公开）
    # ------------------------------------------------------------------
    @filter.command("回声投稿", alias={"投稿回声"})
    async def cmd_submit(self, event: AstrMessageEvent):
        """匿名投稿回声洞，投稿会先进入审核。"""
        yield event.plain_result(await self._submit(event, MODE_ANONYMOUS))

    @filter.command("公开投稿", alias={"公开回声"})
    async def cmd_submit_public(self, event: AstrMessageEvent):
        """公开投稿回声洞，展示昵称（可在末尾自定义），投稿会先进入审核。"""
        yield event.plain_result(await self._submit(event, MODE_PUBLIC))

    async def _submit(self, event: AstrMessageEvent, mode: str) -> str:
        """处理一次投稿，返回回复文本（匿名/公开共用）。"""
        commands = (
            ("回声投稿", "投稿回声")
            if mode == MODE_ANONYMOUS
            else ("公开投稿", "公开回声")
        )
        raw = self._payload(event, commands)
        if mode == MODE_PUBLIC:
            content, nickname = self._split_public_payload(raw)
        else:
            content, nickname = raw, ""

        content = _sanitize_content(content)
        nickname = self._sanitize_nickname(nickname)
        min_length = self._min_length()
        max_length = self._max_length()
        max_nickname = self._max_nickname_length()

        if not content:
            return self._submit_usage(mode)
        if len(content) < min_length:
            return f"内容太短啦：当前 {len(content)} 字，至少需要 {min_length} 字。"
        if len(content) > max_length:
            return (
                f"内容太长啦：当前 {len(content)} 字，最多允许 {max_length} 字，"
                f"请删减 {len(content) - max_length} 字后重试。"
            )
        if mode == MODE_PUBLIC and len(nickname) > max_nickname:
            return (
                f"昵称太长啦：当前 {len(nickname)} 字，最多 {max_nickname} 字。\n"
                f"写法：{self._command_prefix()}公开投稿 内容 | 昵称"
            )

        if not self._admin_targets(event):
            if self._admin_config_present():
                return (
                    "审核 QQ/群号配置有误（需要纯数字），暂时无法投稿。\n"
                    "请联系管理员检查插件配置。"
                )
            return (
                "管理员还没有配置「审核 QQ」或「审核群」，暂时无法投稿。\n"
                "请在插件配置中填写审核 QQ 号和/或审核群号。"
            )

        key = self._user_key(event)
        cost = self._submit_cost()
        if mode == MODE_PUBLIC and not nickname:
            # 回退到群昵称时截断到上限，避免超长群名片直接入库
            nickname = self._sanitize_nickname(self._default_nickname(event))[
                : self._max_nickname_length()
            ]

        fields = {
            "content": content,
            "mode": mode,
            "nickname": nickname if mode == MODE_PUBLIC else "",
            "author_key": key,
            "author_id": str(event.get_sender_id()),
            "author_name": event.get_sender_name() or str(event.get_sender_id()),
            "platform": event.get_platform_name(),
            "source_umo": event.unified_msg_origin,
            "status": STATUS_PENDING,
            "created_at": self._timestamp(),
            "reviewed_at": "",
            "reviewed_by": "",
            "reject_reason": "",
        }

        _api, bill_mode, free_reason = await self._points.resolve_mode(
            self._require_points(), PLUGIN_NAME
        )
        charged = bill_mode == "points"
        if free_reason:
            logger.debug("回声洞：本次投稿免费，原因：%s", free_reason)

        if not charged:
            try:
                echo = await self._store.create_echo(
                    fields, payment={"mode": "free", "status": "none"}
                )
            except Exception:
                logger.exception("回声洞：保存回声失败。")
                return "投稿保存失败，请稍后重试。"
            payment_warning = ""
            balance: int | None = None
        else:
            echo, error, payment_warning, balance = await self._create_paid_echo(
                event, fields, key, cost
            )
            if echo is None:
                return error

        sent, failed = await self._send_to_admins(
            self._render_review_message(echo), event
        )

        mode_text = (
            f"公开（{echo['nickname']}）" if mode == MODE_PUBLIC else "匿名"
        )
        if charged:
            header = f"📨 投稿成功！编号 #{echo['id']}，已扣除 {cost} 积分。"
        else:
            header = f"📨 投稿成功！编号 #{echo['id']}（本次投稿免费）。"
        lines = [header, f"投稿方式：{mode_text}"]
        if balance is not None:
            lines.append(f"当前积分：{balance}")
        if payment_warning:
            lines.append(payment_warning)
        lines.append("投稿已提交给管理员审核，通过后会进入回声洞。")
        if sent == 0:
            lines.append(
                "⚠️ 暂时未能通知到审核目标，管理员可发送「回声管理」查看待审核投稿。"
            )
        elif failed:
            lines.append(f"⚠️ 有 {failed} 个审核目标通知失败，其余已送达。")
        return "\n".join(lines)

    async def _create_paid_echo(
        self,
        event: AstrMessageEvent,
        fields: dict[str, Any],
        key: str,
        cost: int,
    ) -> tuple[dict[str, Any] | None, str, str, int | None]:
        """预留 → 写回声 → 结算。返回 (echo, error, warning, balance)。"""
        request_id = f"echo-{uuid.uuid4().hex}"
        try:
            await self._points.reserve(key, cost, request_id, reason="echo_submit")
        except InsufficientPointsError as exc:
            return (
                None,
                f"积分不足：投稿需要 {cost} 积分，当前可用 {exc.available} 积分。\n"
                "发送「签到」可以每天领取积分。",
                "",
                None,
            )
        except PointsClientError as exc:
            logger.warning("回声洞：预留积分失败：%s", exc)
            return (
                None,
                "积分服务暂时不可用，请稍后再试。",
                "",
                None,
            )

        try:
            echo = await self._store.create_echo(
                fields,
                payment={
                    "mode": "points",
                    "status": "held",
                    "reservation_id": request_id,
                    "amount": cost,
                },
            )
        except Exception:
            logger.exception("回声洞：保存回声失败，释放预留 %s。", request_id)
            with contextlib.suppress(PointsClientError):
                await self._points.release(request_id, reason="echo_write_failed")
            return None, "投稿保存失败，请稍后重试（积分已退回）。", "", None

        warning = ""
        try:
            await self._points.commit(request_id)
        except PointsClientError:
            logger.exception("回声洞：结算预留 %s 失败，已转入后台重试。", request_id)
            await self._store.update_payment(echo["id"], status="commit_failed")
            self._start_reconcile_loop()
            warning = "⚠️ 积分结算暂未完成，系统会自动重试（不会重复扣分）。"
        else:
            await self._store.update_payment(
                echo["id"], status="settled", settled_at=self._timestamp()
            )

        try:
            balance = await self._points.get_points(key)
        except PointsClientError:
            balance = None
        return echo, "", warning, balance

    def _submit_usage(self, mode: str) -> str:
        prefix = self._command_prefix()
        cost_line = (
            f"积分模式下需要 {self._submit_cost()} 积分"
            "（未安装/未链接积分插件或收费开关关闭时免费）。"
        )
        if mode == MODE_PUBLIC:
            return (
                f"用法：{prefix}公开投稿 <内容> [| 昵称]\n"
                "昵称也可以写在最后一行：昵称：xxx（不填则使用你的群昵称）\n"
                f"字数限制：{self._min_length()}-{self._max_length()} 字，"
                f"昵称最多 {self._max_nickname_length()} 字，{cost_line}"
            )
        return (
            f"用法：{prefix}回声投稿 <内容>\n"
            f"字数限制：{self._min_length()}-{self._max_length()} 字，{cost_line}"
        )

    def _split_public_payload(self, raw: str) -> tuple[str, str]:
        """拆分公开投稿的正文与自定义昵称。"""
        text = raw.strip()
        if not text:
            return "", ""

        lines = text.splitlines()
        if len(lines) >= 2:
            match = NICKNAME_LINE_RE.match(lines[-1].strip())
            if match:
                return "\n".join(lines[:-1]).strip(), match.group(1).strip()

        last_sep = max(text.rfind("｜"), text.rfind("|"))
        if last_sep > 0:
            content = text[:last_sep].strip()
            nickname = text[last_sep + 1 :].strip()
            if content and nickname and "\n" not in nickname:
                return content, nickname
        return text, ""

    @staticmethod
    def _sanitize_nickname(text: str) -> str:
        """清洗昵称类单行文本；兼容旧引用，见 :mod:`echo_store`。"""
        return sanitize_nickname(text)

    @staticmethod
    def _default_nickname(event: AstrMessageEvent) -> str:
        name = (event.get_sender_name() or "").strip()
        return name or str(event.get_sender_id())

    def _render_review_message(self, echo: dict[str, Any]) -> str:
        prefix = self._command_prefix()
        if echo.get("mode") == MODE_PUBLIC:
            nickname = echo.get("nickname") or echo.get("author_name") or "匿名"
            mode_text = f"公开（昵称：{nickname}）"
        else:
            mode_text = "匿名"
        payment = echo.get("payment") or {}
        if payment.get("mode") == "points":
            status_label = {
                "settled": "已结算",
                "held": "待结算",
                "commit_failed": "结算待重试",
                "failed": "结算失败",
            }.get(str(payment.get("status")), "处理中")
            payment_text = f"积分（{status_label} {payment.get('amount', '?')}）"
        else:
            payment_text = "免费"
        return "\n".join(
            [
                "📥 收到一条回声洞投稿，请审核",
                f"编号：#{echo['id']}",
                f"方式：{mode_text}",
                f"投稿人：{echo['author_name']}（{echo['author_id']}）",
                f"来源：{self._describe_umo(echo['source_umo'])}",
                f"时间：{self._fmt_time(echo['created_at'])}",
                f"字数：{len(echo['content'])}/{self._max_length()}",
                f"计费：{payment_text}",
                "────────",
                echo["content"],
                "────────",
                f"通过：{prefix}回声审核 通过 {echo['id']}",
                f"拒绝：{prefix}回声审核 拒绝 {echo['id']} 理由",
                "快捷：引用本消息回复「通过」或「拒绝 理由」",
            ]
        )

    # ------------------------------------------------------------------
    # 随机抽取
    # ------------------------------------------------------------------
    @filter.command("回声", alias={"随机回声", "来一条回声"})
    async def cmd_random(self, event: AstrMessageEvent):
        """随机抽取一条已通过审核的回声。"""
        data = await self._read_store()
        if data is None:
            yield event.plain_result("回声洞数据暂时无法读取，请稍后再试。")
            return
        approved = [
            item
            for item in data["echoes"].values()
            if isinstance(item, dict)
            and item.get("status") == STATUS_APPROVED
            and str(item.get("content", "")).strip()
        ]
        if not approved:
            yield event.plain_result(
                "回声洞里还空空的～\n等第一条回声通过审核后就能抽到啦。"
            )
            return

        echo = random.choice(approved)
        if echo.get("mode") == MODE_PUBLIC:
            author_line = (
                f"—— {echo.get('nickname') or echo.get('author_name') or '匿名'}"
            )
        else:
            author_line = "—— 匿名"
        yield event.plain_result(f"📜 回声洞\n{echo['content']}\n{author_line}")

    # ------------------------------------------------------------------
    # 我的投稿
    # ------------------------------------------------------------------
    @filter.command("我的回声", alias={"我的投稿", "投稿查询"})
    async def cmd_mine(self, event: AstrMessageEvent):
        """查询自己投稿的回声洞及审核状态。"""
        payload = self._payload(event, ("我的回声", "我的投稿", "投稿查询"))
        tokens = payload.split()
        page = (self._parse_page(tokens[0]) if tokens else None) or 1

        key = self._user_key(event)
        data = await self._read_store()
        if data is None:
            yield event.plain_result("回声洞数据暂时无法读取，请稍后再试。")
            return
        items = [
            item
            for item in data["echoes"].values()
            if isinstance(item, dict) and item.get("author_key") == key
        ]
        if not items:
            yield event.plain_result(
                "你还没有投稿过回声洞～\n"
                f"匿名投稿：{self._command_prefix()}回声投稿 内容\n"
                f"公开投稿：{self._command_prefix()}公开投稿 内容 | 昵称"
            )
            return

        items.sort(key=lambda item: int(item.get("id", 0)), reverse=True)
        page_items, page, total_pages = self._paginate(items, page, self._page_size())

        lines = [f"📚 我的回声洞投稿（共 {len(items)} 条，第 {page}/{total_pages} 页）"]
        for item in page_items:
            status = STATUS_LABELS.get(
                str(item.get("status", "")), str(item.get("status", "未知"))
            )
            lines.append(
                f"#{item.get('id')} [{status}] [{self._echo_mode_label(item)}] "
                f"{self._fmt_time(item.get('created_at'))} "
                f"{self._preview(item.get('content', ''))}"
            )
            reason = str(item.get("reject_reason") or "").strip()
            if item.get("status") == STATUS_REJECTED and reason:
                lines.append(f"    理由：{reason}")
        lines.append(f"删除自己的投稿：{self._command_prefix()}删除回声 编号")
        yield event.plain_result("\n".join(lines))

    # ------------------------------------------------------------------
    # 删除（本人；管理员可删除任意）
    # ------------------------------------------------------------------
    @filter.command("删除回声", alias={"回声删除"})
    async def cmd_delete(self, event: AstrMessageEvent):
        """删除自己的投稿；管理员可以删除任意投稿。"""
        payload = self._payload(event, ("删除回声", "回声删除"))
        tokens = payload.split()
        echo_id = self._parse_id(tokens[0]) if tokens else None
        prefix = self._command_prefix()
        if echo_id is None:
            yield event.plain_result(
                f"用法：{prefix}删除回声 编号\n例如：{prefix}删除回声 12"
            )
            return

        key = self._user_key(event)
        is_admin = self._is_admin(event)
        removed: dict[str, Any] | None = None
        denied = False
        missing = False

        try:
            async with self._store.transaction() as data:
                echo = data["echoes"].get(str(echo_id))
                if not isinstance(echo, dict):
                    missing = True
                elif echo.get("author_key") != key and not is_admin:
                    denied = True
                else:
                    data["echoes"].pop(str(echo_id), None)
                    removed = echo
        except OSError:
            logger.exception("回声洞：删除回声时读写数据文件失败。")
            yield event.plain_result("回声洞数据暂时无法读写，请稍后再试。")
            return

        if missing:
            yield event.plain_result(f"没有找到编号为 #{echo_id} 的回声洞投稿。")
            return
        if denied:
            yield event.plain_result(
                f"#{echo_id} 不是你投稿的，只有投稿人或管理员才能删除。"
            )
            return
        if removed is None:  # pragma: no cover
            yield event.plain_result(f"删除 #{echo_id} 失败，请稍后重试。")
            return

        by_admin = removed.get("author_key") != key
        tip = "（管理员操作）" if by_admin else ""
        yield event.plain_result(
            f"🗑️ 已删除回声洞 #{echo_id}{tip}。\n"
            f"内容：{self._preview(removed.get('content', ''))}"
        )

    # ------------------------------------------------------------------
    # 审核（管理员）
    # ------------------------------------------------------------------
    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("回声审核", alias={"审核回声"})
    async def cmd_review(self, event: AstrMessageEvent):
        """审核回声洞投稿：通过或拒绝。"""
        payload = self._payload(event, ("回声审核", "审核回声"))
        tokens = payload.split()
        if len(tokens) < 2:
            yield event.plain_result(self._review_usage())
            return

        action, id_token = tokens[0], tokens[1]
        if self._parse_id(action) and not self._parse_id(id_token):
            action, id_token = id_token, action

        echo_id = self._parse_id(id_token)
        if echo_id is None:
            yield event.plain_result(self._review_usage())
            return

        action_key = action.lower()
        approve = action in APPROVE_WORDS or action_key in APPROVE_WORDS
        reject = action in REJECT_WORDS or action_key in REJECT_WORDS
        if not approve and not reject:
            yield event.plain_result(self._review_usage())
            return

        reason = " ".join(tokens[2:]).strip()
        updated, error = await self._perform_review(
            echo_id,
            approve=approve,
            reason=reason,
            reviewer=self._reviewer_label(event),
        )
        if error:
            yield event.plain_result(error)
            return
        yield event.plain_result(self._review_result_text(echo_id, approve, reason))

    def _review_usage(self) -> str:
        prefix = self._command_prefix()
        return (
            f"用法：\n{prefix}回声审核 通过 编号\n{prefix}回声审核 拒绝 编号 [理由]\n"
            "快捷：引用审批消息回复「通过」或「拒绝 理由」也可审核"
        )

    def _reviewer_label(self, event: AstrMessageEvent) -> str:
        return (
            f"{event.get_sender_name() or event.get_sender_id()}"
            f"（{event.get_sender_id()}）"
        )

    def _review_result_text(self, echo_id: int, approve: bool, reason: str) -> str:
        if approve:
            return f"✅ 已通过 #{echo_id}，已进入回声洞。"
        if reason:
            return f"❌ 已拒绝 #{echo_id}，理由：{reason}"
        return (
            f"❌ 已拒绝 #{echo_id}（未填写理由）。\n"
            f"提示：引用审批消息回复「拒绝 理由」"
            f"或发送 {self._command_prefix()}回声审核 拒绝 {echo_id} 理由 "
            f"可以附带拒绝原因。"
        )

    async def _perform_review(
        self,
        echo_id: int,
        *,
        approve: bool,
        reason: str = "",
        reviewer: str = "",
        notify: bool = True,
    ) -> tuple[dict[str, Any] | None, str]:
        """共用审核事务。返回 ``(updated_echo, error)``；成功时 ``error`` 为空。

        指令审核、引用审核与面板管理接口共用，保证状态流转与通知行为一致。
        """
        updated: dict[str, Any] | None = None
        error = ""

        try:
            async with self._store.transaction() as data:
                echo = data["echoes"].get(str(echo_id))
                if not isinstance(echo, dict):
                    error = f"没有找到编号为 #{echo_id} 的回声洞投稿。"
                elif approve and echo.get("status") == STATUS_APPROVED:
                    error = f"#{echo_id} 已经是「已通过」状态，无需重复审核。"
                elif approve:
                    echo["status"] = STATUS_APPROVED
                    echo["reviewed_at"] = self._timestamp()
                    echo["reviewed_by"] = reviewer
                    echo["reject_reason"] = ""
                    updated = dict(echo)
                else:
                    echo["status"] = STATUS_REJECTED
                    echo["reviewed_at"] = self._timestamp()
                    echo["reviewed_by"] = reviewer
                    echo["reject_reason"] = reason
                    updated = dict(echo)
        except OSError:
            logger.exception("回声洞：审核时读写数据文件失败。")
            return None, "回声洞数据暂时无法读写，请稍后再试。"

        if error:
            return None, error
        if updated is None:  # pragma: no cover - 事务异常保护
            return None, f"审核 #{echo_id} 失败，请稍后重试。"
        if notify:
            await self._notify_review_result(updated)
        return updated, ""

    # ------------------------------------------------------------------
    # 引用审批卡片快捷审核
    # ------------------------------------------------------------------
    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_quote_review(self, event: AstrMessageEvent):
        """引用审批消息回复「通过」或「拒绝 理由」快捷审核。

        仅在「引用了机器人发出的审批卡片 + 文本是指令」时才处理并停止事件
        传播；其余消息直接跳过，不影响其它插件与 LLM。
        """
        try:
            handled, reply_text = await self._handle_quote_review(event)
        except Exception:
            logger.exception("回声洞：处理引用审核失败。")
            self._stop_event(event)
            yield event.plain_result(
                "引用审核失败，请改用「回声审核 通过|拒绝 编号」指令。"
            )
            return
        if handled:
            self._stop_event(event)
            if reply_text:
                yield event.plain_result(reply_text)

    async def _handle_quote_review(
        self, event: AstrMessageEvent
    ) -> tuple[bool, str]:
        """识别并执行一次引用审核。

        Returns:
            ``(handled, reply_text)``：``handled`` 表示按审核处理（调用方应
            停止事件传播）；``reply_text`` 为需要回复的文案，可为空。
        """
        components = self._event_chain(event)
        reply = self._find_reply(components)
        if reply is None:
            return False, ""

        text = self._plain_text(components)
        if not text.strip():
            text = self._strip_mention_noise(event.message_str or "")
        approve, reason = self._parse_review_directive(text)
        if approve is None:
            return False, ""

        echo_id = self._match_review_card(self._reply_source_text(reply))
        if echo_id is None or not self._reply_from_self(event, reply):
            return False, ""

        if not self._can_review_quote(event):
            return True, (
                "没有审核权限：仅 AstrBot 管理员、审核群成员或审核 QQ 可以审核。"
            )

        updated, error = await self._perform_review(
            echo_id,
            approve=approve,
            reason=reason,
            reviewer=self._reviewer_label(event),
        )
        if error:
            return True, error
        return True, self._review_result_text(echo_id, approve, reason)

    @staticmethod
    def _event_chain(event: AstrMessageEvent) -> list[Any]:
        """取消息链，兼容 ``get_messages()`` 与 ``message_obj.message``。"""
        getter = getattr(event, "get_messages", None)
        if getter is not None:
            try:
                components = getter()
            except Exception:
                components = None
            else:
                if components:
                    return list(components)
        message_obj = getattr(event, "message_obj", None)
        message = getattr(message_obj, "message", None)
        chain = getattr(message, "chain", None)
        return list(chain or [])

    @staticmethod
    def _find_reply(components: list[Any]) -> Any | None:
        for component in components:
            if type(component).__name__ == "Reply":
                return component
        return None

    @staticmethod
    def _plain_text(components: list[Any]) -> str:
        """拼接消息链里的可见文本，跳过引用与 @ 组件。"""
        parts: list[str] = []
        for component in components:
            kind = type(component).__name__
            if kind == "Reply" or kind in ("At", "AtAll"):
                continue
            text = getattr(component, "text", None)
            if text:
                parts.append(str(text))
        return "".join(parts)

    @staticmethod
    def _reply_source_text(reply: Any) -> str:
        """读取被引用消息的文本，依次尝试 ``message_str`` / ``text`` / ``chain``。"""
        for attr in ("message_str", "text"):
            raw = getattr(reply, attr, None)
            if isinstance(raw, str) and raw.strip():
                return raw
        chain = getattr(reply, "chain", None)
        if isinstance(chain, (list, tuple)):
            parts = []
            for component in chain:
                if type(component).__name__ == "Reply":
                    continue
                text = getattr(component, "text", None)
                if text:
                    parts.append(str(text))
            joined = "".join(parts)
            if joined.strip():
                return joined
        return ""

    def _reply_from_self(self, event: AstrMessageEvent, reply: Any) -> bool:
        """被引用消息必须是机器人自己发出的审批卡片，防止伪造编号。"""
        sender_id = str(getattr(reply, "sender_id", "") or "").strip()
        if not sender_id:
            return True
        self_id = ""
        getter = getattr(event, "get_self_id", None)
        if getter is not None:
            try:
                self_id = str(getter() or "").strip()
            except Exception:
                self_id = ""
        if not self_id:
            message_obj = getattr(event, "message_obj", None)
            self_id = str(getattr(message_obj, "self_id", "") or "").strip()
        return bool(self_id) and sender_id == self_id

    @staticmethod
    def _strip_mention_noise(text: str) -> str:
        """清理群聊引用回复自动附带的 @机器人 与 CQ 码。"""
        cleaned = QUOTE_CQ_CODE_RE.sub(" ", text)
        cleaned = QUOTE_AT_MENTION_RE.sub(" ", cleaned)
        cleaned = QUOTE_AT_DIGIT_RE.sub(" ", cleaned)
        cleaned = QUOTE_AT_GENERIC_RE.sub(" ", cleaned)
        return cleaned

    @staticmethod
    def _parse_review_directive(text: str) -> tuple[bool | None, str]:
        """解析审核指令文本。

        Returns:
            ``(approve, reason)``；``approve`` 为 ``None`` 表示不是审核指令。
        """
        lines = [line.strip() for line in str(text).splitlines()]
        cleaned = " ".join(line for line in lines if line).strip()
        for slash in ("/", "／"):
            if cleaned.startswith(slash):
                cleaned = cleaned[len(slash) :].strip()
                break
        if cleaned.endswith("。"):
            cleaned = cleaned[:-1].strip()
        if not cleaned:
            return None, ""

        if cleaned in QUOTE_APPROVE_WORDS:
            return True, ""
        for word in QUOTE_REJECT_WORDS:
            if cleaned == word:
                return False, ""
            if cleaned.startswith(word):
                rest = cleaned[len(word) :].strip()
                if not rest:
                    return False, ""
                if rest[0] in QUOTE_REASON_SEPARATORS:
                    rest = rest.lstrip(QUOTE_REASON_SEPARATORS).strip()
                return False, rest
        return None, ""

    @staticmethod
    def _match_review_card(text: str) -> int | None:
        """判断文本是否为本插件审批卡片，并提取回声编号。"""
        if QUOTE_REVIEW_CARD_MARK not in str(text or ""):
            return None
        match = QUOTE_ECHO_ID_RE.search(str(text))
        if match is None:
            return None
        return int(match.group(1))

    def _can_review_quote(self, event: AstrMessageEvent) -> bool:
        """引用审核放行者：AstrBot 管理员、审核群成员、审核 QQ。"""
        if self._is_admin(event):
            return True
        group = self._digits(self.config.get("admin_group"))
        if group and self._digits(event.get_group_id()) == group:
            return True
        qq = self._digits(self.config.get("admin_qq"))
        return bool(qq) and str(event.get_sender_id()) == qq

    def _stop_event(self, event: AstrMessageEvent) -> None:
        stop = getattr(event, "stop_event", None)
        if stop is None:
            return
        try:
            stop()
        except Exception:  # pragma: no cover - 桩事件可能不支持
            logger.exception("回声洞：停止事件传播失败。")

    async def _notify_review_result(self, echo: dict[str, Any]) -> None:
        """把审核结果通知给投稿人（结果不影响审核本身）。"""
        if not self._notify_submitter():
            return
        umo = str(echo.get("source_umo") or "")
        if not umo or umo.count(":") < 2:
            return

        if echo.get("status") == STATUS_APPROVED:
            text = (
                f"🎉 好消息！你的回声洞投稿 #{echo['id']} 已通过审核，"
                f"已经进入回声洞啦～\n"
                f"发送「回声」就能随机抽取到它。"
            )
        else:
            reason = str(echo.get("reject_reason") or "").strip()
            text = f"😢 你的回声洞投稿 #{echo['id']} 未通过审核。"
            text += f"\n理由：{reason}" if reason else "\n管理员未填写理由。"
            text += "\n修改后可以重新投稿。"

        await self._send_text(umo, text)

    # ------------------------------------------------------------------
    # 管理（管理员）：查询全部
    # ------------------------------------------------------------------
    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("回声管理", alias={"管理回声"})
    async def cmd_admin_list(self, event: AstrMessageEvent):
        """管理员查询全部回声洞投稿。"""
        payload = self._payload(event, ("回声管理", "管理回声"))
        status_filter = ""
        page = 1
        for token in payload.split():
            parsed_status = STATUS_FILTER_ALIASES.get(token)
            if parsed_status is None:
                parsed_status = STATUS_FILTER_ALIASES.get(token.lower())
            if parsed_status is not None:
                status_filter = parsed_status
                continue
            page_number = self._parse_page(token)
            if page_number:
                page = page_number

        data = await self._read_store()
        if data is None:
            yield event.plain_result("回声洞数据暂时无法读取，请稍后再试。")
            return
        items = [item for item in data["echoes"].values() if isinstance(item, dict)]
        if status_filter:
            items = [item for item in items if item.get("status") == status_filter]
        label = STATUS_LABELS.get(status_filter, "全部") if status_filter else "全部"

        if not items:
            yield event.plain_result(f"回声洞（{label}）暂时没有投稿。")
            return

        items.sort(key=lambda item: int(item.get("id", 0)), reverse=True)
        page_items, page, total_pages = self._paginate(items, page, self._page_size())

        lines = [
            f"🗂️ 回声洞管理（{label}，共 {len(items)} 条，第 {page}/{total_pages} 页）"
        ]
        for item in page_items:
            status = STATUS_LABELS.get(
                str(item.get("status", "")), str(item.get("status", "未知"))
            )
            lines.append(
                f"#{item.get('id')} [{status}] [{self._echo_mode_label(item)}] "
                f"{item.get('author_name', '未知')} "
                f"{self._fmt_time(item.get('created_at'))}"
            )
            lines.append(f"    {self._preview(item.get('content', ''))}")
        prefix = self._command_prefix()
        lines.append(
            f"删除：{prefix}删除回声 编号 ｜ 审核：{prefix}回声审核 通过|拒绝 编号"
        )
        yield event.plain_result("\n".join(lines))

    # ------------------------------------------------------------------
    # 管理：投稿收费开关（运营者级）
    # ------------------------------------------------------------------
    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("回声积分开关", alias={"积分开关"})
    async def cmd_points_toggle(self, event: AstrMessageEvent):
        """开启/关闭本插件的投稿收费（需要已链接积分插件）。"""
        payload = self._payload(event, ("回声积分开关", "积分开关"))
        token = payload.split()[0].lower() if payload.split() else ""
        prefix = self._command_prefix()
        if not token:
            yield event.plain_result(await self._toggle_status_text())
            return
        if token in TOGGLE_ON_WORDS:
            value = True
        elif token in TOGGLE_OFF_WORDS:
            value = False
        else:
            yield event.plain_result(
                f"用法：{prefix}回声积分开关 [开|关]\n"
                f"不带参数时查看当前状态。\n{await self._toggle_status_text()}"
            )
            return

        persist_ok = await self._persist_require_points(value)
        lines = [f"✅ 已{'开启' if value else '关闭'}回声洞投稿收费。"]
        if not persist_ok:
            lines.append("⚠️ 配置写回失败，当前进程内已生效；请检查文件权限。")
        lines.append(await self._toggle_status_text())
        yield event.plain_result("\n".join(lines))

    async def _persist_require_points(self, value: bool) -> bool:
        self.config["require_points"] = value
        for attr in ("save_config_async", "save_config"):
            saver = getattr(self.config, attr, None)
            if saver is None:
                continue
            try:
                try:
                    result = saver()
                except TypeError:
                    result = saver({"require_points": value})
                if inspect.isawaitable(result):
                    await result
                return True
            except Exception:
                logger.exception("回声洞：保存配置 require_points 失败。")
                return False
        return True

    async def _toggle_status_text(self) -> str:
        api = self._points.resolve()
        if api is None:
            mode = "当前模式：免费（未安装/未启用积分插件）"
        else:
            linked = await self._points.is_linked(PLUGIN_NAME)
            if not linked:
                mode = "当前模式：免费（积分插件未链接）"
            elif self._require_points():
                mode = f"当前模式：收费（{self._submit_cost()} 积分/条）"
            else:
                mode = "当前模式：免费（收费开关已关闭）"
        return (
            f"{mode}\n"
            f"收费开关：{'开' if self._require_points() else '关'}\n"
            f"修改：{self._command_prefix()}回声积分开关 开|关"
        )

    # ------------------------------------------------------------------
    # 帮助
    # ------------------------------------------------------------------
    @filter.command("回声帮助", alias={"回声洞帮助"})
    async def cmd_help(self, event: AstrMessageEvent):
        """查看回声洞插件指令说明。"""
        prefix = self._command_prefix()
        min_length = self._min_length()
        max_length = self._max_length()
        _, bill_mode, _ = await self._points.resolve_mode(
            self._require_points(), PLUGIN_NAME
        )
        billing_text = (
            f"积分模式 {self._submit_cost()} 积分"
            if bill_mode == "points"
            else "免费"
        )
        text = "\n".join(
            [
                "📖 回声洞指令说明",
                "",
                f"{prefix}回声投稿 内容 —— 匿名投稿",
                f"{prefix}公开投稿 内容 [| 昵称] —— 公开昵称投稿",
                f"    字数要求：{min_length}-{max_length} 字，"
                f"昵称最多 {self._max_nickname_length()} 字",
                f"{prefix}回声 —— 随机抽取一条回声洞",
                f"{prefix}我的回声 [页码] —— 查询自己的投稿",
                f"{prefix}删除回声 编号 —— 删除自己的投稿",
                "",
                "管理员指令：",
                f"{prefix}回声审核 通过|拒绝 编号 [理由] —— 审核投稿",
                "    引用审批消息回复「通过」或「拒绝 理由」也可审核"
                "（管理员、审核群成员、审核 QQ）",
                f"{prefix}回声管理 [全部|待审核|已通过|已拒绝] [页码] —— 查询全部投稿",
                f"{prefix}删除回声 编号 —— 删除任意投稿",
                f"{prefix}回声积分开关 开|关 —— 控制投稿是否收费",
                "",
                "签到与积分已拆分到「积分中心」插件：",
                "    安装并链接 astrbot_plugin_points 后，可使用「签到」「积分」。",
                f"    未安装/未链接时，投稿免费；当前投稿费用：{billing_text}。",
            ]
        )
        yield event.plain_result(text)


__all__ = ["EchoCavePlugin", "get_points_api"]
