# 回声洞拆分方案

> **状态：已执行（v1.0.0 积分插件 + v2.0.0 回声洞）**
> 版本：v1 · 2026-12-07
> 拆分目标：`astrbot_plugin_points`（签到 + 积分 + 可视化面板）+ `astrbot_plugin_echo_cave`（回声洞）
>
> 实施说明：本文档保留为设计依据；实际实现见同级目录
> `astrbot_plugin_points/` 与本目录的 `echo_store.py` / `points_client.py` / `migration.py`
> 及 `tests/`。与方案的差异仅在文件细分（积分插件的旧数据迁移放在
> `points_store.py`）和测试辅助文件（`tests/support.py`、`tests/fake_points.py`）。
>
> **2026-12-08 市场重命名**：回声洞的市场名/仓库名改为
> `astrbot_plugin_echo_chamber`（v2.1.x），用于避开旧市场 ID 的软删除占用；
> 数据目录同时改为 `data/plugin_data/astrbot_plugin_echo_chamber`，
> 首次启动自动从旧目录 `astrbot_plugin_echo_cave` 迁移，旧配置也会自动迁移。
> 下文涉及 `astrbot_plugin_echo_cave` 的插件身份描述属于 v2.0.x 历史设计。
>
> **2026-12-09 功能增补（v1.1.0 积分 + v2.2.0 回声洞）**：在保持本方案
> 「积分插件不依赖回声洞」的单向依赖与预留/结算语义不变的前提下新增：
> 1. 回声洞审核通知改为「审核群优先」；审批卡片支持引用回复「通过 / 拒绝 理由」
>    快捷审核（权限：AstrBot 管理员、审核群成员、审核 QQ）。
> 2. `/回声` 抽取不再展示编号（管理类指令仍使用编号）。
> 3. 回声洞新增后台管理接口 `echo_admin_api`（`ADMIN_API_VERSION = 1`），
>    积分面板在**已链接**回声洞时代理调用（浏览/审批/编辑/移除/直接添加）；
>    依赖方向变为「积分面板 → 回声洞（运行时可选）」，与本方案第 3 节的
>    单向依赖并存，积分插件始终不导入回声洞代码。
> 4. 积分面板新增「用户积分」标签页（`PointsAPI.list_users` + 调整接口），
>    概览不再展示全站总积分。
>
> 上述增补的实现见 `astrbot_plugin_echo_chamber/echo_admin.py`、
> `astrbot_plugin_points/panel.py` 与 `views/points-panel/`；测试见
> `tests/test_admin_api.py`（回声洞）与 `tests/test_panel_api.py`（积分）。

## 0. 已确认的决策

| 编号 | 决策 |
| --- | --- |
| 1 | 积分插件命名为 **`astrbot_plugin_points`** |
| 2 | 投稿扣分采用 **预留 / 结算（reserve / commit）**，不使用「扣分 + 补偿」 |
| 3 | 回声洞插件**彻底移除** `/签到`、`/积分`、`/积分增加|减少|设置` 指令 |
| 4 | 旧数据文件迁移成功后**自动改名归档** |
| 5 | 配置不做自动迁移，只在 README 指导用户手动重填 |
| 6 | 计费开关为**运营者级**：回声洞配置 + 管理员 `/回声积分开关`，不提供普通用户关闭收费的入口 |

## 1. 目标与非目标

### 目标

1. 积分系统成为独立插件，可被任意其他插件调用。
2. 积分插件提供 AstrBot 内置图形化页面：
   - 检测作者为 `zcz712` 的其他插件；
   - 逐个插件手动开关「链接」；
   - 在页面里查看并修改这些插件的配置。
3. 回声洞插件只负责投稿、审核、抽取、查询、删除。
4. 回声洞与积分插件的联动是可选的：
   - 未安装 / 未链接积分插件 → 回声洞**直接免费投稿**；
   - 已链接 → 由回声洞自己的开关决定是否收费。
5. 拆分后旧数据自动迁移，旧文件自动改名归档。

### 非目标

- 不改变投稿审核流程、审核 QQ/群号配置、随机抽取规则。
- 不做跨进程/远程积分服务，仍是同一 AstrBot 进程内的插件调用。
- 不自动迁移旧配置值（README 手动重填）。
- 不在本次方案里实现新的计费玩法（每日免费次数、VIP 等）。

## 2. 现状与耦合点

当前版本（v1.4.2）所有功能在 [`main.py`](../main.py) 一个插件里：

