"""Export local md game logs to a self-contained, player-only HTML review."""
from __future__ import annotations

from collections import Counter
from html import escape
import json
from pathlib import Path

from .catalog import CardCatalog
from .clock import SECOND, recount

KINDS = dict(main="主要阶段", battle="战斗指令", effect="可选效果", yesno="是否", option="选项",
             cards="选卡", chain="连锁", place="区域", position="表示形式", toggle="逐项选择")
ACTIONS = dict(activate="发动", summon="通常召唤", special="特殊召唤", change="改变表示形式",
               set_monster="盖放怪兽", set_spell="盖放魔陷", battle_phase="进入战斗阶段",
               end="结束阶段或回合", shuffle="洗牌", attack="攻击", main2="主要阶段二",
               yes="是", no="否", option="选择效果", select="选择", unselect="取消选中",
               chain="连锁", place="放置", position="表示形式", cancel="取消", finish="完成选择")
ACTIONS["pass"] = "不连锁"
POSITIONS = {1: "表侧攻击", 2: "里侧攻击", 4: "表侧守备", 8: "里侧守备"}


def render_match(report: dict, records: list[dict], name, number: int) -> str:
    timer = recount(records)
    if timer["mode"] != "md" or report["timer"] != timer:
        raise ValueError("只接受计时可复算的 md 记录")
    if report["result"] not in ("win", "loss", "draw"):
        raise ValueError("请使用已完赛的记录")
    seat = report["seat"]
    side = "先攻" if timer["going_first"] else "后攻"
    result = {"win": "获胜", "loss": "败北", "draw": "平局"}[report["result"]]
    choices = [e for e in records if e["event"] == "action"]
    total = sum(e["billable_ns"] for e in choices)
    if total != timer["spent_ns"] or len(choices) != report["response"]["count"]:
        raise ValueError("逐次耗时或响应数量与摘要不符")
    decisions = len(choices) - timer["automatic_requests"]
    counts = Counter(e["prompt"]["kind"] for e in choices if not e["automatic"])
    stats = "".join(f'<span>{KINDS[k]}　<b>{n}</b></span>' for k, n in counts.most_common())

    def describe(a: dict) -> str:
        kind = a["kind"]
        title = ACTIONS.get(kind, kind)
        if a["card"]:
            title += " · " + name(a["card"])
        if kind == "position":
            title += " · " + POSITIONS.get(a["index"], "?")
        elif kind == "place":
            title += " · " + ("己方" if a["player"] == seat else "对方")
            title += ("怪兽区" if a["zone"] == 4 else "魔陷区") + str(a["slot"] + 1)
        elif kind == "option":
            title += " " + str(a["index"] + 1) + f'（描述编号 {a["desc"]}）'
        elif kind in ("select", "unselect") and not a["card"]:
            title += " · 未显示卡名的候选 " + str(a["index"] + 1)
        return escape(title)

    parts = [f"""<article id="m{number}" data-cap="{timer['cap_ns']//SECOND}">
    <header><div><small>对局 {number:02}　 /　{report['turns']} 回合</small>
    <h2>{side} · {result}</h2></div><strong>{report['lp'][seat]} ∶ {report['lp'][1-seat]}</strong></header>
    <div class="metrics"><div>决策扣时<b>{total/1e6:.4f} ms</b></div>
    <div>策略选择<b>{decisions} 次</b></div><div>自动处理<b>{len(choices)-decisions} 次</b></div>
    <div>完整响应 P95<b>{report['response']['p95_ms']:.4f} ms</b></div></div>
    <div class="model"><b>按上方延迟估算</b><output aria-live="polite"></output></div>
    <div class="chips">{stats}</div>"""]
    for window in timer["windows"]:
        turn = window["start_turn"]
        title = "我方" if window["first_active_is_us"] else "对方"
        parts.append(f"""<section data-bonus="{window['increment_ns']//SECOND}">
        <h3>T{turn}　{title}回合 <small>实际加时 {window['added_ns']/SECOND:.7f} 秒</small></h3>
        <p>开始 {window['available_ns']/SECOND:.7f} 秒　·　决策 {window['spent_ns']/1e6:.4f} ms\u3000
        ·　结束 {window['remaining_ns']/SECOND:.7f} 秒</p>""")
        for event in records:
            v = event.get("view", {})
            if v.get("turn") != turn:
                continue
            lp = f'{v["lp"][seat]} ∶ {v["lp"][1-seat]}'
            if event["event"] == "lp":
                parts.append(f'<div class="lp">生命值变动　<b>{lp}</b></div>')
            if event["event"] != "action":
                continue
            p, d = event["prompt"], event["decision"]
            picked = [p["actions"][i] for i in d["picks"]]
            action = "、".join(map(describe, picked)) or "不选择"
            detail = "　/　".join(map(describe, p["actions"])) or "无"
            hand = "、".join(escape(name(c)) for c in v["hand"]) or "空"
            minor = all(a["kind"] in ("pass", "no", "place", "position", "finish") for a in picked)
            billed = event["billable_ns"]
            kind = "auto" if event["automatic"] else p["kind"]
            timing = "自动 · 0 ms" if event["automatic"] else f"{billed/1e6:.4f} ms"
            parts.append(f"""<details class="{'minor' if minor else 'move'}" data-id="{p['request_id']}"
                 data-kind="{kind}" data-cost="{billed}">
            <summary><small>#{p['request_id']} · {KINDS[p['kind']]}</small><b>{action}</b><em>{timing}</em></summary>
            <div class="extra">策略记录　{escape(d['reason'])}<br>当时手牌　{hand}<br>可选动作　{detail}
            <br>行动前 LP　{lp}　·　完整响应 {event['total_ns']/1e6:.4f} ms\u3000
            ·　行动后余 {event['timer']['remaining_ns']/SECOND:.7f} 秒</div></details>""")
        parts.append("</section>")
    parts.append("</article>")
    return "".join(parts)


