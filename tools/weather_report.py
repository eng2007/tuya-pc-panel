"""Собирает страницу с погодными графиками для дома.

Берёт скачанный Open-Meteo (data/weather/weather.json) и нашу историю
(data/history.db), рисует два SVG: улица за 14 дней и дом против улицы.

Координаты и название точки задаются аргументами — в коде их нет намеренно.
"""
import argparse
import json
import os
import sqlite3
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ap = argparse.ArgumentParser()
ap.add_argument("--json", default=os.path.join(ROOT, "data", "weather", "weather.json"))
ap.add_argument("--out", default=os.path.join(ROOT, "data", "weather", "weather.html"))
ap.add_argument("--name", default="Дом")
ap.add_argument("--lat", type=float, required=True,
                help="широта точки, для которой скачан прогноз")
ap.add_argument("--lon", type=float, required=True,
                help="долгота точки, для которой скачан прогноз")
ap.add_argument("--limit", type=float, default=5000,
                help="разрешённая электрическая мощность, Вт")
ARGS = ap.parse_args()

W = json.load(open(ARGS.json, encoding="utf-8"))
hourly = W["hourly"]
times = hourly["time"]
temps = hourly["temperature_2m"]
feels = hourly["apparent_temperature"]
wind = hourly["wind_speed_10m"]

now = time.time()
ts_list = [int(time.mktime(time.strptime(t, "%Y-%m-%dT%H:%M"))) for t in times]
i_now = max(i for i, t in enumerate(ts_list) if t <= now)
wmap = dict(zip(ts_list, temps, strict=True))

# --- история дома -----------------------------------------------------------
db = sqlite3.connect(os.path.join(ROOT, "data", "history.db"))
dev = json.load(open(os.path.join(ROOT, "devices.json"), encoding="utf-8"))["devices"]
heat = [k for k, v in dev.items() if v["category"] == "dlq"]
sens = [k for k, v in dev.items() if v["category"] == "wsdcg"]


def hourly_avg(device_id, dp):
    return {int(h): v for h, v in db.execute(
        "SELECT (ts/3600)*3600 h, AVG(num) FROM samples "
        "WHERE device_id=? AND dp=? AND ts>=? GROUP BY h",
        (device_id, dp, int(now) - 72 * 3600)).fetchall()}


power = {}
for k in heat:
    for h, v in hourly_avg(k, "19").items():
        power[h] = power.get(h, 0) + v / 10
inside = {}
for k in sens:
    for h, v in hourly_avg(k, "1").items():
        inside.setdefault(h, []).append(v / 10)
inside = {h: sum(v) / len(v) for h, v in inside.items()}

PAIRS = [(h, inside[h], power.get(h, 0), wmap[h]) for h in inside if h in wmap]
PAIRS.sort()
sat = [p for p in PAIRS if p[2] > 3200]
UA = sum(p / (ti - to) for _, ti, p, to in sat) / len(sat) if sat else 300
PMAX = 3559
CRIT = 5 - PMAX / UA            # улица, при которой дом держится на 5 °C

# --- геометрия --------------------------------------------------------------
CW, CH = 900, 300
PAD = {"l": 52, "r": 18, "t": 18, "b": 34}
IW, IH = CW - PAD["l"] - PAD["r"], CH - PAD["t"] - PAD["b"]

t0, t1 = ts_list[0], ts_list[-1]
all_t = temps + [v for _, v, _, _ in PAIRS]
lo = min(min(all_t), CRIT) - 2
hi = max(all_t) + 2


def X(t):
    return PAD["l"] + (t - t0) / (t1 - t0) * IW


def Y(v):
    return PAD["t"] + (1 - (v - lo) / (hi - lo)) * IH


def path(pts, fx=None, fy=None, max_gap=None):
    """SVG-путь по точкам. max_gap — разрывать линию на пропусках данных."""
    fx = fx or X
    fy = fy or Y
    out = []
    prev_t = None
    for i, (t, v) in enumerate(pts):
        brk = prev_t is not None and max_gap is not None and (t - prev_t) > max_gap
        cmd = "M" if (i == 0 or brk) else "L"
        out.append(f"{cmd}{fx(t):.1f} {fy(v):.1f}")
        prev_t = t
    return " ".join(out)