| 位置 | 现状 | 拆分影响 |
| --- | --- | --- |
| [`main.py:133`](../main.py) | `EchoCaveStore` 同时存 `users` 和 `echoes` | 需要拆成两个存储 |
| [`main.py:531`](../main.py) | `cmd_checkin` 写 `users` | 移到积分插件 |
| [`main.py:592`](../main.py) | `_submit` 在同一事务里扣分 + 写回声 | 改为「预留 → 写回声 → 结算」 |
| [`main.py:1071`](../main.py) | 管理员加/减/设积分 | 移到积分插件 |
| [`main.py:1182`](../main.py) | `/积分` 查询 | 移到积分插件 |
| [`main.py:1236`](../main.py) | `get_points_api` | 改为查积分插件 |
| [`echo_cave_points.py`](../echo_cave_points.py) | 积分 API 绑定回声洞的 store | 整个类移到积分插件 |

核心难点有两个：

1. **数据拆分**：一个 JSON 拆成两个插件的两份数据，且旧数据不能丢。
2. **跨插件扣分**：两个插件各自有锁，无法用单个事务保证「扣分 + 写回声」原子性，所以采用预留/结算。

## 3. 目标架构

```text
┌─────────────────────────────┐        ┌──────────────────────────────┐
│ astrbot_plugin_points       │        │ astrbot_plugin_echo_cave     │
│                             │        │                              │
│  /签到 /积分                │        │  /回声投稿 /公开投稿          │
│  /积分增加|减少|设置        │        │  /回声 /我的回声 /删除回声    │
│                             │        │  /回声审核 /回声管理          │
│  points.json                │        │  echoes.json                 │
│  links.json                 │        │                              │
│  points_api (reserve/commit)│◀───────│  points_client               │
│  views/points-panel         │  调用   │  （未安装/未链接时免费）      │
└─────────────────────────────┘        └──────────────────────────────┘
              ▲
              │ 图形化页面里检测、链接、改配置
              │
     作者为 zcz712 的其他插件
```

依赖方向单向：回声洞依赖积分插件，积分插件不依赖回声洞。

## 4. 插件 A：`astrbot_plugin_points`

### 4.1 目录结构

```text
astrbot_plugin_points/
├── main.py                  # 插件入口：指令、生命周期、Web API 注册
├── points_store.py          # points.json / links.json 的存储（原子写 + 锁）
├── points_api.py            # 对外 PointsAPI（签到、查询、增减、预留/结算）
├── reservations.py          # 预留状态机与过期回收
├── panel.py                 # 可视化页面的后端接口
├── metadata.yaml
├── _conf_schema.json
├── views/
│   └── points-panel/
│       ├── index.html
│       ├── app.js
│       └── style.css
├── README.md
├── LICENSE
└── tests/
    ├── stub_astrbot.py
    ├── test_points.py
    ├── test_api.py
    ├── test_reservations.py
    └── test_panel_api.py
```

### 4.2 数据模型

**`data/plugin_data/astrbot_plugin_points/points.json`**

```json
{
  "schema_version": 1,
  "users": {
    "aiocqhttp:123456": {
      "points": 120,
      "reserved": 30,
      "last_checkin": "2026-12-07",
      "streak": 3,
      "total_checkin": 12
    }
  },
  "reservations": {
    "echo-9f2c...": {
      "user_key": "aiocqhttp:123456",
      "amount": 30,
      "status": "held",
      "reason": "echo_submit",
      "created_at": "2026-12-07T10:00:00+08:00",
      "expires_at": "2026-12-07T10:10:00+08:00"
    }
  }
}
```

不变式：

- `0 <= reserved <= points`
- `status ∈ {held, committed, released, expired}`
- `committed / released / expired` 为终态，重复 commit/release 不重复扣款
- `reservations` 只保留最近 500 条终态记录，避免文件无限增长

**`data/plugin_data/astrbot_plugin_points/links.json`**

```json
{
  "schema_version": 1,
  "links": {
    "astrbot_plugin_echo_cave": true
  }
}
```

链接状态单独放文件，避免动态插件名污染插件配置 schema。

### 4.3 指令

| 指令 | 权限 | 说明 |
| --- | --- | --- |
| `/签到`（`/打卡`） | 所有人 | 每日签到，逻辑沿用现有实现 |
| `/积分`（`/我的积分`） | 所有人 | 积分、可用积分、冻结积分、签到状态 |
| `/积分增加 数量 [QQ号]` | 管理员 | 增加积分 |
| `/积分减少 数量 [QQ号]` | 管理员 | 减少积分，只能扣可用部分 |
| `/积分设置 数量 [QQ号]` | 管理员 | 设置积分，不能低于冻结值 |