PAGE = """<!doctype html><html lang="zh-Hans"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<title>YGO Agent · 对局复盘与决策计时</title><style>
*{box-sizing:border-box}body{margin:0;color:#162e3b;background:#f3f6f6;font:16px/1.65 "Microsoft YaHei UI",sans-serif;
font-variant-numeric:tabular-nums}main{max-width:1020px;margin:auto;padding:30px 22px 70px}
h1,h2,h3,p{margin:0}h1{font-size:clamp(24px,4vw,36px);margin:6px 0}h2{font-size:26px}h3{font-size:20px}
small,em,p,footer{color:#4a6471;font-size:14px;font-style:normal}a{color:#006c60;text-decoration:none}
nav,.bar,.chips,header,.model,summary{display:flex;align-items:center;gap:14px;flex-wrap:wrap}
nav{margin:18px 0}nav a{border-bottom:2px solid #008575;font-weight:bold}.bar{margin:10px 0}
input,select{accent-color:#008372;font:inherit;vertical-align:middle;max-width:100%}
select{border:1px solid #aac2c5;padding:4px;border-radius:6px;color:inherit}
aside,article{background:white;padding:22px 26px;margin:18px 0;border:1px solid #d5e1e1;border-radius:14px}
aside{border-top:4px solid #007769}header,.model{justify-content:space-between}header small{letter-spacing:.1em}
strong{font:700 30px "Segoe UI",sans-serif;color:#006e60}.metrics{display:grid;grid-template-columns:repeat(4,1fr);
margin:16px 0;gap:10px;color:#526b77;font-size:14px}.metrics b{display:block;font-size:19px;color:#152f3d}
.model{background:#173745;color:#fff;padding:12px 15px;border-radius:7px}.model output{color:#92f3d7;font-weight:bold}
.model output.late{color:#ffca8e}.chips{gap:8px;margin:14px 0;font-size:13px}.chips span{background:#edf3f4;padding:3px 8px;border-radius:4px}
section{margin:24px 0 10px}h3 small{margin-left:10px}section p{margin:2px 0 10px}
summary{cursor:pointer;list-style:none;padding:9px 0;font-size:15px;flex-wrap:nowrap}summary:hover{background:#f2f8f7}
summary small{min-width:118px}summary b{flex:1}summary em{white-space:nowrap}summary:before{content:"＋";color:#007769}
details[open] summary:before{content:"−"}details{border-top:1px solid #e5edee}
.extra{padding:10px 16px 12px;background:#f6f9f9;color:#3d5866;font-size:14px;overflow-wrap:anywhere}
.lp{background:#e5f6f1;color:#005949;padding:6px 18px;text-align:right}.minor b{font-weight:400}
.focus .minor{display:none}footer{margin-top:16px}#value{display:inline-block;min-width:66px;color:#006e60}
@media(max-width:680px){main{padding:15px 10px}aside,article{padding:15px}.metrics{grid-template-columns:1fr 1fr}
summary{flex-wrap:wrap;gap:4px 8px}summary b{width:100%;flex-basis:100%;order:3}summary em{margin-left:auto}h3 small{display:block;margin:0}}
</style></head><body><main><small>YGO AGENT　/　BO1　/　玩家视角</small><h1>对局复盘与决策计时</h1>
<p>按实战顺序展开每条动作，可查看当时手牌、候选和策略记录。生命值按我方在前排列。页面包含我方手牌，仅供个人复盘。</p>
<nav>{{NAV}}</nav><aside><b>如果模型每次响应都需要等待，还能按时打完吗？</b>
<div class="bar"><label>额外等待　<input id="delay" type="range" min="0" max="15" step=".25" value="5">
<b id="value">5 秒</b></label><select id="scope" aria-label="调用模型的询问范围">
<option value="all">所有需要选择的询问</option><option value="phase">仅主要阶段与战斗指令</option>
<option value="chain">仅连锁选择</option></select></div>
<p>按原局逐次增加固定等待，其他动作保留实测耗时。每回合结转并按上限加时，超时即停。此处只估算时间，未调用模型。下方动作和实测数据保持不变。</p>
<label><input type="checkbox" id="focus"> 只看关键动作，折叠放弃、位置和表示形式等记录</label></aside>
{{MATCHES}}<footer>本机决策计时初始 300 秒，己方回合加 60 秒，对方回合加 30 秒。先攻上限 300 秒，后攻上限 330 秒。首回合也计加时。只有一个合法单选时由客户端处理。完整响应另含解码、编码与发送。策略记录来自本地规则，可能省略具体卡效。</footer>
</main><script>
const get = id => document.getElementById(id)
function estimate(game, wait, scope) {
  let left = 300e9, count = 0, cap = Number(game.dataset.cap)*1e9
  for (const turn of game.querySelectorAll('section')) {
    left = Math.min(cap, left + Number(turn.dataset.bonus)*1e9)
    for (const row of turn.querySelectorAll('details')) {
      const {kind, cost, id} = row.dataset
      if (kind === 'auto') continue
      if (scope === 'all' || (scope === 'phase' && ['main','battle'].includes(kind)) || (scope === 'chain' && kind === 'chain')) {
        left -= wait*1e9
        count++
      }
      left -= Number(cost)
      if (left <= 0) return [true, '第 '+count+' 次调用时超时 · 询问 #'+id]
    }
  }
  return [false, '可完成 · 调用 '+count+' 次 · 余 '+(left/1e9).toFixed(3)+' 秒']
}
function update(){
  const delay=Number(get('delay').value)
  get('value').textContent=delay+' 秒'
  document.body.classList.toggle('focus',get('focus').checked)
  for (const game of document.querySelectorAll('article')){
    const out=game.querySelector('output')
    const [late, text]=estimate(game,delay,get('scope').value)
    out.classList.toggle('late',late)
    out.textContent=text
  }
}
for (const id of ['delay','scope','focus']) get(id).addEventListener('input',update)
update()
</script></body></html>"""


def export_review(root: Path, folders: list[Path], target: Path) -> None:
    if target.suffix.lower() != ".html" or target.resolve().is_relative_to(root.resolve()):
        raise ValueError("请选择游戏目录之外的新 .html 文件")
    catalog = CardCatalog(root)

    def name(code):
        card = catalog.get(code) if code else None
        return card.name if card else (str(code) if code else "未知")

    matches, nav = [], []
    for number, folder in enumerate(folders, 1):
        report = json.loads((folder / "summary.json").read_text("utf-8"))
        with (folder / "events.jsonl").open(encoding="utf-8") as source:
            records = [json.loads(line) for line in source if line.strip()]
        matches.append(render_match(report, records, name, number))
        side = "先攻" if report["timer"]["going_first"] else "后攻"
        nav.append(f'<a href="#m{number}">第 {number} 局 · {side}</a>')
    with target.open("x", encoding="utf-8") as output:
        output.write(PAGE.replace("{{NAV}}", "".join(nav)).replace("{{MATCHES}}", "".join(matches)))
