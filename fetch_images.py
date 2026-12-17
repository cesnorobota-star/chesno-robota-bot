"""Підбирає безкоштовні стокові фото для постів у черзі.

Для кожного поста зі status=queued, де заповнено image_query (англійською, напр. "empty office pizza party")
і порожня колонка image, шукає фото, зберігає його в images/<id поста>.jpg і записує шлях у колонку image.
Далі autopost.py публікує пост з цією картинкою.

Джерела (по черзі, доки щось знайдеться):
  1. Pixabay - якщо є секрет PIXABAY_API_KEY (безкоштовний ключ: https://pixabay.com/api/docs/ після реєстрації)
  2. Pexels  - якщо є секрет PEXELS_API_KEY
  3. Openverse - без ключа, лише фото з ліцензіями CC0 / Public Domain (можна без підпису)

  python fetch_images.py              # обробити пости на найближчі FETCH_DAYS днів (типово 3)
  python fetch_images.py --dry-run    # лише показати, що знайдеться

Колонка image_credit отримує джерело, автора і посилання на фото.
"""
from __future__ import annotations

import argparse
import os
import random
import sys
from datetime import timedelta

import requests

import autopost
from threads_api import BASE_DIR

IMAGES = BASE_DIR / "images"
FETCH_DAYS = int(os.environ.get("FETCH_DAYS", "3"))
UA = {"User-Agent": "chesno-robota-bot/1.0"}


def pixabay(query: str) -> list[dict]:
    key = os.environ.get("PIXABAY_API_KEY", "").strip()
    if not key:
        return []
    r = requests.get("https://pixabay.com/api/", timeout=30, headers=UA, params={
        "key": key, "q": query[:100], "image_type": "photo", "safesearch": "true", "per_page": 20})
    r.raise_for_status()
    return [{"id": f"pixabay-{h['id']}", "url": h["largeImageURL"], "page": h["pageURL"],
             "author": h.get("user", ""), "alt": h.get("tags", "")} for h in r.json().get("hits", [])]


def pexels(query: str) -> list[dict]:
    key = os.environ.get("PEXELS_API_KEY", "").strip()
    if not key:
        return []
    r = requests.get("https://api.pexels.com/v1/search", timeout=30, headers={"Authorization": key, **UA},
                     params={"query": query, "per_page": 15})
    r.raise_for_status()
    return [{"id": f"pexels-{p['id']}", "url": p["src"]["large"], "page": p["url"],
             "author": p.get("photographer", ""), "alt": p.get("alt", "")} for p in r.json().get("photos", [])]


def openverse(query: str) -> list[dict]:
    r = requests.get("https://api.openverse.org/v1/images/", timeout=30, headers=UA, params={
        "q": query, "license": "cc0,pdm", "category": "photograph", "mature": "false", "page_size": 20})
    r.raise_for_status()
    out = []
    for p in r.json().get("results", []):
        if (p.get("width") or 0) < 400 or (p.get("filetype") or "jpg").lower() not in ("jpg", "jpeg", "png"):
            continue
        out.append({"id": f"openverse-{p['id']}", "url": p["url"], "page": p.get("foreign_landing_url") or p["url"],
                    "author": p.get("creator") or "", "alt": p.get("title") or ""})
    return out


PROVIDERS = [("Pixabay", pixabay), ("Pexels", pexels), ("Openverse", openverse)]


def used_photo_ids(rows: list[dict]) -> set[str]:
    return {(r.get("image_credit") or "").split(" ", 1)[0] for r in rows if r.get("image_credit")}


def find_photo(query: str, used: set[str]) -> tuple[str, dict] | bool:
    """Повертає (джерело, фото); False - ніде не знайдено; None - жодне джерело не відповіло."""
    answered = False
    for name, fn in PROVIDERS:
        try:
            photos = [p for p in fn(query) if p["id"] not in used]
        except requests.RequestException as e:
            print(f"  {name}: помилка {e}")
            continue
        answered = True
        if photos:
            return name, random.choice(photos[:5])
    return False if answered else None


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    rows = autopost.read_queue()
    if "image_query" not in autopost._extra_fields:
        print("У черзі немає колонки image_query.")
        return
    if "image_credit" not in autopost._extra_fields:
        autopost._extra_fields.append("image_credit")

    horizon = autopost.now() + timedelta(days=FETCH_DAYS)
    todo = [r for r in rows if r["status"] == "queued" and not r["image"]
            and (r.get("image_query") or "").strip() and not (r.get("image_credit") or "").startswith("none")
            and r["scheduled_at"] and autopost.parse_dt(r["scheduled_at"]) <= horizon]
    if not todo:
        print("Немає постів, яким потрібна картинка.")
        return

    used = used_photo_ids(rows)
    IMAGES.mkdir(exist_ok=True)
    changed = 0
    for r in todo:
        query = r["image_query"].strip()
        found = find_photo(query, used)
        if found is None:
            print(f"#{r['id']}: джерела фото недоступні, спробую пізніше")
            continue
        if not found:
            print(f"#{r['id']}: нічого не знайдено за «{query}», пост вийде без картинки")
            if not args.dry_run:
                r["image_credit"] = "none: нічого не знайдено"
                changed += 1
            continue
        source, ph = found
        used.add(ph["id"])
        print(f"#{r['id']}: «{query}» -> {source} {ph['page']}")
        if args.dry_run:
            continue
        try:
            img = requests.get(ph["url"], timeout=60, headers=UA)
            img.raise_for_status()
        except requests.RequestException as e:
            print(f"  не вдалося завантажити: {e}")
            continue
        ext = ".png" if img.headers.get("content-type", "").endswith("png") else ".jpg"
        path = IMAGES / f"{r['id']}{ext}"
        path.write_bytes(img.content)
        r["image"] = f"images/{path.name}"
        r["image_credit"] = f"{ph['id']} {source} {ph['author']} {ph['page']}".strip()
        if not r["image_alt"]:
            r["image_alt"] = (ph.get("alt") or "")[:300]
        changed += 1
    if changed:
        autopost.write_queue(rows)
    print(f"Оновлено постів: {changed}")


if __name__ == "__main__":
    sys.exit(main())
