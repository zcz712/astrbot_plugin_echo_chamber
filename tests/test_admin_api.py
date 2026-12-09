"""回声洞：后台管理接口（echo_admin）测试。

运行方式：

    python tests/test_admin_api.py -v
"""

from __future__ import annotations

import contextlib
import importlib.util
import logging
import shutil
import sys
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import stub_astrbot  # noqa: E402

stub_astrbot.install()
logging.getLogger("astrbot-test").setLevel(logging.CRITICAL)

PLUGIN_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_DIR))

import echo_store  # noqa: E402
from echo_admin import ADMIN_API_VERSION, EchoAdminError  # noqa: E402
from echo_store import (  # noqa: E402
    MODE_ANONYMOUS,
    MODE_PUBLIC,
    STATUS_APPROVED,
    STATUS_PENDING,
    STATUS_REJECTED,
)

TMP_ROOT = Path(__file__).resolve().parent / ".tmp"
PRIVATE_UMO = "aiocqhttp:FriendMessage:10001"

DEFAULT_CONFIG = {
    "admin_qq": "90000",
    "admin_group": "",
    "submit_cost": 10,
    "require_points": False,
    "min_length": 3,
    "max_length": 30,
    "max_nickname_length": 6,
    "page_size": 5,
    "notify_submitter": True,
    "timezone": "Asia/Shanghai",
}