def nice_ticks(a, b, n=5):
    raw = (b - a) / n
    mag = 10 ** int(str(f"{raw:e}").split("e")[1])
    norm = raw / mag
    step = (1 if norm <= 1 else 2 if norm <= 2 else 5 if norm <= 5 else 10) * mag
    out, v = [], (int(a / step)) * step
    while v <= b:
        if v >= a:
            out.append(round(v, 6))
        v += step
    return out


def day_label(t):
    return time.strftime("%d.%m", time.localtime(t))


# --- график 1: улица --------------------------------------------------------
past = [(t, v) for t, v in zip(ts_list, temps, strict=True) if t <= now]
fut = [(t, v) for t, v in zip(ts_list, temps, strict=True) if t >= now]

g1 = []
for tk in nice_ticks(lo, hi):
    y = Y(tk)
    g1.append(f'<line x1="{PAD["l"]}" y1="{y:.1f}" x2="{PAD["l"]+IW}" y2="{y:.1f}" stroke="#eef1f5"/>')
    g1.append(f'<text x="{PAD["l"]-8}" y="{y+4:.1f}" text-anchor="end" class="ax">{tk:g}°</text>')
for d in range(0, 15, 2):
    t = t0 + d * 86400
    if t > t1:
        break
    g1.append(f'<text x="{X(t):.1f}" y="{CH-12}" text-anchor="middle" class="ax">{day_label(t)}</text>')

# зона прогноза
g1.append(f'<rect x="{X(now):.1f}" y="{PAD["t"]}" width="{PAD["l"]+IW-X(now):.1f}" '
          f'height="{IH}" fill="#2563eb" opacity=".05"/>')
g1.append(f'<text x="{X(now)+8:.1f}" y="{PAD["t"]+14}" class="ax" fill="#2563eb">прогноз</text>')
# ноль и критическая линия
g1.append(f'<line x1="{PAD["l"]}" y1="{Y(0):.1f}" x2="{PAD["l"]+IW}" y2="{Y(0):.1f}" stroke="#c8d0da"/>')
g1.append(f'<line x1="{PAD["l"]}" y1="{Y(CRIT):.1f}" x2="{PAD["l"]+IW}" y2="{Y(CRIT):.1f}" '
          f'stroke="#dc2626" stroke-dasharray="5 4" stroke-width="1.4"/>')
g1.append(f'<text x="{PAD["l"]+6}" y="{Y(CRIT)-7:.1f}" class="ax" fill="#dc2626" '
          f'paint-order="stroke" stroke="#fff" stroke-width="3">'
          f'порог для +5 °C в доме: {CRIT:.1f}°</text>')
# линия температуры
g1.append(f'<path d="{path(past)}" fill="none" stroke="#2563eb" stroke-width="2.2" '
          f'stroke-linejoin="round"/>')
g1.append(f'<path d="{path(fut)}" fill="none" stroke="#2563eb" stroke-width="2.2" '
          f'stroke-dasharray="6 4" opacity=".75"/>')
# минимум прогноза
imin = min(range(i_now, len(temps)), key=lambda i: temps[i])
g1.append(f'<circle cx="{X(ts_list[imin]):.1f}" cy="{Y(temps[imin]):.1f}" r="4" fill="#dc2626"/>')
g1.append(f'<text x="{X(ts_list[imin]):.1f}" y="{Y(temps[imin])-10:.1f}" text-anchor="middle" '
          f'class="mark">{temps[imin]:.1f}° · {time.strftime("%d.%m %H:%M", time.localtime(ts_list[imin]))}</text>')
# сейчас
g1.append(f'<line x1="{X(now):.1f}" y1="{PAD["t"]}" x2="{X(now):.1f}" y2="{PAD["t"]+IH}" '
          f'stroke="#94a3b8" stroke-dasharray="3 3"/>')

svg1 = (f'<svg viewBox="0 0 {CW} {CH}" width="100%" height="{CH}">'
        f'<defs><linearGradient id="f" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0%" stop-color="#2563eb" stop-opacity=".18"/>'
        f'<stop offset="100%" stop-color="#2563eb" stop-opacity="0"/></linearGradient></defs>'
        + "".join(g1) +
        f'<path d="{path(past)} L {X(past[-1][0]):.1f} {PAD["t"]+IH} L {X(past[0][0]):.1f} {PAD["t"]+IH} Z" fill="url(#f)"/>'
        f'</svg>')

