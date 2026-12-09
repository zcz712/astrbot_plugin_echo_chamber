# astrbot_plugin_echo_chamber（回声洞）

匿名 / 公开投稿 AstrBot 插件：投稿进入审核，通过后进入回声洞，任何人都可以随机抽取。

> **v2.2.x 审核与管理增强**：审核通知改为「审核群优先」（配置了审核群后不再向
> 审核 QQ 私聊发送）；支持直接引用审批消息回复「通过」或「拒绝 理由」快捷审核；
> `/回声` 抽取不再展示编号；在「积分中心」面板链接本插件后，可在面板里浏览、
> 审批、编辑与管理全部投稿（见文末「面板管理接口」）。

> **v2.1.x 市场重命名**：插件技术名与仓库名从 `astrbot_plugin_echo_cave` 改为
> `astrbot_plugin_echo_chamber`，用于避开旧市场 ID 的软删除占用。
> 显示名仍是「回声洞」，数据目录改为标准路径
> `data/plugin_data/astrbot_plugin_echo_chamber`；首次启动会自动从旧目录
> `data/plugin_data/astrbot_plugin_echo_cave` 迁移已有回声，旧目录保留为备份。
> 旧仓库
> [`astrbot_plugin_echo_cave`](https://github.com/zcz712/astrbot_plugin_echo_cave) 保留归档。

> **v2.0.0 拆分说明**：签到与积分已拆到独立的
> [`astrbot_plugin_points`](https://github.com/zcz712/astrbot_plugin_points)（积分中心）。
> 回声洞不再提供 `/签到`、`/积分`、`/积分增加|减少|设置`。
> 未安装积分插件时回声洞仍可正常使用，投稿默认免费。

## 功能

- `/回声投稿 内容`：匿名投稿，进入审核；
- `/公开投稿 内容 [| 昵称]`：公开昵称投稿（昵称也可写在最后一行 `昵称：xxx`）；
- `/回声`：随机抽取一条已通过审核的回声（不展示编号）；
- `/我的回声 [页码]`：查询自己的投稿与审核状态；
- `/删除回声 编号`：删除自己的投稿；管理员可删除任意投稿；
- `/回声审核 通过|拒绝 编号 [理由]`：管理员审核；
- `/回声管理 [全部|待审核|已通过|已拒绝] [页码]`：管理员查询；
- `/回声积分开关 开|关`：管理员控制本插件在已链接积分插件时是否收费。

## 审核通知与快捷审核

- **审核群优先**：投稿只发送到配置的审核群；仅当未配置审核群时，才会私聊发送给
  审核 QQ。审核 QQ / 群号必须为纯数字。
- **引用快捷审核**：审批消息发出后，直接引用它回复「通过」或「拒绝 理由」即可
  完成审核（支持 `拒绝：理由`、`/通过。` 等写法，只识别中文指令）。
  可执行者：AstrBot 管理员、审核群内的任意成员、配置的审核 QQ 本人。
  只有「引用了机器人发出的审批卡片 + 文本是指令」才会触发；其余消息不受影响。
  `/回声审核` 指令审核仍然仅限 AstrBot 管理员。
- 防伪：被引用消息必须是机器人自己发出的审批卡片；伪造编号无法通过引用审核。
- 审核结果仍会按 `notify_submitter` 配置通知投稿人。

## 投稿计费（可选）

| 条件 | 模式 |
| --- | --- |
| 未安装 / 未启用积分插件 | 免费 |
| 积分插件未链接到回声洞 | 免费 |
| 已链接，但 `require_points=false` 或 `/回声积分开关 关` | 免费 |
| 已链接，且 `require_points=true` | 积分模式：预留 → 写回声 → 结算 |

- 积分模式下先调用 `reserve_points` 冻结 `submit_cost` 积分，余额不足直接拒绝，
  不写回声；写回声失败会 `release_reservation` 退回冻结积分；
- 结算失败时回声照常保存，`payment.status=commit_failed`，插件会在后台按退避间隔
  自动重试（重启时也会对账）；
- 历史投稿与免费投稿不追溯扣分；
- 审核不通过不会退还积分（与原行为一致）。

## 安装

1. 将本目录放到 AstrBot 的 `data/plugins/astrbot_plugin_echo_chamber/`；
2. 如需签到攒积分，再安装 `astrbot_plugin_points`；
3. 在 WebUI 的「积分中心」页面把「回声洞」插件链接打开（新市场 ID 为
   `astrbot_plugin_echo_chamber`）；
4. 在回声洞配置里按需设置 `require_points` 与 `submit_cost`。

发布顺序建议：先发积分插件，再发回声洞；两者都要求 AstrBot `>=4.30.0`。

## 配置

| 配置项 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `admin_qq` | string | 空 | 审核 QQ（私聊；仅当未配置审核群时使用） |
| `admin_group` | string | 空 | 审核群号（配置后投稿只发到群，不再私聊审核 QQ） |
| `submit_cost` | int | 30 | 积分模式下的投稿费用 |
| `require_points` | bool | true | 已链接积分插件时是否收费 |
| `min_length` / `max_length` | int | 1 / 200 | 正文字数 |
| `max_nickname_length` | int | 12 | 公开昵称上限 |
| `page_size` | int | 5 | 列表分页 |
| `notify_submitter` | bool | true | 审核结果通知 |
| `timezone` | string | 空 | 时间显示时区 |

`checkin_points` 已移到积分插件；`timezone` 两个插件各自填写一次。

## 数据

- 回声：`data/plugin_data/astrbot_plugin_echo_chamber/echoes.json`（schema v3）；
- 旧回声目录：`data/plugin_data/astrbot_plugin_echo_cave/`（首次启动后保留为备份）；
- 积分：`data/plugin_data/astrbot_plugin_points/points.json`；
- 链接：`data/plugin_data/astrbot_plugin_points/links.json`。

`payment` 字段：

```json
{"mode": "free", "status": "none"}
{"mode": "points", "status": "settled", "reservation_id": "echo-...", "amount": 30}
```

`payment.mode`：`free | points`；`payment.status`：
`none | held | settled | failed | released | commit_failed`。

## 从 v1.4.2 升级与迁移

1. **备份** `data/plugin_data/` 与 `data/config/astrbot_plugin_echo_cave_config.json`；
2. 先安装并启动积分插件：它会从旧 `echo_cave.json` 只读迁移 `users`；
3. 安装回声洞 v2：它会从同一旧文件只读迁移 `echoes`（历史投稿补
   `payment={"mode":"free","status":"none"}`，ID 不变）；
4. 两边新文件都存在后，旧 `echo_cave.json` 自动改名为
   `echo_cave.json.migrated-<时间戳>` 归档（只装了其中一边时不归档，避免丢数据）；
5. 在积分插件里重新填写 `checkin_points`、`timezone`；在回声洞配置里补
   `require_points`（默认开）。

## 从旧市场插件升级到 v2.1.x

新市场身份是 `zcz712/astrbot_plugin_echo_chamber`，与旧的
`astrbot_plugin_echo_cave` 是两个插件条目：

- 首次启动会把旧目录里的 `echoes.json` 复制到新目录；若旧目录只有
  `echo_cave.json`，则按旧数据迁移逻辑写入新目录；新目录已有数据时不会被覆盖；
- 旧目录保留为备份，确认无误后可手动删除；
- 首次启动会尝试从旧配置
  `data/config/astrbot_plugin_echo_cave_config.json` 自动迁移配置；
  如果新配置已经被修改过，则不会覆盖，请手动复制旧配置；
- 需要在「积分中心 → 插件链接」里重新链接新插件；
- 旧市场条目不会自动更新，确认新插件正常后可停用/卸载旧插件。

回滚：停用积分插件、恢复回声洞 v1.4.2；旧版本只读旧文件，可正常签到/投稿。
拆分后新增数据不会自动合并回旧文件，回滚前请先备份/导出。

## 对外积分接口（deprecated 代理）

v2 保留一个只读代理属性，给第三方一个版本的迁移期：

```python
meta = context.get_registered_star("astrbot_plugin_echo_chamber")
api = meta.star_cls.points_api if meta and meta.star_cls else None  # 可能为 None
```

模块函数 `get_points_api(context)` 也保留，内部改为查询积分插件。
新代码请直接使用：

```python
meta = context.get_registered_star("astrbot_plugin_points")
api = meta.star_cls.points_api if meta and meta.star_cls else None
```

计划在后续版本移除代理。

## 面板管理接口（echo_admin）

v2.2.0 起本插件把后台管理能力挂在实例属性 `echo_admin_api`（`ADMIN_API_VERSION = 1`）上，
供「积分中心」面板在**已链接本插件**时调用。积分面板只依赖该属性与版本号约定，
不导入本插件代码；未安装积分插件时本功能完全无副作用。

面板可以：

- 浏览全部投稿（按状态 / 展示方式 / 关键字筛选，待审核按编号升序「先投先审」）；
- 一键通过、拒绝（可附理由并选择是否通知投稿人）、下架已通过回声、重新通过已拒绝回声；
- 编辑正文、匿名/公开互换、修改昵称与拒绝理由（校验规则与投稿一致，写入
  `updated_at` / `updated_by` 审计字段）；
- 移除投稿（积分不退还，与 `/删除回声` 行为一致）；
- 直接添加无需审核的回声（立即进入已通过池，计费记为免费；支持每行一条的批量添加）。

## 测试

```bash
python tests/test_echo.py -v
python tests/test_points_client.py -v
python tests/test_migration.py -v
python tests/test_integration.py -v   # 需要同级 astrbot_plugin_points 目录
python tests/test_admin_api.py -v
```

测试使用 `tests/stub_astrbot.py` 的 AstrBot 模块桩，不依赖 AstrBot 本体。

## License

MIT