`[QQ号]` 规则沿用现有实现：留空为自己，支持 `@号码`、`平台:号码`。

### 4.4 配置（`_conf_schema.json`）

| 配置项 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `checkin_points` | int | 10 | 每日签到积分 |
| `timezone` | string | 空 | 签到判定时区 |
| `max_points` | int | 1000000 | 单用户积分上限 |
| `reservation_ttl_seconds` | int | 600 | 预留过期秒数 |
| `managed_authors` | list | `["zcz712"]` | 面板允许检测/链接的插件作者列表 |

`managed_authors` 默认取积分插件自己的 `author`；面板只展示作者命中的插件。

### 4.5 预留 / 结算 API

这是两个插件之间的核心契约。

#### 4.5.1 状态机

```text
reserve_points
     │  检查 available = points - reserved
     ▼
  [held] ──commit_reservation──▶ [committed]   points -= amount, reserved -= amount
     │
     ├──release_reservation──▶ [released]      reserved -= amount
     │
     └──超过 expires_at（后台/惰性回收）──▶ [expired]   reserved -= amount
```

- 预留期间 `points` 不变，`reserved` 增加，`available` 减少。
- 结算时 `points` 减少、`reserved` 减少；总积分才真正变少。
- 过期回收由 `initialize()` 里的后台任务每 60 秒执行一次，同时在每次 reserve 前惰性清理。

#### 4.5.2 方法签名

```python
class PointsAPI:
    API_VERSION = 2

    async def get_points(user_id, platform="aiocqhttp") -> int
    async def get_available_points(user_id, platform="aiocqhttp") -> int
    async def get_profile(user_id, platform="aiocqhttp") -> dict
    async def add_points(user_id, amount, platform="aiocqhttp") -> PointsChange
    async def reduce_points(user_id, amount, platform="aiocqhttp") -> PointsChange
    async def set_points(user_id, amount, platform="aiocqhttp") -> PointsChange

    async def reserve_points(
        user_id, amount, request_id: str, platform="aiocqhttp",
        reason: str = "", ttl_seconds: int | None = None,
    ) -> Reservation

    async def commit_reservation(reservation_id: str) -> PointsChange
    async def release_reservation(reservation_id: str, reason: str = "") -> PointsChange
    async def get_reservation(reservation_id: str) -> Reservation | None
    async def is_linked(plugin_name: str) -> bool
```

异常：

- `PointsAPIError`：参数错误 / 状态错误。
- `InsufficientPointsError`：可用积分不足（`reserve_points` 抛出）。
- `ReservationNotFoundError`：结算/释放时找不到预留。

`reserve_points` 的 `request_id` 必须由调用方生成且唯一；同一个 `request_id` 重复调用返回同一预留（幂等），不会重复冻结。

#### 4.5.3 与管理员指令的关系

- `add_points`：直接加到 `points`。
- `reduce_points`：最多扣到 `points - reserved`，不会破坏冻结金额。
- `set_points`：目标值必须 `>= reserved`，否则返回错误，提示先结束预留。
- `/积分` 展示：总积分 / 可用 / 冻结。

### 4.6 图形化 UI（AstrBot 内置插件页面）

使用 AstrBot 的「独立插件页面」能力：`views/<name>/index.html` + Bridge API + 后端 Web API。

#### 4.6.1 声明与文件

`metadata.yaml`：

```yaml
views:
  - name: points-panel
    target: plugin_page
    title: 积分中心
    description: 积分概览、插件链接与配置管理
```

页面：`views/points-panel/index.html`，脚本 `app.js` 使用 `window.AstrBotPluginView`：

```js
const bridge = window.AstrBotPluginView;
const ctx = await bridge.ready();
document.documentElement.dataset.theme = ctx.isDark ? "dark" : "light";

const overview = await bridge.apiGet("overview");
const plugins = await bridge.apiGet("plugins");
```

#### 4.6.2 页面分区

**顶部概览卡片**

- 用户数
- 总积分 / 冻结积分
- 待结算预留数
- 已链接插件数

**标签页 1：插件链接**

列出 `context.get_all_stars()` 中作者命中 `managed_authors` 的插件（排除自己、排除未激活插件），每张卡片显示：

- 插件名 / 显示名 / 作者 / 版本
- 是否已链接（开关）
- 是否有可编辑配置（有 `_conf_schema.json`）
- 「编辑配置」按钮

开关调用 `POST plugins/link`，立即写 `links.json`。

**标签页 2：已链接插件配置**

