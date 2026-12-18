"""Щотижневий звіт для планування контенту: статистика наших постів + теми тижня в Україні.

  python weekly_report.py            # пише reports/YYYY-MM-DD.md
  python weekly_report.py --days 14  # за скільки днів брати пости (типово 14)

Що збирає:
  1. Статистику кожного опублікованого поста з черги (перегляди, лайки, відповіді, репости, цитати, шери).
     Потрібен дозвіл threads_manage_insights у токені; без нього звіт про це скаже і піде далі.
  2. Підсумки по рубриках і пост з фото vs без фото.
  3. Тренди Google в Україні за добу (RSS) - сирий список, з якого Claude вибирає теми про роботу.
Звіт читає щотижнева задача Claude, яка пише пости на наступний тиждень.
"""
from __future__ import annotations

import argparse
import statistics
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import timedelta

import requests

import autopost
from threads_api import BASE_DIR, Threads, ThreadsError

METRICS = "views,likes,replies,reposts,quotes,shares"
REPORTS = BASE_DIR / "reports"


def post_insights(api: Threads, media_id: str) -> dict:
    data = api._get(f"{media_id}/insights", metric=METRICS).get("data", [])
    out = {}
    for m in data:
        vals = m.get("values") or [{}]
        out[m["name"]] = (m.get("total_value") or {}).get("value", vals[0].get("value", 0)) or 0
    return out


def google_trends_ua() -> list[str]:
    r = requests.get("https://trends.google.com/trending/rss?geo=UA", timeout=30,
                     headers={"User-Agent": "chesno-robota-bot/1.0"})
    r.raise_for_status()
    root = ET.fromstring(r.content)
    ns = {"ht": "https://trends.google.com/trending/rss"}
    out = []
    for item in root.iter("item"):
        title = item.findtext("title") or ""
        traffic = item.findtext("ht:approx_traffic", default="", namespaces=ns)
        news = [n.findtext("ht:news_item_title", default="", namespaces=ns)
                for n in item.findall("ht:news_item", ns)][:2]
        out.append(f"{title} ({traffic})" + (f": {' / '.join(x for x in news if x)}" if news else ""))
    return out


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--days", type=int, default=14)
    args = p.parse_args()

    rows = autopost.read_queue()
    since = autopost.now() - timedelta(days=args.days)
    posted = [r for r in rows if r["status"] == "posted" and r["post_id"] and r["posted_at"]
              and autopost.parse_dt(r["posted_at"]) >= since]
    lines = [f"# Звіт {autopost.now():%Y-%m-%d}", "", f"Постів за {args.days} днів: {len(posted)}", ""]

    stats = []
    err = None
    try:
        api = Threads()
        for r in posted:
            try:
                stats.append((r, post_insights(api, r["post_id"])))
            except ThreadsError as e:
                err = str(e)
                break
    except Exception as e:  # немає токена тощо
        err = str(e)
    if err:
        lines += [f"Статистику не отримано: {err[:300]}",
                  "(Ймовірно, токену бракує дозволу threads_manage_insights.)", ""]
    if stats:
        stats.sort(key=lambda x: (x[1].get("replies", 0), x[1].get("views", 0)), reverse=True)
        lines += ["## Пости (за відповідями)", "", "| id | рубрика | фото | перегл. | лайки | відп. | репости | текст |",
                  "|---|---|---|---|---|---|---|---|"]
        for r, s in stats:
            text = r["text"].replace("\n", " / ").replace("|", "/")[:90]
            lines.append(f"| {r['id']} | {r.get('rubric', '')} | {'так' if r['image'] else ''} | {s.get('views', 0)} | "
                         f"{s.get('likes', 0)} | {s.get('replies', 0)} | {s.get('reposts', 0)} | {text} |")
        groups = defaultdict(list)
        for r, s in stats:
            groups[f"рубрика {r.get('rubric') or '-'}"].append(s)
            groups["з фото" if r["image"] else "без фото"].append(s)
        lines += ["", "## Середні значення", "", "| група | постів | перегл. | лайки | відп. |", "|---|---|---|---|---|"]
        for g, ss in sorted(groups.items()):
            avg = lambda k: round(statistics.mean(x.get(k, 0) for x in ss), 1)
            lines.append(f"| {g} | {len(ss)} | {avg('views')} | {avg('likes')} | {avg('replies')} |")
        lines.append("")

    try:
        trends = google_trends_ua()
        lines += ["## Google Trends, Україна (останні)", ""] + [f"- {t}" for t in trends[:30]] + [""]
    except Exception as e:
        lines += [f"Google Trends не отримано: {e}", ""]

    REPORTS.mkdir(exist_ok=True)
    path = REPORTS / f"{autopost.now():%Y-%m-%d}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    print(f"\nЗбережено: {path}")


if __name__ == "__main__":
    main()
