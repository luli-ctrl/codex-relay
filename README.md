# Codex Relay

为同一 Codex 工程里的长对话接力和临时分题生成精简交接。支持工程内采集、全文检索、生成记忆提案与手动复核。需要 Python 3.9+ 和 SQLite FTS5。提取记忆会调用已登录的 Codex 模型。默认关闭自动提取，所有提案在复核应用前均不改写当前记忆。

## 安装与启用

在源码目录通过 `uv tool install .` 或 `pipx install .` 安装 CLI。也可以用 `python3 -m pip install .` 安装到已激活的独立虚拟环境。目录中保留了 `python3 relay.py` 入口。全局安装 CLI 不会注册全局 Hook。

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

## 检查当前对话有没有漏采

在原对话中执行 `relay status --check`。工程级 `last_capture` 可能来自另一个聊天。`current_chat` 只读核对当前对话的本地记录和对应任务库。默认任务的 `relay draft status` 也显示这项检查。

| 字段 | 含义 |
|---|---|
| `missing` | 当前聊天已写入原始文件、还未导入的可识别消息数 |
| `missing_user_messages` | 上述消息中用户消息的数量 |
| `pending_review` | 已经导入该任务、仍待审阅的消息数 |
| `state` | `current` 已追上完整记录，`behind` 有缺口，`incomplete` 尾行未写完，`unavailable` 无法核验，`no_current_chat` 缺少会话 ID |

例如 `pending_review=0`、`missing_user_messages=1` 表示还有一条用户消息未入库。先执行 `relay sync`，再核对 `relay pending`。检查仅覆盖读取时已落盘、解析器支持的文本，无法证明 Hook 始终在线。

## 桌面端使用

`relay install-skill` 把随包提供的 Skill 复制到当前工程的 `.agents/skills/codex-relay/`。已存在的同名文件如有改动则停止安装，升级时先备份。安装后重新打开工程或新建聊天。例如：

- 「用 $codex-relay 查一下我们当初为什么选这个方案，给我原话。」
- 「用 $codex-relay 检查待审阅消息，准备接力到新对话。」
- 「用 $codex-relay 单独开个对话讨论索引，只继承相关约束。」

Skill 让 Codex 调用本地命令，无法代替 Hook 信任。只有用户明确请求且桌面端提供创建聊天工具时，Skill 才会尝试打开新聊天。也可以手动开空白聊天，给出快照绝对路径并要求接手。请勿在需要保留独立历史的旧聊天中接手。

## 后台提案

```sh
relay auto status
relay auto on --min-chars 20000
relay auto off
```

开启后，本工程的 Stop 回调会检查当前任务已入库、尚未审阅的消息字符数。达到阈值后启动一次独立进程，每次只生成一个批次。它会发送该批文本、部分前文和当前记忆给 Codex，消耗额度。只在允许提交这些内容的工程开启。关闭后不再触发新任务，已开始的模型请求可能继续。没有常驻服务。Hook 未信任时可从桌面对话或 CLI 显式启动：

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
- `invalid` 不允许直接应用。`failed` 只记录错误类型，需手动重试。应用或丢弃后下一批可手动启动。不要为了推进进度而跳过未读消息。

## 交接和分题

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

快照按内容命名，已有文件不会被覆盖。只要还有未审阅记录，新快照就会被阻止。`preview` 和 `resume` 都会核对工程、文件和当前交接正文。两者返回已审阅位置 `reviewed`、已入库但未审阅的消息总数 `pending_after_snapshot` 及其中的用户消息数 `pending_user_messages`。这些数字不覆盖未采集的对话。若有新的用户消息，先在原聊天核对要求并更新交接。

`preview` 以只读方式打开任务库，无需当前聊天 ID，不改变绑定。`resume` 会让旧聊天停止默认写入，仍可用显式 `--task` 读取。分题只在新聊天读取 topic 文件，不能用于绑定，也不会自动回写主线。多个聊天共享同一目录的代码改动。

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

在原工程打开空白聊天，指明本次 HANDOFF.md 的路径，要求先读交接、核对工作区，再按需查出处。新聊天后续可导入同一任务库。避免继续导入已交接的旧聊天。在另一台设备阅读交接摘要无需复制数据库，但无法凭摘要回查原话。

## 按需查证和分题

从 list 或摘要中选取实际的 key。show 返回该项引文、来源会话和行号，以及对应原文或批注。分题时只导出相关条目，必要约束也要选入。下例 key 仅用于演示。

```sh
relay --task "$id" show storage.choice
relay --task "$id" handoff --only project.goal storage.choice -o "$task/topic.md"
```

分题输出只筛选交接文本。请给分题另用独立数据库，切勿直接复用主库。尚未实现自动复制可见历史、权限隔离或合并结论。同目录文件修改仍然共享。

## 硅基流动语义检索（可选）