左侧插件列表，右侧根据 `_conf_schema.json` 动态生成表单：

- `string` / `text`：输入框 / 多行文本框
- `int` / `float`：数字输入，带 `slider` 时显示滑块
- `bool`：开关
- `list`：标签输入 / JSON 文本
- `object` / `dict` / `template_list`：JSON 编辑器（兜底）
- `secret: true`：只显示「已设置 / 未设置」，不回显原值；留空表示不修改

保存时只提交本表单声明的 key，未声明 key 一律拒绝。

**标签页 3：维护**

- 展示最近预留记录（id / 用户 / 金额 / 状态 / 过期时间）
- 「立即清理过期预留」按钮
- 手动释放某条预留（谨慎操作，二次确认）

#### 4.6.3 后端 Web API

注册方式：

```python
context.register_web_api(f"/{PLUGIN_NAME}/overview", self.api_overview, ["GET"], "...")
```

路由与前端调用：

| 方法 | 路由 | Bridge 调用 | 作用 |
| --- | --- | --- | --- |
| GET | `/{plugin}/overview` | `apiGet("overview")` | 概览统计 |
| GET | `/{plugin}/plugins` | `apiGet("plugins")` | 检测到的插件 + 链接状态 |
| POST | `/{plugin}/plugins/link` | `apiPost("plugins/link", {name, linked})` | 开关链接 |
| GET | `/{plugin}/plugins/<name>/config` | `apiGet("plugins/xxx/config")` | 读取 schema + 当前值 |
| POST | `/{plugin}/plugins/<name>/config` | `apiPost("plugins/xxx/config", {values})` | 保存配置 |
| GET | `/{plugin}/reservations` | `apiGet("reservations")` | 预留列表 |
| POST | `/{plugin}/reservations/cleanup` | `apiPost("reservations/cleanup")` | 清理过期预留 |
| POST | `/{plugin}/reservations/<id>/release` | `apiPost(...)` | 手动释放 |

返回统一使用 `astrbot.api.web.json_response` / `error_response`。

#### 4.6.4 读取与保存其他插件配置

读取：

1. `meta = context.get_registered_star(name)`；
2. 活配置：`meta.config`（`AstrBotConfig`，dict 子类）；
3. schema：优先 `meta.config.schema`，否则读 `get_astrbot_plugin_path() / meta.root_dir_name / "_conf_schema.json"`；
4. 只返回 schema 中声明的 key；`secret` 字段返回 `{"$secret_set": bool}`，不返回明文。

保存：

1. 校验 `name` 在已链接列表且作者命中 `managed_authors`；
2. 逐项按 schema 类型转换/校验，拒绝未知 key；
3. `await meta.config.save_config_async({...})`（AstrBot 的原子写入，带 fsync）；
4. 对 `secret` 字段：提交空字符串时不覆盖原值；
5. 返回 `{"saved": true, "needs_reload": bool}`。

说明：

- 保存后部分插件可能仍需重载才能完全生效，页面提示「配置已保存；如未生效请重载该插件」。
- 不主动调用插件重载（AstrBot 没有稳定的公开重载 API），避免副作用。
- 若 `meta.config` 为 `None`（插件未激活/加载失败），配置页只读并提示。

#### 4.6.5 权限与安全

- 页面本身在 AstrBot WebUI 登录后打开；后端仍校验 `request.username` 非空，否则 401。
- 只允许 `managed_authors` 作者列表内的插件被链接/改配置，禁止改自身。
- 插件名来自 `context.get_all_stars()`，不接受任意路径。
- 配置 key 必须存在于该插件 schema；类型强校验；不写未知字段。
- `secret` 字段永不回显；日志不打印配置值。
- 所有写操作串行化（同一把锁），避免并发写 JSON/配置。
- 页面通过 iframe Bridge 调用，不直接访问 Dashboard DOM/cookie。

#### 4.6.6 交互细节

- 空状态：没有检测到插件时显示「没有找到作者为 zcz712 的插件」并给出刷新按钮。
- 插件未激活：卡片置灰，链接开关禁用，提示「插件未启用」。
- 保存成功/失败：页面顶部 toast；失败展示后端 `error_response` 的 message。
- 配置项很多时：表单分组折叠，提供搜索框过滤 key。
- 危险项（`secret`、`list` 大 JSON）：保存前二次确认。
- 主题：使用 `ctx.themeColors` / `ctx.isDark`，跟随 WebUI 深浅色。

### 4.7 插件检测与链接语义

