"""Render the LinkedIn / README images (1080x1350 PNG) from real results and real model answers.

  uv run python scripts/make_post_images.py     # needs chromium on PATH
Writes docs/img/{1_demo,2_results,3_hinglish_and_refusal}.png
"""
import html
import json
import re
import subprocess
from pathlib import Path

OUT = Path("docs/img")
R = Path("results")
W, H = 1080, 1350

CSS = """
*{box-sizing:border-box;margin:0;padding:0}
body{width:1080px;height:1350px;background:#f6f5f1;font-family:'Fira Sans',sans-serif;color:#191919;
  padding:72px 72px 60px;display:flex;flex-direction:column}
.kicker{font-size:22px;font-weight:600;color:#257de0;letter-spacing:.02em}
h1{font-size:58px;line-height:1.08;font-weight:700;margin:14px 0 0;letter-spacing:-.015em}
h1 em{font-style:normal;color:#257de0}
.sub{font-size:25px;line-height:1.4;color:#555;margin-top:18px;max-width:900px}
.card{background:#fff;border:1px solid #e4e2dc;border-radius:20px;padding:30px 34px}
.q{display:inline-block;background:#191919;color:#fff;font-size:28px;padding:16px 24px;border-radius:18px 18px 18px 4px;
  font-weight:500;line-height:1.3}
.lbl{font-size:16px;font-weight:600;color:#888;text-transform:none;letter-spacing:.04em;margin-bottom:10px}
pre{font-family:'Fira Mono','DejaVu Sans Mono',monospace;font-size:17.5px;line-height:1.55;white-space:pre-wrap;color:#2b2b2b}
.kw{color:#6a4ce2;font-weight:600}.fn{color:#257de0}.str{color:#008a17}
.expl{font-size:24px;line-height:1.45}
.expl b{font-weight:600}
.foot{margin-top:auto;display:flex;justify-content:space-between;align-items:center;font-size:19px;color:#777;
  border-top:1px solid #dcd9d1;padding-top:22px}
.foot b{color:#191919;font-weight:600}
.pill{display:inline-block;font-size:17px;font-weight:600;padding:5px 12px;border-radius:999px;background:#e7f0fc;color:#1b5fae}
"""


def page(body: str) -> str:
    return f"<!doctype html><html><head><meta charset=utf-8><style>{CSS}</style></head><body>{body}</body></html>"


def foot() -> str:
    return ('<div class="foot"><span><b>InvenTalk</b> · Qwen3.5-2B + LoRA · trained with Adaption AutoScientist</span>'
            '<span>Adaptive Intelligence Challenge</span></div>')


def sql_html(sql: str) -> str:
    s = html.escape(sql)
    s = re.sub(r"('[^']*')", r'<span class="str">\1</span>', s)
    kws = r"\b(SELECT|FROM|JOIN|ON|WHERE|GROUP BY|ORDER BY|AND|AS|DESC|SUM|COUNT|INTERVAL|date_trunc)\b"
    s = re.sub(kws, lambda m: f'<span class="{"fn" if m.group(1) in ("SUM","COUNT","date_trunc") else "kw"}">{m.group(1)}</span>', s)
    for k in ("FROM", "JOIN", "WHERE", "GROUP BY", "ORDER BY"):
        s = s.replace(f'<span class="kw">{k}</span>', f'\n<span class="kw">{k}</span>')
    return s.strip()


def hbar_svg(rows, w=870, bar_h=25, gap=8, label_w=230, fmt=lambda v: f"{v:.1f} L"):
    mx = max(v for _, v in rows)
    plot = w - label_w - 90
    h = len(rows) * (bar_h + gap)
    out = [f'<svg width="{w}" height="{h}" xmlns="http://www.w3.org/2000/svg" font-family="Fira Sans">']
    for i, (k, v) in enumerate(rows):
        y = i * (bar_h + gap)
        bw = max(4, v / mx * plot)
        fill = "#257de0" if i == 0 else "#9cc3ef"
        out.append(f'<text x="{label_w-14}" y="{y+bar_h/2+7}" text-anchor="end" font-size="20" fill="#333">{html.escape(k)}</text>')
        out.append(f'<rect x="{label_w}" y="{y}" width="{bw}" height="{bar_h}" rx="4" fill="{fill}"/>')
        out.append(f'<text x="{label_w+bw+10}" y="{y+bar_h/2+7}" font-size="19" fill="#555">{fmt(v)}</text>')
    out.append("</svg>")
    return "".join(out)


