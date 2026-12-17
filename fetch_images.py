"""Підбирає стокові фото з Pexels для постів у черзі.

Для кожного поста зі status=queued, де заповнено image_query (англійською, напр. "empty office pizza party")
і порожня колонка image, шукає фото на Pexels, зберігає його в images/<id поста>.jpg
і записує шлях у колонку image. Далі autopost.py публікує пост з цією картинкою.

  python fetch_images.py              # обробити пости на найближчі FETCH_DAYS днів (типово 3)
  python fetch_images.py --dry-run    # лише показати, що знайдеться

Потрібен безкоштовний ключ PEXELS_API_KEY (https://www.pexels.com/api/).
Колонка image_credit отримує автора фото і посилання (ліцензія Pexels дозволяє без підпису,
але автора зберігаємо про всяк випадок).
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

API = "https://api.pexels.com/v1/search"
IMAGES = BASE_DIR / "images"
FETCH_DAYS = int(os.environ.get("FETCH_DAYS", "3"))


def used_photo_ids(rows: list[dict]) -> set[str]:
    ids = set()
    for r in rows:
        credit = r.get("image_credit") or ""
        if "pexels.com/photo/" in credit:
            ids.add(credit.rstrip("/").rsplit("-", 1)[-1])
    return ids


def search(key: str, query: str, orientation: str) -> list[dict]:
    resp = requests.get(API, headers={"Authorization": key}, timeout=30,
                        params={"query": query, "orientation": orientation, "per_page": 15})
    resp.raise_for_status()
    return resp.json().get("photos", [])


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    key = os.environ.get("PEXELS_API_KEY", "").strip()
    if not key:
        print("Немає PEXELS_API_KEY, картинки не підбираю.")
        return
    rows = autopost.read_queue()
    if "image_query" not in autopost._extra_fields:
        print("У черзі немає колонки image_query.")
        return
    for extra in ("image_credit",):
        if extra not in autopost._extra_fields:
            autopost._extra_fields.append(extra)

    horizon = autopost.now() + timedelta(days=FETCH_DAYS)
    todo = [r for r in rows if r["status"] == "queued" and not r["image"]
            and (r.get("image_query") or "").strip()
            and r["scheduled_at"] and autopost.parse_dt(r["scheduled_at"]) <= horizon]
    if not todo:
        print("Немає постів, яким потрібна картинка.")
        return

    used = used_photo_ids(rows)
    IMAGES.mkdir(exist_ok=True)
    changed = 0
    for r in todo:
        query = r["image_query"].strip()
        photos = []
        for orientation in ("square", "landscape"):
            try:
                photos = [ph for ph in search(key, query, orientation) if str(ph["id"]) not in used]
            except requests.RequestException as e:
                print(f"#{r['id']}: помилка Pexels: {e}")
                break
            if photos:
                break
        if not photos:
            print(f"#{r['id']}: нічого не знайдено за «{query}», пост вийде без картинки")
            continue
        ph = random.choice(photos[:5])
        used.add(str(ph["id"]))
        print(f"#{r['id']}: «{query}» -> {ph['url']}")
        if args.dry_run:
            continue
        try:
            img = requests.get(ph["src"]["large"], timeout=60)
            img.raise_for_status()
        except requests.RequestException as e:
            print(f"  не вдалося завантажити: {e}")
            continue
        path = IMAGES / f"{r['id']}.jpg"
        path.write_bytes(img.content)
        r["image"] = f"images/{path.name}"
        r["image_credit"] = f"{ph.get('photographer', '')} {ph['url']}".strip()
        if not r["image_alt"]:
            r["image_alt"] = (ph.get("alt") or "")[:300]
        changed += 1
    if changed:
        autopost.write_queue(rows)
    print(f"Додано картинок: {changed}")


if __name__ == "__main__":
    sys.exit(main())