- 检测：`context.get_all_stars()` → `meta.author in managed_authors`、`meta.name != PLUGIN_NAME`、`meta.activated`。
- 链接：只写入 `links.json`，不修改对方插件。
- 被链接插件可以调用 `points_api.is_linked("自己的插件名")` 判断是否启用积分联动。
- 取消链接立即生效（回声洞下一次投稿就回到免费模式）。

## 5. 插件 B：`astrbot_plugin_echo_cave`

### 5.1 目录结构

```text
astrbot_plugin_echo_cave/
├── main.py                  # 指令与生命周期
├── echo_store.py            # echoes.json（原子写 + 锁）
├── points_client.py         # 查找积分插件、预留/结算封装
├── migration.py             # 旧 echo_cave.json 迁移/归档
├── metadata.yaml
├── _conf_schema.json
├── README.md
├── LICENSE
└── tests/
    ├── stub_astrbot.py
    ├── test_echo.py
    ├── test_points_client.py
    └── test_migration.py
```

### 5.2 数据模型

**`data/plugin_data/astrbot_plugin_echo_cave/echoes.json`**

```json
{
  "schema_version": 3,
  "next_id": 12,
  "echoes": {
    "11": {
      "id": 11,
      "content": "今天也要开心呀",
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
      "payment": {
        "mode": "points",
        "status": "settled",
        "reservation_id": "echo-9f2c...",
        "amount": 30,
        "settled_at": "2026-12-07T10:00:02+08:00"
      }
    }
  }
}
```

`payment.mode`：

- `free`：未收费（未安装/未链接/开关关闭/历史迁移数据）
- `points`：走预留/结算
- `payment.status`：`none | held | settled | failed | released`

### 5.3 指令变化

| 指令 | 处理 |
| --- | --- |
| `/签到` `/打卡` | **移除**（由积分插件提供） |
| `/积分` `/我的积分` | **移除** |
| `/积分增加|减少|设置` | **移除** |
| `/回声投稿` `/公开投稿` | 保留，按 5.4 决定是否收费 |
| `/回声` `/我的回声` `/删除回声` | 保留 |
| `/回声审核` `/回声管理` | 保留（管理员） |
| `/回声帮助` | 重写，不再出现签到/积分指令；提示安装积分插件 |
| `/回声积分开关 [开|关]` | **新增**，管理员，控制本插件是否收费 |

### 5.4 投稿计费判定

投稿入口先计算模式：

```text
points = 查找 astrbot_plugin_points 的 points_api
if points is None:                 → free   （未安装）
elif not points.is_linked(self):   → free   （未链接）
elif not self.require_points:      → free   （本插件开关关闭）
else:                              → points （预留/结算）
```

- 未链接/未安装时完全跳过积分，**不检查余额、不报“积分不足”**。
- `/回声积分开关` 修改 `require_points`，写入本插件配置并立即生效。
- 帮助/投稿回复里能看出当前模式（例如「本次投稿：免费」）。

> 「用户手动开关」已明确为**插件运营者级别**：通过回声洞配置项 `require_points` 或管理员指令
> `/回声积分开关` 控制；**不提供普通用户自行关闭收费的入口**，避免随意绕过积分。
> 该层级已确认，不再保留用户级开关的扩展设计。

### 5.5 投稿时序（预留 / 结算）

```text
1. 校验内容/昵称/字数
2. 计算模式
3. 免费模式：直接写 echoes.json（payment.mode=free, status=none）
4. 积分模式：
   4.1 request_id = "echo-" + uuid4().hex
   4.2 points.reserve_points(user, cost, request_id)   ← 余额不足在这里失败
   4.3 写 echoes.json（status=pending, payment.status=held）
   4.4 points.commit_reservation(request_id)          ← 真正扣分
   4.5 回写 payment.status=settled
```

失败处理：

| 失败点 | 行为 |
| --- | --- |
| 4.2 余额不足 | 回复「积分不足」，不写回声 |
| 4.3 写回声失败 | `release_reservation(request_id)`，回复失败 |
| 4.4 结算失败 | 保留 held 状态，回声标记 `payment.status=commit_failed`，后台重试；过期由积分插件回收 |
| 4.5 回写失败 | 下次启动对账时按预留状态补正 |

### 5.6 异常与对账

- `initialize()` 启动时扫描 `status=pending` 且 `payment.status in ("held", "commit_failed")` 的回声：
  - 预留仍 `held` → `commit_reservation`，回写 `settled`；
  - 预留已 `committed` → 回写 `settled`；
  - 预留已 `released/expired` → 标记 `payment.status=failed`，回声状态改为 `rejected`，理由「积分结算失败」，并通知投稿人（若开启通知）。
