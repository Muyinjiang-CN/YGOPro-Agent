# YGOPro-Agent

让自己的 AI 直接参与 YGOPro 本机对战。客户端把当前玩家能看到的局面和可选动作整理成 JSON，Agent 只需返回本次选择的编号。原版游戏负责规则裁定和观战画面，出牌过程无需识别屏幕或模拟鼠标。

[下载 Windows x64 便携版](https://github.com/Muyinjiang-CN/YGOPro-Agent/releases/latest) · [使用与接口指南](GUIDE.md) · [Python 接入示例](example_agent.py)

## 快速开始

1. 解压完整的 Windows 便携包，打开 `YGOAgent.exe`，点击「离线自检」。自检无需安装游戏或 Python。
2. 选择自己的 YGOPro 目录和 `.ydk` 牌表，点击「校验牌表」。
3. 在 YGOPro 单人模式选择人机对手，进入房间并切到「观战」。
4. 回到专用端点击「连接并准备」。双方准备后，在游戏窗口点击「开始」。

图形面板内置基础召唤与战斗策略。要换成自己的策略，请通过 `YGOAgentCLI.exe --stdio` 接入。示例使用标准输入输出，每行传递一个 UTF-8 JSON 对象。

```powershell
# 在解压目录运行，模拟一次询问
.\YGOAgentCLI.exe --demo

# 安装了 Python 3.10+ 时，可测试外部 Agent 的完整收发流程
python .\example_agent.py
```

## 能力与范围

- 支持 YGOPro 1.036.2 的 BO1 本机人机房，只连接 `127.0.0.1`。可自动识别本机房间端口或手动指定。
- 提供当前手牌、场上卡片、连锁、生命值和合法候选。支持主要阶段、战斗、连锁、选卡等十类询问。未知询问会中止并留下本地诊断记录。
- 支持独立决策计时、逐步日志、原生录像保存及离线 HTML 复盘。复盘页可估算模型响应延迟对时间预算的影响。
- 本项目不含游戏程序、WindBot、卡库、卡图、牌表、对局数据或大模型服务。请自备兼容的游戏环境。仅使用正式卡库 `cards.cdb`，暂不支持只存在于扩展包中的卡。
- 日志、录像和复盘页可能包含手牌。对外分享请使用原始发布包。外接模型时请自行控制发送的数据。

## 从源代码运行

需要 Python 3.10 或更高版本及标准库。图形界面使用 Tk。以下命令在仓库根目录执行。

```powershell
python -m ygo_agent --demo
python -m ygo_agent.desktop
python -m unittest discover -s tests
```

Windows 打包步骤见[构建说明](BUILD.md)。本项目为独立开发的本地工具，与游戏官方无隶属关系。
