"""回声洞插件 v2 单元测试（不依赖 AstrBot 本体）。

覆盖：免费投稿、积分模式（预留/结算）、失败回滚、启动对账、审核、查询、删除、
配置开关与帮助文案。

运行方式：

    python tests/test_echo.py -v
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import logging
import shutil
import sys
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import stub_astrbot  # noqa: E402

stub_astrbot.install()
logging.getLogger("astrbot-test").setLevel(logging.CRITICAL)

from fake_points import FakePointsAPI  # noqa: E402

PLUGIN_DIR = Path(__file__).resolve().parents[1]
ADMIN_UMO = "aiocqhttp:FriendMessage:90000"
PRIVATE_UMO = "aiocqhttp:FriendMessage:10001"
GROUP_UMO = "aiocqhttp:GroupMessage:55555"

DEFAULT_CONFIG = {
    "admin_qq": "90000",
    "admin_group": "",
    "submit_cost": 10,
    "require_points": False,
    "min_length": 3,
    "max_length": 30,
    "max_nickname_length": 12,
    "page_size": 5,
    "notify_submitter": True,
    "timezone": "Asia/Shanghai",
}


def load_plugin_module():
    spec = importlib.util.spec_from_file_location(
        "echo_cave_main", PLUGIN_DIR / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["echo_cave_main"] = module
    spec.loader.exec_module(module)
    return module


main = load_plugin_module()


class FakeResult:
    def __init__(self, text: str) -> None:
        self.text = text


class Plain:
    """AstrBot Plain 组件的最小替身（类名与真实组件一致）。"""

    def __init__(self, text: str) -> None:
        self.type = "plain"
        self.text = text


class At:
    """AstrBot At 组件的最小替身（类名与真实组件一致）。"""

    def __init__(self, qq: str, name: str = "") -> None:
        self.type = "at"
        self.qq = qq
        self.name = name


class Reply:
    """AstrBot Reply（引用）组件的最小替身（类名与真实组件一致）。

    按需携带 ``message_str`` / ``text`` / ``chain`` / ``sender_id``，
    模拟不同平台适配器对引用消息的字段差异。
    """

    def __init__(
        self,
        message_str: str | None = None,
        chain: list | None = None,
        sender_id: str | None = None,
        text: str | None = None,
    ) -> None:
        self.type = "reply"
        if message_str is not None:
            self.message_str = message_str
        if text is not None:
            self.text = text
        self.chain = list(chain or [])
        if sender_id is not None:
            self.sender_id = sender_id


class FakeEvent:
    def __init__(
        self,
        message_str: str,
        sender_id: str = "10001",
        sender_name: str = "小明",
        umo: str = PRIVATE_UMO,
        admin: bool = False,
        messages: list | None = None,
        self_id: str = "88888",
    ) -> None:
        self.message_str = message_str
        self._sender_id = sender_id
        self._sender_name = sender_name
        self._umo = umo
        self._admin = admin
        self._messages = list(messages or [])
        self._self_id = self_id
        self.role = "admin" if admin else "member"
        self.stopped = False

    def get_sender_id(self) -> str:
        return self._sender_id

    def get_sender_name(self) -> str:
        return self._sender_name

    def get_platform_name(self) -> str:
        return "aiocqhttp"

    def get_platform_id(self) -> str:
        return "aiocqhttp"

    def get_group_id(self) -> str:
        return self._umo.split(":", 2)[2] if "GroupMessage" in self._umo else ""

    def get_messages(self) -> list:
        return list(self._messages)

    def get_self_id(self) -> str:
        return self._self_id

    def stop_event(self) -> None:
        self.stopped = True

    @property
    def unified_msg_origin(self) -> str:
        return self._umo

    def is_admin(self) -> bool:
        return self._admin

    def plain_result(self, text: str) -> FakeResult:
        return FakeResult(text)


class FakeMeta:
    def __init__(self, platform_id: str = "aiocqhttp", name: str = "aiocqhttp"):
        self.id = platform_id
        self.name = name


class FakePlatform:
    def __init__(self, platform_id: str = "aiocqhttp", name: str = "aiocqhttp"):
        self._meta = FakeMeta(platform_id, name)

    def meta(self) -> FakeMeta:
        return self._meta


class FakePlatformManager:
    def __init__(self, instances=None):
        self._instances = instances if instances is not None else [FakePlatform()]

    def get_insts(self):
        return list(self._instances)


class FakeContext:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.config = {"wake_prefix": ["/"]}
        self.platform_manager = FakePlatformManager()
        self.registered: dict[str, object] = {}

    async def send_message(self, umo, message_chain) -> bool:
        text = "".join(part.get("text", "") for part in message_chain.chain)
        self.sent.append((umo, text))
        return True

    def get_config(self) -> dict:
        return self.config

    def get_registered_star(self, name: str):
        return self.registered.get(name)


class SavingConfig(dict):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.saved = None

    async def save_config_async(self):
        self.saved = dict(self)


class EchoCaveTestCase(unittest.IsolatedAsyncioTestCase):
    TMP_ROOT = Path(__file__).resolve().parent / ".tmp"

    def setUp(self) -> None:
        self.TMP_ROOT.mkdir(parents=True, exist_ok=True)
        self._tmpdir = self.TMP_ROOT / f"case-{uuid.uuid4().hex[:8]}"
        self._tmpdir.mkdir()
        self._data_dir = (
            self._tmpdir / "data" / "plugin_data" / "astrbot_plugin_echo_chamber"
        )
        self._old_data_dir = (
            self._tmpdir / "data" / "plugin_data" / "astrbot_plugin_echo_cave"
        )
        self._old_resolver = main._resolve_data_dir
        main._resolve_data_dir = lambda: self._data_dir
        self.context = FakeContext()
        self._plugins: list = []
        self.plugin = self.new_plugin()

    async def asyncTearDown(self) -> None:
        # 统一终止本用例创建的插件实例，取消可能存在的后台对账任务
        for plugin in self._plugins:
            await plugin.terminate()
        main._resolve_data_dir = self._old_resolver
        shutil.rmtree(self._tmpdir, ignore_errors=True)
        with contextlib.suppress(OSError):
            self.TMP_ROOT.rmdir()

    # ------------------------------------------------------------------
    # 测试辅助
    # ------------------------------------------------------------------
    def new_plugin(self, **overrides):
        config = dict(DEFAULT_CONFIG)
        config.update(overrides)
        plugin = main.EchoCavePlugin(self.context, config)
        self._plugins.append(plugin)
        return plugin

    def register_points(self, *, linked: bool = True, points: int = 100):
        fake = FakePointsAPI()
        if linked:
            fake.link(main.PLUGIN_NAME)
        fake.set_points("aiocqhttp:10001", points)
        self.context.registered["astrbot_plugin_points"] = SimpleNamespace(
            activated=True, star_cls=SimpleNamespace(points_api=fake)
        )
        return fake

    @property
    def data_file(self) -> Path:
        return self._data_dir / "echoes.json"

    def read_data(self) -> dict:
        return json.loads(self.data_file.read_text(encoding="utf-8"))

    async def run_command(self, handler, event) -> list[str]:
        results = []
        async for item in handler(event):
            results.append(item.text)
        return results

    def event(self, text: str, **kwargs) -> FakeEvent:
        kwargs.setdefault("message_str", text)
        return FakeEvent(**kwargs)

    def admin_event(self, text: str) -> FakeEvent:
        return self.event(
            text, sender_id="90000", sender_name="管理员", umo=ADMIN_UMO, admin=True
        )

    async def submit(self, content: str, event=None):
        return await self.run_command(
            self.plugin.cmd_submit, event or self.event(f"回声投稿 {content}")
        )

    async def submit_public(self, payload: str, event=None):
        return await self.run_command(
            self.plugin.cmd_submit_public,
            event or self.event(f"公开投稿 {payload}"),
        )

    # ------------------------------------------------------------------
    # 免费投稿
    # ------------------------------------------------------------------
    async def test_submit_sends_review_message(self):
        texts = await self.submit("今天也要开心呀")
        self.assertIn("投稿成功", texts[0])
        self.assertIn("#1", texts[0])
        self.assertIn("本次投稿免费", texts[0])

        self.assertEqual(len(self.context.sent), 1)
        umo, text = self.context.sent[0]
        self.assertEqual(umo, ADMIN_UMO)
        self.assertIn("今天也要开心呀", text)
        self.assertIn("回声审核 通过 1", text)
        self.assertIn("回声审核 拒绝 1", text)
        self.assertIn("字数：7/30", text)
        self.assertIn("计费：免费", text)

        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["status"], "pending")
        self.assertEqual(echo["author_key"], "aiocqhttp:10001")
        self.assertEqual(echo["payment"], {"mode": "free", "status": "none"})

    async def test_free_submit_works_without_points_plugin(self):
        texts = await self.submit("没有积分插件也能投稿")
        self.assertIn("本次投稿免费", texts[0])
        self.assertIsNone(self.plugin.points_api)

    async def test_submit_rejects_too_short_content(self):
        texts = await self.submit("短")
        self.assertIn("内容太短啦", texts[0])
        self.assertEqual(self.context.sent, [])
        self.assertFalse(self.data_file.exists())

    async def test_submit_rejects_too_long_content(self):
        texts = await self.submit("长" * 31)
        self.assertIn("内容太长啦", texts[0])
        self.assertIn("1 字", texts[0])
        self.assertEqual(self.context.sent, [])

    async def test_submit_without_admin_targets(self):
        plugin = self.new_plugin(admin_qq="", admin_group="")
        texts = await self.run_command(
            plugin.cmd_submit, self.event("回声投稿 没有审核目标的投稿")
        )
        self.assertIn("还没有配置「审核 QQ」或「审核群」", texts[0])
        self.assertFalse(self.data_file.exists())

    async def test_submit_with_invalid_admin_target(self):
        plugin = self.new_plugin(admin_qq="不是数字", admin_group="")
        texts = await self.run_command(
            plugin.cmd_submit, self.event("回声投稿 审核配置有误的投稿")
        )
        self.assertIn("配置有误", texts[0])
        self.assertFalse(self.data_file.exists())

    async def test_submit_without_content_shows_usage(self):
        texts = await self.submit("")
        self.assertIn("用法", texts[0])

    async def test_zero_width_and_control_chars_removed(self):
        await self.submit("\u200b你好\u200b，回声洞\x07")
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["content"], "你好，回声洞")

    async def test_multiline_content_preserved(self):
        await self.submit("第一行\n第二行")
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["content"], "第一行\n第二行")

    async def test_admin_targets_qq_and_group(self):
        plugin = self.new_plugin(admin_qq="90000", admin_group="77777")
        texts = await self.run_command(
            plugin.cmd_submit, self.event("回声投稿 同时配置时只发群")
        )
        self.assertIn("投稿成功", texts[0])
        targets = [item[0] for item in self.context.sent]
        self.assertEqual(targets, ["aiocqhttp:GroupMessage:77777"])

    async def test_admin_targets_only_qq(self):
        plugin = self.new_plugin(admin_qq="90000", admin_group="")
        texts = await self.run_command(
            plugin.cmd_submit, self.event("回声投稿 只配置私聊")
        )
        self.assertIn("投稿成功", texts[0])
        targets = [item[0] for item in self.context.sent]
        self.assertEqual(targets, ["aiocqhttp:FriendMessage:90000"])

    async def test_admin_group_invalid_falls_back_to_qq(self):
        plugin = self.new_plugin(admin_qq="90000", admin_group="不是数字")
        texts = await self.run_command(
            plugin.cmd_submit, self.event("回声投稿 群号非法时回退私聊")
        )
        self.assertIn("投稿成功", texts[0])
        targets = [item[0] for item in self.context.sent]
        self.assertEqual(targets, ["aiocqhttp:FriendMessage:90000"])

    async def test_echo_saved_when_review_message_fails(self):
        class FailingContext(FakeContext):
            async def send_message(self, umo, message_chain) -> bool:
                raise RuntimeError("平台不可用")

        failing = FailingContext()
        plugin = main.EchoCavePlugin(failing, dict(DEFAULT_CONFIG))
        texts = await self.run_command(
            plugin.cmd_submit, self.event("回声投稿 通道异常时也要保存")
        )
        self.assertIn("投稿成功", texts[0])
        self.assertIn("暂时未能通知到审核目标", texts[0])
        self.assertEqual(self.read_data()["echoes"]["1"]["status"], "pending")

    # ------------------------------------------------------------------
    # 积分模式
    # ------------------------------------------------------------------
    async def test_paid_submit_reserves_and_commits(self):
        fake = self.register_points(points=100)
        plugin = self.new_plugin(require_points=True, submit_cost=10)
        texts = await self.run_command(
            plugin.cmd_submit, self.event("回声投稿 付费的一条投稿")
        )
        self.assertIn("已扣除 10 积分", texts[0])
        self.assertIn("当前积分：90", texts[0])
        self.assertEqual(fake.reserve_calls, 1)
        self.assertEqual(fake.commit_calls, 1)
        self.assertEqual(fake.release_calls, 0)
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["payment"]["mode"], "points")
        self.assertEqual(echo["payment"]["status"], "settled")
        self.assertTrue(echo["payment"]["reservation_id"].startswith("echo-"))

    async def test_paid_submit_insufficient_leaves_no_echo(self):
        fake = self.register_points(points=5)
        plugin = self.new_plugin(require_points=True, submit_cost=10)
        texts = await self.run_command(
            plugin.cmd_submit, self.event("回声投稿 积分不够的投稿")
        )
        self.assertIn("积分不足", texts[0])
        self.assertIn("当前可用 5 积分", texts[0])
        self.assertFalse(self.data_file.exists())
        self.assertEqual(fake.commit_calls, 0)
        self.assertEqual(await fake.get_available_points("aiocqhttp:10001"), 5)

    async def test_free_when_points_plugin_not_linked(self):
        fake = self.register_points(linked=False, points=100)
        plugin = self.new_plugin(require_points=True, submit_cost=10)
        texts = await self.run_command(
            plugin.cmd_submit, self.event("回声投稿 未链接时免费")
        )
        self.assertIn("本次投稿免费", texts[0])
        self.assertEqual(fake.reserve_calls, 0)
        self.assertEqual(await fake.get_points("aiocqhttp:10001"), 100)
        self.assertEqual(self.read_data()["echoes"]["1"]["payment"]["mode"], "free")

    async def test_free_when_switch_off(self):
        fake = self.register_points(points=100)
        plugin = self.new_plugin(require_points=False, submit_cost=10)
        texts = await self.run_command(
            plugin.cmd_submit, self.event("回声投稿 开关关闭时免费")
        )
        self.assertIn("本次投稿免费", texts[0])
        self.assertEqual(fake.reserve_calls, 0)

    async def test_write_failure_releases_reservation(self):
        fake = self.register_points(points=100)
        plugin = self.new_plugin(require_points=True, submit_cost=10)
        with mock.patch.object(
            plugin._store, "create_echo", side_effect=RuntimeError("disk full")
        ):
            texts = await self.run_command(
                plugin.cmd_submit, self.event("回声投稿 写盘失败的投稿")
            )
        self.assertIn("投稿保存失败", texts[0])
        self.assertIn("积分已退回", texts[0])
        self.assertEqual(fake.release_calls, 1)
        self.assertEqual(fake.commit_calls, 0)
        self.assertEqual(await fake.get_available_points("aiocqhttp:10001"), 100)

    async def test_commit_failure_marks_commit_failed(self):
        fake = self.register_points(points=100)
        fake.fail_commit = True
        plugin = self.new_plugin(require_points=True, submit_cost=10)
        texts = await self.run_command(
            plugin.cmd_submit, self.event("回声投稿 结算失败的投稿")
        )
        self.assertIn("投稿成功", texts[0])
        self.assertIn("积分结算暂未完成", texts[0])
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["payment"]["status"], "commit_failed")
        reservation_id = echo["payment"]["reservation_id"]
        self.assertEqual(fake.reservations[reservation_id]["status"], "held")

    async def test_reserve_service_error_is_reported(self):
        fake = self.register_points(points=100)
        fake.fail_reserve = RuntimeError("service down")
        plugin = self.new_plugin(require_points=True, submit_cost=10)
        texts = await self.run_command(
            plugin.cmd_submit, self.event("回声投稿 服务异常的投稿")
        )
        self.assertIn("积分服务暂时不可用", texts[0])
        self.assertFalse(self.data_file.exists())

    # ------------------------------------------------------------------
    # 读失败保护
    # ------------------------------------------------------------------
    async def test_read_failure_does_not_overwrite_data(self):
        """读取失败不能当成空数据写回，覆盖真实文件。"""
        await self.submit("读失败保护用的投稿")
        original = self.data_file.read_text(encoding="utf-8")

        real_read_text = Path.read_text

        def locked_read_text(path, *args, **kwargs):
            if path == self.data_file:
                raise PermissionError(13, "模拟文件被占用")
            return real_read_text(path, *args, **kwargs)

        with (
            mock.patch.object(Path, "read_text", locked_read_text),
            self.assertRaises(OSError),
        ):
            async with self.plugin.store.transaction():
                pass
        self.assertEqual(self.data_file.read_text(encoding="utf-8"), original)

    async def test_random_reports_read_failure(self):
        """数据文件被占用时抽取给出友好提示。"""
        await self.submit("读失败提示用的投稿")
        real_read_text = Path.read_text

        def locked_read_text(path, *args, **kwargs):
            if path == self.data_file:
                raise PermissionError(13, "模拟文件被占用")
            return real_read_text(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", locked_read_text):
            texts = await self.run_command(self.plugin.cmd_random, self.event("回声"))
        self.assertIn("暂时无法读取", texts[0])

    # ------------------------------------------------------------------
    # 启动对账
    # ------------------------------------------------------------------
    async def _seed_paid_echo(self, fake, rid: str, status: str):
        fake.held_reservation(rid, "aiocqhttp:10001", 10)
        fake.reservations[rid]["status"] = status
        plugin = self.new_plugin(require_points=True, submit_cost=10)
        await plugin._store.create_echo(
            {
                "content": "对账用的回声",
                "author_key": "aiocqhttp:10001",
                "author_id": "10001",
                "author_name": "小明",
                "source_umo": PRIVATE_UMO,
                "created_at": "2026-12-07T10:00:00+08:00",
            },
            payment={
                "mode": "points",
                "status": "held",
                "reservation_id": rid,
                "amount": 10,
            },
        )
        return plugin

    async def test_reconcile_held_reservation_settles(self):
        fake = self.register_points(points=100)
        plugin = await self._seed_paid_echo(fake, "echo-abc", "held")
        await plugin.initialize()
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["payment"]["status"], "settled")
        self.assertEqual(await fake.get_points("aiocqhttp:10001"), 90)

    async def test_reconcile_committed_reservation_marks_settled(self):
        fake = self.register_points(points=90)
        plugin = await self._seed_paid_echo(fake, "echo-abc", "committed")
        await plugin.initialize()
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["payment"]["status"], "settled")

    async def test_reconcile_expired_reservation_rejects_echo(self):
        fake = self.register_points(points=100)
        plugin = await self._seed_paid_echo(fake, "echo-abc", "expired")
        await plugin.initialize()
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["payment"]["status"], "failed")
        self.assertEqual(echo["status"], "rejected")
        self.assertIn("积分结算失败", echo["reject_reason"])
        self.assertEqual(fake.commit_calls, 0)

    async def test_reconcile_without_points_plugin_keeps_data(self):
        plugin = await self._seed_paid_echo(FakePointsAPI(), "echo-abc", "held")
        await plugin.initialize()
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["payment"]["status"], "held")

    # ------------------------------------------------------------------
    # 后台对账循环
    # ------------------------------------------------------------------
    async def test_commit_failure_starts_background_retry(self):
        fake = self.register_points(points=100)
        fake.fail_commit = True
        plugin = self.new_plugin(require_points=True, submit_cost=10)
        plugin._reconcile_delays = (0.01,)
        plugin._reconcile_max_rounds = 100
        texts = await self.run_command(
            plugin.cmd_submit, self.event("回声投稿 后台重试的投稿")
        )
        self.assertIn("积分结算暂未完成", texts[0])
        self.assertIsNotNone(plugin._reconcile_task)
        # 积分服务恢复后，后台循环把预留补结算
        fake.fail_commit = False
        await plugin._reconcile_task
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["payment"]["status"], "settled")

    async def test_reconcile_loop_retries_until_resolved(self):
        fake = self.register_points(points=100)
        fake.fail_commit = True
        plugin = await self._seed_paid_echo(fake, "echo-abc", "held")
        plugin._reconcile_delays = (0.01,)
        plugin._reconcile_max_rounds = 100
        await plugin.initialize()
        # 启动对账没能结算（commit 失败），后台循环被拉起
        self.assertIsNotNone(plugin._reconcile_task)
        fake.fail_commit = False
        await plugin._reconcile_task
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["payment"]["status"], "settled")
        self.assertEqual(await fake.get_points("aiocqhttp:10001"), 90)

    async def test_reconcile_loop_gives_up_after_max_rounds(self):
        fake = self.register_points(points=100)
        fake.fail_commit = True
        plugin = await self._seed_paid_echo(fake, "echo-abc", "held")
        plugin._reconcile_delays = (0.01,)
        plugin._reconcile_max_rounds = 2
        await plugin.initialize()
        await plugin._reconcile_task
        # 轮次用尽后循环退出，未解决的回款保持原状（seed 的记录是 held）
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["payment"]["status"], "held")
        self.assertIsNone(plugin._reconcile_task)

    async def test_terminate_cancels_reconcile_loop(self):
        fake = self.register_points(points=100)
        fake.fail_commit = True
        plugin = await self._seed_paid_echo(fake, "echo-abc", "held")
        plugin._reconcile_delays = (60,)
        await plugin.initialize()
        task = plugin._reconcile_task
        self.assertIsNotNone(task)
        await plugin.terminate()
        self.assertTrue(task.cancelled())
        self.assertIsNone(plugin._reconcile_task)

    # ------------------------------------------------------------------
    # 收费开关
    # ------------------------------------------------------------------
    async def test_toggle_command_turns_billing_off(self):
        self.register_points(points=100)
        config = SavingConfig(DEFAULT_CONFIG)
        plugin = main.EchoCavePlugin(self.context, config)
        texts = await self.run_command(
            plugin.cmd_points_toggle, self.admin_event("回声积分开关 关")
        )
        self.assertIn("已关闭", texts[0])
        self.assertFalse(config["require_points"])
        self.assertFalse(config.saved["require_points"])

        texts = await self.run_command(
            plugin.cmd_submit, self.event("回声投稿 关闭收费后免费")
        )
        self.assertIn("本次投稿免费", texts[0])

    async def test_toggle_status_without_argument(self):
        self.register_points(linked=True, points=100)
        plugin = self.new_plugin(require_points=True, submit_cost=10)
        texts = await self.run_command(
            plugin.cmd_points_toggle, self.admin_event("回声积分开关")
        )
        self.assertIn("当前模式：收费（10 积分/条）", texts[0])

    async def test_toggle_status_when_not_linked(self):
        self.register_points(linked=False, points=100)
        plugin = self.new_plugin(require_points=True)
        texts = await self.run_command(
            plugin.cmd_points_toggle, self.admin_event("回声积分开关")
        )
        self.assertIn("积分插件未链接", texts[0])

    async def test_toggle_invalid_argument(self):
        texts = await self.run_command(
            self.plugin.cmd_points_toggle, self.admin_event("回声积分开关 随便")
        )
        self.assertIn("用法", texts[0])

    # ------------------------------------------------------------------
    # 公开投稿
    # ------------------------------------------------------------------
    async def test_public_submit_uses_sender_nickname(self):
        texts = await self.submit_public("公开投稿默认昵称")
        self.assertIn("投稿成功", texts[0])
        self.assertIn("公开（小明）", texts[0])

        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["mode"], "public")
        self.assertEqual(echo["nickname"], "小明")

        card = self.context.sent[0][1]
        self.assertIn("方式：公开（昵称：小明）", card)

    async def test_public_submit_custom_nickname_with_bar(self):
        await self.submit_public("今天天气真好 | 小可爱")
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["content"], "今天天气真好")
        self.assertEqual(echo["nickname"], "小可爱")

    async def test_public_submit_custom_nickname_with_nickname_line(self):
        await self.submit_public("第一行内容\n第二行内容\n昵称：夜莺")
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["content"], "第一行内容\n第二行内容")
        self.assertEqual(echo["nickname"], "夜莺")

    async def test_public_nickname_sanitized(self):
        await self.submit_public("内容够长了吧 |  小\u200b可爱  ")
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["nickname"], "小可爱")

    async def test_public_nickname_too_long_rejected(self):
        texts = await self.submit_public("够长的内容 | " + "昵" * 13)
        self.assertIn("昵称太长啦", texts[0])
        self.assertEqual(self.context.sent, [])

    async def test_public_submit_truncates_long_sender_nickname(self):
        """回退到超长群名片时截断到上限，而不是直接入库。"""
        texts = await self.run_command(
            self.plugin.cmd_submit_public,
            self.event("公开投稿 群名片超长的投稿", sender_name="超" * 20),
        )
        self.assertIn("投稿成功", texts[0])
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["nickname"], "超" * 12)

    async def test_public_echo_drawn_with_nickname(self):
        await self.submit_public("公开的回声内容 | 小可爱")
        await self.run_command(
            self.plugin.cmd_review, self.admin_event("回声审核 通过 1")
        )
        texts = await self.run_command(self.plugin.cmd_random, self.event("回声"))
        self.assertIn("公开的回声内容", texts[0])
        self.assertIn("—— 小可爱", texts[0])
        self.assertNotIn("匿名", texts[0])

    async def test_anonymous_echo_drawn_without_nickname(self):
        await self.submit("匿名的回声内容")
        await self.run_command(
            self.plugin.cmd_review, self.admin_event("回声审核 通过 1")
        )
        texts = await self.run_command(self.plugin.cmd_random, self.event("回声"))
        self.assertIn("—— 匿名", texts[0])
        self.assertNotIn("小明", texts[0])

    async def test_my_list_shows_mode_labels(self):
        await self.submit("匿名的一条投稿")
        await self.submit_public("公开的一条投稿 | 小可爱")
        texts = await self.run_command(self.plugin.cmd_mine, self.event("我的回声"))
        self.assertIn("[匿名]", texts[0])
        self.assertIn("[公开·小可爱]", texts[0])

    # ------------------------------------------------------------------
    # 投稿 -> 审核 -> 回声洞
    # ------------------------------------------------------------------
    async def test_random_is_empty_before_approval(self):
        await self.submit("等待审核的回声")
        texts = await self.run_command(self.plugin.cmd_random, self.event("回声"))
        self.assertIn("还空空的", texts[0])

    async def test_admin_approve_then_random_returns_echo(self):
        await self.submit("今天也要开心呀")
        texts = await self.run_command(
            self.plugin.cmd_review, self.admin_event("回声审核 通过 1")
        )
        self.assertIn("已通过 #1", texts[0])

        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["status"], "approved")
        self.assertTrue(echo["reviewed_at"])
        self.assertIn("90000", echo["reviewed_by"])

        notify = [item for item in self.context.sent if item[0] == PRIVATE_UMO]
        self.assertEqual(len(notify), 1)
        self.assertIn("已通过审核", notify[0][1])

        texts = await self.run_command(self.plugin.cmd_random, self.event("回声"))
        self.assertIn("今天也要开心呀", texts[0])
        self.assertNotIn("#", texts[0])

    async def test_admin_reject_excludes_echo_and_notifies_reason(self):
        await self.submit("不太合适的投稿")
        texts = await self.run_command(
            self.plugin.cmd_review,
            self.admin_event("回声审核 拒绝 1 内容不符合要求"),
        )
        self.assertIn("已拒绝 #1", texts[0])
        self.assertIn("内容不符合要求", texts[0])

        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["status"], "rejected")
        self.assertEqual(echo["reject_reason"], "内容不符合要求")

        texts = await self.run_command(self.plugin.cmd_random, self.event("回声"))
        self.assertIn("还空空的", texts[0])

        notify = [item for item in self.context.sent if item[0] == PRIVATE_UMO]
        self.assertIn("未通过审核", notify[-1][1])
        self.assertIn("内容不符合要求", notify[-1][1])

    async def test_review_supports_id_first_order(self):
        await self.submit("换个顺序审核")
        texts = await self.run_command(
            self.plugin.cmd_review, self.admin_event("回声审核 1 通过")
        )
        self.assertIn("已通过 #1", texts[0])

    async def test_review_unknown_id(self):
        texts = await self.run_command(
            self.plugin.cmd_review, self.admin_event("回声审核 通过 99")
        )
        self.assertIn("没有找到编号为 #99", texts[0])

    async def test_review_invalid_usage(self):
        texts = await self.run_command(
            self.plugin.cmd_review, self.admin_event("回声审核")
        )
        self.assertIn("用法", texts[0])

    async def test_review_approve_twice_is_rejected(self):
        await self.submit("重复审核测试")
        await self.run_command(
            self.plugin.cmd_review, self.admin_event("回声审核 通过 1")
        )
        texts = await self.run_command(
            self.plugin.cmd_review, self.admin_event("回声审核 通过 1")
        )
        self.assertIn("已经是「已通过」状态", texts[0])

    # ------------------------------------------------------------------
    # 引用审批卡片快捷审核
    # ------------------------------------------------------------------
    async def submit_and_get_card(self, content: str = "待引用审核的回声内容") -> str:
        await self.submit(content)
        self.assertEqual(len(self.context.sent), 1)
        return self.context.sent[0][1]

    def quote_event(self, text: str, reply, **kwargs) -> FakeEvent:
        kwargs.setdefault("message_str", text)
        kwargs.setdefault("messages", [reply, Plain(text)])
        return FakeEvent(**kwargs)

    async def run_quote(self, event: FakeEvent) -> list[str]:
        return await self.run_command(self.plugin.on_quote_review, event)

    async def test_quote_review_approve_by_admin(self):
        card = await self.submit_and_get_card()
        event = self.quote_event(
            "通过",
            Reply(message_str=card),
            sender_id="90000",
            sender_name="管理员",
            admin=True,
            umo=ADMIN_UMO,
        )
        texts = await self.run_quote(event)
        self.assertIn("已通过 #1", texts[0])
        self.assertTrue(event.stopped, "快捷审核后应停止事件传播")
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["status"], "approved")
        self.assertIn("90000", echo["reviewed_by"])
        notify = [item for item in self.context.sent if item[0] == PRIVATE_UMO]
        self.assertTrue(notify, "应通知投稿人")
        self.assertIn("已通过审核", notify[-1][1])

    async def test_quote_review_reject_with_reason_by_group_member(self):
        plugin = self.new_plugin(admin_qq="", admin_group="55555")
        main_plugin = plugin
        await self.run_command(
            main_plugin.cmd_submit,
            self.event("回声投稿 群成员引用审核的内容", umo=GROUP_UMO),
        )
        self.assertEqual(
            [item[0] for item in self.context.sent], [GROUP_UMO]
        )
        card = self.context.sent[0][1]
        member = FakeEvent(
            "拒绝：内容不太合适",
            sender_id="10002",
            sender_name="群友",
            umo=GROUP_UMO,
            messages=[Reply(message_str=card), Plain("拒绝：内容不太合适")],
        )
        texts = await self.run_command(main_plugin.on_quote_review, member)
        self.assertIn("已拒绝 #1", texts[0])
        self.assertIn("内容不太合适", texts[0])
        self.assertTrue(member.stopped)
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["status"], "rejected")
        self.assertEqual(echo["reject_reason"], "内容不太合适")
        self.assertIn("10002", echo["reviewed_by"])

    async def test_quote_review_admin_qq_sender_allowed(self):
        card = await self.submit_and_get_card()
        event = self.quote_event(
            "通过",
            Reply(message_str=card),
            sender_id="90000",
            sender_name="审核员",
            umo=ADMIN_UMO,
        )
        texts = await self.run_quote(event)
        self.assertIn("已通过 #1", texts[0])

    async def test_quote_review_unauthorized_rejected(self):
        card = await self.submit_and_get_card()
        event = self.quote_event(
            "通过",
            Reply(message_str=card),
            sender_id="10002",
            umo="aiocqhttp:FriendMessage:10002",
        )
        texts = await self.run_quote(event)
        self.assertIn("没有审核权限", texts[0])
        self.assertTrue(event.stopped)
        self.assertEqual(self.read_data()["echoes"]["1"]["status"], "pending")

    async def test_quote_review_ignores_non_card_reply(self):
        await self.submit("普通引用不触发审核的内容")
        event = self.quote_event(
            "通过", Reply(message_str="随便一条普通消息")
        )
        texts = await self.run_quote(event)
        self.assertEqual(texts, [])
        self.assertFalse(event.stopped)
        self.assertEqual(self.read_data()["echoes"]["1"]["status"], "pending")

    async def test_quote_review_ignores_card_without_directive(self):
        card = await self.submit_and_get_card()
        event = self.quote_event(
            "今天天气不错", Reply(message_str=card)
        )
        texts = await self.run_quote(event)
        self.assertEqual(texts, [])
        self.assertFalse(event.stopped)

    async def test_quote_review_ignores_without_reply(self):
        await self.submit("没有引用的普通消息")
        event = self.quote_event("通过", Reply(message_str="占位"))
        event._messages = [Plain("通过")]
        texts = await self.run_quote(event)
        self.assertEqual(texts, [])
        self.assertFalse(event.stopped)

    async def test_quote_review_ignores_forged_reply(self):
        card = await self.submit_and_get_card()
        event = self.quote_event(
            "通过",
            Reply(message_str=card, sender_id="10002"),
            sender_id="10002",
            umo="aiocqhttp:FriendMessage:10002",
        )
        texts = await self.run_quote(event)
        self.assertEqual(texts, [])
        self.assertFalse(event.stopped)
        self.assertEqual(self.read_data()["echoes"]["1"]["status"], "pending")

    async def test_quote_review_reads_reply_chain_fallback(self):
        card = await self.submit_and_get_card()
        event = self.quote_event(
            "通过",
            Reply(chain=[Plain(card)]),
            sender_id="90000",
            admin=True,
            umo=ADMIN_UMO,
        )
        texts = await self.run_quote(event)
        self.assertIn("已通过 #1", texts[0])

    async def test_quote_review_strips_at_noise_from_message_str(self):
        card = await self.submit_and_get_card()
        event = FakeEvent(
            "@机器人(88888) 拒绝：内容低俗",
            sender_id="90000",
            sender_name="管理员",
            umo=ADMIN_UMO,
            admin=True,
            messages=[At("88888", "机器人"), Reply(message_str=card)],
        )
        texts = await self.run_quote(event)
        self.assertIn("已拒绝 #1", texts[0])
        self.assertIn("内容低俗", texts[0])
        echo = self.read_data()["echoes"]["1"]
        self.assertEqual(echo["reject_reason"], "内容低俗")

    async def test_quote_review_accepts_slash_and_period(self):
        card = await self.submit_and_get_card()
        event = self.quote_event(
            "/通过。",
            Reply(message_str=card),
            sender_id="90000",
            admin=True,
            umo=ADMIN_UMO,
        )
        texts = await self.run_quote(event)
        self.assertIn("已通过 #1", texts[0])

    async def test_quote_review_reject_without_reason(self):
        card = await self.submit_and_get_card()
        event = self.quote_event(
            "拒绝",
            Reply(message_str=card),
            sender_id="90000",
            admin=True,
            umo=ADMIN_UMO,
        )
        texts = await self.run_quote(event)
        self.assertIn("已拒绝 #1", texts[0])
        self.assertIn("未填写理由", texts[0])

    async def test_quote_review_multiline_reject_reason(self):
        card = await self.submit_and_get_card()
        event = self.quote_event(
            "拒绝\n理由是：内容违规",
            Reply(message_str=card),
            sender_id="90000",
            admin=True,
            umo=ADMIN_UMO,
        )
        texts = await self.run_quote(event)
        self.assertIn("已拒绝 #1", texts[0])
        self.assertIn("理由是：内容违规", texts[0])

    async def test_quote_review_unknown_echo_id(self):
        event = self.quote_event(
            "通过",
            Reply(message_str="收到一条回声洞投稿，请审核\n编号：#99"),
            sender_id="90000",
            admin=True,
            umo=ADMIN_UMO,
        )
        texts = await self.run_quote(event)
        self.assertIn("没有找到编号为 #99", texts[0])
        self.assertTrue(event.stopped)

    async def test_quote_review_duplicate_approve_reports_conflict(self):
        card = await self.submit_and_get_card()
        first = self.quote_event(
            "通过",
            Reply(message_str=card),
            sender_id="90000",
            admin=True,
            umo=ADMIN_UMO,
        )
        await self.run_quote(first)
        second = self.quote_event(
            "通过",
            Reply(message_str=card),
            sender_id="90000",
            admin=True,
            umo=ADMIN_UMO,
        )
        texts = await self.run_quote(second)
        self.assertIn("已经是「已通过」状态", texts[0])

    async def test_quote_review_second_card_id(self):
        await self.submit("第一条约定的内容")
        await self.submit("第二条约定的内容")
        card = self.context.sent[-1][1]
        event = self.quote_event(
            "通过",
            Reply(message_str=card),
            sender_id="90000",
            admin=True,
            umo=ADMIN_UMO,
        )
        texts = await self.run_quote(event)
        self.assertIn("已通过 #2", texts[0])
        self.assertEqual(
            self.read_data()["echoes"]["2"]["status"], "approved"
        )

    async def test_quote_review_handler_registration(self):
        handler = main.EchoCavePlugin.on_quote_review
        self.assertFalse(getattr(handler, "__admin_only__", False))
        self.assertEqual(
            getattr(handler, "__event_message_type__", None),
            stub_astrbot.Filter.EventMessageType.ALL,
        )

    async def test_review_card_mentions_quote_hint(self):
        card = await self.submit_and_get_card()
        self.assertIn("引用本消息回复「通过」", card)

    # ------------------------------------------------------------------
    # 查询与删除
    # ------------------------------------------------------------------
    async def test_my_list_shows_status(self):
        await self.submit("我的第一条回声")
        texts = await self.run_command(self.plugin.cmd_mine, self.event("我的回声"))
        self.assertIn("我的回声洞投稿（共 1 条", texts[0])
        self.assertIn("#1 [待审核]", texts[0])
        self.assertIn("我的第一条回声", texts[0])

    async def test_my_list_empty(self):
        texts = await self.run_command(self.plugin.cmd_mine, self.event("我的回声"))
        self.assertIn("还没有投稿过回声洞", texts[0])

    async def test_delete_own_echo(self):
        await self.submit("准备删除的回声")
        texts = await self.run_command(self.plugin.cmd_delete, self.event("删除回声 1"))
        self.assertIn("已删除回声洞 #1", texts[0])
        self.assertEqual(self.read_data()["echoes"], {})
        texts = await self.run_command(self.plugin.cmd_random, self.event("回声"))
        self.assertIn("还空空的", texts[0])

    async def test_delete_others_echo_denied(self):
        await self.submit("别人的回声")
        intruder = self.event(
            "删除回声 1", sender_id="10002", umo="aiocqhttp:FriendMessage:10002"
        )
        texts = await self.run_command(self.plugin.cmd_delete, intruder)
        self.assertIn("不是你投稿的", texts[0])
        self.assertIn("1", self.read_data()["echoes"])

    async def test_admin_can_delete_others_echo(self):
        await self.submit("管理员要删的回声")
        texts = await self.run_command(
            self.plugin.cmd_delete, self.admin_event("删除回声 1")
        )
        self.assertIn("管理员操作", texts[0])
        self.assertEqual(self.read_data()["echoes"], {})

    async def test_delete_unknown_id(self):
        texts = await self.run_command(
            self.plugin.cmd_delete, self.event("删除回声 42")
        )
        self.assertIn("没有找到编号为 #42", texts[0])

    async def test_admin_list_filters_and_paging(self):
        await self.submit("第一条待审核", self.event("回声投稿 第一条待审核"))
        await self.submit(
            "第二条待审核",
            self.event(
                "回声投稿 第二条待审核",
                sender_id="10002",
                umo="aiocqhttp:FriendMessage:10002",
            ),
        )
        await self.run_command(
            self.plugin.cmd_review, self.admin_event("回声审核 通过 1")
        )

        texts = await self.run_command(
            self.plugin.cmd_admin_list, self.admin_event("回声管理 全部")
        )
        self.assertIn("共 2 条", texts[0])
        self.assertIn("#1 [已通过]", texts[0])
        self.assertIn("#2 [待审核]", texts[0])

        texts = await self.run_command(
            self.plugin.cmd_admin_list, self.admin_event("回声管理 待审核")
        )
        self.assertIn("共 1 条", texts[0])
        self.assertNotIn("#1 [已通过]", texts[0])

        texts = await self.run_command(
            self.plugin.cmd_admin_list, self.admin_event("回声管理 已拒绝")
        )
        self.assertIn("暂时没有投稿", texts[0])

    # ------------------------------------------------------------------
    # 持久化、帮助、接口代理
    # ------------------------------------------------------------------
    async def test_data_persists_across_plugin_instances(self):
        await self.submit("跨实例读取的回声")
        other = self.new_plugin()
        await self.run_command(other.cmd_review, self.admin_event("回声审核 通过 1"))
        texts = await self.run_command(self.new_plugin().cmd_random, self.event("回声"))
        self.assertIn("跨实例读取的回声", texts[0])

    async def test_corrupt_data_file_is_quarantined(self):
        self.data_file.parent.mkdir(parents=True, exist_ok=True)
        self.data_file.write_text("{ 这不是合法 JSON", encoding="utf-8")
        texts = await self.run_command(self.plugin.cmd_random, self.event("回声"))
        self.assertIn("还空空的", texts[0])
        broken = list(self.data_file.parent.glob("echoes.json.broken-*"))
        self.assertEqual(len(broken), 1)

    async def test_help_mentions_split_and_no_legacy_commands(self):
        texts = await self.run_command(self.plugin.cmd_help, self.event("回声帮助"))
        self.assertIn("回声投稿", texts[0])
        self.assertIn("回声审核", texts[0])
        self.assertIn("积分中心", texts[0])
        self.assertNotIn("积分增加", texts[0])
        self.assertFalse(hasattr(self.plugin, "cmd_checkin"))
        self.assertFalse(hasattr(self.plugin, "cmd_points"))
        self.assertFalse(hasattr(self.plugin, "cmd_points_add"))

    async def test_points_api_proxy(self):
        fake = self.register_points()
        self.assertIs(self.plugin.points_api, fake)
        self.context.registered.clear()
        self.assertIsNone(self.plugin.points_api)

    async def test_points_api_proxy_ignores_inactive_plugin(self):
        fake = self.register_points()
        self.context.registered["astrbot_plugin_points"] = SimpleNamespace(
            activated=False, star_cls=SimpleNamespace(points_api=fake)
        )
        self.assertIsNone(self.plugin.points_api)

    # ------------------------------------------------------------------
    # v2.1.x 市场改名
    # ------------------------------------------------------------------
    async def test_plugin_name_and_data_dir_match(self):
        import echo_store

        self.assertEqual(main.PLUGIN_NAME, "astrbot_plugin_echo_chamber")
        self.assertEqual(echo_store.DATA_DIR_NAME, "astrbot_plugin_echo_chamber")
        self.assertEqual(
            echo_store.LEGACY_DATA_DIR_NAME, "astrbot_plugin_echo_cave"
        )

    async def test_initialize_migrates_existing_echoes_from_old_dir(self):
        self._old_data_dir.mkdir(parents=True)
        old_echo = {
            "schema_version": 3,
            "next_id": 3,
            "echoes": {
                "2": {
                    "id": 2,
                    "content": "旧目录里的回声",
                    "mode": "anonymous",
                    "status": "approved",
                    "payment": {"mode": "free", "status": "none"},
                }
            },
        }
        (self._old_data_dir / "echoes.json").write_text(
            json.dumps(old_echo, ensure_ascii=False), encoding="utf-8"
        )
        await self.plugin.initialize()
        data = self.read_data()
        self.assertEqual(data["echoes"]["2"]["content"], "旧目录里的回声")
        self.assertTrue((self._old_data_dir / "echoes.json").exists())

    async def test_initialize_migrates_legacy_file_from_old_dir(self):
        self._old_data_dir.mkdir(parents=True)
        (self._old_data_dir / "echo_cave.json").write_text(
            json.dumps(
                {
                    "next_id": 4,
                    "users": {},
                    "echoes": {
                        "3": {"id": 3, "content": "旧版回声", "status": "approved"}
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        await self.plugin.initialize()
        data = self.read_data()
        self.assertEqual(data["echoes"]["3"]["content"], "旧版回声")
        self.assertEqual(
            data["echoes"]["3"]["payment"], {"mode": "free", "status": "none"}
        )

    async def test_new_data_dir_is_not_overwritten_by_old(self):
        self._old_data_dir.mkdir(parents=True)
        (self._old_data_dir / "echoes.json").write_text(
            '{"schema_version": 3, "next_id": 2, "echoes": {}}',
            encoding="utf-8",
        )
        await self.submit("新目录已有的回声")
        await self.plugin.initialize()
        data = self.read_data()
        self.assertEqual(data["echoes"]["1"]["content"], "新目录已有的回声")

    async def test_legacy_config_migrated_after_rename(self):
        old_config = self._tmpdir / "old_config.json"
        old_config.write_text(
            json.dumps(
                {
                    "admin_qq": "12345",
                    "submit_cost": 15,
                    "require_points": False,
                    "min_length": 2,
                    "timezone": "Asia/Shanghai",
                }
            ),
            encoding="utf-8",
        )
        old_resolver = main._legacy_config_path
        main._legacy_config_path = lambda: old_config
        try:
            config = SavingConfig(
                {
                    "admin_qq": "",
                    "admin_group": "",
                    "submit_cost": 30,
                    "require_points": True,
                    "min_length": 1,
                    "max_length": 200,
                    "max_nickname_length": 12,
                    "page_size": 5,
                    "notify_submitter": True,
                    "timezone": "",
                }
            )
            plugin = main.EchoCavePlugin(self.context, config)
            await plugin.initialize()
        finally:
            main._legacy_config_path = old_resolver

        self.assertEqual(config["admin_qq"], "12345")
        self.assertEqual(config["submit_cost"], 15)
        self.assertFalse(config["require_points"])
        self.assertEqual(config["min_length"], 2)
        self.assertEqual(config["timezone"], "Asia/Shanghai")
        self.assertEqual(config.saved["admin_qq"], "12345")

    async def test_legacy_config_does_not_overwrite_customized_config(self):
        old_config = self._tmpdir / "old_config.json"
        old_config.write_text(
            json.dumps({"admin_qq": "12345"}), encoding="utf-8"
        )
        old_resolver = main._legacy_config_path
        main._legacy_config_path = lambda: old_config
        try:
            config = SavingConfig(
                {
                    "admin_qq": "99999",
                    "admin_group": "",
                    "submit_cost": 30,
                    "require_points": True,
                    "min_length": 1,
                    "max_length": 200,
                    "max_nickname_length": 12,
                    "page_size": 5,
                    "notify_submitter": True,
                    "timezone": "",
                }
            )
            plugin = main.EchoCavePlugin(self.context, config)
            await plugin.initialize()
        finally:
            main._legacy_config_path = old_resolver

        self.assertEqual(config["admin_qq"], "99999")
        self.assertIsNone(config.saved)


if __name__ == "__main__":
    unittest.main(verbosity=2)