- 管理员可用 `/回声管理 待审核` 看到异常记录；可手动删除或让用户重投。
- 预留 TTL 默认 10 分钟；正常投稿 4.2→4.5 在毫秒级完成，TTL 只用于崩溃兜底。

### 5.7 配置

| 配置项 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `admin_qq` | string | 空 | 审核 QQ |
| `admin_group` | string | 空 | 审核群 |
| `submit_cost` | int | 30 | 积分模式下的投稿费用 |
| `require_points` | bool | true | 已链接时是否收费 |
| `min_length` / `max_length` | int | 1 / 200 | 正文字数 |
| `max_nickname_length` | int | 12 | 公开昵称上限 |
| `page_size` | int | 5 | 列表分页 |
| `notify_submitter` | bool | true | 审核结果通知 |
| `timezone` | string | 空 | 时间显示 |

（`checkin_points` 不再属于回声洞。）

## 6. 数据迁移

### 6.1 文件布局

| 文件 | 归属 |
| --- | --- |
| 旧：`data/plugin_data/astrbot_plugin_echo_cave/echo_cave.json` | 迁移源 |
| 新：`data/plugin_data/astrbot_plugin_points/points.json` | 积分插件 |
| 新：`data/plugin_data/astrbot_plugin_echo_cave/echoes.json` | 回声洞插件 |

旧文件同时包含 `users` 与 `echoes`，两个新插件各取所需。

### 6.2 迁移步骤

两边都以「自己的新文件是否存在」作为幂等标记：

**积分插件首次启动**

1. `points.json` 不存在且旧文件存在 → 读取 `users`；
2. 为每个用户补 `reserved: 0`；
3. 写入 `points.json`（临时文件 + `os.replace`）；
4. 不改动旧文件。

**回声洞插件首次启动**

1. `echoes.json` 不存在且旧文件存在 → 读取 `echoes`；
2. 为每条旧回声补 `payment: {"mode": "free", "status": "none"}`；
3. 写入 `echoes.json`；
4. 不改动旧文件。

**归档**

- 当 `points.json` 与 `echoes.json` **同时存在**时，任意一方可把旧文件改名为
  `echo_cave.json.migrated-YYYYmmddHHMMSS`（`os.replace`，捕获 `FileNotFoundError` 视为已完成）。
- 只有一个新文件存在时（例如用户还没装积分插件）**不归档**，避免积分数据丢失。
- 积分插件的迁移源同时兼容 `echo_cave.json` 与 `echo_cave.json.migrated-*`
  （防止回声洞先归档、积分插件后首次启动）。

### 6.3 旧数据兼容

- 旧用户的 `points / last_checkin / streak / total_checkin` 原样保留，`reserved = 0`。
- 旧回声全部按 `payment.mode=free` 处理，历史投稿不追溯扣分。
- 旧文件损坏：沿用现有 `.broken-<时间戳>` 隔离逻辑，迁移中止并记录日志，不覆盖旧文件。

### 6.4 回滚

- 旧版本仍只读旧 `echo_cave.json`；回滚前建议备份整个 `plugin_data`。
- 拆分后新增的积分/回声只写新文件，回滚不会自动合并；如需回滚，先导出新文件再手工合并（README 说明）。

## 7. 配置迁移（README 手动）

按决策 5，不做自动迁移。升级 README 要明确：

| 旧配置（回声洞） | 新归属 |
| --- | --- |
| `checkin_points` | 积分插件 |
| `timezone` | 两个插件各填一次 |
| `submit_cost` / `admin_qq` / `admin_group` / 字数 / 昵称 / 分页 / 通知 | 回声洞插件（原值保留） |

升级步骤：

1. 备份 `data/config/astrbot_plugin_echo_cave_config.json`；
2. 按新 README 在积分插件里重新填写 `checkin_points`、`timezone`；
3. 回声洞插件配置里补 `require_points`（默认开）。

## 8. 兼容性

### 8.1 指令

- 回声洞删除签到/积分相关指令；用户升级后需安装积分插件才能继续签到攒分。
- 未安装积分插件时回声洞仍可免费投稿，不会报错。

### 8.2 对其他开发者的积分 API

- 积分插件实例暴露 `points_api`（`PointsAPI`），API 版本升到 2，保留 v1 方法名。
- 回声洞插件保留一个**只读代理属性** `points_api`：
  - 找到积分插件 → 返回其 API；
  - 找不到 → `None`。
- 回声洞模块函数 `get_points_api(context)` 保留，内部改为查积分插件（标记 deprecated）。
- 文档推荐新调用方式：

