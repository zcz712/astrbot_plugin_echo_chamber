"""回声洞：旧 echo_cave.json 迁移与归档测试。

运行方式：

    python tests/test_migration.py -v
"""

from __future__ import annotations

import contextlib
import json
import logging
import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import stub_astrbot  # noqa: E402

stub_astrbot.install()
logging.getLogger("astrbot-test").setLevel(logging.CRITICAL)

PLUGIN_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_DIR))

import echo_store  # noqa: E402
import migration  # noqa: E402

TMP_ROOT = Path(__file__).resolve().parent / ".tmp"


class MigrationTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmpdir = TMP_ROOT / f"migration-{id(self)}"
        shutil.rmtree(self._tmpdir, ignore_errors=True)
        self.data_dir = (
            self._tmpdir / "data" / "plugin_data" / "astrbot_plugin_echo_chamber"
        )
        self.old_data_dir = (
            self._tmpdir / "data" / "plugin_data" / "astrbot_plugin_echo_cave"
        )
        self.data_dir.mkdir(parents=True)
        self.store = echo_store.EchoCaveStore(self.data_dir / "echoes.json")

    def tearDown(self) -> None:
        shutil.rmtree(self._tmpdir, ignore_errors=True)
        with contextlib.suppress(OSError):
            TMP_ROOT.rmdir()

    def write_legacy(self, payload: dict) -> Path:
        path = self.data_dir / "echo_cave.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    # ------------------------------------------------------------------
    # 迁移
    # ------------------------------------------------------------------
    async def test_migrate_echoes(self):
        legacy_path = self.write_legacy(
            {
                "schema_version": 2,
                "next_id": 5,
                "users": {"aiocqhttp:10001": {"points": 50}},
                "echoes": {
                    "3": {
                        "id": 3,
                        "content": "旧回声",
                        "mode": "public",
                        "nickname": "老用户",
                        "author_key": "aiocqhttp:10001",
                        "status": "approved",
                    }
                },
            }
        )
        migrated = await migration.migrate_legacy_echoes(self.store, self.data_dir)
        self.assertEqual(migrated, 1)
        data = await self.store.read()
        echo = data["echoes"]["3"]
        self.assertEqual(echo["content"], "旧回声")
        self.assertEqual(echo["mode"], "public")
        self.assertEqual(echo["nickname"], "老用户")
        self.assertEqual(echo["payment"], {"mode": "free", "status": "none"})
        self.assertEqual(data["next_id"], 5)
        self.assertEqual(data["schema_version"], 3)
        # 只读迁移
        self.assertTrue(legacy_path.exists())
        self.assertTrue(json.loads(legacy_path.read_text(encoding="utf-8"))["users"])

    async def test_migrate_legacy_file_from_old_plugin_dir(self):
        self.old_data_dir.mkdir(parents=True)
        old_path = self.old_data_dir / "echo_cave.json"
        old_path.write_text(
            json.dumps(
                {"echoes": {"7": {"id": 7, "content": "旧目录回声"}}},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        migrated = await migration.migrate_legacy_echoes(
            self.store, self.data_dir
        )
        self.assertEqual(migrated, 1)
        data = await self.store.read()
        self.assertEqual(data["echoes"]["7"]["content"], "旧目录回声")
        self.assertTrue(old_path.exists())

    async def test_migrate_existing_echoes_from_old_plugin_dir(self):
        self.old_data_dir.mkdir(parents=True)
        old_echoes = self.old_data_dir / "echoes.json"
        old_echoes.write_text(
            json.dumps(
                {
                    "schema_version": 3,
                    "next_id": 2,
                    "echoes": {
                        "1": {
                            "id": 1,
                            "content": "旧目录 echoes.json",
                            "status": "approved",
                        }
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        migrated = await migration.migrate_existing_echoes(
            self.store, self.data_dir
        )
        self.assertEqual(migrated, 1)
        data = await self.store.read()
        self.assertEqual(
            data["echoes"]["1"]["content"], "旧目录 echoes.json"
        )
        self.assertTrue(old_echoes.exists())

    async def test_new_echoes_wins_over_old_dir(self):
        async with self.store.transaction() as data:
            data["echoes"]["1"] = {
                "id": 1,
                "content": "新目录",
                "status": "approved",
            }
        self.old_data_dir.mkdir(parents=True)
        (self.old_data_dir / "echoes.json").write_text(
            json.dumps(
                {"echoes": {"1": {"id": 1, "content": "旧目录"}}},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.assertEqual(
            await migration.migrate_existing_echoes(self.store, self.data_dir), 0
        )
        data = await self.store.read()
        self.assertEqual(data["echoes"]["1"]["content"], "新目录")

    async def test_migrate_is_idempotent(self):
        self.write_legacy({"echoes": {"1": {"id": 1, "content": "旧"}}})
        self.assertEqual(
            await migration.migrate_legacy_echoes(self.store, self.data_dir), 1
        )
        self.assertEqual(
            await migration.migrate_legacy_echoes(self.store, self.data_dir), 0
        )
        data = await self.store.read()
        self.assertEqual(len(data["echoes"]), 1)

    async def test_migrate_skips_invalid_entries(self):
        self.write_legacy(
            {
                "echoes": {
                    "1": {"id": 1, "content": "合法"},
                    "abc": {"id": 2, "content": "非法 ID"},
                    "2": "not-a-dict",
                }
            }
        )
        migrated = await migration.migrate_legacy_echoes(self.store, self.data_dir)
        self.assertEqual(migrated, 1)
        data = await self.store.read()
        self.assertEqual(list(data["echoes"]), ["1"])

    async def test_migrate_without_legacy_file(self):
        self.assertEqual(
            await migration.migrate_legacy_echoes(self.store, self.data_dir), 0
        )
        self.assertFalse((self.data_dir / "echoes.json").exists())

    async def test_corrupt_legacy_file_is_quarantined(self):
        old_path = self.data_dir / "echo_cave.json"
        old_path.write_text("{ 坏掉的 JSON", encoding="utf-8")
        migrated = await migration.migrate_legacy_echoes(self.store, self.data_dir)
        self.assertEqual(migrated, 0)
        self.assertFalse((self.data_dir / "echoes.json").exists())
        broken = list(self.data_dir.glob("echo_cave.json.broken-*"))
        self.assertEqual(len(broken), 1)

    # ------------------------------------------------------------------
    # 归档
    # ------------------------------------------------------------------
    async def test_archive_requires_both_new_files(self):
        legacy_path = self.write_legacy({"echoes": {}})
        await self.store.read()
        async with self.store.transaction():
            pass
        # 只有 echoes.json，没有 points.json → 不归档
        self.assertIsNone(migration.archive_legacy_file(self.data_dir))
        self.assertTrue(legacy_path.exists())

        points_dir = self.data_dir.parent / "astrbot_plugin_points"
        points_dir.mkdir()
        (points_dir / "points.json").write_text("{}", encoding="utf-8")
        target = migration.archive_legacy_file(self.data_dir)
        self.assertIsNotNone(target)
        self.assertFalse(legacy_path.exists())
        self.assertTrue(str(target.name).startswith("echo_cave.json.migrated-"))

    async def test_archive_without_echoes_file(self):
        self.write_legacy({"echoes": {}})
        points_dir = self.data_dir.parent / "astrbot_plugin_points"
        points_dir.mkdir()
        (points_dir / "points.json").write_text("{}", encoding="utf-8")
        self.assertIsNone(migration.archive_legacy_file(self.data_dir))

    async def test_archive_legacy_file_in_new_and_old_dirs(self):
        async with self.store.transaction():
            pass
        points_dir = self.data_dir.parent / "astrbot_plugin_points"
        points_dir.mkdir()
        (points_dir / "points.json").write_text("{}", encoding="utf-8")
        new_legacy = self.write_legacy({"echoes": {}})
        self.old_data_dir.mkdir(parents=True)
        old_legacy = self.old_data_dir / "echo_cave.json"
        old_legacy.write_text('{"echoes": {}}', encoding="utf-8")

        target = migration.archive_legacy_file(self.data_dir)
        self.assertIsNotNone(target)
        self.assertFalse(new_legacy.exists())
        self.assertFalse(old_legacy.exists())
        self.assertEqual(
            len(list(self.data_dir.glob("echo_cave.json.migrated-*"))), 1
        )
        self.assertEqual(
            len(list(self.old_data_dir.glob("echo_cave.json.migrated-*"))), 1
        )

    async def test_archive_without_legacy_file(self):
        self.assertIsNone(migration.archive_legacy_file(self.data_dir))

    async def test_archive_is_safe_to_repeat(self):
        self.write_legacy({"echoes": {}})
        async with self.store.transaction():
            pass
        points_dir = self.data_dir.parent / "astrbot_plugin_points"
        points_dir.mkdir()
        (points_dir / "points.json").write_text("{}", encoding="utf-8")
        self.assertIsNotNone(migration.archive_legacy_file(self.data_dir))
        self.assertIsNone(migration.archive_legacy_file(self.data_dir))


if __name__ == "__main__":
    unittest.main(verbosity=2)
