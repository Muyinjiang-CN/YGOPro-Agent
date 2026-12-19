# YGOPro-Agent 使用与接口指南

## 运行环境

Windows x64 便携版包含图形程序、命令行程序和共享运行库。请将整个压缩包解压到游戏目录之外、空间充足且可写的文件夹，保留 `_internal` 目录。当前版本未签名。使用源代码时，可将下文中的 `.\YGOAgentCLI.exe` 换成 `python -m ygo_agent`。

## 连接本机人机房

1. 运行 `YGOAgent.exe`。先点「离线自检」，再选择含 `cards.cdb` 的游戏根目录和 `.ydk` 牌表。牌表需有 40–60 张主卡，额外与副卡各至多 15 张，BO1 可不带副卡。牌表校验涵盖格式、基本数量与正式卡库卡密。房间最终判定能否使用。
2. 打开兼容的 YGOPro 1.036.2，进入单人模式，选一名人机对手。进入房间后，点「→观战」空出玩家席。保留这个窗口观看对战。
3. 在专用端选择计时模式，点「连接并准备」。留空端口时，程序通过 Windows PowerShell 只读查询 YGOPro 进程在 127.0.0.1 上的监听。未识别到唯一房间时，请手动填写该房间的本机端口。
4. 两名玩家都准备好后，在游戏里点「开始」。客户端自动猜拳，猜拳获胜时选择后攻。观战动画可能晚于决斗计算结果。

内置策略只演示低星通常召唤、攻击及基础选择。复杂卡组建议接入自定义 Agent。当前局面只覆盖部分可见区域和事件，暂不提供完整墓地、除外区或全卡效果推理。遇到不支持的询问或非法答案时会中止并记录现场。

## 命令行

以下命令中的游戏目录、牌表与记录目录为相对路径示例，请按实际位置替换。`--demo` 不连接游戏。`--check` 仅读取本地资料。

```powershell
.\YGOAgentCLI.exe --demo
.\YGOAgentCLI.exe --ygopro-root .\game --deck .\decks\sample.ydk --check
.\YGOAgentCLI.exe --ygopro-root .\game --deck .\decks\sample.ydk --clock md --runs .\runs
```

## 用自己的 Agent 作答

将本程序作为子进程启动，添加 `--stdio`。也可以直接修改 `example_agent.py` 中的 `decide`。示例需要 Python 3.10+。

```powershell
python .\example_agent.py
python .\example_agent.py --ygopro-root .\game --deck .\decks\sample.ydk
```

协议标识为 `ygo-agent/1`，使用 UTF-8 JSON Lines。标准输出每行一个 JSON 对象，标准错误用于普通日志。无需开设模型服务端口。读取标准错误时注意持续消费或重定向，避免子进程阻塞。

| 消息类型 | 内容 | 操作 |
| --- | --- | --- |
| `hello` | 协议版本、计时设置、我方牌表各区卡密数量 `inventory` 和卡片资料 `cards`。字典卡密键为字符串 | 初始化策略，无需回复 |
| `prompt` | `view` 为当前玩家视角，`prompt` 为本次候选，`remaining_ns` 为我方剩余纳秒 | 按请求编号返回选择 |
| `result` | 结果、摘要或 `demo_ok` | 检查退出码，结束本局 |

`view` 中的 `seat` 和 `active` 分别为自己的座位和当前回合方。`lp` 按座位索引。`hand`、`monsters`、`spells` 和 `chain` 提供手牌、怪兽区、魔陷区与连锁信息。卡密 0 表示未知。`clock_s` 为房间报告的剩余秒数，可能为空。不得把它与 `remaining_ns` 混用。

支持 `main`、`battle`、`effect`、`yesno`、`option`、`cards`、`chain`、`place`、`position` 和 `toggle` 十类询问。只响应 `prompt`。从 `prompt.actions` 中选取本次整数 `id`，按 `minimum` 和 `maximum` 的约束返回不重复的 `picks`。放弃、取消、完成只能单独选择。`request_id` 必须与本次询问相同，自动处理的动作可能使编号跳跃。

以下是 `--stdio --demo` 的合法回答。每条回答以换行结束，立即刷新输出，单行最多 16384 个字符。可选的 `reason` 限单行可显示文本，最多 256 字。

```json
{"request_id":1,"picks":[1],"reason":"暂不发动"}
```

## 计时

默认 `md` 模拟大师决斗常规时间预算。每个玩家端统计自己的用时，开局 300 秒。进入己方回合加 60 秒，进入对方回合加 30 秒，保留余额。先攻上限 300 秒，后攻上限 330 秒。本工具把首次进入回合也记作加时，后攻在第 1 回合可用 330 秒。

扣时从发起实际决策到收到回答，包括等待模型推理、是否连锁和选择不发动。只有一个合法单选时客户端直接处理。对手思考、动画、结算、洗牌以及游戏协议收发均不扣时。用尽时间会中止并记为 `local_timeout`。房间原有的计时机制独立运作。

`paired` 在己方回合开始重置到 300 秒，和接下来的对方回合共用。后攻第 1 回合单独计算。此模式按完整响应耗时统计。

## 复盘与隐私

默认在便携程序同级的 `runs` 或源码运行目录下的 `runs` 按局保存。`events.jsonl` 包含询问、候选、选择和手牌。`summary.json` 汇总结果和耗时。收到完整录像才保存 `match.yrp`。

```powershell
.\YGOAgentCLI.exe --recount .\runs\sample\events.jsonl
.\YGOAgentCLI.exe --review .\runs\sample --ygopro-root .\game --out .\review.html
```

`--review` 可传入多个已完成的 `md` 记录目录。输出文件须为游戏目录之外的新文件。用本地浏览器打开即可，页面不请求外部资源。模型延迟模拟保留原动作顺序，无法预测策略变化后的胜负。

请保护好自己的日志、回放和复盘页面。外部程序会获得我方卡组与玩家视角，接入第三方服务前请检查数据去向。