```python
meta = context.get_registered_star("astrbot_plugin_points")
api = meta.star_cls.points_api if meta and meta.star_cls else None
```

- 计划在回声洞 v2.1 / v3 移除代理，给第三方一个版本的迁移期。

### 8.3 插件 ID

- 回声洞 v2.0.x 的市场 ID 为 `zcz712/astrbot_plugin_echo_cave`。
- **v2.1.x 起市场名/仓库名改为 `zcz712/astrbot_plugin_echo_chamber`**，用于避开旧 ID 的
  软删除占用；数据目录也改为 `astrbot_plugin_echo_chamber`，首次启动从旧目录迁移。
- 积分插件 ID `zcz712/astrbot_plugin_points`。

## 9. 仓库与发布

AstrBot 市场按「一个仓库根目录一个 `metadata.yaml`」安装，因此：

| 仓库 | 内容 | 版本 |
| --- | --- | --- |
| `zcz712/astrbot_plugin_points` | 积分插件全部代码 | v1.0.2 |
| `zcz712/astrbot_plugin_echo_chamber` | 回声洞（v2.1.x 起的新市场身份） | v2.1.1 |
| `zcz712/astrbot_plugin_echo_cave` | 旧仓库，保留归档 | v2.0.1 |

发布顺序：

1. 先发 `astrbot_plugin_points`；
2. 再发 `astrbot_plugin_echo_chamber`；
3. 两边 README 互相链接，回声洞 README 注明积分插件是可选的收费联动依赖。

版本约束：

- 积分插件：`astrbot_version: ">=4.30.0"`（视图/Web API 需要较新版本）。
- 回声洞 v2：`astrbot_version: ">=4.30.0"`（与积分插件配套，避免旧版本无 API）。

## 10. 测试计划

| 套件 | 覆盖 |
| --- | --- |
| 积分插件 · 签到 | 首签/重复/连续天数/时区/跨会话共享 |
| 积分插件 · 管理指令 | 加/减/设置、可用余额约束、预留保护 |
| 积分插件 · 预留 | 冻结、结算、释放、过期回收、幂等、余额不足、并发 reserve |
| 积分插件 · 持久化 | 原子写、损坏隔离、重启恢复 |
| 积分插件 · 面板 API | 插件检测过滤作者、链接开关、schema 读取、配置保存、secret 不回显、权限拒绝 |
| 回声洞 · 投稿 | 免费模式、积分模式、余额不足、写回声失败释放、结算失败对账 |
| 回声洞 · 审核/抽取 | 原有 61 个用例拆分后保留 |
| 回声洞 · 迁移 | 旧文件同时迁移、ID 不变、重复启动幂等、归档触发条件 |
| 集成 | 两插件同时加载：签到 → 投稿（预留/结算）→ 审核 → 随机 |
| 回归 | 旧版本数据、旧配置、第三方 API 代理 |

测试仍采用现有的「astrbot 模块桩 + 临时目录」方式；面板 API 用直接调用 handler + 假 `request` 上下文测试。

## 11. 风险与回滚

| 风险 | 影响 | 缓解 |
| --- | --- | --- |
| 迁移时序导致用户/回声丢失 | 高 | 两边各自幂等、只读旧文件、同时存在才归档、迁移日志 |
| 预留泄漏（held 未结算） | 中 | TTL 回收 + 启动对账 + 维护页手动释放 |
| 回写失败导致状态不一致 | 中 | 启动对账按预留状态补正 |
| 面板改配置误伤 | 高 | 仅作者命中插件、schema 白名单、类型校验、secret 不回显 |
| 用户不装积分插件 | 低 | 回声洞自动免费模式，README 说明 |
| 第三方 API 断供 | 中 | 回声洞保留代理属性 + `get_points_api` 一个版本 |
| 市场身份变化 | 低 | 回声洞 ID 不变，积分插件新 ID |

回滚方案：

1. 回滚前备份 `plugin_data` 与 `data/config`；
2. 停用积分插件、恢复回声洞 v1.4.2；
3. 旧版本只读旧文件，可正常签到/投稿；
4. 拆分后新增的数据需要手工合并（README 提供字段说明）。

## 12. 实施步骤与工时