# --- график 2: дом против улицы --------------------------------------------
h0, h1 = PAIRS[0][0], PAIRS[-1][0]
vlo, vhi = min(min(p[1] for p in PAIRS), min(p[3] for p in PAIRS)) - 1, \
           max(max(p[1] for p in PAIRS), max(p[3] for p in PAIRS)) + 1


def X2(t):
    return PAD["l"] + (t - h0) / (h1 - h0) * IW


def Y2(v):
    return PAD["t"] + (1 - (v - vlo) / (vhi - vlo)) * IH


g2 = []
for tk in nice_ticks(vlo, vhi):
    y = Y2(tk)
    g2.append(f'<line x1="{PAD["l"]}" y1="{y:.1f}" x2="{PAD["l"]+IW}" y2="{y:.1f}" stroke="#eef1f5"/>')
    g2.append(f'<text x="{PAD["l"]-8}" y="{y+4:.1f}" text-anchor="end" class="ax">{tk:g}°</text>')
for d in range(0, 4):
    t = h0 + d * 86400
    if t > h1:
        break
    g2.append(f'<text x="{X2(t):.1f}" y="{CH-12}" text-anchor="middle" class="ax">{day_label(t)}</text>')

g2.append(f'<line x1="{PAD["l"]}" y1="{Y2(5):.1f}" x2="{PAD["l"]+IW}" y2="{Y2(5):.1f}" '
          f'stroke="#dc2626" stroke-dasharray="5 4" stroke-width="1.2"/>')
g2.append(f'<text x="{PAD["l"]+6}" y="{Y2(5)-6:.1f}" class="ax" fill="#dc2626">цель +5 °C</text>')
g2.append(f'<path d="{path([(p[0], p[3]) for p in PAIRS], X2, Y2, 7200)}" fill="none" stroke="#2563eb" '
          f'stroke-width="2" opacity=".85"/>')
g2.append(f'<path d="{path([(p[0], p[1]) for p in PAIRS], X2, Y2, 7200)}" fill="none" stroke="#0d9488" '
          f'stroke-width="2.4"/>')
# полосы «ТЭНы на полной мощности»
for h, _ti, p, _to in PAIRS:
    if p > 3200:
        g2.append(f'<rect x="{X2(h):.1f}" y="{PAD["t"]+IH-6}" width="{IW/((h1-h0)/3600):.1f}" '
                  f'height="5" fill="#f59e0b" opacity=".7"/>')

svg2 = f'<svg viewBox="0 0 {CW} {CH}" width="100%" height="{CH}">' + "".join(g2) + "</svg>"

# --- сводка -----------------------------------------------------------------
coldest = min(range(i_now, len(temps)), key=lambda i: temps[i])
pred_full = temps[coldest] + PMAX / UA
pred_duty = temps[coldest] + PMAX * 0.63 / UA
pred_limit = temps[coldest] + ARGS.limit / UA
pred_real = temps[coldest] + max(0, ARGS.limit - 600) / UA
need = (5 - temps[coldest]) * UA

stats = [
    ("Сейчас на улице", f"{temps[i_now]:.1f} °C", f"ощущается {feels[i_now]:.1f} °C, ветер {wind[i_now]:.0f} км/ч"),
    ("Минимум в прогнозе", f"{temps[coldest]:.1f} °C", time.strftime("%d.%m в %H:%M", time.localtime(ts_list[coldest]))),
    ("Теплопотери дома", f"{UA:.0f} Вт/К", f"по {len(sat)} часам полной мощности ТЭНов"),
    ("Держит +5 °C до", f"{CRIT:.1f} °C", "на улице — при обоих ТЭНах на 100%"),
    ("Будет в доме при минимуме", f"{pred_full:+.1f} °C", f"если греть без остановки; при текущей загрузке ≈ {pred_duty:+.1f} °C"),
    ("Нужно мощности", f"{need/1000:.2f} кВт", f"есть {PMAX/1000:.2f} кВт — не хватает {(need-PMAX)/1000:.2f} кВт"),
    (f"Потолок при вводе {ARGS.limit/1000:.0f} кВт", f"{pred_limit:+.1f} °C",
     "если всё электричество уйдёт в обогрев, без быта"),
]

rows_html = "".join(
    f'<div class="row"><span>{a}</span><b>{b}</b><em>{c}</em></div>' for a, b, c in stats)

verdict_no = pred_full < 5

