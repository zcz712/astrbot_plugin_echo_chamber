"""两个插件同时加载的集成测试（需要同级的 astrbot_plugin_points 目录）。

覆盖：签到 → 投稿（预留/结算）→ 审核 → 随机，以及旧数据同时迁移与归档。

运行方式：

    python tests/test_integration.py -v
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import logging
import shutil
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

import stub_astrbot  # noqa: E402

stub_astrbot.install()
logging.getLogger("astrbot-test").setLevel(logging.CRITICAL)

PLUGIN_DIR = Path(__file__).resolve().parents[1]
POINTS_DIR = PLUGIN_DIR.parent / "astrbot_plugin_points"
TMP_ROOT = Path(__file__).resolve().parent / ".tmp"
ADMIN_UMO = "aiocqhttp:FriendMessage:90000"
USER_UMO = "aiocqhttp:FriendMessage:10001"


class FakeResult:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeEvent:
    def __init__(self, message_str, sender_id="10001", admin=False, umo=USER_UMO):
        self.message_str = message_str
        self._sender_id = sender_id
        self._admin = admin
        self._umo = umo
        self.role = "admin" if admin else "member"

    def get_sender_id(self):
        return self._sender_id

    def get_sender_name(self):
        return "管理员" if self._admin else "小明"

    def get_platform_name(self):
        return "aiocqhttp"

    def get_platform_id(self):
        return "aiocqhttp"

    @property
    def unified_msg_origin(self):
        return self._umo

    def is_admin(self):
        return self._admin

    def plain_result(self, text):
        return FakeResult(text)

    def chain_result(self, chain):
        # 积分 v1.3.0 起签到成功回图片；本测试关注文字流程，见 points_config
        return FakeResult("", chain=list(chain))


class FakePlatformMeta:
    id = "aiocqhttp"
    name = "aiocqhttp"


class FakePlatform:
    def meta(self):
        return FakePlatformMeta()


class FakeContext:
    def __init__(self):
        self.config = {"wake_prefix": ["/"]}
        self.platform_manager = SimpleNamespace(get_insts=lambda: [FakePlatform()])
        self.registered = {}
        self.sent = []
        self.stars = []
        self.web_routes = []

    def get_config(self):
        return self.config

    def get_registered_star(self, name):
        return self.registered.get(name)

    def get_all_stars(self):
        return list(self.stars)

    def register_web_api(self, route, handler, methods, desc):
        self.web_routes.append((route, handler, methods, desc))

    async def send_message(self, umo, message_chain):
        text = "".join(part.get("text", "") for part in message_chain.chain)
        self.sent.append((umo, text))
        return True


class FakePanelRequest:
    """积分面板 Web API 用的假请求上下文。"""

    def __init__(self, username="admin", body=None, query=None):
        self.username = username
        self.body = body if body is not None else {}
        self.query = query if query is not None else {}

    async def json(self, default=None):
        return self.body if self.body is not None else default


async def collect(handler, event):
    return [item.text async for item in handler(event)]


def load_points_module():
    spec = importlib.util.spec_from_file_location(
        "points_main_integration", POINTS_DIR / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["points_main_integration"] = module
    spec.loader.exec_module(module)
    return module


def load_echo_module():
    spec = importlib.util.spec_from_file_location(
        "echo_cave_main_integration", PLUGIN_DIR / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["echo_cave_main_integration"] = module
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(
    (POINTS_DIR / "main.py").exists(), "需要同级的 astrbot_plugin_points 目录"
)
class TwoPluginIntegrationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmpdir = TMP_ROOT / f"integration-{id(self)}"
        shutil.rmtree(self._tmpdir, ignore_errors=True)
        self._tmpdir.mkdir(parents=True)
        self.data_root = self._tmpdir / "data" / "plugin_data"
        self.echo_dir = self.data_root / "astrbot_plugin_echo_chamber"
        self.old_echo_dir = self.data_root / "astrbot_plugin_echo_cave"
        self.points_dir = self.data_root / "astrbot_plugin_points"
        self.echo_dir.mkdir(parents=True)
        self.old_echo_dir.mkdir(parents=True)
        self.context = FakeContext()
        self.points_main = load_points_module()
        self.echo_main = load_echo_module()
        self._old_points_resolver = self.points_main._resolve_data_dir
        self._old_echo_resolver = self.echo_main._resolve_data_dir
        self.points_main._resolve_data_dir = lambda: self.points_dir
        self.echo_main._resolve_data_dir = lambda: self.echo_dir

    async def asyncTearDown(self):
        self.points_main._resolve_data_dir = self._old_points_resolver
        self.echo_main._resolve_data_dir = self._old_echo_resolver
        shutil.rmtree(self._tmpdir, ignore_errors=True)
        with contextlib.suppress(OSError):
            TMP_ROOT.rmdir()

    async def build_plugins(self, *, cost: int = 30):
        points_config = stub_astrbot.AstrBotConfig(
            {
                "checkin_points": 100,
                "timezone": "",
                "max_points": 1_000_000,
                "reservation_ttl_seconds": 600,
                "managed_authors": ["zcz712"],
                # 本测试断言签到的文字回复；图片卡片在积分插件自己的套件里覆盖
                "checkin_card": {"enabled": False},
            }
        )
        points = self.points_main.PointsPlugin(self.context, points_config)
        await points.initialize()
        async with points.store.links_transaction() as data:
            data.setdefault("links", {})[self.echo_main.PLUGIN_NAME] = True
        self.context.registered["astrbot_plugin_points"] = SimpleNamespace(
            activated=True, star_cls=points
        )

        echo_config = stub_astrbot.AstrBotConfig(
            {
                "admin_qq": "90000",
                "admin_group": "",
                "submit_cost": cost,
                "require_points": True,
                "min_length": 1,
                "max_length": 200,
                "max_nickname_length": 12,
                "page_size": 5,
                "notify_submitter": True,
                "timezone": "",
            }
        )
        echo = self.echo_main.EchoCavePlugin(self.context, echo_config)
        await echo.initialize()
        return points, echo

    # ------------------------------------------------------------------
    # 积分面板直接管理回声洞与用户积分
    # ------------------------------------------------------------------
    async def test_panel_manages_echo_and_points(self):
        points, echo = await self.build_plugins(cost=30)
        self.request = FakePanelRequest()
        panel = points.panel
        panel._request_getter = lambda: self.request
        try:
            # 让面板能发现回声洞插件（作者命中 managed_authors）
            self.context.stars = [
                SimpleNamespace(
                    name=self.echo_main.PLUGIN_NAME,
                    author="zcz712",
                    display_name="回声洞",
                    version="2.2.0",
                    activated=True,
                    star_cls=echo,
                )
            ]

            status = await panel.handle_echo_status()
            self.assertEqual(status.status_code, 200)
            self.assertTrue(status.data["available"])
            self.assertEqual(status.data["counts"]["pending"], 0)

            # 用户投稿（积分模式：签到给的积分不够，先给投稿人加积分）
            self.request.body = {"user_id": "10001", "action": "add", "amount": 50}
            adjusted = await panel.handle_user_adjust()
            self.assertEqual(adjusted.status_code, 200)
            self.assertEqual(adjusted.data["change"]["after"], 50)

            submit_texts = await collect(
                echo.cmd_submit, FakeEvent("回声投稿 面板联动的投稿")
            )
            self.assertIn("投稿成功", submit_texts[0])

            # 面板看到待审核并审核通过
            self.request.query = {"status": "pending"}
            listed = await panel.handle_echo_list()
            self.assertEqual(listed.status_code, 200)
            self.assertEqual(listed.data["total"], 1)
            echo_id = listed.data["items"][0]["id"]
            self.assertEqual(listed.data["items"][0]["payment"]["mode"], "points")

            self.request.body = {"approve": True}
            reviewed = await panel.handle_echo_review(str(echo_id))
            self.assertEqual(reviewed.status_code, 200)
            self.assertEqual(reviewed.data["echo"]["status"], "approved")

            # /回声 能抽到（且不展示编号）
            texts = await collect(echo.cmd_random, FakeEvent("回声"))
            self.assertIn("面板联动的投稿", texts[0])
            self.assertNotIn("#", texts[0])

            # 面板直接添加（无需审核，公开方式）
            self.request.body = {
                "content": "面板直接添加的回声",
                "mode": "public",
                "nickname": "夜莺",
            }
            created = await panel.handle_echo_create()
            self.assertEqual(created.status_code, 200)
            self.assertEqual(len(created.data["created"]), 1)
            direct = created.data["created"][0]
            self.assertEqual(direct["status"], "approved")
            self.assertEqual(direct["payment"]["mode"], "free")

            # 面板编辑正文
            self.request.body = {"content": "面板修改后的正文"}
            updated = await panel.handle_echo_update(str(echo_id))
            self.assertEqual(updated.status_code, 200)
            self.assertEqual(updated.data["echo"]["content"], "面板修改后的正文")

            # 面板下架（拒绝已通过记录）
            self.request.body = {
                "approve": False,
                "reason": "下架复查",
                "notify": False,
            }
            takedown = await panel.handle_echo_review(str(echo_id))
            self.assertEqual(takedown.status_code, 200)
            self.assertEqual(takedown.data["echo"]["status"], "rejected")
            self.assertEqual(takedown.data["echo"]["reject_reason"], "下架复查")

            # 面板移除
            removed = await panel.handle_echo_delete(str(echo_id))
            self.assertEqual(removed.status_code, 200)
            data = json.loads(
                (self.echo_dir / "echoes.json").read_text(encoding="utf-8")
            )
            self.assertNotIn(str(echo_id), data["echoes"])

            # 面板概览不再包含 total_points
            overview = await panel.handle_overview()
            self.assertNotIn("total_points", overview.data)
        finally:
            await points.terminate()

    # ------------------------------------------------------------------
    # 签到 -> 投稿 -> 审核 -> 随机
    # ------------------------------------------------------------------
    async def test_full_flow(self):
        points, echo = await self.build_plugins(cost=30)
        try:
            checkin_texts = await collect(
                points.cmd_checkin, FakeEvent("签到")
            )
            self.assertIn("签到成功", checkin_texts[0])
            self.assertIn("当前积分：100", checkin_texts[0])

            submit_texts = await collect(
                echo.cmd_submit, FakeEvent("回声投稿 集成测试的一条回声")
            )
            self.assertIn("已扣除 30 积分", submit_texts[0])
            self.assertIn("当前积分：70", submit_texts[0])

            points_data = json.loads(
                (self.points_dir / "points.json").read_text(encoding="utf-8")
            )
            self.assertEqual(
                points_data["users"]["aiocqhttp:10001"]["points"], 70
            )
            self.assertEqual(
                points_data["users"]["aiocqhttp:10001"]["reserved"], 0
            )

            echoes_data = json.loads(
                (self.echo_dir / "echoes.json").read_text(encoding="utf-8")
            )
            payment = echoes_data["echoes"]["1"]["payment"]
            self.assertEqual(payment["mode"], "points")
            self.assertEqual(payment["status"], "settled")
            self.assertEqual(payment["amount"], 30)

            review_texts = await collect(
                echo.cmd_review,
                FakeEvent(
                    "回声审核 通过 1",
                    sender_id="90000",
                    admin=True,
                    umo=ADMIN_UMO,
                ),
            )
            self.assertIn("已通过 #1", review_texts[0])
            random_texts = await collect(echo.cmd_random, FakeEvent("回声"))
            self.assertIn("集成测试的一条回声", random_texts[0])
        finally:
            await points.terminate()

    async def test_free_mode_when_unlinked(self):
        points, echo = await self.build_plugins(cost=30)
        try:
            async with points.store.links_transaction() as data:
                data["links"].pop(self.echo_main.PLUGIN_NAME, None)
            texts = await collect(
                echo.cmd_submit, FakeEvent("回声投稿 取消链接后免费")
            )
            self.assertIn("本次投稿免费", texts[0])
            points_file = self.points_dir / "points.json"
            points_data = (
                json.loads(points_file.read_text(encoding="utf-8"))
                if points_file.exists()
                else {"users": {}}
            )
            self.assertNotIn("aiocqhttp:10001", points_data["users"])
        finally:
            await points.terminate()

    # ------------------------------------------------------------------
    # 旧数据迁移 + 归档
    # ------------------------------------------------------------------
    async def test_legacy_data_migration_and_archive(self):
        legacy = {
            "schema_version": 2,
            "next_id": 2,
            "users": {
                "aiocqhttp:10001": {
                    "points": 88,
                    "last_checkin": "2026-12-06",
                    "streak": 2,
                    "total_checkin": 7,
                }
            },
            "echoes": {
                "1": {
                    "id": 1,
                    "content": "旧版本的回声",
                    "mode": "anonymous",
                    "status": "approved",
                }
            },
        }
        old_path = self.old_echo_dir / "echo_cave.json"
        old_path.write_text(
            json.dumps(legacy, ensure_ascii=False), encoding="utf-8"
        )

        points = self.points_main.PointsPlugin(
            self.context,
            stub_astrbot.AstrBotConfig({"checkin_points": 10}),
        )
        await points.initialize()
        self.assertTrue((self.points_dir / "points.json").exists())
        self.assertTrue(old_path.exists(), "只有 points.json 时不应归档旧文件")

        echo = self.echo_main.EchoCavePlugin(
            self.context,
            stub_astrbot.AstrBotConfig(
                {"admin_qq": "90000", "require_points": True}
            ),
        )
        await echo.initialize()
        try:
            points_data = json.loads(
                (self.points_dir / "points.json").read_text(encoding="utf-8")
            )
            self.assertEqual(
                points_data["users"]["aiocqhttp:10001"]["points"], 88
            )
            echoes_data = json.loads(
                (self.echo_dir / "echoes.json").read_text(encoding="utf-8")
            )
            self.assertEqual(echoes_data["echoes"]["1"]["content"], "旧版本的回声")
            self.assertEqual(
                echoes_data["echoes"]["1"]["payment"],
                {"mode": "free", "status": "none"},
            )
            self.assertFalse(old_path.exists(), "两边就绪后应归档旧文件")
            archived = list(self.old_echo_dir.glob("echo_cave.json.migrated-*"))
            self.assertEqual(len(archived), 1)
        finally:
            await points.terminate()


if __name__ == "__main__":
    unittest.main(verbosity=2)