| 步骤 | 内容 | 预估 |
| --- | --- | --- |
| 1 | 冻结当前版本，打 `v1.4.2` tag | 0.1 天 |
| 2 | 新建 `astrbot_plugin_points` 骨架、迁移代码与 API | 0.8 天 |
| 3 | 实现预留/结算 + 过期回收 + 对账 | 0.6 天 |
| 4 | 回声洞 v2：删积分代码、接 `points_client`、迁移与归档 | 0.6 天 |
| 5 | 可视化页面（HTML/JS + 面板 API + 配置编辑） | 0.8 天 |
| 6 | 测试拆分与集成、迁移用例 | 0.6 天 |
| 7 | 文档、README、版本、发布 | 0.3 天 |

合计约 **3.5 个工作日**（不含市场审核）。

## 13. 待确认（可选，不阻塞方案）

1. 面板是否也允许编辑**积分插件自己**的配置（目前交给 AstrBot 标准插件配置页）。
2. 回声洞 v2 是否保留第三方 `points_api` 代理（方案默认保留一个版本）。

## 附录 A：关键 JSON 契约

### A.1 面板接口

```json
GET /astrbot_plugin_points/plugins
[
  {
    "name": "astrbot_plugin_echo_cave",
    "display_name": "回声洞",
    "author": "zcz712",
    "version": "2.0.0",
    "activated": true,
    "linked": true,
    "has_config": true
  }
]
```

```json
POST /astrbot_plugin_points/plugins/link
{"name": "astrbot_plugin_echo_cave", "linked": true}
→ {"ok": true}
```

```json
GET /astrbot_plugin_points/plugins/astrbot_plugin_echo_cave/config
{
  "name": "astrbot_plugin_echo_cave",
  "schema": { "submit_cost": {"type": "int", "default": 30, "...": "..."} },
  "values": { "submit_cost": 30, "admin_qq": "" },
  "secrets": { "some_token": true }
}
```

```json
POST /astrbot_plugin_points/plugins/astrbot_plugin_echo_cave/config
{"values": {"submit_cost": 50}}
→ {"saved": true, "needs_reload": false}
```

### A.2 预留

```json
POST body → {
  "id": "echo-9f2c...",
  "user_key": "aiocqhttp:123456",
  "amount": 30,
  "status": "held",
  "created_at": "...",
  "expires_at": "..."
}
```

## 附录 B：页面线框

```text
┌──────────────────────────────────────────────────────────────┐
│ 积分中心                                          [刷新]     │
├──────────────────────────────────────────────────────────────┤
│ 用户 128   总积分 4,520   冻结 30   待结算 1   已链接 1      │
├──────────────────────────────────────────────────────────────┤
│ [插件链接] [已链接配置] [维护]                               │
├──────────────────────────────────────────────────────────────┤
│ 插件                             作者     状态    链接       │
│ 回声洞 astrbot_plugin_echo_cave  zcz712   已启用  [开] 编辑  │
│ 其他插件……                                                   │
└──────────────────────────────────────────────────────────────┘
```

## 附录 C：关键代码骨架（示意，不是最终实现）

### C.1 预留

```python
async def reserve_points(self, user_id, amount, request_id, platform="aiocqhttp", reason="", ttl_seconds=None):
    amount = self._validate_amount(amount)
    key = self.resolve_key(user_id, platform)
    ttl = ttl_seconds or self._default_ttl
    async with self._store.transaction() as data:
        self._expire_locked(data, now=time.time())
        existing = data["reservations"].get(request_id)
        if existing:
            if existing["user_key"] != key or existing["amount"] != amount:
                raise ReservationConflictError(request_id)
            return Reservation(**existing)
        user = user_record(data, key)
        available = user["points"] - user["reserved"]
        if available < amount:
            raise InsufficientPointsError(available=available, required=amount)
        user["reserved"] += amount
        data["reservations"][request_id] = {
            "user_key": key,
            "amount": amount,
            "status": "held",
            "reason": reason,
            "created_at": iso_now(),
            "expires_at": iso_after(ttl),
        }
        return Reservation(...)
```

### C.2 回声洞投稿

```python
async def _submit(self, event, mode):
    ...
    points = await self._points.resolve()
    if points and await points.is_linked(PLUGIN_NAME) and self._require_points():
        request_id = f"echo-{uuid.uuid4().hex}"
        reservation = await points.reserve_points(uid, cost, request_id, reason="echo_submit")
        try:
            echo = await self._store.create(... payment={"mode": "points", "status": "held", "reservation_id": request_id})
        except Exception:
            await points.release_reservation(request_id, reason="echo_write_failed")
            raise
        await points.commit_reservation(request_id)
        await self._store.mark_paid(echo["id"], request_id)
    else:
        echo = await self._store.create(... payment={"mode": "free", "status": "none"})
```

---

**本方案已按上述实现落地；测试见两个插件的 `tests/` 目录。**
