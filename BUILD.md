# 构建 Windows x64 便携包

使用包含 Tk 的 64 位 Python。以下示例在仓库根目录的 PowerShell 执行，构建工具使用独立虚拟环境。选择全新输出目录，避免混入旧的运行数据。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install "pyinstaller==6.17.0"
.\.venv\Scripts\python.exe -m unittest discover -s tests
.\.venv\Scripts\python.exe -m PyInstaller --distpath dist --workpath build portable\YGOAgent.spec
.\.venv\Scripts\python.exe portable\package.py dist\YGOAgent YGOPro-Agent-win64.zip
Get-FileHash .\YGOPro-Agent-win64.zip -Algorithm SHA256
```

打包程序从新建的单目录构建结果收集两个入口、共享运行库、许可文本、接入示例与使用指南。它会校验 ZIP 完整性并拒绝覆盖已有压缩包。解压后运行 `.\YGOAgentCLI.exe --demo` 和 `python .\example_agent.py` 验证两个入口。避免直接压缩运行过对战的文件夹。