def demo():
    sql = ("SELECT w.warehouse_name, SUM(s.quantity * p.unit_cost) AS stock_value FROM stock_levels s "
           "JOIN products p ON p.product_id = s.product_id JOIN warehouses w ON w.warehouse_id = s.warehouse_id "
           "GROUP BY w.warehouse_name ORDER BY stock_value DESC")
    rows = [("Jaipur Store", 90.53), ("Ahmedabad Store", 81.00), ("Pune Central", 80.33), ("Bengaluru Regional", 73.94),
            ("Delhi Regional", 72.26), ("Mumbai Regional", 68.26), ("Chennai Store", 65.67), ("Hyderabad Store", 64.70),
            ("Kolkata Regional", 54.90)]
    body = f"""
<div class=kicker>InvenTalk · open-weights 2B model</div>
<h1 style="font-size:52px">Ask your inventory database.<br><em>Get SQL, a chart and real numbers.</em></h1>
<div style="margin-top:32px"><span class=q style="font-size:25px">I need a chart of inventory value for each of our warehouses, biggest first.</span></div>
<div class=card style="margin-top:22px;padding:24px 34px"><div class=lbl>MODEL OUTPUT · PostgreSQL + chart spec <span class=pill style="margin-left:8px">bar</span></div>
<pre>{sql_html(sql)}</pre></div>
<div class=card style="margin-top:16px;padding:24px 34px;margin-bottom:24px"><div class=lbl>RUN READ-ONLY · stock value, ₹ lakh</div>{hbar_svg(rows)}
<div class=expl style="margin-top:14px;font-size:22px">9 warehouses, total <b>₹6.52 crore</b>. Highest: <b>Jaipur Store</b> (90.53 lakh). Lowest: Kolkata Regional (54.90 lakh).</div>
<div style="font-size:17px;color:#888;margin-top:8px">Explanation is computed from the returned rows, never written by the model.</div></div>
{foot()}"""
    return page(body)


def load(name):
    p = R / f"Qwen3.5-2B_{name}.json"
    return json.loads(p.read_text()) if p.exists() else None


def results():
    sets = [("test_phrasing", "Held-out phrasings", "500 questions"), ("handwritten", "Hand-written", "30 questions, incl. Hinglish")]
    models = [("base", "Qwen3.5-2B, untuned", "#c9c6bd"), ("fewshot", "+ business rules & 3 examples", "#9a978f"),
              ("ft", "InvenTalk (LoRA)", "#257de0")]
    groups = []
    for key, title, sub in sets:
        bars = []
        for m, lab, col in models:
            d = load(f"{m}_{key}")
            v = d["exec_match"] * 100 if d else None
            width = (v or 0) / 100 * 600
            val = f"{v:.1f}%" if v is not None else "pending"
            weight = 700 if m == "ft" else 400
            bars.append(f"""<div style="display:flex;align-items:center;margin-top:12px">
<div style="width:300px;font-size:20px;color:#444;font-weight:{weight}">{lab}</div>
<div style="width:{max(width,4)}px;height:46px;background:{col};border-radius:4px"></div>
<div style="margin-left:14px;font-size:24px;font-weight:{weight};color:#191919">{val}</div></div>""")
        groups.append(f'<div class=card style="margin-top:22px"><div style="font-size:26px;font-weight:600">{title} '
                      f'<span style="font-size:19px;color:#888;font-weight:400">· {sub}</span></div>{"".join(bars)}</div>')
    hb, hf = load("base_test_phrasing"), load("ft_test_phrasing")
    stats = [("SQL error rate", f'{hb["sql_error_rate"]*100:.0f}%', f'{hf["sql_error_rate"]*100:.0f}%'),
             ("Valid JSON", f'{hb["json_valid"]*100:.0f}%', f'{hf["json_valid"]*100:.0f}%'),
             ("Right chart type", f'{hb["chart_type"]*100:.0f}%', f'{hf["chart_type"]*100:.0f}%')]
    tiles = "".join(f'<div class=card style="flex:1;padding:22px 24px"><div class=lbl>{n.upper()}</div>'
                    f'<div style="font-size:22px;color:#888">{a} <span style="color:#bbb">→</span> '
                    f'<span style="font-size:40px;font-weight:700;color:#191919">{b}</span></div></div>' for n, a, b in stats)
    body = f"""
<div class=kicker>Execution accuracy · SQL is run, rows are compared</div>
<h1>Same 2B model.<br><em>Fine-tuned on one schema.</em></h1>
<div class=sub>Both test sets were frozen and hashed before training. Greedy decoding, 4-bit, on a 4 GB laptop GPU.</div>
{''.join(groups)}
<div style="display:flex;gap:16px;margin-top:22px">{tiles}</div>
<div style="font-size:17px;color:#888;margin-top:10px">Tiles: 500 held-out questions, untuned → InvenTalk.</div>
{foot()}"""
    return page(body)


