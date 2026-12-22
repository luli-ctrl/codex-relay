# Codex Relay 1.0.0rc10 · 新电脑安装指南

适用于在本地工程里使用 Codex 的人。示例覆盖 macOS 和 Windows 原生 PowerShell。安装包内含 Relay 基础版和项目 Skill，用这一包即可安装，不需要访问 GitHub 或配置向量 API。Python、Codex 和模型登录需另行准备。没有包含旧电脑的聊天、记忆或密钥。

## 1. 准备电脑

1. 安装并登录 [桌面应用](https://learn.chatgpt.com/docs/quickstart)，选择 Codex 编程界面和本地工程。记下工程根目录，例如 Mac 上的 ~/Projects/hello 或 Windows 上的 D:\Projects\hello。可以先新建一个空文件夹练习。
2. 从 [Python 官网](https://www.python.org/downloads/) 安装 Python 3，推荐 3.12 或 3.13。最低要求 3.9，需包含 venv、pip 和 SQLite FTS5。
3. 在终端运行 `codex --version`。已有命令可直接检查登录。若找不到，请安装 [Codex CLI](https://learn.chatgpt.com/docs/codex/cli)。macOS 可运行下方第一条，Windows 使用第二个代码块。只在可信网络中使用官方安装脚本。已装桌面应用的电脑也请确认终端能找到 codex，Relay 的提案提取和 Hook 诊断要调用它。

macOS 终端

```sh
curl -fsSL https://chatgpt.com/codex/install.sh | sh
```

Windows 原生 PowerShell（[官方 Windows 安装说明](https://learn.chatgpt.com/docs/enterprise/windows-deployment)）

```powershell
irm https://chatgpt.com/codex/install.ps1 | iex
```

重开终端，执行以下两行。若尚未登录，运行 `codex login` 并按提示完成。桌面和命令行请使用同一个系统用户和本地环境。不要在 Windows 与 WSL 之间混装。

```text
codex --version
codex login status
```

## 2. 安装到本机并启用第一个工程

解压压缩包。打开包含 install.py 和 .whl 的文件夹，在这个文件夹打开终端。macOS 可在终端输入 `cd `，将文件夹拖到终端后按回车。Windows 可在文件夹空白处右键选择“在终端中打开”。

将下方 PROJECT 改成要在 Codex 里打开的已有工程根目录。**不要填解压目录**。执行对应系统的一组命令。

### macOS · zsh

```sh
PROJECT="$HOME/Projects/hello"
python3 --version
python3 install.py --project "$PROJECT" --wheel codex_relay-1.0.0rc10-py3-none-any.whl
```

确认安装成功后，在同一终端继续执行。

```sh
export PATH="$HOME/.local/bin:$PATH"
cd "$PROJECT" && relay --version && relay status
```

如需每次打开终端都能用 relay，将上面 export 那一行加入 ~/.zshrc 一次。如果 Codex 里找不到命令，可让它使用绝对路径 `"$HOME/.local/bin/relay"`。例如在工程目录执行 `"$HOME/.local/bin/relay" ui`。

### Windows · PowerShell

```powershell
$Project = "D:\Projects\hello"
py -3 --version
py -3 install.py --project "$Project" --wheel codex_relay-1.0.0rc10-py3-none-any.whl
```

若系统只有 python 命令，且 `python --version` 显示满足要求的 Python 3，可将两处 `py -3` 换成 `python`。确认安装成功后继续执行。

```powershell
$env:Path = "$HOME\.local\bin;$env:Path"
Set-Location -LiteralPath $Project
relay --version
relay status
```

在系统的“编辑账户的环境变量”中，把用户目录下的 .local\bin 的完整路径加入用户 Path。也可以直接执行 `& "$HOME\.local\bin\relay.cmd" ui`。改好后重启终端和桌面应用。

### 安装完会有什么

- 每个系统用户安装一次程序，位置为 ~/.local/share/codex-relay/venv，启动器在 ~/.local/bin。
- 工程内 .agents/skills/codex-relay/SKILL.md 负责告诉 Codex 怎样调用 Relay。保留原有 AGENTS.md 即可。
- 工程内 .codex/hooks.json 增加四个采集事件。文件包含本机路径，提交代码前请检查差异。
- 工程内 .codex-relay/ 保存本地配置和任务数据。不要提交、分享或打包该目录。
- 成功时版本为 1.0.0rc10，relay status 显示 enabled 为 true、registered 为 4。此时仍要确认信任。安装器不会创建“打开记忆库.command”快捷方式，直接使用 relay ui 即可。

## 3. 确认四个 Hook

保持终端位于目标工程，运行 `codex` 进入交互界面，确认当前目录是你信任的工程。在 Codex 输入框输入 `/hooks`，核对来自该工程 .codex/hooks.json、指向本机 Relay 且包含 `--project` 和 `_capture` 的四项。逐项审核并信任，保留其他 Hook 原有设置。参考 [官方 Hook 信任说明](https://learn.chatgpt.com/docs/hooks)。

| 事件 | 尝试采集的时机 |
| --- | --- |
| UserPromptSubmit | 提交消息时 |
| Stop | 当前轮回复结束时 |
| PreCompact | 上下文压缩前 |
| SessionEnd | 会话结束时 |

退出 Codex 交互界面，回到同一工程的普通终端运行 `relay status --check`。检查 project 指向目标工程、skill 为 true、codex.detected 为 4，且 codex.events 四项都是 trusted。若只看到 registered 为 4，仅表示配置已写入。若 CLI 不支持 /hooks 或检测异常，检查 CLI 版本、工程信任、命令路径以及组织策略，切勿跳过审核。

## 4. 用第一条消息验收

1. 在桌面端重新打开这个本地工程，新建聊天。先发一条不含敏感信息的测试消息，例如“本次演示代号是青竹731，请只回复收到。”等待回复结束。
2. 在工程目录运行 `relay ui`。打开“原始对话”，查找“青竹731”。能找到说明该消息已采集。首次使用时“全部记忆”可能为空，原文需提取、审核后才会成为正式记忆。
3. 在同一个聊天里选择 Codex Relay，输入“只用本地搜索，查一下我刚才说的演示代号，列出原话。”用支持 $ 的 Codex 界面可输入 `$codex-relay`。在使用 @ 的桌面界面，输入 @ 选择 Skill。参见 [官方 Skill 说明](https://learn.chatgpt.com/docs/build-skills)。
4. 如果找不到测试消息，先看 `relay status --check` 的 last_capture，再让当前 Codex 聊天运行 `relay sync` 补采，刷新记忆库。只有手动补采后才出现时，请继续排查 Hook。普通终端通常没有当前聊天 ID。
5. 允许使用模型后，可在该聊天说“用 Codex Relay 给当前聊天生成记忆提案，先不要写入。”在“提案审核”中核对引文并确认。提交会推进整批进度，想把消息保留在待整理队列时请丢弃提案。模型可能按内容判断没有值得保留的条目。
6. 右上角“关闭服务”可释放端口，也可以从同工程的另一个终端运行 `relay ui --stop`。普通情况下，最后一个标签页关闭约 15 秒后服务退出。关掉网页不影响已信任的采集 Hook。

## 5. 日常直接在桌面聊天中说

- 接力。“用 Codex Relay 整理当前任务，帮我开一个全新聊天继续做。接管成功后告诉我。”提案有待审核项时先处理。新聊天带摘要，原文按需查找。若桌面环境无法代开聊天，手动在同一工程新开聊天，将返回的完整接力提示作为第一条消息。接力码限一次使用，有效期 30 分钟。接管后请在新窗口继续。
- 分题。“用 Codex Relay 开一个旁支，单独讨论数据库方案，主线继续保留。”旁支有独立记忆，工程文件仍共享。
- 查原话。“用 Codex Relay 在本地找出存储方案最后一次修改和依据。”

自动提取、自动写入和自动向量化默认关闭。建议先用本地采集和关键词搜索。提取提案会将相关上下文发给 Codex 模型并消耗额度。启用向量化或手动发送片段会向工程配置的嵌入服务发送文本。无需把任何密钥发到聊天中。

## 6. 配置嵌入模型（可选）

只想采集聊天、接力或按关键词查找时，可以跳过这一步。向量检索使用独立的嵌入服务，记忆提案仍由 Codex 生成。

打开目标工程里的 **`.codex-relay/embedding.json`**。安装时会生成这个文件。macOS 的 Finder 可按 Command + Shift + . 显示隐藏目录。用文本编辑器改好后保存为 UTF-8，在记忆库的「自动化」页面刷新即可。命令行、记忆库和后台采集使用同一份配置。

### 最小配置

以下示例使用硅基流动。把 `api_key` 的空字符串替换为自己的密钥。其他兼容 OpenAI Embeddings 格式的服务，直接替换这四项即可，无需修改源码或设置环境变量。

```json
{
  "api_url": "https://api.siliconflow.cn/v1/embeddings",
  "api_key": "",
  "model": "Qwen/Qwen3-Embedding-4B",
  "dimensions": 1024
}
```

- `api_url` 填完整的 POST 地址，包含路径。Relay 不会追加 `/v1/embeddings`，也不会跟随重定向。远程服务请用 HTTPS，HTTP 会明文传输密钥和正文。
- `api_key` 填密钥本身，Relay 自动添加 Bearer 前缀。无鉴权的本机服务可留空。仅对上面完全相同的默认地址，留空时兼容旧环境变量 `SILICONFLOW_API_KEY`。不会把这个变量转发给其他地址。
- `model` 填服务商提供的模型或部署名称，允许自定义。
- `dimensions` 必须与每个返回向量的实际长度相同，范围 1–65536。若服务需要在请求中指定维度，请另加 `"send_dimensions": true`。返回长度不符会报错，当前批次不会写入。

密钥以明文保存在本地。只在可信工程里填写。请勿提交、分享或截图真实配置。ZIP 中的 `embedding.example.json` 只供参考，始终在工程内的 `embedding.json` 中填写。

### 本机接口与扩展参数

下面用一个假设的本机服务演示可选参数。请按实际服务文档替换。服务需接收包含 `model`、`input` 文本数组的 JSON，返回 `data` 数组，每项包含数字数组 `embedding`。支持按 `index` 排序，未提供索引时按返回顺序读取。

```json
{
  "api_url": "http://127.0.0.1:8080/v1/embeddings",
  "api_key": "",
  "model": "my-embedding",
  "dimensions": 768,
  "send_dimensions": false,
  "batch_size": 4,
  "timeout_seconds": 30,
  "query_prefix": "query: ",
  "document_prefix": "passage: ",
  "extra_body": {"truncate": true},
  "extra_headers": {"X-Deployment": "local"}
}
```

| 参数 | 说明 |
| --- | --- |
| `send_dimensions` | 控制请求体是否包含 dimensions。默认仅对示例硅基流动地址的 Qwen 系列开启。固定维度的服务一般留为 false。 |
| `batch_size` | 每批 1–64 段，默认 8。也决定手动预览的分页大小。 |
| `timeout_seconds` | 网络超时时间，1–90 秒，默认 20 秒。 |
| `query_prefix`、`document_prefix` | 分别加在查询和入库文本前。默认留空，仅旧版硅基流动 Qwen 查询沿用检索指令。显式空字符串可取消。 |
| `extra_body` | 服务商的额外 JSON 请求字段。不得覆盖 model、input、dimensions 或 encoding_format。 |
| `extra_headers` | 额外 HTTP 请求头，例如自定义部署标识。需要 api-key 请求头的服务可将 api_key 留空，在这里填 api-key。不可覆盖 Authorization、Host 等保留头。 |

### 检查配置、验证接口

在工程目录运行 `relay embedding status`。它只做本地检查，显示接口来源、模型、维度、批量大小等，不输出密钥、URL 路径、查询参数或自定义请求头。`key_present` 只表示读到了 Bearer 密钥。

确认接口可信后，可运行 `relay embedding test --send`。它会向配置的地址发送固定测试短语和已配置的文档前缀，可能计费，不发送聊天，不写入索引。返回 `verified: true` 表示响应和向量维度通过校验。

之后在「自动化」里预览并勾选历史片段，确认后发送。自动向量化仍需按聊天另行开启。普通关键词搜索不调用嵌入接口。

更换地址、模型、维度或影响入库的选项后，已有向量保留在原索引。仅轮换 api_key 不会重建索引。已授权的自动任务沿用授权时的模型。接口地址或其他入库配置变化时暂停发送。核对目标后关闭再重新开启。旧版本的硅基流动索引可直接复用。

## 7. 以后新增工程、迁移和停用

- 同一电脑在另一个工程根目录运行 `relay setup`，再为该工程检查四个 Hook 的信任。不要重复安装 Python 和 Relay。
- 同一版重新安装可重复第 2 步。升级或移动工程前先关闭旧记忆库服务，升级后重新核对 Hook 和 Skill。
- 本包只装基础版，不包含加密迁移依赖。跨电脑安装不会自动同步历史。需要迁移时请另行按项目 README 的备份与恢复流程操作。
- 在工程目录执行 `relay disable` 停用该工程的采集，保留已有数据。

本包已验证的场景包括 macOS 空白用户目录试装、第二工程启用。此版本的 Windows 安装和桌面端授权步骤尚未人工实测。
