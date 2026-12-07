"""回声洞：积分插件客户端封装测试。

运行方式：

    python tests/test_points_client.py -v
"""

from __future__ import annotations

import logging
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

import stub_astrbot  # noqa: E402

stub_astrbot.install()
logging.getLogger("astrbot-test").setLevel(logging.CRITICAL)

from fake_points import FakePointsAPI  # noqa: E402

PLUGIN_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_DIR))

import points_client  # noqa: E402

ECHO_PLUGIN = "astrbot_plugin_echo_chamber"


class FakeContext:
    def __init__(self) -> None:
        self.registered: dict[str, object] = {}

    def get_registered_star(self, name: str):
        return self.registered.get(name)

    def register(self, api, *, activated: bool = True) -> None:
        self.registered["astrbot_plugin_points"] = SimpleNamespace(
            activated=activated, star_cls=SimpleNamespace(points_api=api)
        )


class PointsClientTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.context = FakeContext()
        self.fake = FakePointsAPI()
        self.fake.link(ECHO_PLUGIN)
        self.fake.set_points("aiocqhttp:10001", 100)
        self.client = points_client.PointsClient(self.context)

    # ------------------------------------------------------------------
    # 解析插件
    # ------------------------------------------------------------------
    async def test_resolve_returns_none_without_plugin(self):
        self.assertIsNone(self.client.resolve())
        self.assertIsNone(points_client.get_points_api(self.context))

    async def test_resolve_ignores_inactive_plugin(self):
        self.context.register(self.fake, activated=False)
        self.assertIsNone(self.client.resolve())

    async def test_resolve_ignores_missing_star_class(self):
        self.context.registered["astrbot_plugin_points"] = SimpleNamespace(
            activated=True, star_cls=None
        )
        self.assertIsNone(self.client.resolve())

    async def test_resolve_returns_points_api(self):
        self.context.register(self.fake)
        self.assertIs(self.client.resolve(), self.fake)
        self.assertIs(points_client.get_points_api(self.context), self.fake)

    # ------------------------------------------------------------------
    # 链接与模式
    # ------------------------------------------------------------------
    async def test_is_linked(self):
        self.context.register(self.fake)
        self.assertTrue(await self.client.is_linked(ECHO_PLUGIN))
        self.assertFalse(await self.client.is_linked("other_plugin"))
        self.context.registered.clear()
        self.assertFalse(await self.client.is_linked(ECHO_PLUGIN))

    async def test_resolve_mode_missing_plugin(self):
        api, mode, reason = await self.client.resolve_mode(True, ECHO_PLUGIN)
        self.assertIsNone(api)
        self.assertEqual(mode, "free")
        self.assertEqual(reason, points_client.REASON_PLUGIN_MISSING)

    async def test_resolve_mode_not_linked(self):
        self.context.register(self.fake)
        self.fake.linked.clear()
        api, mode, reason = await self.client.resolve_mode(True, ECHO_PLUGIN)
        self.assertIs(api, self.fake)
        self.assertEqual(mode, "free")
        self.assertEqual(reason, points_client.REASON_NOT_LINKED)

    async def test_resolve_mode_disabled(self):
        self.context.register(self.fake)
        _, mode, reason = await self.client.resolve_mode(False, ECHO_PLUGIN)
        self.assertEqual(mode, "free")
        self.assertEqual(reason, points_client.REASON_DISABLED)

    async def test_resolve_mode_points(self):
        self.context.register(self.fake)
        api, mode, reason = await self.client.resolve_mode(True, ECHO_PLUGIN)
        self.assertIs(api, self.fake)
        self.assertEqual(mode, "points")
        self.assertEqual(reason, "")

    async def test_resolve_mode_link_check_failure(self):
        class BrokenLinked(FakePointsAPI):
            async def is_linked(self, plugin_name: str) -> bool:
                raise RuntimeError("boom")

        self.context.register(BrokenLinked())
        _, mode, reason = await self.client.resolve_mode(True, ECHO_PLUGIN)
        self.assertEqual(mode, "free")
        self.assertEqual(reason, points_client.REASON_LINK_CHECK_FAILED)

    # ------------------------------------------------------------------
    # 预留 / 结算 / 释放
    # ------------------------------------------------------------------
    async def test_reserve_commit_release(self):
        self.context.register(self.fake)
        reservation = await self.client.reserve(
            "aiocqhttp:10001", 30, "echo-1", reason="echo_submit"
        )
        self.assertEqual(reservation.status, "held")
        await self.client.commit("echo-1")
        self.assertEqual(await self.client.get_points("aiocqhttp:10001"), 70)
        await self.client.release("echo-1")

    async def test_reserve_maps_insufficient(self):
        self.context.register(self.fake)
        with self.assertRaises(points_client.InsufficientPointsError) as ctx:
            await self.client.reserve("aiocqhttp:10001", 200, "echo-1")
        self.assertEqual(ctx.exception.available, 100)
        self.assertEqual(ctx.exception.required, 200)

    async def test_reserve_maps_generic_error(self):
        self.context.register(self.fake)
        self.fake.fail_reserve = RuntimeError("boom")
        with self.assertRaises(points_client.PointsClientError):
            await self.client.reserve("aiocqhttp:10001", 10, "echo-1")

    async def test_commit_maps_error(self):
        self.context.register(self.fake)
        with self.assertRaises(points_client.PointsClientError):
            await self.client.commit("missing")

    async def test_release_maps_error(self):
        self.context.register(self.fake)
        with self.assertRaises(points_client.PointsClientError):
            await self.client.release("missing")

    async def test_get_reservation(self):
        self.context.register(self.fake)
        self.fake.held_reservation("echo-1", "aiocqhttp:10001", 10)
        reservation = await self.client.get_reservation("echo-1")
        self.assertEqual(reservation.status, "held")
        self.assertIsNone(await self.client.get_reservation("missing"))
        self.context.registered.clear()
        self.assertIsNone(await self.client.get_reservation("echo-1"))

    async def test_point_queries_without_plugin_raise(self):
        with self.assertRaises(points_client.PointsClientError):
            await self.client.get_points("aiocqhttp:10001")
        with self.assertRaises(points_client.PointsClientError):
            await self.client.get_available_points("aiocqhttp:10001")

    async def test_operations_without_plugin_raise(self):
        with self.assertRaises(points_client.PointsClientError):
            await self.client.reserve("aiocqhttp:10001", 10, "echo-1")
        with self.assertRaises(points_client.PointsClientError):
            await self.client.commit("echo-1")
        with self.assertRaises(points_client.PointsClientError):
            await self.client.release("echo-1")


if __name__ == "__main__":
    unittest.main(verbosity=2)