def hinglish():
    sql = ("SELECT date_trunc('month', m.txn_date)::date AS month, SUM(m.quantity) AS qty_out FROM stock_movements m "
           "WHERE m.txn_type = 'OUT' AND m.txn_date >= date_trunc('month', CURRENT_DATE) - INTERVAL '2 months' "
           "GROUP BY 1 ORDER BY 1")
    pts = [("Oct 2026", 48347), ("Nov 2026", 47416), ("Dec 2026*", 30096)]
    # simple line svg
    w, h, pad = 880, 220, 60
    xs = [pad + i * (w - 2 * pad) / 2 for i in range(3)]
    ys = [30 + (1 - v / 52000) * (h - 70) for _, v in pts]
    path = " ".join(f"{'M' if i == 0 else 'L'}{x:.0f},{y:.0f}" for i, (x, y) in enumerate(zip(xs, ys)))
    svg = [f'<svg width="{w}" height="{h}" font-family="Fira Sans">',
           f'<line x1="{pad}" x2="{w-pad}" y1="{h-40}" y2="{h-40}" stroke="#e4e2dc"/>',
           f'<path d="{path}" fill="none" stroke="#257de0" stroke-width="3"/>']
    for (k, v), x, y in zip(pts, xs, ys):
        svg.append(f'<circle cx="{x}" cy="{y}" r="7" fill="#257de0" stroke="#fff" stroke-width="2"/>')
        svg.append(f'<text x="{x}" y="{y-16}" text-anchor="middle" font-size="20" font-weight="600" fill="#191919">{v:,}</text>')
        svg.append(f'<text x="{x}" y="{h-12}" text-anchor="middle" font-size="18" fill="#666">{k}</text>')
    svg.append("</svg>")
    a = load("ft_handwritten")["abstain_correct"]
    ABST = f"{round(a*4)} of 4 hand-written ones"
    body = f"""
<div class=kicker>English or Hinglish · and questions the data can’t answer</div>
<h1>Ask like you talk.</h1>
<div style="margin-top:34px"><span class=q>Pichle 3 mahine mein har mahine kitna maal bahar gaya?</span></div>
<div class=card style="margin-top:22px"><div class=lbl>MODEL OUTPUT <span class=pill style="margin-left:8px">line</span></div>
<pre>{sql_html(sql)}</pre>
<div style="margin-top:14px">{''.join(svg)}</div>
<div class=expl style="margin-top:6px">Qty out went from <b>48,347</b> in Oct to <b>30,096</b> in Dec (−38%).<br>
<span style="color:#777;font-size:20px">*Dec 2026 is still in progress, so its value is partial. The runtime adds this note, not the model.</span></div></div>
<div style="margin-top:30px"><span class=q>Which customer ordered the most Office Chairs?</span></div>
<div class=card style="margin-top:22px;display:flex;gap:26px;align-items:center">
<pre style="font-size:24px;flex:none">{{"sql": <span class=kw>null</span>, "chart": <span class=kw>null</span>}}</pre>
<div class=expl style="font-size:21px;color:#444">No customers in this database, so no query is run. The untuned base model never refused. InvenTalk now does, though not yet every time ({ABST}): the next thing to improve.</div></div>
{foot()}"""
    return page(body)


def shot(name: str, doc: str) -> None:
    src = OUT / f"{name}.html"
    src.write_text(doc)
    png = OUT / f"{name}.png"
    subprocess.run(["chromium", "--headless=new", "--disable-gpu", "--hide-scrollbars", f"--window-size={W},{H}",
                    "--force-device-scale-factor=1", f"--screenshot={png.resolve()}", src.resolve().as_uri()],
                   check=True, capture_output=True)
    src.unlink()
    print("wrote", png)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    shot("1_demo", demo())
    shot("2_results", results())
    shot("3_hinglish_and_refusal", hinglish())
