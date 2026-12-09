"""回声洞后台管理接口（供「积分中心」面板调用）。

依赖方向：积分插件 → 本接口（运行时可选能力）。回声洞插件实例把
:class:`EchoAdminAPI` 挂在 ``echo_admin_api`` 属性上；积分面板只依赖
``ADMIN_API_VERSION`` 与本模块描述的方法签名和 ``EchoAdminError`` 的
``status_code`` 约定，不导入回声洞的任何代码。

约定：

- 所有方法只在 ``EchoCaveStore`` 的锁与原子写下操作数据；
- 业务错误抛 :class:`EchoAdminError`（``ValueError`` 子类），
  ``status_code`` 供 Web 层映射（默认 400，不存在 404，状态冲突 409）；
- 面板发起的审核/编辑/删除与聊天指令共用同一套校验与通知行为；
- 直接添加的回声立即进入已通过池，计费记为免费，不追溯扣分。
"""

from __future__ import annotations

from typing import Any

from astrbot.api import logger

try:  # 正常安装时，AstrBot 以 data.plugins.<插件名>.echo_admin 的方式导入
    from .echo_store import (
        MODE_ANONYMOUS,
        MODE_PUBLIC,
        STATUS_APPROVED,
        STATUS_PENDING,
        STATUS_REJECTED,
        EchoCaveStore,
        sanitize_content,
        sanitize_nickname,
    )
except ImportError:  # pragma: no cover - 以顶层模块加载时（单元测试）
    from echo_store import (  # type: ignore[no-redef]
        MODE_ANONYMOUS,
        MODE_PUBLIC,
        STATUS_APPROVED,
        STATUS_PENDING,
        STATUS_REJECTED,
        EchoCaveStore,
        sanitize_content,
        sanitize_nickname,
    )

ADMIN_API_VERSION = 1
"""管理接口版本；积分面板据此判断兼容性。"""

MAX_PAGE_SIZE = 50
MAX_BATCH_LINES = 100
DEFAULT_OPERATOR = "WebUI 管理员"

STATUS_LABELS = {
    STATUS_PENDING: "待审核",
    STATUS_APPROVED: "已通过",
    STATUS_REJECTED: "已拒绝",
}
MODE_LABELS = {MODE_ANONYMOUS: "匿名", MODE_PUBLIC: "公开"}
PAYMENT_MODE_LABELS = {"free": "免费", "points": "积分"}


class EchoAdminError(ValueError):
    """管理接口的业务错误；``status_code`` 供 Web 层映射。"""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