普通 `relay search`、采集 Hook 和生成快照均不调用硅基流动。查询前先检查当前任务和允许外发的内容。只给需要联网的进程提供环境变量 `SILICONFLOW_API_KEY`，不要把密钥放进仓库、聊天或命令行参数。

```sh
# 只统计当前任务已入库的用户消息，无网络请求
relay embed --role user --limit 64
# 确认允许发送后，向硅基流动发送最多 64 个尚未缓存的片段
relay embed --role user --limit 64 --send
# 有对应向量时仅发送查询文本和检索指令，在本机排序
relay search '当时为什么放弃这个选项' --role user --hybrid
```

- 不指定角色会处理当前任务中的用户和助手消息。用户批注可能包含被引用的助手文字。角色过滤不构成保密边界。外部服务可能计费。新入库文本及向量输入遮蔽部分常见密钥格式，无法自动识别所有敏感信息，不修改原始会话文件或清理旧数据库。
- 默认使用 `Qwen/Qwen3-Embedding-4B`，1024 维。可在建库和检索时同时指定 `--model` 选择同系列 8B、0.6B 或 `BAAI/bge-m3`。不同模型的向量分开存放。已有 8B 索引可继续用 `--model Qwen/Qwen3-Embedding-8B` 检索。接口参数参见[硅基流动文档](https://api-docs.siliconflow.cn/docs/api/embeddings-post)。
- 每段正文最多 800 字符，相邻段重叠 80 字符，批注额外附最多 200 字符引用。每批最多 8 段。成功的批次保存在任务 SQLite 中，相同内容只编码一次。重复运行直到 `remaining` 为 0。只覆盖已导入且能解析的文字。不会自动补发新消息。
- 混合搜索用余弦相似度遍历本地向量，按原始消息或批注去重，用倒数排名融合合并关键词与向量结果。`via` 标明命中渠道。索引不完整时提示缺口。未建库、密钥缺失或 API 失败时提示原因并回退到本地关键词检索。检索相似性不代表用户已确认该观点。
- 可用 `python3 -B bench_embeddings.py --send` 对比四个模型。加上 `--project-cases` 测试 16 道含相似干扰项的项目问题。该脚本仅发送内置合成样本，可能产生费用。指标只反映样本上的纯向量检索效果。核对决策时请查看多个候选、来源行号及 `relay show KEY` 中的当前结论，避免把旧提案当作现行要求。

## 验证与边界

```sh
python3 -B -m unittest -v
python3 -B bench.py
```

请在源码目录执行测试。测试与基准使用合成数据，不访问模型。自动检查覆盖引用归属、原文匹配、按键覆盖、批次重放和中断恢复等。程序无法判断模型是否正确理解否定、假设、同意范围，或是否漏掉关键信息。应用前应复核提案。使用空 operations 也会将整批标记为已审阅。

数据库、提案、交接和命令输出可能含敏感明文。仅导入和处理允许用于该任务、允许发送至对应模型的数据。review 和后台提取使用临时工作目录和只读沙箱，忽略用户 config.toml，沿用 CLI 登录状态，并禁用若干工具和 Hook。它不会实现自动脱敏或保障完全离线。脚本不会修改全局配置。

再次导入同一文件时校验旧前缀，只写新增完整行。旧前缀校验仍需读取旧字节。源文件重写时保留旧库，另建新库重新导入。

## 已实现的范围

- 读取以 session_meta 开头的 Codex JSONL 中 response_item.message 的用户和助手文本。按前缀跳过部分环境消息，识别可能有误。未覆盖工具、图片、附件和其他事件格式。角色标签不能单独证明用户授权。
- 本地关键词搜索统一 Unicode 和大小写，按相邻双字符建立倒排索引，FTS5 选出候选，再检查连续子串。空格分开的词必须全部出现。单字独立查询会扫描消息。返回规范化片段、会话 ID 和原始行号。
- 检索用户批注和选择题时，`excerpt` 显示用户写的文字，`selection_excerpt` 显示被引用的段落或问题。`matched_in` 标明命中正文、引用或两者组合（`text`、`selection`、`both`）。同一条消息的不同批注分别匹配。`unparsed` 表示格式异常，需回查原文。旧索引中以 Unicode 转义存储的批注可能漏检，可将原始记录重新导入独立空库验证。
- [官方 Hook 文档](https://learn.chatgpt.com/docs/hooks) 明确提示 transcript_path 可为空、文件格式可能变化。此解析器是实验性适配器。正式版应优先使用 [App Server](https://learn.chatgpt.com/docs/app-server) 支持的历史读取接口，按客户端版本探测能力。

## 后续计划

- 桌面端持续采集验证、分题来源范围和接力时点管理。
- 扩大混合检索评测集，验证大任务的查询延迟与召回率。
- 增加跨设备私有数据迁移和多平台测试。