html = f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<title>Погода · {ARGS.name}</title>
<style>
  :root{{--text:#0f1720;--muted:#6b7787;--line:#e6eaf0;--accent:#0d9488;--bg:#f7f9fb}}
  *{{box-sizing:border-box}}
  body{{margin:0;padding:28px 20px 48px;background:var(--bg);color:var(--text);
        font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif}}
  .wrap{{max-width:980px;margin:0 auto}}
  h1{{font-size:22px;margin:0 0 4px;letter-spacing:-.02em}}
  .sub{{color:var(--muted);font-size:13px;margin-bottom:22px}}
  .card{{background:#fff;border:1px solid var(--line);border-radius:14px;padding:16px 18px 10px;
         margin-bottom:16px;box-shadow:0 1px 2px rgba(16,24,40,.04)}}
  .card h2{{font-size:13px;font-weight:600;color:var(--muted);text-transform:uppercase;
            letter-spacing:.06em;margin:0 0 10px}}
  .ax{{font-size:10px;fill:#98a2b3;font-family:inherit}}
  .mark{{font-size:11px;fill:#dc2626;font-weight:600;font-family:inherit}}
  .legend{{display:flex;gap:16px;font-size:12px;color:var(--muted);padding:6px 4px 0}}
  .legend i{{display:inline-block;width:18px;height:3px;border-radius:2px;margin-right:6px;vertical-align:middle}}
  .row{{display:flex;align-items:baseline;gap:12px;padding:9px 2px;border-top:1px solid var(--line)}}
  .row:first-child{{border-top:none}}
  .row span{{flex:0 0 210px;color:var(--muted)}}
  .row b{{flex:0 0 120px;font-variant-numeric:tabular-nums}}
  .row em{{font-style:normal;color:var(--muted);font-size:12.5px}}
  .verdict{{border-radius:14px;padding:16px 18px;margin-bottom:16px;font-size:14.5px;line-height:1.6}}
  .bad{{background:#fef2f2;border:1px solid #fecaca;color:#7f1d1d}}
  .good{{background:#ecfdf5;border:1px solid #a7f3d0;color:#065f46}}
  .verdict b{{display:block;font-size:16px;margin-bottom:4px}}
</style></head><body><div class="wrap">
<h1>{ARGS.name}</h1>
<div class="sub">{ARGS.lat:.4f}, {ARGS.lon:.4f} ·
данные Open-Meteo, 7 дней истории + 7 дней прогноза, время московское</div>

<div class="verdict {'bad' if verdict_no else 'good'}">
  <b>{'Нет, 5 °C не удержит' if verdict_no else 'Да, 5 °C удержит'}</b>
  При {temps[coldest]:.1f} °C на улице дом с текущими двумя ТЭНами (3.56 кВт) выйдет
  примерно на {pred_full:+.1f} °C даже при непрерывной работе. Порог, ниже которого
  5 °C уже не держатся, — {CRIT:.1f} °C на улице, а в прогнозе холоднее на
  {abs(temps[coldest] - CRIT):.1f} K. Не хватает {(need - PMAX)/1000:.2f} кВт.
  При вводе {ARGS.limit/1000:.0f} кВт потолок — <b style="display:inline">{pred_limit:+.1f} °C</b>,
  и то лишь если всё электричество пустить в обогрев. С насосом, светом и
  автоматикой (~0.6 кВт) остаётся около {pred_real:+.1f} °C.
</div>

<div class="card"><h2>Улица, 14 дней</h2>{svg1}
  <div class="legend">
    <span><i style="background:#2563eb"></i>температура</span>
    <span><i style="background:#dc2626"></i>порог +5 °C в доме</span>
  </div>
</div>

<div class="card"><h2>Дом и улица, последние 3 суток</h2>{svg2}
  <div class="legend">
    <span><i style="background:#0d9488"></i>в доме (среднее по 4 датчикам)</span>
    <span><i style="background:#2563eb"></i>на улице</span>
    <span><i style="background:#f59e0b"></i>ТЭНы на полной мощности</span>
  </div>
</div>

<div class="card"><h2>Расчёт</h2>{rows_html}</div>
</div></body></html>
"""

out = ARGS.out
open(out, "w", encoding="utf-8").write(html)
print("готово:", out, len(html), "байт")
print(f"UA={UA:.0f} Вт/К  порог={CRIT:.1f}°C  прогноз min={temps[coldest]:.1f}°C  "
      f"будет={pred_full:+.1f}°C  дефицит={(need-PMAX)/1000:.2f} кВт")