class EchoAdminAPI:
    """回声洞的后台管理能力，全部以插件实例为操作入口。"""

    ADMIN_API_VERSION = ADMIN_API_VERSION
    """版本握手字段；积分面板读取它判断兼容性。"""

    def __init__(self, plugin: Any) -> None:
        self._plugin = plugin

    @property
    def store(self) -> EchoCaveStore:
        return self._plugin.store

    # ------------------------------------------------------------------
    # 状态与列表
    # ------------------------------------------------------------------
    async def get_status(self) -> dict[str, Any]:
        """返回各状态计数与投稿限制，供面板展示。"""
        data = await self.store.read()
        counts = {
            STATUS_PENDING: 0,
            STATUS_APPROVED: 0,
            STATUS_REJECTED: 0,
        }
        for echo in data["echoes"].values():
            if isinstance(echo, dict) and echo.get("status") in counts:
                counts[echo["status"]] += 1
        return {
            "version": ADMIN_API_VERSION,
            "counts": {
                "all": sum(counts.values()),
                "pending": counts[STATUS_PENDING],
                "approved": counts[STATUS_APPROVED],
                "rejected": counts[STATUS_REJECTED],
            },
            "limits": self._limits(),
        }

    async def list_echoes(
        self,
        *,
        status: str = "",
        mode: str = "",
        query: str = "",
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        """按状态/方式/关键字分页列出回声。

        待审核按编号升序（先投先审），其余状态按编号降序（新记录在前）。
        """
        data = await self.store.read()
        status_filter = str(status or "").strip().lower()
        mode_filter = str(mode or "").strip().lower()
        keyword = str(query or "").strip().lower()
        page_number = _as_positive_int(page, 1)
        size = _clamp(max(1, _as_positive_int(page_size, 20)), 1, MAX_PAGE_SIZE)

        items = []
        for echo in data["echoes"].values():
            if not isinstance(echo, dict):
                continue
            if status_filter and echo.get("status") != status_filter:
                continue
            if mode_filter and echo.get("mode") != mode_filter:
                continue
            if keyword and not self._match_keyword(echo, keyword):
                continue
            items.append(echo)

        items.sort(
            key=lambda item: int(item.get("id", 0) or 0),
            reverse=status_filter != STATUS_PENDING,
        )
        total = len(items)
        total_pages = max(1, (total + size - 1) // size)
        page_number = min(page_number, total_pages)
        start = (page_number - 1) * size
        return {
            "items": [self._present(echo) for echo in items[start : start + size]],
            "total": total,
            "page": page_number,
            "page_size": size,
            "total_pages": total_pages,
        }

    @staticmethod
    def _match_keyword(echo: dict[str, Any], keyword: str) -> bool:
        payment = echo.get("payment") or {}
        haystacks = (
            str(echo.get("id", "")),
            echo.get("content", ""),
            echo.get("nickname", ""),
            echo.get("author_name", ""),
            echo.get("author_id", ""),
            echo.get("author_key", ""),
            echo.get("reject_reason", ""),
            echo.get("reviewed_by", ""),
            str(payment.get("reservation_id", "")),
        )
        return any(keyword in str(field).lower() for field in haystacks)

    def _limits(self) -> dict[str, Any]:
        plugin = self._plugin
        return {
            "min_length": plugin._min_length(),
            "max_length": plugin._max_length(),
            "max_nickname_length": plugin._max_nickname_length(),
            "notify_submitter": plugin._notify_submitter(),
            "require_points": plugin._require_points(),
            "submit_cost": plugin._submit_cost(),
        }

    # ------------------------------------------------------------------
    # 审核 / 编辑 / 删除 / 直接添加
    # ------------------------------------------------------------------
    async def review_echo(
        self,
        echo_id: int,
        *,
        approve: bool,
        reason: str = "",
        reviewer: str = DEFAULT_OPERATOR,
        notify: bool | None = None,
    ) -> dict[str, Any]:
        """审核一条回声；拒绝已通过记录即为「下架」。

        ``notify`` 缺省时跟随插件配置 ``notify_submitter``。
        """
        current = await self._require_echo(echo_id)
        if not approve and current.get("status") == STATUS_REJECTED:
            raise EchoAdminError(
                f"#{current['id']} 已经是「已拒绝」状态", status_code=409
            )
        if notify is None:
            notify = self._plugin._notify_submitter()
        updated, error = await self._plugin._perform_review(
            int(current["id"]),
            approve=bool(approve),
            reason=sanitize_nickname(reason),
            reviewer=str(reviewer or DEFAULT_OPERATOR),
            notify=notify,
        )
        if error:
            if "没有找到" in error:
                raise EchoAdminError(error, status_code=404)
            raise EchoAdminError(error, status_code=409)
        return self._present(updated)

    async def update_echo(
        self,
        echo_id: int,
        *,
        content: str | None = None,
        mode: str | None = None,
        nickname: str | None = None,
        reject_reason: str | None = None,
        editor: str = DEFAULT_OPERATOR,
    ) -> dict[str, Any]:
        """编辑回声正文、展示方式、昵称与拒绝理由。

        校验规则与投稿一致；转回匿名时清空昵称。写入 ``updated_at`` /
        ``updated_by`` 便于审计。
        """
        current = await self._require_echo(echo_id)
        plugin = self._plugin
        fields: dict[str, Any] = {}

        if content is not None:
            cleaned = sanitize_content(str(content))
            problem = self._validate_content(cleaned)
            if problem:
                raise EchoAdminError(problem)
            fields["content"] = cleaned

        new_mode = current.get("mode", MODE_ANONYMOUS)
        if mode is not None:
            if mode not in (MODE_ANONYMOUS, MODE_PUBLIC):
                raise EchoAdminError("方式只能是 anonymous 或 public")
            new_mode = mode
        fields["mode"] = new_mode

        if new_mode == MODE_PUBLIC:
            if nickname is not None:
                cleaned_nickname = sanitize_nickname(nickname)
                if not cleaned_nickname:
                    raise EchoAdminError("公开回声需要昵称")
                if len(cleaned_nickname) > plugin._max_nickname_length():
                    raise EchoAdminError(
                        f"昵称太长：最多 {plugin._max_nickname_length()} 字"
                    )
                fields["nickname"] = cleaned_nickname
            else:
                # 未提供昵称时保留现有值：历史超长昵称不应阻塞正文编辑，
                # 但匿名→公开切换时仍然要求已有昵称
                existing = str(current.get("nickname", "") or "")
                if not existing:
                    raise EchoAdminError("公开回声需要昵称")
                fields["nickname"] = existing
        else:
            fields["nickname"] = ""

        if reject_reason is not None:
            fields["reject_reason"] = sanitize_nickname(reject_reason)

        fields["updated_at"] = plugin._timestamp()
        fields["updated_by"] = str(editor or DEFAULT_OPERATOR)
        updated = await self.store.update_echo(int(current["id"]), **fields)
        if updated is None:  # pragma: no cover - _require_echo 已确认存在
            raise EchoAdminError(f"#{current['id']} 更新失败", status_code=404)
        return self._present(updated)

    async def delete_echo(
        self, echo_id: int, *, operator: str = DEFAULT_OPERATOR
    ) -> dict[str, Any]:
        """彻底删除一条回声（积分不退还，与聊天指令行为一致）。"""
        current = await self._require_echo(echo_id)
        removed = await self.store.delete_echo(int(current["id"]))
        if removed is None:  # pragma: no cover - _require_echo 已确认存在
            raise EchoAdminError(f"#{current['id']} 删除失败", status_code=404)
        logger.info("回声洞：%s 删除了回声 #%s。", operator, current["id"])
        return self._present(removed)

    async def create_direct_echo(
        self,
        *,
        content: str,
        mode: str = MODE_ANONYMOUS,
        nickname: str = "",
        author_name: str = "",
        batch: bool = False,
        creator: str = DEFAULT_OPERATOR,
    ) -> list[dict[str, Any]]:
        """直接添加无需审核的回声（立即进入已通过池，计费免费）。

        ``batch=True`` 时按行拆分批量添加；任一行不合法则整批不写入。
        """
        plugin = self._plugin
        if mode not in (MODE_ANONYMOUS, MODE_PUBLIC):
            raise EchoAdminError("方式只能是 anonymous 或 public")
        cleaned_nickname = sanitize_nickname(nickname)
        if mode == MODE_PUBLIC:
            if not cleaned_nickname:
                raise EchoAdminError("公开回声需要昵称")
            if len(cleaned_nickname) > plugin._max_nickname_length():
                raise EchoAdminError(
                    f"昵称太长：最多 {plugin._max_nickname_length()} 字"
                )
        display_author = sanitize_nickname(author_name) or "管理员（面板添加）"
        timestamp = plugin._timestamp()

        if batch:
            raw_lines = [
                line.strip() for line in str(content or "").splitlines()
            ]
            raw_lines = [line for line in raw_lines if line]
            if not raw_lines:
                raise EchoAdminError("批量内容不能为空")
            if len(raw_lines) > MAX_BATCH_LINES:
                raise EchoAdminError(f"批量添加一次最多 {MAX_BATCH_LINES} 行")
            records = []
            for index, line in enumerate(raw_lines, start=1):
                cleaned = sanitize_content(line)
                problem = self._validate_content(cleaned)
                if problem:
                    raise EchoAdminError(f"第 {index} 行：{problem}")
                records.append(
                    self._direct_entry(
                        cleaned, mode, cleaned_nickname, display_author,
                        timestamp, creator,
                    )
                )
        else:
            cleaned = sanitize_content(str(content or ""))
            problem = self._validate_content(cleaned)
            if problem:
                raise EchoAdminError(problem)
            records = [
                self._direct_entry(
                    cleaned, mode, cleaned_nickname, display_author,
                    timestamp, creator,
                )
            ]

        created = await self.store.create_echoes(records)
        logger.info("回声洞：%s 通过面板直接添加了 %s 条回声。", creator, len(created))
        return [self._present(item) for item in created]

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------
    async def _require_echo(self, echo_id: Any) -> dict[str, Any]:
        numeric_id = _as_echo_id(echo_id)
        data = await self.store.read()
        echo = data["echoes"].get(str(numeric_id))
        if not isinstance(echo, dict):
            raise EchoAdminError(
                f"没有找到编号为 #{numeric_id} 的回声", status_code=404
            )
        return dict(echo)

    def _validate_content(self, content: str) -> str:
        if not content:
            return "内容不能为空"
        plugin = self._plugin
        if len(content) < plugin._min_length():
            return (
                f"内容太短：当前 {len(content)} 字，"
                f"至少需要 {plugin._min_length()} 字"
            )
        if len(content) > plugin._max_length():
            return (
                f"内容太长：当前 {len(content)} 字，"
                f"最多允许 {plugin._max_length()} 字"
            )
        return ""

    def _direct_entry(
        self,
        content: str,
        mode: str,
        nickname: str,
        author_name: str,
        timestamp: str,
        creator: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        fields = {
            "content": content,
            "mode": mode,
            "nickname": nickname if mode == MODE_PUBLIC else "",
            "author_key": "",
            "author_id": "",
            "author_name": author_name,
            "platform": "webui",
            "source_umo": "",
            "status": STATUS_APPROVED,
            "created_at": timestamp,
            "reviewed_at": timestamp,
            "reviewed_by": f"{creator}（直接添加）",
            "reject_reason": "",
        }
        return fields, {"mode": "free", "status": "none"}

    @staticmethod
    def _present(echo: dict[str, Any]) -> dict[str, Any]:
        """把回声记录序列化为面板展示字段。"""
        payment = echo.get("payment") or {}
        mode = echo.get("mode", MODE_ANONYMOUS)
        status = echo.get("status", "")
        content = str(echo.get("content", ""))
        return {
            "id": echo.get("id"),
            "content": content,
            "length": len(content),
            "mode": mode,
            "mode_label": MODE_LABELS.get(mode, mode),
            "nickname": echo.get("nickname", ""),
            "author_name": echo.get("author_name", ""),
            "author_id": echo.get("author_id", ""),
            "author_key": echo.get("author_key", ""),
            "platform": echo.get("platform", ""),
            "source_umo": echo.get("source_umo", ""),
            "status": status,
            "status_label": STATUS_LABELS.get(status, status),
            "created_at": echo.get("created_at", ""),
            "reviewed_at": echo.get("reviewed_at", ""),
            "reviewed_by": echo.get("reviewed_by", ""),
            "reject_reason": echo.get("reject_reason", ""),
            "updated_at": echo.get("updated_at", ""),
            "updated_by": echo.get("updated_by", ""),
            "payment": {
                "mode": payment.get("mode", "free"),
                "mode_label": PAYMENT_MODE_LABELS.get(
                    payment.get("mode"), payment.get("mode", "")
                ),
                "status": payment.get("status", "none"),
                "amount": payment.get("amount", 0),
            },
        }


def _as_positive_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _clamp(value: int, minimum: int, maximum: int) -> int:
    return max(minimum, min(value, maximum))


def _as_echo_id(echo_id: Any) -> int:
    try:
        numeric = int(echo_id)
    except (TypeError, ValueError):
        raise EchoAdminError("编号必须是正整数") from None
    if numeric <= 0:
        raise EchoAdminError("编号必须是正整数")
    return numeric