def load_plugin_module():
    spec = importlib.util.spec_from_file_location(
        "echo_cave_main_admin", PLUGIN_DIR / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["echo_cave_main_admin"] = module
    spec.loader.exec_module(module)
    return module


main = load_plugin_module()


class FakeContext:
    def __init__(self) -> None:
        self.config = {"wake_prefix": ["/"]}
        self.sent: list[tuple[str, str]] = []

    async def send_message(self, umo, message_chain) -> bool:
        text = "".join(part.get("text", "") for part in message_chain.chain)
        self.sent.append((umo, text))
        return True

    def get_config(self) -> dict:
        return self.config


class EchoAdminAPITestCase(unittest.IsolatedAsyncioTestCase):
    TMP_ROOT = TMP_ROOT

    def setUp(self) -> None:
        self.TMP_ROOT.mkdir(parents=True, exist_ok=True)
        self._tmpdir = self.TMP_ROOT / f"admin-{uuid.uuid4().hex[:8]}"
        self._tmpdir.mkdir()
        self._data_dir = (
            self._tmpdir / "data" / "plugin_data" / "astrbot_plugin_echo_chamber"
        )
        self._old_resolver = main._resolve_data_dir
        main._resolve_data_dir = lambda: self._data_dir
        self.context = FakeContext()
        self.plugin = main.EchoCavePlugin(self.context, dict(DEFAULT_CONFIG))
        self.api = self.plugin.echo_admin_api

    def tearDown(self) -> None:
        main._resolve_data_dir = self._old_resolver
        shutil.rmtree(self._tmpdir, ignore_errors=True)
        with contextlib.suppress(OSError):
            self.TMP_ROOT.rmdir()

    # ------------------------------------------------------------------
    # 辅助
    # ------------------------------------------------------------------
    async def seed(
        self,
        *,
        count: int = 1,
        status: str = STATUS_PENDING,
        mode: str = MODE_ANONYMOUS,
        content_prefix: str = "内容",
        author_name: str = "小明",
        author_id: str = "10001",
        source_umo: str = "",
    ) -> list[dict]:
        created = []
        for index in range(count):
            created.append(
                await self.plugin.store.create_echo(
                    {
                        "content": f"{content_prefix}{index}",
                        "mode": mode,
                        "nickname": "小可爱" if mode == MODE_PUBLIC else "",
                        "author_key": f"aiocqhttp:{author_id}",
                        "author_id": author_id,
                        "author_name": author_name,
                        "source_umo": source_umo,
                        "status": status,
                        "created_at": "2026-12-09T10:00:00+08:00",
                    }
                )
            )
        return created

    def read_data(self) -> dict:
        return echo_store.EchoCaveStore(
            self._data_dir / "echoes.json"
        )._load_sync()

    # ------------------------------------------------------------------
    # 状态与列表
    # ------------------------------------------------------------------
    async def test_status_counts_and_limits(self):
        await self.seed(count=2, status=STATUS_PENDING)
        await self.seed(count=1, status=STATUS_APPROVED)
        await self.seed(count=3, status=STATUS_REJECTED)
        status = await self.api.get_status()
        self.assertEqual(status["version"], ADMIN_API_VERSION)
        self.assertEqual(
            status["counts"],
            {"all": 6, "pending": 2, "approved": 1, "rejected": 3},
        )
        self.assertEqual(status["limits"]["max_length"], 30)
        self.assertEqual(status["limits"]["max_nickname_length"], 6)
        self.assertTrue(status["limits"]["notify_submitter"])

    async def test_list_filters_status_and_mode(self):
        await self.seed(count=2, status=STATUS_PENDING)
        await self.seed(count=1, status=STATUS_APPROVED)
        await self.seed(count=1, status=STATUS_PENDING, mode=MODE_PUBLIC)
        listed = await self.api.list_echoes(status="pending")
        self.assertEqual(listed["total"], 3)
        listed = await self.api.list_echoes(status="pending", mode="public")
        self.assertEqual(listed["total"], 1)
        self.assertEqual(listed["items"][0]["nickname"], "小可爱")
        listed = await self.api.list_echoes()
        self.assertEqual(listed["total"], 4)

    async def test_list_keyword_matches_fields(self):
        await self.seed(count=1, content_prefix="今天天气")
        await self.seed(
            count=1,
            status=STATUS_APPROVED,
            content_prefix="别的正文",
            author_name="夜莺",
        )
        listed = await self.api.list_echoes(query="今天天气")
        self.assertEqual(listed["total"], 1)
        listed = await self.api.list_echoes(query="夜莺")
        self.assertEqual(listed["total"], 1)
        listed = await self.api.list_echoes(query="10001")
        self.assertEqual(listed["total"], 2)
        listed = await self.api.list_echoes(query="#2")
        self.assertEqual(listed["total"], 0)

    async def test_list_pending_ascending_others_descending(self):
        await self.seed(count=3, status=STATUS_PENDING)
        await self.seed(count=2, status=STATUS_APPROVED)
        pending = await self.api.list_echoes(status="pending")
        self.assertEqual(
            [item["id"] for item in pending["items"]], [1, 2, 3]
        )
        approved = await self.api.list_echoes(status="approved")
        self.assertEqual([item["id"] for item in approved["items"]], [5, 4])

    async def test_list_pagination(self):
        await self.seed(count=7, status=STATUS_PENDING)
        listed = await self.api.list_echoes(status="pending", page=2, page_size=3)
        self.assertEqual(listed["total"], 7)
        self.assertEqual(listed["total_pages"], 3)
        self.assertEqual(listed["page"], 2)
        self.assertEqual([item["id"] for item in listed["items"]], [4, 5, 6])
        listed = await self.api.list_echoes(status="pending", page=9, page_size=3)
        self.assertEqual(listed["page"], 3)
        self.assertEqual([item["id"] for item in listed["items"]], [7])

    async def test_list_presents_fields(self):
        await self.seed(count=1, status=STATUS_APPROVED)
        item = (await self.api.list_echoes(status="approved"))["items"][0]
        self.assertEqual(item["status_label"], "已通过")
        self.assertEqual(item["mode_label"], "匿名")
        self.assertEqual(item["payment"]["mode"], "free")
        self.assertEqual(item["length"], len(item["content"]))

    # ------------------------------------------------------------------
    # 审核
    # ------------------------------------------------------------------
    async def test_review_approve_and_reject(self):
        await self.seed(count=1)
        approved = await self.api.review_echo(1, approve=True, reviewer="面板管理员")
        self.assertEqual(approved["status"], STATUS_APPROVED)
        self.assertIn("面板管理员", approved["reviewed_by"])
        rejected = await self.api.review_echo(
            1, approve=False, reason="内容低俗", reviewer="面板管理员"
        )
        self.assertEqual(rejected["status"], STATUS_REJECTED)
        self.assertEqual(rejected["reject_reason"], "内容低俗")

    async def test_review_notify_forwarded_to_submitter(self):
        await self.seed(count=1, source_umo=PRIVATE_UMO)
        await self.api.review_echo(1, approve=True)
        self.assertEqual(len(self.context.sent), 1)
        self.assertEqual(self.context.sent[0][0], PRIVATE_UMO)
        self.assertIn("已通过审核", self.context.sent[0][1])
        self.context.sent.clear()
        await self.api.review_echo(1, approve=False, reason="不合适", notify=False)
        self.assertEqual(self.context.sent, [])

    async def test_review_unknown_and_conflicts(self):
        await self.seed(count=1)
        with self.assertRaises(EchoAdminError) as ctx:
            await self.api.review_echo(99, approve=True)
        self.assertEqual(ctx.exception.status_code, 404)
        await self.api.review_echo(1, approve=True)
        with self.assertRaises(EchoAdminError) as ctx:
            await self.api.review_echo(1, approve=True)
        self.assertEqual(ctx.exception.status_code, 409)

    async def test_reject_rejected_conflict_and_takedown_approved(self):
        await self.seed(count=2)
        await self.api.review_echo(1, approve=False, reason="第一条")
        with self.assertRaises(EchoAdminError) as ctx:
            await self.api.review_echo(1, approve=False, reason="重复拒绝")
        self.assertEqual(ctx.exception.status_code, 409)
        await self.api.review_echo(2, approve=True)
        taken = await self.api.review_echo(2, approve=False, reason="下架复查")
        self.assertEqual(taken["status"], STATUS_REJECTED)
        self.assertEqual(taken["reject_reason"], "下架复查")

    async def test_review_invalid_echo_id(self):
        for bad in ("abc", 0, -1, None):
            with self.assertRaises(EchoAdminError):
                await self.api.review_echo(bad, approve=True)

    # ------------------------------------------------------------------
    # 编辑
    # ------------------------------------------------------------------
    async def test_update_content_validations(self):
        await self.seed(count=1)
        for bad in ("", "短", "长" * 31):
            with self.assertRaises(EchoAdminError):
                await self.api.update_echo(1, content=bad)
        updated = await self.api.update_echo(1, content="更新后的正文内容")
        self.assertEqual(updated["content"], "更新后的正文内容")

    async def test_update_mode_switch_and_nickname(self):
        await self.seed(count=1)
        with self.assertRaises(EchoAdminError):
            await self.api.update_echo(1, mode=MODE_PUBLIC)
        updated = await self.api.update_echo(
            1, mode=MODE_PUBLIC, nickname="夜莺"
        )
        self.assertEqual(updated["mode"], MODE_PUBLIC)
        self.assertEqual(updated["nickname"], "夜莺")
        with self.assertRaises(EchoAdminError):
            await self.api.update_echo(1, nickname="一个特别长的昵称")
        updated = await self.api.update_echo(1, mode=MODE_ANONYMOUS)
        self.assertEqual(updated["mode"], MODE_ANONYMOUS)
        self.assertEqual(updated["nickname"], "")

    async def test_update_reject_reason_and_audit_fields(self):
        await self.seed(count=1, status=STATUS_REJECTED)
        updated = await self.api.update_echo(
            1, reject_reason="更新后的拒绝理由", editor="WebUI:alice"
        )
        self.assertEqual(updated["reject_reason"], "更新后的拒绝理由")
        self.assertEqual(updated["updated_by"], "WebUI:alice")
        self.assertTrue(updated["updated_at"])
        data = self.read_data()
        self.assertIn("updated_at", data["echoes"]["1"])

    async def test_update_keeps_public_nickname_when_only_content(self):
        await self.seed(count=1, mode=MODE_PUBLIC)
        updated = await self.api.update_echo(1, content="只改正文的公开回声")
        self.assertEqual(updated["nickname"], "小可爱")
        self.assertEqual(updated["content"], "只改正文的公开回声")

    async def test_update_allows_legacy_overlong_nickname(self):
        """历史超长昵称不应阻塞正文/方式编辑；显式改昵称仍校验长度。"""
        await self.plugin.store.create_echo(
            {
                "content": "带历史超长昵称的回声",
                "mode": MODE_PUBLIC,
                "nickname": "一个超出了上限很多的历史昵称",
                "author_key": "aiocqhttp:10001",
                "author_id": "10001",
                "author_name": "小明",
                "status": STATUS_APPROVED,
                "created_at": "2026-12-09T10:00:00+08:00",
            }
        )
        updated = await self.api.update_echo(1, content="只改正文也能保存")
        self.assertEqual(updated["content"], "只改正文也能保存")
        self.assertEqual(updated["nickname"], "一个超出了上限很多的历史昵称")
        with self.assertRaises(EchoAdminError):
            await self.api.update_echo(1, nickname="新的超长昵称啊")

    async def test_update_invalid_mode_and_unknown_id(self):
        await self.seed(count=1)
        with self.assertRaises(EchoAdminError):
            await self.api.update_echo(1, mode="secret")
        with self.assertRaises(EchoAdminError) as ctx:
            await self.api.update_echo(42, content="没有这条回声")
        self.assertEqual(ctx.exception.status_code, 404)

    # ------------------------------------------------------------------
    # 删除
    # ------------------------------------------------------------------
    async def test_delete_echo_and_unknown(self):
        await self.seed(count=2)
        removed = await self.api.delete_echo(1, operator="WebUI:alice")
        self.assertEqual(removed["id"], 1)
        self.assertEqual(self.read_data()["echoes"].keys(), {"2"})
        with self.assertRaises(EchoAdminError) as ctx:
            await self.api.delete_echo(1)
        self.assertEqual(ctx.exception.status_code, 404)

    # ------------------------------------------------------------------
    # 直接添加
    # ------------------------------------------------------------------
    async def test_create_direct_single(self):
        created = await self.api.create_direct_echo(
            content="面板直接添加的一条回声", creator="WebUI:alice"
        )
        self.assertEqual(len(created), 1)
        item = created[0]
        self.assertEqual(item["status"], STATUS_APPROVED)
        self.assertEqual(item["payment"]["mode"], "free")
        self.assertEqual(item["platform"], "webui")
        self.assertIn("WebUI:alice", item["reviewed_by"])
        self.assertIn("直接添加", item["reviewed_by"])
        data = self.read_data()
        self.assertEqual(data["echoes"]["1"]["status"], "approved")

    async def test_create_direct_validations(self):
        with self.assertRaises(EchoAdminError):
            await self.api.create_direct_echo(content="")
        with self.assertRaises(EchoAdminError):
            await self.api.create_direct_echo(content="短")
        with self.assertRaises(EchoAdminError):
            await self.api.create_direct_echo(content="长" * 31)
        with self.assertRaises(EchoAdminError):
            await self.api.create_direct_echo(content="合法内容", mode="secret")
        with self.assertRaises(EchoAdminError):
            await self.api.create_direct_echo(
                content="公开需要昵称", mode=MODE_PUBLIC
            )
        with self.assertRaises(EchoAdminError):
            await self.api.create_direct_echo(
                content="公开昵称太长", mode=MODE_PUBLIC, nickname="一个特别长的昵称"
            )
        self.assertEqual(self.read_data()["echoes"], {})

    async def test_create_direct_batch(self):
        created = await self.api.create_direct_echo(
            content="第一条批量\n\n第二条批量\n第三条批量",
            batch=True,
            creator="WebUI:alice",
        )
        self.assertEqual(len(created), 3)
        self.assertEqual([item["id"] for item in created], [1, 2, 3])
        self.assertTrue(
            all(item["status"] == STATUS_APPROVED for item in created)
        )

    async def test_create_direct_batch_atomic(self):
        await self.api.create_direct_echo(content="批次前已有的回声")
        with self.assertRaises(EchoAdminError) as ctx:
            await self.api.create_direct_echo(
                content="合法的一条\n短", batch=True
            )
        self.assertIn("第 2 行", str(ctx.exception))
        self.assertEqual(len(self.read_data()["echoes"]), 1)

    async def test_create_direct_batch_limit(self):
        content = "\n".join(f"批量第{i}条内容" for i in range(101))
        with self.assertRaises(EchoAdminError):
            await self.api.create_direct_echo(content=content, batch=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
