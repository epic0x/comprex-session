# hermes-agent-session-handoff

[![tests](https://github.com/IRDcode/hermes-agent-session-handoff/actions/workflows/tests.yml/badge.svg)](https://github.com/IRDcode/hermes-agent-session-handoff/actions/workflows/tests.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](../LICENSE)
[![python: 3.8+](https://img.shields.io/badge/python-3.8%2B-blue.svg)](https://www.python.org/)

<p align="right">
  <a href="../README.md">English</a> ·
  <a href="README.ja.md">日本語</a> ·
  <a href="README.es.md">Español</a> ·
  <a href="README.fa.md">فارسی</a>
</p>

为 [Hermes Agent](https://github.com/NousResearch/hermes-agent) 提供的**长会话交接**工具：
当一个对话接近终止它的 token 上限时，本工具会先测量真实距离，把整个会话导出到磁盘，
然后在一个新对话中继续 —— 而那个新对话在做任何事之前，**会完整读完父对话的原始记录**。

Hermes 在会话满时会就地压缩：你的对话被摘要替换，工作在一个信息受损的对话里继续。
你通常是这样发现的 —— 模型开始重问两小时前你已经定下的事情。本工具在那之前就把工作搬走，
并且能把之前压缩已经拿掉的内容找回来。

两个 Python 脚本、一个插件、零依赖。

---

## 安装

需要 Python 3.8+ 和 Hermes Agent，别无其他。

```bash
git clone https://github.com/IRDcode/hermes-agent-session-handoff
cd hermes-agent-session-handoff
python install.py --dry-run     # 先看清每一处改动
python install.py
```

然后**重启 Hermes** —— 插件在每个进程里只发现一次，所以已经打开的对话不会启用监测器。
检查它测到了什么：

```bash
python install.py --check
```

全部卸载：

```bash
python install.py --uninstall
```

`<hermes home>/handoffs/` 下的导出文件不会被删除 —— 那是你的数据。
`config.yaml` 通过 `hermes config set` 修改，绝不手写 YAML。

## 安装了什么

| 路径 | 内容 |
|---|---|
| `<hermes home>/skills/productivity/long-session-handoff/` | 模型遵循的流程，加三个脚本 |
| `<hermes home>/plugins/session-weight-watch/` | 检测器 —— 一个 `pre_llm_call` 钩子 |
| `<hermes home>/runtime/session-weight-watch.json` | 防重复提示状态与学习到的 token 差额 |
| `<hermes home>/handoffs/` | 导出文件，以及记录父子关系的 `chains.json` |

`config.yaml` 只多一行：`plugins.enabled` 里加入 `session-weight-watch`。
其他都不动 —— 特别是**你的压缩设置不会被改**。本工具在触及上限之前交接，
不改变触及上限时会发生什么。

## 与默认行为的差别

| | 原生 Hermes | 装了本工具 |
|---|---|---|
| 会话满时 | 触发压缩，对话被摘要替换 | 在那之前很早就先向你提出交接 |
| 下一个对话知道什么 | 摘要抓到的内容，由已经跟不上的那个 agent 写的 | 父对话自己的记录，完整读完并用计数验证 |
| 已被丢弃的上下文 | 归档在 `state.db`，但没人读回来 | 恢复到 `05-dropped-context.md` |
| 到底满了多少？ | 不按对话呈现 | `session_weight.py` 按精确的墙打印 token |
| 之后怎么找到续接对话 | 翻会话列表 | `chains.json` 记录父、子、迁移时的重量，以及读取是否已验证 |

## 测量

```bash
python "$HERMES_HOME/skills/productivity/long-session-handoff/scripts/session_weight.py"
```

```
WINDOW
  context window   1,000,000   (source context_length_cache.yaml)
  threshold        0.50 configured -> 0.50 effective
  compression      enabled

WALL -- the token count past which this session stops growing
  500,000 tokens, then Hermes COMPACTS IN PLACE

NOW
  live rows        251   (archived on disk: 1)
  context          227,037 / 500,000  [#####.....] 45%
  token source     provider (usage delta)
  active time      1.6h   (elapsed span 1.8h, idle included)

VERDICT  STAY HERE  (below gate (45% < 62%))
```

每一个输入都被写明，所以错误的数字是看得见的，而不是悄悄发生的。
已对照 Hermes 自己的日志验证：窗口 1,000,000、阈值 0.50 得到 500,000，
而 Hermes 触发时记录的是 `~501,079 tokens >= 500,000 threshold`。

### 两个会让人意外的下限

```
压缩触发于   窗口 × 阈值      （下限 64,000 tokens）
提供方拒绝于  窗口 − 预留输出   （关闭压缩时）
```

**小于 512,000 的窗口按 75% 触发**，而不是你配置的 50%。所以 200,000 的窗口
在 150,000 触发；而 64,000 的窗口按 85% 触发，因为 64,000 的下限本身就等于整个窗口，
永远到不了。`session_weight.py` 两者都镜像实现，`--json` 会给你每一项输入。

## 何时触发

| 信号 | 阈值 |
|---|---|
| 上下文 / 墙 | ≥ 62% 记一票，≥ 85% 交接，≥ 95% 不再重复询问 |
| 活跃行数（`active = 1`） | > 400 |
| 工具调用 | ≥ 250 |
| 实际工作时长 | > 4 小时 |

**低于墙的 62% 一律不提议，无论其他信号如何。** 行数、工具调用、时长都只是上下文压力的
代理指标，是为那些无法直接测量上下文的工具发明的。这里能测，所以它们只在上下文本身
说该走了之后，才用来判断有多急。

这个门槛不是猜的。把加门槛之前那版检测器的 21 次真实触发重新打分，有 6 次低于墙的 40%。
最糟的一次：**1,685 行、5.2 小时实际工作，而活跃上下文是 500,000 墙中的 157,759 —— 32%。**
在那里迁移，等于白扔约 340,000 token 的已付费余量。

提议最多在每个升级档位出现一次（多 200 活跃行，或又跨过墙的十分之一），且有 15 分钟下限，
并且绝不在子 agent、cron 运行或被委派的子会话中触发。

## 本工具自己出过并修掉的三个测量 bug

坦率写出来，因为一个做测量的工具，应当对自己错过这件事诚实。

**1. 数行数而不是数上下文。** Hermes 是归档而非删除：被压缩的轮次仍留在 `state.db` 里，
带着 `active = 0, compacted = 1`。在真实会话上测得，总行数是活跃集的 **2 到 4 倍**
（最糟一例：磁盘上 3,389 行，活跃 832 行）。数总行数正是所有误报的来源。
只有 `active = 1` 才是上下文。

**2. 把流逝时间当成工作时间。** 一个开着过夜的对话报出 **15.98 小时** 跨度，
其中一段 14.43 小时是睡觉 —— 实际工作 **1.55 小时**。工作时长是所有小于 10 分钟的间隔之和。

**3. 用子串搜索统计压缩标记。** `content LIKE '%CONTEXT COMPACTION%'`
会在任何人 grep 它的那一刻匹配到 agent 自己的工具输出。在一个真实数据库里测得：
**35 条工具行**含有该字符串，纯粹因为某个会话读过引用它的文件；
还有一个从未被压缩过的会话被算成 3 次压缩。现在压缩是从归档行结构化统计的。

**还有一个无法彻底解决的：** chars/4 估算本身**低约 28%**，因为工具 schema 随每个请求发送，
既不在数据库里也不在消息列表里。实测：提供方报告 **297,239** prompt token，
而估算给出 **214,715**（0.72 倍）。解决办法是对两个回合之间的
`sessions.input_tokens / api_call_count` 求差 —— 那是提供方自己的精确计数 ——
并学习每个会话的差额。它需要两个回合来学习，第一个回合刻意保守。

## 交接本身

```
测量  ->  询问  ->  导出  ->  创建续接对话  ->  它读完父对话
```

一条命令做完全部：

```bash
python "$SKILL_DIR/scripts/handoff.py" <parent_session_id> \
    --brief ".hermes/handoff/my-project-continuation-2.md" \
    --task "下一个待办事项，写具体"
```

导出会写五个文件：每条用户消息原文并去重、每条实质性的助手消息、
工具载荷被裁剪的完整记录、一份计数索引，以及 —— 当会话曾被压缩过 ——
压缩拿掉的那些轮次，从磁盘恢复。

随后续接对话被创建并**无人值守地预读**：它读完导出，必须回报与索引一致的计数。
若不一致，说明读取不完整，交接就没完成。这次读取发生在没人等待的会话里，
所以迁移中最昂贵的部分不占用你的挂钟时间。

然后子会话按父会话命名，父会话的模型、提供方、端点和迭代预算被写入它的行，
父子关系被记录。加上 `--task`，它会自己继续干活。

`--dry-run` 打印每一步，什么都不改。

## 四个值得知道的 Hermes 行为（即使你什么都不装）

以下每一条都是实测的，不是假设的。

**`hermes sessions rename` 会剥掉零宽非连接符（ZWNJ）。** 标题净化器移除
U+200B–U+200F，其中包含 ZWNJ —— 在波斯语、阿拉伯语和乌尔都语中，那是字母级别的字符。
重命名为 `تست‌های انتقال` 会存成 `تستهای انتقال`：你自己项目名里的一个拼写错误。
直接写 `sessions.title` 可以保住它。

**`hermes chat` 的 `-m` 不会持久化。** 这个 flag 只作用于那个进程；
存下来的 `sessions.model` 仍是配置默认值解析出的结果。要写行来固定它，然后读回来核对。

**`--max-turns N` 会把 `max_iterations = N` 冻结在会话行上。** 25 适合「读完并汇报」，
之后就永久饿死真正的工作。预读完成后要重写它。

**`parent_session_id` 会让会话从列表里消失。** 那一列标记的是实现细节子会话
（子 agent 运行、压缩续接），Hermes 的列表查询会把它们过滤掉：
带有该列的行中 **52 条里有 51 条** 对 `hermes sessions list` 不可见。
所以交接的父子关系记在 `model_config._handoff_from` 和 `chains.json` 里，不在那一列。

## 兼容性

**Hermes 版本。** 这里没有任何东西给 Hermes 打补丁或包一层。它读的是有文档的
`pre_llm_call` 钩子契约、会话库自己的 schema，以及 Hermes 自己探测并缓存的窗口。
需要精确数字的地方，都取自证据而非断言：

1. 窗口来自 `context_length_cache.yaml` —— Hermes 探测你的端点后测到的值。
2. 压缩阈值用 Hermes 自己的算术从你的 `config.yaml` 重新算出，两个下限都算进去。
3. token 计数优先用 Hermes 自己的估算器（可导入时），并优先采用提供方报告的
   `prompt_tokens` 而不是任何估算。

报告里会写明每个来源，所以偏移是可见的而不是无声的。

**操作系统。** 纯 Python，无依赖，无编译部分。路径走 `pathlib`，
`HERMES_HOME` 和 `--profile` 处处遵守，sqlite URI 做百分号编码
（包含 `#` 的主目录会让朴素写法悄悄出错），每个入口都对自己的流强制 UTF-8，
所以旧式 Windows 控制台不会把一次成功的导出变成 traceback。

在你自己的机器上验证：

```bash
python tests/test_session_weight.py    # 算术、门槛、三个陷阱
python tests/test_handoff.py           # 导出、命名、插件钩子、链记录
python tests/test_compat.py            # 语法下限、入口点、其他 Python
```

`test_compat.py` 会找出你机器上安装的每一个其他 Python，并在每一个下重跑上面两套测试。

完整的前因后果见 [HOW-IT-WORKS.md](HOW-IT-WORKS.md)；若有异常，先看 [TROUBLESHOOTING.md](TROUBLESHOOTING.md)；贡献规则在 [../CONTRIBUTING.md](../CONTRIBUTING.md)。

## 弱模型也能用

这套流程不假定你用的是前沿模型。所有必须精确的部分 —— 测量墙、导出记录、
命名续接对话、固定模型、记录链条 —— 都由带打印输出的脚本完成，而不依赖模型的判断。
模型的工作是：请求许可、读完导出、回报计数。

续接对话的命名跟随父对话标题的语言，所以一条链在自己的文字体系里保持可读：

```
Refactor auth          ->  Refactor auth (cont. 2)
重构登录流程              ->  重构登录流程（续 2）
ログイン改修              ->  ログイン改修（続き 2）
ربات ثبت‌نام            ->  ربات ثبت‌نام — ادامه ۲
تحليل البيانات          ->  تحليل البيانات (الجزء ٢)
```

## 局限

- 压缩算术镜像的是 Hermes 0.20.x，并对照其日志输出验证过。未来版本可能改动它；
  报告里的窗口来源是你察觉到的方式。
- 以提供方为锚的 token 计数需要会话内两个回合来学习差额。在那之前估算低约 28%，
  工具会偏向留在原地。
- token 估算对图片按固定单价计，与 Hermes 一致。
- 交接会开一个新会话，所以它的 prompt 缓存是冷的。对一个接近墙的会话这笔交易划算，
  但它仍是成本。
- 预读会花掉你自己模型的一个无人值守回合。`--no-kickoff` 把它限制在恰好那一个回合。
- 已在 Windows（Python 3.11、3.14）上实测；CI 在 Linux、macOS、Windows 上跑全部三套测试（Python 3.8、3.11、3.13），并做一次真实的安装/卸载循环。

## Claude Code 版本

同一个想法最初是为 Claude Code 做的，在
[**claude-code-session-handoff**](https://github.com/IRDcode/claude-code-session-handoff)。
它额外诊断了一个配置陷阱：`autoCompactWindow` 会被静默夹到模型上限，
于是一个按百万 token 配置的会话在 167,000 就被压缩了。

**这里的 Hermes 版本是更好的那个。** Hermes 归档被压缩的轮次而不是丢弃它们，
所以这个移植版能恢复已经丢失的上下文（`05-dropped-context.md`）、
从会话库里读到提供方自己的 token 计数，并且从真正的插件钩子触发，而不是 shell 钩子。

## 贡献

欢迎报 bug，特别是「在我这儿数字不对」—— 请附上
`session_weight.py --session-id <id> --json` 的输出。
如果某个 Hermes 版本改了算术，那份报告修得最快。

提 PR 前请跑完三套测试 —— 完整清单见 [CONTRIBUTING.md](../CONTRIBUTING.md)。

## 安全

[`SECURITY.md`](../SECURITY.md) 写明了它读什么、写什么、往网络上发什么（什么都不发）。
在安装任何接触你会话文件的东西之前，值得一看。

## 许可与署名

MIT —— 见 [LICENSE](../LICENSE)。可自由使用、修改、再分发，包括商用。
唯一条件是版权声明和许可文本随之保留，这样 fork 出去的副本也还说得清它从哪来。

作者 [IRDkiya](https://github.com/IRDcode)。与 Nous Research 无隶属关系；
Hermes Agent 是他们的项目。
