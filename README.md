# Codex Relay

[English](README.en.md) · [版本记录](CHANGELOG.md)

为同一 Codex 工程里的长对话接力和临时分题生成精简交接。支持工程内采集、全文检索、生成记忆提案与手动复核。需要 Python 3.9+ 和 SQLite FTS5。提取记忆会调用已登录的 Codex 模型。自动提取和自动写入默认关闭。仅开启后台提案时，记忆仍需人工复核后应用。

## 新电脑快速安装

[下载 1.0.0rc9 基础版 ZIP](downloads/1.0.0rc9/codex-relay-1.0.0rc9.zip?raw=1) · [中文安装与使用教程](downloads/1.0.0rc9/QUICKSTART-zh.md) · [SHA-256 校验值](downloads/1.0.0rc9/SHA256SUMS.txt)

先准备 Python 和 Codex，再按教程解压安装。需要语义搜索时请看[嵌入模型配置](#配置嵌入模型可选)。ZIP 包含安装脚本、Relay 和工程级 Skill。安装后请在目标工程审核四个 Hook。基础版不含加密迁移依赖。

## 从源码安装与启用

在源码目录使用 `python3 install.py --project "/path/to/workspace" --portable` 安装或升级并初始化指定工程。省略 `--portable` 可只装标准库运行版本。默认安装在 `~/.local/share/codex-relay/venv`，启动器在 `~/.local/bin`，确保该目录位于 PATH。已有 CLI 可在目标工程执行 `relay setup`，一次完成 Hook 和 Skill 安装。只自动更新能识别的旧版原装 Skill，遇到自定义内容时保留原文件。Hook 信任需用户自行确认。

也可以在源码目录通过 `uv tool install .` 或 `pipx install .` 安装 CLI。也可以用 `python3 -m pip install .` 安装到已激活的独立虚拟环境。目录中保留了 `python3 relay.py` 入口。全局安装 CLI 不会注册全局 Hook。

在目标 Codex 工程根目录运行以下命令。

```sh
relay init
relay install-skill
relay status --check
```

1. `init` 创建 `.codex-relay/config.json` 并合并工程内的 `.codex/hooks.json`。其他工具的 Hook 会保留。Relay 使用绝对路径，换电脑或移动目录后请重新初始化。共享工程时注意 Hook 文件里含本机路径。
2. 在支持该入口的桌面端查看 Settings → Hooks，或用 Codex CLI 在同一工程输入 `/hooks`，检查四个指向 `relay --project ... _capture` 的事件并信任。新定义或发生更改的定义可能需要再次审核。详见 [Codex Hook 信任说明](https://learn.chatgpt.com/docs/hooks)。
3. 重新打开工程会话。`relay status` 显示配置与最近一次采集，不代表已获信任。`relay status --check` 临时启动本机 Codex App Server 调用 `hooks/list`，核对检测数量、信任状态和警告，不申请信任、不调用模型。确认真实消息入库还要查看 last_capture 以及实际检索结果。
4. `relay disable` 移除本工程中未被手改的 Relay 事件，并保留任务数据。`relay enable` 恢复配置。卸载 CLI 前先对各启用工程执行 disable，再通过原安装工具卸载。

启用后，UserPromptSubmit、Stop、PreCompact、SessionEnd 在本地按当前 session_id 导入已落盘的完整消息行。兼容本机 Codex CLI 0.147.0，使用 3 秒超时的同步 Hook，不在回调中提取记忆。若回调发生时消息还没写完、文件很大超时或历史暂不可用，下次导入会从上次成功位置继续。没有 transcript_path 时，仅在本机能按 session_id 找到唯一记录且会话和工程校验通过时补采。关闭自动采集不会禁用手工命令。

在 Codex 对话内可运行 `relay sync`，依据 CODEX_THREAD_ID 定位当前工程会话，显式补采并输出新增消息数。普通终端可使用 `relay ingest /path/to/rollout.jsonl`。未绑定的聊天各自建库。执行 `relay resume` 后，当前聊天的采集和查询默认跟随原任务。评审和交接前先完成补采。

## 本机记忆库

在已启用 Relay 的工程里运行 `relay ui`，浏览器会自动打开。再次打开同一工程会复用正在运行的服务。需要手动打开时用 `relay ui --no-open`，端口可用 `--port 8765` 指定。`relay --task TASK_ID ui` 选择初始任务，仍可在左栏切换本工程的其他任务。

**关闭服务**可直接点击右上角「关闭服务」并确认。在同一工程的任意终端运行 `relay ui --stop` 也能关闭，或在首次启动的终端按 Ctrl+C。这些操作会断开该工程的所有记忆库标签页，保留任务数据和采集配置。

**升级后**，如果新页面提示服务版本不一致，请先保存其他标签页的编辑，关闭服务再运行 `relay ui`。仅刷新页面会继续使用原先运行的服务。

正常关闭最后一个标签页后，服务会等待 15 秒再释放端口。其他标签页还开着或在此期间刷新页面，服务会继续运行。浏览器异常退出或标签页长时间被冻结时，服务在最后一次心跳约 5 分钟后退出。`--no-open` 会持续等待首次连接。

- **全部记忆**包括交接摘要里通常省略的细节。按 `/` 搜索内容、标识或引文。点击记忆可核对原文和相邻消息。旁支继承的记录可能只保留引用片段。锁定某条记忆后，本任务的提案和旁支合并都不能改写或删除它。需要修改时先解锁。加密备份会保留锁定状态。
- **原始对话**支持按聊天、角色、待整理状态和关键词筛选已采集的消息。接力后的两个聊天可以共享同一份任务记忆。
- **提案审核**可逐项接受或拒绝，新增和更新项可修改记忆正文。请核对原引文能否支持修改后的表述。提交审核仅写入选中项，**整批消息都会标为已整理**，包括被拒绝的条目和未引用的消息。若要保留整批消息重新整理，请丢弃提案。审核期间有新消息或锁定状态变化时，请刷新后重新核对。
- **自动化**可分别管理整个工程的自动提取、所选任务主线聊天的自动写入和自动向量化。三项默认关闭。启用聊天级功能前，先在该聊天运行 `relay sync`。更换主线聊天后，需重新授权聊天级功能。
- **旁支关系**显示上级、当前任务、直接旁支和继承的记忆标识。点击任务继续查看，可从聊天列表回到原文。

服务仅监听 127.0.0.1。打开链接包含本次运行的临时访问令牌，请勿转发。浏览器使用标签页会话存储。为复用端口，本机用户临时目录也会保存当前端口和令牌，正常退出时会清除这份记录。界面读取工程内的 SQLite 数据，手动刷新获取更新。常见密钥格式会被遮盖，原文仍可能包含敏感信息，请谨慎分享截图。

## 检查当前对话有没有漏采

在原对话中执行 `relay status --check`。工程级 `last_capture` 可能来自另一个聊天。`current_chat` 只读核对当前对话的本地记录和对应任务库。默认任务的 `relay draft status` 也显示这项检查。

| 字段 | 含义 |
|---|---|
| `missing` | 当前聊天已写入原始文件、还未导入的可识别消息数 |
| `missing_user_messages` | 上述消息中用户消息的数量 |
| `pending_review` | 已经导入该任务、仍待审阅的消息数 |
| `state` | `current` 已追上完整记录，`behind` 有缺口，`incomplete` 尾行未写完，`unavailable` 无法核验，`no_current_chat` 缺少会话 ID |

例如 `pending_review=0`、`missing_user_messages=1` 表示还有一条用户消息未入库。先执行 `relay sync`，再核对 `relay pending`。检查仅覆盖读取时已落盘、解析器支持的文本，无法证明 Hook 始终在线。

### 接力后继续在旧窗口工作

同一任务只有一个主线聊天。接力成功后，旧窗口的后续用户和助手文本保存为**交接后补充**。可以在原窗口继续运行 `relay sync` 和 `relay search "关键词"`，不用切回主线。记忆库「原始对话」可按「交接后补充」筛选，顶部的补充数量也可直接点击。

- `relay gaps` 逐个核对当前任务的关联聊天，分别报告主线和已交接窗口的缺口。普通终端可用 `relay --task TASK_ID gaps`。也可在记忆库的「原始对话」点击「检查采集缺口」。
- `relay gaps --repair` 或「补采缺失原文」仅索引完整行，不主动调用模型。主线新增消息进入正常待整理队列。旧窗口的补充单独保存，不进入正式记忆、自动提案、向量化、工具索引或加密迁移包。重复补采不会重复入库。源文件无法定位、旧前缀变化或工程归属不符时会跳过对应聊天并报告，尾行未落盘可稍后重试。
- 需要把旧窗口的某条补充纳入主线时，先核对消息全文和编号。搜索结果包含 `followup_id`，界面显示「交接后补充 #编号」。仅在当前任务的主线聊天运行 `relay include-followups 3 5`，把示例编号替换为确认过的编号。选中的是整条消息，包括批注引用。此操作只加入主线待整理队列，不直接改写记忆。之后适用主线的提案、手动向量化和备份范围。

## 桌面端使用

`relay install-skill` 把随包提供的 Skill 复制到当前工程的 `.agents/skills/codex-relay/`。已存在的同名文件如有改动则停止安装，升级时先备份。安装后重新打开工程或新建聊天。例如：

- 「用 $codex-relay 查一下我们当初为什么选这个方案，给我原话。」
- 「用 $codex-relay 检查待审阅消息，准备接力到新对话。」
- 「用 $codex-relay 单独开个对话讨论索引，只继承相关约束。」

Skill 让 Codex 调用本地命令，无法代替 Hook 信任。只有用户明确请求且桌面端提供创建聊天工具时，Skill 才会尝试打开新聊天。也可以手动开空白聊天，给出快照绝对路径并要求接手。请勿在需要保留独立历史的旧聊天中接手。

## 在桌面端接力到新聊天

在开启 Relay 且已安装工程 Skill 的原聊天中说「用 $codex-relay 把当前工作接力到同一工程的新聊天，继续未完成的任务」。Skill 调用本机 CLI 核对交接，在用户明确要求新开聊天且桌面端具备创建工具时打开新窗口。CLI 本身不控制桌面窗口。没有创建工具时，把返回的 `prompt` 原样作为同一工程新聊天的首条消息。

| 操作 | 执行位置 | 效果 |
|---|---|---|
| `relay transfer` | 原聊天 | 本地补采并检查审阅进度。就绪时生成完整快照、一次性接力码和开场提示 |
| `relay transfer --start-review` | 原聊天 | 允许将一批待审阅消息、部分前文和当前记忆发给 Codex 生成提案，可能消耗额度 |
| `relay accept CODE` | 同工程新聊天 | 核对两端记录及快照后接管。手动接管用完整开场提示，桌面端自动建聊时核对来源聊天和完整委派内容 |
| `relay transfer --status` | 两端均可 | 只读查询接力状态，不输出接力码。原聊天显示 `handed_off` 才说明接管完成 |
| `relay transfer --cancel` | 原聊天 | 撤销尚未接管的接力码和本次审阅边界，保留历史、快照与提案 |

**待审阅时**，`state=pending` 不会给出接力码。`action=review` 表示需审阅下一批。`wait` 表示等待独立任务。`inspect` 或 `repair` 时用 `relay draft show` 核对提案和引文。`retry` 时先排查失败原因。按下方步骤复核应用后再执行 `relay transfer`，直至 `state=ready`。普通 `transfer` 不调用模型、不自动确认提案。

**审阅范围**以首次准备时已入库的位置为准。整理期间追加的助手消息会保留在任务库，接力命令用 `pending_assistant` 报告数量，接管后用 `relay pending` 查阅。新用户消息会扩大审阅范围。接管前再次读取原聊天的已落盘文本，发现新增用户输入、记录不完整、快照修改或审阅位置改变时停止，需回原聊天重新准备。无法覆盖尚未落盘的内容、工具结果、图片或附件。

**接力码**有效期 30 分钟，限同一工程使用一次。请勿分享开场提示。重复准备同一份交接会复用尚未过期的码。停用工程会撤销待接管的码。接力成功后，新聊天默认读写原任务，旧聊天后续文本仅写入本地补充区。新聊天不会继承原聊天的按聊天自动写入或向量化设置。工程级后台提案仍按工程配置运行。开新聊天和接管任务是两步，`issued` 仅表示已生成接力码。

## 后台提案

```sh
relay auto status
relay auto on --min-chars 20000
relay auto off
```

开启后，本工程的 Stop 回调会检查当前任务已入库、尚未审阅的用户和助手消息字符数。达到阈值后启动一次独立进程，每次只生成一个批次。它会发送该批文本、部分前文和当前记忆给 Codex，消耗额度。只在允许提交这些内容的工程开启。关闭后不再触发新任务，已开始的模型请求可能继续。没有常驻服务。

例如，想在长聊天中提前提取可运行 `relay auto on --min-chars 20000 --every-turns 5 --on-change --before-compact`。以下条件满足任一项即可尝试生成提案。

- Stop 时，待整理正文达到 20000 字符，或用户消息达到 5 条。一条消息含多条批注也只计一次。`--every-turns 0` 关闭按用户消息数触发。
- Stop 时，下一批用户输入命中本地更正或决策等规则。可用 `relay draft audit` 检查命中情况。
- 收到 PreCompact 时已有待整理消息。Hook 只启动后台进程，无法保证在压缩开始前完成提取。已在运行或等待审核的提案不会重复生成。

再次执行 `relay auto on` 会清除这三种额外触发条件，保留上次的字符阈值。Hook 未信任时可从桌面对话或 CLI 显式启动。

```sh
relay sync
relay draft start
relay draft status
relay draft show
# 核对引文、用户要求、未引用原话和验证范围后，替换 TICKET
relay draft apply TICKET
# 或放弃该提案，待审阅进度不变
# relay draft discard TICKET
```

- `running` 期间新增消息留在后续批次。五分钟未返回标为 `expired`，可重新启动。过期任务的结果不能覆盖新任务。
- `ready` 表示通过格式、来源和引文校验，语义仍需复核。未引用预览每条最多 160 字，完整上下文用 `relay pending`。可将 show 输出中的 proposal 对象单独保存为私有文件，人工修订后用 `relay apply FILE`。
- `invalid` 不允许直接应用。`relay draft show` 的 `validation_error` 指明首个校验错误。遇到 `UPDATE` 的键不存在时，先用 `relay list` 核对是否写错已有键。确认属于新事项后才改为 `ADD`。修订后仍需通过整批校验。`failed` 只记录错误类型，需手动重试。应用或丢弃后下一批可手动启动。不要为了推进进度而跳过未读消息。

### 识别改口和检查遗漏

`relay draft audit` 在本地扫描下一批已入库消息，输出每条用户输入的来源编号、意图提示和是否带引用。它不生成提案、不调用模型、不写入记忆。需要核对原文时用 `relay pending`。例如“如果存储方案改用数据库呢？”标为提问，“存储方案改用数据库”标为更正。判断只看用户写的文字，批注所选段落不算用户表态。

确认允许把本工程待审阅内容发给 Codex 后，可用 `relay auto on --on-change`。这会在原来的字符阈值之外增加一个触发条件。Stop 时如果下一批含有更正、撤回、约束、决定或简短确认，可提前生成提案。`audit` 的 `trigger` 只表示命中这条规则。已有待处理提案时不会启动第二个。再次执行 `relay auto on` 恢复只按字符数触发。`relay auto off` 关闭后台提案并使自动写入授权失效。

查看 `relay draft show` 的 `review`：

| 字段 | 含义 |
|---|---|
| `inputs` | 本批用户输入的来源、意图提示和引用标记 |
| `changes` | 每项修改的旧值、新值、来源和需要核对的原因 |
| `reasons` | 整批风险，例如未引用的用户消息或助手进展、空提案 |
| `eligible` | 内容是否通过本地保守规则。仍须核对授权、聊天和最新消息 |
| `hold` | 保留待审阅的原因，例如 `before_opt_in`、`newer_messages`、`needs_review` |

### 可选的自动写入

自动写入默认关闭。先核对工程级后台提案的数据范围，再在目标聊天里单独开启。检查状态和关闭不会启动模型。

```sh
relay auto status
relay auto-apply status
# 已开启后台提案且确认允许后续自动写入时，在目标聊天执行
relay sync
relay auto-apply on
# 检查上次写入位置和已写批次数
relay draft status
# 随时关闭此任务的自动写入
relay auto-apply off
```

- 自动写入只适用于开启之后、同一聊天的后台提案。开启前尚未审阅的消息和手动提案仍须复核。普通终端可用 `relay --task ID auto-apply off` 关闭。停用工程或接力后，新聊天需要重新授权。
- 只放行很窄的中文单句格式。例如用户说“存储方案采用文件”，后来又说“存储方案改用数据库”，两次均按原句写入，第二次须复用原 key 且主体与类型一致。允许同批新增逐字引用的简短助手进展，仍标为待核实的对话报告。没有用户原话时不自动写入。
- 问句、设想、指代不明的“可以”、批注、删除、跨类型更新、同一主题的冲突、遗漏用户输入、未引用的非简短助手回复和空提案都需要复核。一项存疑就保留整批。生成期间若有其他消息入库，也保留整批。手工应用前核对后续消息，必要时丢弃旧提案重新生成。
- 自动写入在本地事务中复核当前提案、证据和权限，一起更新记忆与审阅进度。旧值不进入当前交接，历史对话仍可查。规则无法证明所有语义均正确，也无法检查尚未入库的更正。重要任务可保持手动复核。上述开关与硅基流动向量化各自独立。

## 手动快照交接和分题

```sh
# 在原聊天中完成补采和审阅后
relay snapshot
# 只输出指定事项，替换为实际的 key
relay snapshot --only project.goal storage.choice
# 只读检查完整快照，无需接管任务
relay preview /absolute/path/to/handoff-xxxxxxxxxxxxxxxxxxxx.md
# 用户明确要求接管时，才在新聊天中执行
relay resume /absolute/path/to/handoff-xxxxxxxxxxxxxxxxxxxx.md
```

启用工程后，从当前对话执行 `snapshot` 或 `handoff` 时默认先补采。发现新增消息时，先入库并等待审阅，不自动调用模型。找不到唯一会话、工程不匹配、旧文件被改写或尾行尚未写完时暂停导出。显式 `--task`、旧版数据库或停用工程的导出只读取已有索引，需自行确认补采范围。

快照按内容命名，已有文件不会被覆盖。只要还有未审阅记录，新快照就会被阻止。`preview` 和 `resume` 都会核对工程、文件和当前交接正文。两者返回已审阅位置 `reviewed`、已入库但未审阅的消息总数 `pending_after_snapshot` 及其中的用户消息数 `pending_user_messages`。这些数字不覆盖未采集的对话。若有新的已入库用户消息，向新窗口绑定时会拒绝接管。先在原聊天核对要求并更新交接。手动路径不会重新读取原聊天实时文件，桌面端优先使用接力码。

`preview` 以只读方式打开任务库，无需当前聊天 ID，不改变绑定。`resume` 会让旧聊天后续文本仅写入本地补充区，仍可用显式 `--task` 读取。分题只在新聊天读取 topic 文件，不能用于绑定，也不会自动回写主线。多个聊天共享同一目录的代码改动。

## 四层记忆怎么放

工程决定适用的工作规则，任务决定有哪些对话可以共享。两个任务即使在同一工程中，也各用一份数据库。

| 层 | 作用 | 当前实现 | 新对话如何使用 |
| --- | --- | --- | --- |
| L1 工程规则 | 开发规范、命令、固定约束 | 工程中已有的 AGENTS.md | 沿用工程规则，Relay 不修改或重复抄录 |
| L2 交接摘要 | 当前目标、约束、已确认方案、进度、疑问、下一步 | 从当前条目生成 HANDOFF.md | 接力时只带这份，默认上限 2000 字符 |
| L3 当前知识 | 各事项的当前值、理由、证据定位 | 任务库 memory 表，list 和 show | 按 key 查。detail 默认不进摘要，原要求被明确替代后只留新值 |
| L4 原始记录 | 回看当时说了什么 | 原始 JSONL 在 Codex 中，任务库保留已导入的消息文本和检索索引 | 需要核实时用 search 或 show。索引只负责定位 |

L2 是 L3 的一次快照。更新 L3 后应重新生成。L3 按 key 覆盖时不维护历史版本，L4 仍可检索旧讨论。已经导出的摘要和提案不会随之自动删除。不要把旧摘要当作最新状态。

## 工程内存储

init 默认将工作目录作为工程根，其他命令优先使用最近一个已初始化的上级工程（含当前目录），找不到时使用工作目录。指定其他工程时使用 `--project /path/to/workspace`。程序不会根据 Git 仓库、同名目录或最近活跃的聊天猜测工程。

```text
<工程>/
├── AGENTS.md
├── .agents/skills/codex-relay/
├── .codex/hooks.json
└── .codex-relay/
    ├── config.json
    ├── bindings.sqlite
    ├── .gitignore
    └── tasks/
        ├── <首个对话 ID>/
        │   ├── messages.sqlite
        │   ├── proposal.json
        │   └── HANDOFF.md
        └── <另一个对话 ID>/
            └── messages.sqlite
```

- 导入时默认以原始会话的 session_meta.id 作为任务名。再次导入同一会话会增量更新，其他会话各自建库。
- 查询、审阅、交接默认使用环境变量 CODEX_THREAD_ID。普通终端中没有该变量时，明确传入 `--task`。不会回退到用户主目录或其他会话。
- 执行 resume 后，任务关联保存在工程的 bindings.sqlite 中。分题默认沿用新窗口自己的 ID。任务名也可以是自定义的小写英文、数字、连字符和下划线组合。显式使用同一个名字会共享任务库。
- 初始化时在私有目录中生成忽略全部内容的 .gitignore。它不能阻止强制提交、已跟踪文件更新、目录同步或本机读取。删除工程前请单独备份私有目录，尤其注意清理忽略文件的 Git 命令。
- 兼容旧版 `relay.py DATABASE command`。旧库不会自动移动或合并。原始会话文件仍由 Codex 管理。

## 兼容旧版的手动工作流

在工程根目录执行。示例使用 POSIX shell。替换会话路径和导入时打印的任务 ID。

```sh
relay ingest /path/to/rollout.jsonl
id=replace-with-session-id
task=".codex-relay/tasks/$id"
relay --task "$id" search '记忆 生成' --role user
relay --task "$id" pending
# 下一步会把本批消息、部分前文和当前知识发给 Codex 模型，可能消耗额度
relay --task "$id" review
cat "$task/proposal.json"
# 核对提案，必要时手工修订 operations，保留 batch 和 through
relay --task "$id" apply
relay --task "$id" list
relay --task "$id" handoff -o

# 后续批次或接力的新聊天显式沿用原任务
relay --task "$id" ingest /path/to/next-rollout.jsonl
relay --task "$id" review "$task/02.json"
# 核实第二批提案后再应用
relay --task "$id" apply "$task/02.json"
relay --task "$id" handoff -o "$task/HANDOFF-02.md"
```

review 会列出提案未引用的用户消息或批注编号，方便对照 pending 查漏。未引用不一定代表遗漏。原文校验失败时仍保留提案供核对，修正后再 apply。

每个提案最多 100 条消息，按约 32000 个原文字符分批，单条超长消息独占一批，极端情况下仍可能超出模型窗口。重复 review 和 apply，逐批使用新文件名，直到 review 输出 Up to date。提案和交接文件均拒绝覆盖。旧提案、跨库提案和缺少逐字证据的提案会被拒绝。审阅期间新增记录留给下一批。尚有未审阅消息或超过预算时交接命令会报错。进度仅针对已导入消息，不代表已读到原会话的实时末尾。

在原工程打开空白聊天，指明本次 HANDOFF.md 的路径，要求先读交接、核对工作区，再按需查出处。新聊天后续可导入同一任务库。旧聊天补采用 `relay sync`，不需要手工导入整个文件。在另一台设备阅读交接摘要无需复制数据库，但无法凭摘要回查原话。

## 按需查证和分题

从 list 或摘要中选取实际的 key。show 返回该项引文、来源会话和行号，以及对应原文或批注。分题时只导出相关条目，必要约束也要选入。下例 key 仅用于演示。

```sh
relay --task "$id" show storage.choice
relay --task "$id" handoff --only project.goal storage.choice -o "$task/topic.md"
```

手动主题快照只筛选交接文本。如需回查与选择性合并，请使用以下旁支流程。

## 旁支讨论与结论合并

在主聊天说「用 $codex-relay 新开一个旁支，只讨论缓存选择，保留相关约束」。Skill 先同步消息，再核对现行记忆。也可以手动操作。

```sh
relay branch suggest '缓存 选型'
relay list
relay branch start --only project.goal storage.choice --topic "比较缓存方案"
```

`suggest` 只做本地字符匹配，单独列出目标和约束供核对。将示例 key 换成真实条目。只继承明确选择的已审阅内容，`pending` 大于零时检查尚未入库或未审阅的要求。可用 `--topic` 写入单行讨论目标，最多 200 字，不含尖括号。将返回的 `prompt` 原样作为同一工程新聊天的首条消息。桌面端自动建聊时校验发起聊天及完整提示，勿另行追加主题。新聊天执行 `relay branch join CODE`。邀请有效期 30 分钟，只能使用一次。期间所选记忆如有变化，需重新生成。主聊天保持可用。

- `relay branch info` 显示父任务、继承的 key 和直接子任务。旁支的 `relay list` 和 `relay show KEY` 只显示自己的记忆和引文。`relay branch lookup KEY` 按创建时的引用定位父任务证据，可能包含同一段原文中的其他内容。没有选中的 key 不能用此命令回查。
- 旁支默认不复制主聊天历史和向量。任务之间共享代码文件及本机账户权限。显式使用 `--task` 仍可读取同工程其他任务，分题不提供操作系统级访问控制。
- 在旁支中完成同步与审阅，回到主线查看差异。下面的 CHILD、KEY 和 REVISION 均替换成实际值。

```sh
relay branch merge CHILD
relay branch merge CHILD --only KEY
# 明确同意所选内容后，使用上一步返回的 revision
relay branch merge CHILD --only KEY --apply REVISION
```

预览会列出分题时的基准、主线当前值及旁支提议。可只选择一部分合并，旁支删除不传播。双方改了同一项时默认拒绝，只有已核对差异并明确决定保留旁支版本后才追加 `--prefer-branch`。新消息、未处理提案、未审阅的旁支记录或过期预览会阻止写入。主线有待审阅消息时先检查这些消息，合并不会推进审阅游标。合并后保留来源聊天、原始行号和引文。

## 完整性检查、工具记录和代码状态

```sh
relay doctor
relay checkpoint --repo /path/to/workspace/repo
relay trace index
relay trace search '测试'
```

- `doctor` 检查数据库、关键词索引中缺失的消息、当前引文、提案状态、当前聊天漏采和已登记仓库的变化。显式指定 `--task` 时不推测对应的实时聊天。发现缺口先运行 `relay sync`，然后核对原话。待审阅数量与漏采数量分别报告。
- `checkpoint` 记录工程内某个 Git 仓库当前 HEAD、分支、变动文件名、工作区指纹和审阅位置。每个仓库保留最近一次。再次执行 `doctor` 检查漂移。工作区检查会读取已修改和未跟踪的普通文件，不保留代码正文。检测到变化时需要重新核对记忆与代码，检查通过也不证明业务结论正确。
- 工具索引默认关闭。`trace index` 单次增量读取当前聊天已落盘的调用、输出和图片或附件引用。`trace on` 包含当前已有记录，并在之后采集时追加，`trace off` 停止追加，`trace clear` 删除当前聊天的索引记录。限定为受支持的 response_item 格式，每段只存前 8192 字符，内嵌图片只留标记，不读取附件文件。搜索范围是当前任务，输出最多 20 条。索引独立于记忆提取、向量上传和迁移包。命令和输出仍可能包含隐私，只在允许留存的工程开启。

## 跨设备迁移

需安装 portable 扩展。在私有终端中运行，使用至少 12 个字符的独立口令。不要在聊天或命令参数中提供口令。无人值守时可为单次进程设置 `RELAY_BACKUP_PASSWORD`，用后清除。

```sh
# 原设备先在聊天中 sync，确认任务编号及待审阅数量，再在私有终端执行
relay --task TASK backup task.relaypack
# 在目标设备初始化的工程中，以全新任务名恢复
relay restore task.relaypack --as imported
relay --task imported doctor
relay --task imported list
relay --task imported snapshot
```

单任务包使用 scrypt 和 AES-GCM。包与口令请分开传递。包包含入库消息、当前记忆、引用证据、审阅位置和缓存向量。还原时重建全文索引，使用独立任务身份。不会恢复会话绑定、自动开关、凭据配置、工作草稿、工具索引、Git 检查点、旁支关系、附件文件或原始 JSONL。历史消息本身仍可能有敏感文本。只从可信来源恢复。包内数据上限 256 MiB，需有足够内存和支持硬链接的本地文件系统。不会覆盖已有任务或备份。口令遗失无法恢复。

如果有待审核记录，先完成审核再生成快照。目标设备上从新聊天明确要求 `relay resume` 该快照的绝对路径即可接管。两台设备不会自动同步后续修改，避免同时编辑同一任务。

## 配置嵌入模型（可选）

只使用采集、接力、记忆提案和关键词搜索时可以跳过。嵌入模型用于把文本转成向量，帮助找出用词不同但含义相近的原话。记忆提案仍由 Codex 生成。以下命令均在目标工程目录运行。

### 保存工程默认模型

在记忆库的「自动化 → 嵌入模型」选择模型，点击「保存默认模型」并确认。还没有聊天时也可以用命令行。

```sh
relay embedding status
relay embedding set --model Qwen/Qwen3-Embedding-4B
```

安装或执行 `relay setup` 会在工程中创建 `.codex-relay/embedding.json`，保留已有设置。旧工程没有文件时默认使用 4B，执行上面的 set 命令即可生成。文件只支持以下两个字段。

```json
{
  "provider": "siliconflow",
  "model": "Qwen/Qwen3-Embedding-4B"
}
```

也可选 `Qwen/Qwen3-Embedding-8B`、`Qwen/Qwen3-Embedding-0.6B`、`BAAI/bge-m3`。Relay 按 1024 维处理，固定请求硅基流动。保存设置不发请求，不会开启任何自动化。

- `relay embed`、`relay search --hybrid` 和新开启的 `relay auto-embed on` 使用工程默认值。命令中的 `--model` 优先。界面下方「自动向量化」的选择器用于当前预览或该次授权。
- 索引按模型隔离，换模型后覆盖率可能从零开始。切回原模型即可复用旧向量。已开启自动向量化的聊天继续使用授权时的模型。想切换时，先关闭并核对范围，再重新开启。重新开启只处理之后的新增消息。

### 在本机提供 API 密钥

在[硅基流动控制台](https://cloud.siliconflow.cn/account/ak)创建 API 密钥，参见[官方快速上手](https://docs.siliconflow.cn/docs/userguide/quickstart)。Relay 从环境变量 `SILICONFLOW_API_KEY` 读取。请在自己的终端里按提示粘贴，不要把真实值写进 JSON、聊天、Hook、命令参数或 Git。下列方法只对当前终端和继承它环境的进程生效。每次新开终端需重新设置。

macOS 默认 zsh，逐行执行。运行第一行后，粘贴密钥并回车，输入时不回显。

```zsh
read -rs 'SILICONFLOW_API_KEY?SiliconFlow API Key: '
echo
export SILICONFLOW_API_KEY
relay embedding status
```

Windows PowerShell，先运行第一行并按提示输入。

```powershell
$secret = Read-Host "SiliconFlow API Key" -AsSecureString
$env:SILICONFLOW_API_KEY = [System.Net.NetworkCredential]::new("", $secret).Password
Remove-Variable secret
relay embedding status
```

`key_present: true` 只表示当前进程能读到非空值。需要联网验证时，运行下面这条命令。它只发送固定测试短语 `Codex Relay embedding check`，可能计费，不读取聊天、不写入索引。成功时显示 `verified: true`。

```sh
relay embedding test --send
```

### 确认哪个进程能用密钥

| 想做什么 | 在哪里配置和验证 |
| --- | --- |
| 补齐历史向量 | 保存其他标签页的编辑，关闭旧服务。在已设置密钥的终端启动 `relay ui`。在「自动化」查看密钥状态，点击「预览缺失片段」，逐条勾选并确认发送。单纯预览不联网。 |
| 混合搜索 | 确认同一模型已有索引。在能读取密钥的工程终端使用 `relay --task TASK_ID search "检索词" --hybrid`，将 TASK_ID 替换为目标任务编号。查询文本可能外发。 |
| 后台向量化 | 需让启动 Codex 的环境向采集 Hook 提供密钥。已打开的桌面应用不会因另一个终端设置变量而更新。可在已设置变量的终端启动 `codex`，完成一个回合后查看 `relay embedding status` 的 `last_hook_key_present`。这是本工程最近一次采集的记录，可能来自别的聊天，null 表示暂无记录。仅在确认目标聊天允许发送后，才在「自动化」里开启。 |

密钥状态只显示是否存在。记忆库进程能读取密钥不代表桌面 Hook 也能读取。若只需手动补齐，保持自动向量化关闭即可。结束后关闭使用该变量的进程，再执行 macOS 的 `unset SILICONFLOW_API_KEY` 或 PowerShell 的 `Remove-Item Env:SILICONFLOW_API_KEY` 清除当前终端的值。

## 硅基流动语义检索（可选）

普通 `relay search` 和生成快照均不调用硅基流动。采集 Hook 默认只在本地建索引，后台向量化需按聊天单独开启。查询前先检查当前任务和允许外发的内容。只给需要联网的进程提供环境变量 `SILICONFLOW_API_KEY`，不要把密钥放进仓库、聊天或命令行参数。

```sh
# 只统计当前任务已入库的用户消息，无网络请求
relay embed --role user --limit 64
# 确认允许发送后，向硅基流动发送最多 64 个尚未缓存的片段
relay embed --role user --limit 64 --send
# 有对应向量时仅发送查询文本和检索指令，在本机排序
relay search '用户当初为什么要求放弃这个选项' --hybrid
# 只用本地关键词，优先展示可能相关的发言人
relay search '测试 结果' --role auto
```

- 不指定角色会处理当前任务中的用户和助手消息。用户批注可能包含被引用的助手文字。角色过滤不构成保密边界。外部服务可能计费。新入库文本及向量输入遮蔽部分常见密钥格式，无法自动识别所有敏感信息，不修改原始会话文件或清理旧数据库。
- 默认使用 `Qwen/Qwen3-Embedding-4B`，1024 维。可在建库和检索时同时指定 `--model` 选择同系列 8B、0.6B 或 `BAAI/bge-m3`。不同模型的向量分开存放。已有 8B 索引可继续用 `--model Qwen/Qwen3-Embedding-8B` 检索。接口参数参见[硅基流动文档](https://api-docs.siliconflow.cn/docs/api/embeddings-post)。
- 每段正文最多 800 字符，相邻段重叠 80 字符，批注额外附最多 200 字符引用。每批最多 8 段。成功的批次保存在任务 SQLite 中，相同内容只编码一次。重复运行直到 `remaining` 为 0。只覆盖已导入且能解析的文字。手动建库和检索均不会开启后台发送。
- 混合搜索用余弦相似度遍历本地向量，按原始消息或批注去重，用倒数排名融合合并关键词与向量结果。`via` 标明命中渠道。索引不完整时提示缺口。未建库、密钥缺失或 API 失败时提示原因并回退到本地关键词检索。检索相似性不代表用户已确认该观点。
- 可用 `python3 -B bench_embeddings.py --send` 对比四个模型。加上 `--project-cases` 测试 16 道含相似干扰项的项目问题。该脚本仅发送内置合成样本，可能产生费用。指标只反映样本上的纯向量检索效果。核对决策时请查看多个候选、来源行号及 `relay show KEY` 中的当前结论，避免把旧提案当作现行要求。

### 按提问优先查找证据

`search --hybrid` 默认使用 `--role auto`。本地规则根据中英文问法判断优先查哪一方。查需求、原话与纠正优先用户，查测试、进度和实验结果优先助手。对两个角色分别排序，默认十条结果中前五个位置优先给目标角色，另一方补充证据。只请求一次查询向量。推断不明确时混合排序。输出的 `preferred_role` 是排序提示，`role` 才是消息作者。

用 `--role user` 或 `--role assistant` 严格限定发言人，`--role all` 恢复混排。普通关键词搜索默认混排，加 `--role auto` 可离线调整顺序，仍需匹配所有关键词。查用户决定时需复核引文和后续变更。

### 在记忆库补齐历史向量

在「自动化」中选择角色和模型，查看本任务主线历史中已缓存的去重片段占比。查看覆盖率和「预览缺失片段」均在本机完成。每页最多 8 个片段，默认全部不选。逐条核对正文，勾选后确认才会把本页所选正文发给硅基流动，可能计费。启动 `relay ui` 的进程需能读取 `SILICONFLOW_API_KEY`。手动补齐不会开启自动向量化。

交接后补充在纳入主线前不参与统计。预览会跳过命中常见敏感信息规则的整条消息，所以可选数量可能小于缺失数量。过滤无法识别所有隐私内容。涉及保密信息时请勿发送。

### 当前聊天的后台向量化

默认关闭，与 `relay auto` 的记忆提案独立。只有明确允许把后续消息交给硅基流动处理时才开启。启动 Codex 的环境需能向 Hook 提供 `SILICONFLOW_API_KEY`。不要在 Hook 定义、配置文件或聊天中保存密钥。

```sh
relay auto-embed status
# 在目标聊天内核对并同步已有记录，历史消息留在本机
relay sync
# 确认外发范围后选择 user、assistant 或 all
relay auto-embed on --role user --send
# 失败或过期后，排查原因再允许下次 Stop 重试
relay auto-embed retry
# 取消后续自动发送，保留本地向量
relay auto-embed off
```

- 开启时要求会话记录完整且已入库，记录当前行号和任务历史片段的指纹。仅处理此后当前聊天新增的指定角色消息。后台跳过历史片段的完全相同副本和已缓存的向量。改写、摘录、放进新引用的旧内容仍可能被发送。手动 `embed --send` 单独授权，范围可包含历史记录。
- 后台会整条跳过检测到的常见密钥、邮箱标记、网址、部分本机路径和长数字等，包括解码后的批注和引用。过滤会漏判和误判，无法识别所有个人、业务或公司信息。涉及保密内容时保持关闭。
- 每次 Stop 最多启动一个后台批次，最多发送 8 个片段。积压和超长消息留到后续 Stop，持续无新回合时不会主动排空。`pending_messages` 统计尚未检查的消息（含不匹配的角色），`added` 统计新增向量，`skipped_messages` 统计过滤或解析失败的消息。
- 失败或超过 120 秒暂停，错误仅记录类型。`MissingKey` 表示后台环境中没有密钥。关闭后已发出的请求可能完成。停用工程或接力到新聊天后须重新开启。变更范围需先关闭再开启，重新开启前积压的消息留在本地。普通终端可以用 `--task ID auto-embed status` 或 `--task ID auto-embed off`，开启和重试须在当前聊天操作。

## 验证与边界

```sh
python3 -B -m unittest -v
python3 -B bench.py
```

请在源码目录执行测试。测试与基准使用合成数据，不访问模型。自动检查覆盖引用归属、原文匹配、按键覆盖、批次重放和中断恢复等。程序无法判断模型是否正确理解否定、假设、同意范围，或是否漏掉关键信息。应用前应复核提案。手工应用空 operations 也会将整批标记为已审阅。

数据库、提案、交接和命令输出可能含敏感明文。仅导入和处理允许用于该任务、允许发送至对应模型的数据。review 和后台提取使用临时工作目录和只读沙箱，忽略用户 config.toml，沿用 CLI 登录状态，并禁用若干工具和 Hook。它不会实现自动脱敏或保障完全离线。脚本不会修改全局配置。

再次导入同一文件时校验旧前缀，只写新增完整行。旧前缀校验仍需读取旧字节。源文件重写时保留旧库，另建新库重新导入。

## 已实现的范围

- 读取以 session_meta 开头的 Codex JSONL 中 response_item.message 的用户和助手文本。按前缀跳过部分环境消息，识别可能有误。工具和附件引用需单独开启本地索引，暂不识别图片内容。角色标签不能单独证明用户授权。
- 本地关键词搜索统一 Unicode 和大小写，按相邻双字符建立倒排索引，FTS5 选出候选，再检查连续子串。空格分开的词必须全部出现。单字独立查询会扫描消息。返回规范化片段、会话 ID 和原始行号。
- 检索用户批注和选择题时，`excerpt` 显示用户写的文字，`selection_excerpt` 显示被引用的段落或问题。`matched_in` 标明命中正文、引用或两者组合（`text`、`selection`、`both`）。同一条消息的不同批注分别匹配。`unparsed` 表示格式异常，需回查原文。旧索引中以 Unicode 转义存储的批注可能漏检，可将原始记录重新导入独立空库验证。
- [官方 Hook 文档](https://learn.chatgpt.com/docs/hooks) 明确提示 transcript_path 可为空、文件格式可能变化。此解析器是实验性适配器。正式版应优先使用 [App Server](https://learn.chatgpt.com/docs/app-server) 支持的历史读取接口，按客户端版本探测能力。

## 发布前验证

安装 portable 扩展后运行测试以覆盖加密迁移。`python -m build` 生成 wheel 和源码包，`python scripts/check_dist.py` 核对包内文件、源码一致性和校验值。仓库附有 Windows、macOS、Linux 的 GitHub Actions 工作流。它不会自动发布到软件包平台。新窗口交接、实际模型质量及多系统兼容性仍需在对应环境实测。
