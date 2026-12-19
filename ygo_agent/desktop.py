"""Windows 便携版控制面板，不启动或操纵游戏窗口。"""
from __future__ import annotations

from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
from time import perf_counter_ns
import tkinter as tk
from tkinter import filedialog, ttk

from .app import RELEASE, default_runs, demo, run
from .clock import SECOND


def start() -> None:
    ui = tk.Tk()
    ui.title(f"YGO Agent  ·  {RELEASE}")
    ui.geometry("960x700")
    ui.minsize(800, 590)
    paper, ink, green = "#f3f6f7", "#142a38", "#006b60"
    ui.configure(bg=paper)
    ui.option_add("*Font", "{Microsoft YaHei UI} 10")
    ui.grid_columnconfigure(0, weight=1)
    ui.grid_rowconfigure(2, weight=1)
    style = ttk.Style()
    style.theme_use("clam")
    style.configure("TEntry", padding=6, fieldbackground="white", foreground=ink)
    style.configure("TCombobox", padding=5)
    style.configure("TButton", padding=(10, 6), background="#e1e9ed", foreground=ink, borderwidth=0)
    style.configure("Go.TButton", background=green, foreground="white")
    style.map("Go.TButton", background=[("disabled", "#71848b"), ("active", "#00534b")])
    status = tk.StringVar(value="待连接")
    details = tk.StringVar()
    clocks = {"大师决斗": "md", "双回合重置": "paired"}
    clock = tk.StringVar(value="大师决斗")
    deadline = None
    root, deck, port = tk.StringVar(), tk.StringVar(), tk.StringVar()
    busy = False
    messages = SimpleQueue()

    header = tk.Frame(ui, bg=ink, padx=24, pady=14)
    header.grid(row=0, column=0, sticky="ew")
    tk.Label(header, text="YGO Agent", font=("Segoe UI", 20, "bold"), fg="white", bg=ink).pack(side="left")
    tk.Label(header, text="  本机单局   /   1.036.2", fg="#b7d3df", bg=ink).pack(side="left")
    tk.Label(header, textvariable=status, font=("Microsoft YaHei UI", 11, "bold"),
             fg="#7be3c4", bg=ink).pack(side="right")
    form = tk.Frame(ui, bg=paper)
    form.grid(row=1, column=0, sticky="ew", padx=24, pady=(12, 6))
    form.grid_columnconfigure(1, weight=1)

    def label(text, row):
        tk.Label(form, text=text, fg=ink, bg=paper, anchor="w").grid(row=row, column=0,
                                                                        sticky="w", padx=(0, 12))

    def browse_root():
        file = filedialog.askdirectory(parent=ui, title="选择含 cards.cdb 的 YGOPro 文件夹")
        if file:
            root.set(file)

    def browse_deck():
        base = Path(root.get()) / "deck"
        file = filedialog.askopenfilename(parent=ui, title="选择 BO1 牌表",
                                          filetypes=[("卡组", "*.ydk")],
                                          initialdir=str(base) if base.is_dir() else None)
        if file:
            deck.set(file)
            if not root.get() and (Path(file).parent.parent / "cards.cdb").exists():
                root.set(str(Path(file).parent.parent))

    for row, (name, var, cmd) in enumerate((("游戏目录", root, browse_root), ("对战牌表", deck, browse_deck))):
        label(name, row)
        ttk.Entry(form, textvariable=var).grid(row=row, column=1, sticky="ew", pady=4)
        ttk.Button(form, text="选择…", command=cmd).grid(row=row, column=2, padx=(8, 0))
    label("本地策略", 2)
    line = tk.Frame(form, bg=paper)
    line.grid(row=2, column=1, columnspan=2, sticky="ew", pady=5)
    tk.Label(line, text="基础召唤与战斗", bg=paper, fg=ink).pack(side="left")
    tk.Label(line, text="计时", fg=ink, bg=paper).pack(side="left", padx=(16, 8))
    clock_box = ttk.Combobox(line, state="readonly", textvariable=clock, width=12, values=tuple(clocks))
    clock_box.pack(side="left")
    tk.Label(line, text="本机端口", fg=ink, bg=paper).pack(side="left", padx=(18, 8))
    ttk.Entry(line, textvariable=port, width=8).pack(side="left")
    tk.Label(line, text="留空自动识别", fg="#516878", bg=paper).pack(side="left", padx=8)
    tk.Label(form, text="先在 YGOPro 单人模式选择人机，再点「→观战」。双方准备后，在游戏里点「开始」。",
             bg=paper, fg=green, anchor="w").grid(row=3, column=0, columnspan=3, sticky="ew", pady=(7, 4))
    bar = tk.Frame(form, bg=paper)
    bar.grid(row=4, column=0, columnspan=3, sticky="ew", pady=6)
    tk.Label(bar, textvariable=details, fg=ink, bg=paper).pack(side="left")
    logbox = tk.Frame(ui, bg="white")
    logbox.grid(row=2, column=0, padx=24, sticky="nsew")
    scroll = ttk.Scrollbar(logbox)
    scroll.pack(side="right", fill="y")
    console = tk.Text(logbox, state="disabled", height=10, borderwidth=0, bg="white",
                      font=("Microsoft YaHei UI", 10), padx=12, pady=10, wrap="word", fg=ink,
                      spacing3=4, yscrollcommand=scroll.set)
    console.pack(fill="both", expand=True)
    scroll.configure(command=console.yview)

    def append(text):
        console.configure(state="normal")
        console.insert("end", text + "\n")
        console.see("end")
        console.configure(state="disabled")

    def post(text):
        messages.put(("log", text))

    def show_rules(*_):
        details.set("初始 300 秒  ·  己方 +60  /  对方 +30" if clocks[clock.get()] == "md"
                    else "每次我方回合开始重置为 300 秒")

    clock_box.bind("<<ComboboxSelected>>", show_rules)
    show_rules()

    def on_clock(remaining, until):
        messages.put(("timer", (remaining, until)))

    def execute(mode, directory, path, port_text, clock_mode):
        try:
            if mode == "demo":
                demo(None, post, clock_mode)
                messages.put(("end", "自检通过"))
                return
            if not directory.strip() or not path.strip():
                raise ValueError("请先选择游戏目录和 .ydk 牌表")
            if port_text and not port_text.isdecimal():
                raise ValueError("请填写数字端口或留空")
            report = run(Path(directory), Path(path), default_runs(),
                         int(port_text) if port_text else None, check=mode == "check", output=post,
                         clock_mode=clock_mode, on_clock=on_clock)
            summary = {"win": "胜利", "loss": "败北", "draw": "平局", "check_ok": "校验通过",
                       "local_timeout": "我方超时", "incomplete": "未完成"}
            messages.put(("end", summary.get(report["result"], "已结束")))
        except Exception as exc:
            post(str(exc))
            messages.put(("end", "请检查设置"))

    def begin(mode):
        nonlocal busy
        if busy:
            return
        busy = True
        status.set("正在连接" if mode == "play" else "正在检查")
        show_rules()
        clock_box.state(["disabled"])
        for button in buttons:
            button.state(["disabled"])
        append("─" * 42)
        args = (mode, root.get(), deck.get(), port.get().strip(), clocks[clock.get()])
        Thread(target=execute, args=args, daemon=True).start()

    def drain():
        nonlocal busy, deadline
        try:
            while True:
                kind, text = messages.get_nowait()
                if kind == "timer":
                    remaining, deadline = text
                    details.set(f"我方剩余   {remaining/SECOND:.3f} 秒")
                elif kind == "end":
                    deadline = None
                    busy = False
                    clock_box.state(["!disabled"])
                    status.set(text)
                    for button in buttons:
                        button.state(["!disabled"])
                else:
                    if text.startswith("Agent 已准备"):
                        status.set("等待房主开始")
                    elif text.startswith("T") and "回合，" in text:
                        status.set(text.split("，")[0])
                    append(text)
        except Empty:
            pass
        if deadline is not None:
            details.set(f"我方决策中   {max(0, deadline-perf_counter_ns())/SECOND:.3f} 秒")
        ui.after(70, drain)

    buttons = []
    for title, mode in (("连接并准备", "play"), ("校验牌表", "check"), ("离线自检", "demo")):
        btn = ttk.Button(bar, text=title, style="Go.TButton" if mode == "play" else "TButton",
                         command=lambda m=mode: begin(m))
        btn.pack(side="right", padx=(6, 0))
        buttons.append(btn)
    append("仅连接本机 127.0.0.1。原版游戏负责开房和观战，玩家端通过对战协议作答。")
    append("接入自己的 Agent 请用 YGOAgentCLI.exe --stdio，详见随包指南。")
    tk.Label(ui, text=f"对局记录   {default_runs()}", fg="#516878", bg=paper, anchor="w",
             wraplength=740, justify="left").grid(row=3, column=0, padx=24, pady=10, sticky="ew")
    drain()
    ui.mainloop()


if __name__ == "__main__":
    start()
