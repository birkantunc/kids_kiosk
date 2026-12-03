import json
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import urllib.error

import ssl
SSL_CTX = ssl._create_unverified_context()

MODE = "list"  # "list" (uses SOURCE_JSON) or "all" (full ARASAAC catalog)
SOURCE_JSON = Path("words_source.json")
OUTPUT_JSON = Path("words.json")
IMAGE_DIR = Path("word_images")

MIN_LEN = 4
MAX_LEN = 10   # Set to None for no upper limit
IMG_SIZE = 500 # 300 or 500
MAX_WORKERS = 4
VERBOSE = True

HEADERS = {"User-Agent": "KioskWordDownloader/1.0"}
WORD_RE = re.compile(r"^[a-z]+$")


def fetch_bytes(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status}")
        return resp.read()


def fetch_json(url: str):
    return json.loads(fetch_bytes(url).decode("utf-8"))


def is_valid_word(w: str) -> bool:
    if len(w) < MIN_LEN:
        return False
    if MAX_LEN is not None and len(w) > MAX_LEN:
        return False
    return bool(WORD_RE.match(w))


def is_kid_safe(item: dict) -> bool:
    return not item.get("sex", False) and not item.get("violence", False)


def get_targets_from_list() -> list[tuple[str, int | None]]:
    data = json.loads(SOURCE_JSON.read_text(encoding="utf-8"))
    raw = data if isinstance(data, list) else data.get("words", [])
    seen = set()
    targets = []
    for entry in raw:
        w = (entry["word"] if isinstance(entry, dict) else str(entry)).strip().lower()
        if is_valid_word(w) and w not in seen:
            seen.add(w)
            targets.append((w, None))
    return targets


def get_targets_from_all() -> list[tuple[str, int]]:
    catalog = fetch_json("https://api.arasaac.org/v1/pictograms/all/en")
    word_to_id: dict[str, int] = {}
    for item in catalog:
        if not is_kid_safe(item):
            continue
        pic_id = item.get("_id")
        if not pic_id:
            continue
        for kw_obj in item.get("keywords", []):
            w = str(kw_obj.get("keyword", "")).strip().lower()
            if is_valid_word(w) and w not in word_to_id:
                word_to_id[w] = pic_id
    return sorted(word_to_id.items())


def resolve_pic_id(word: str) -> int | None:
    encoded = urllib.parse.quote(word)
    for endpoint in ("bestsearch", "search"):
        url = f"https://api.arasaac.org/v1/pictograms/en/{endpoint}/{encoded}"
        try:
            results = fetch_json(url)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue
            if VERBOSE:
                print(f"[FAIL {endpoint}] {word} -> {url} | {e}")
            return None
        except Exception as e:
            if VERBOSE:
                print(f"[FAIL {endpoint}] {word} -> {url} | {type(e).__name__}: {e}")
            return None
        for item in results:
            if is_kid_safe(item) and item.get("_id"):
                return item["_id"]
    if VERBOSE:
        print(f"[NO MATCH] {word}")
    return None


def download_one(word: str, pic_id: int | None) -> dict | None:
    img_path = IMAGE_DIR / f"{word}.png"
    rel_path = f"{IMAGE_DIR.name}/{word}.png"

    if img_path.exists() and img_path.stat().st_size > 100:
        return {"word": word, "image": rel_path}

    img_url = None
    try:
        if pic_id is None:
            pic_id = resolve_pic_id(word)
            if pic_id is None:
                return None

        img_url = f"https://static.arasaac.org/pictograms/{pic_id}/{pic_id}_{IMG_SIZE}.png"
        data = fetch_bytes(img_url)
        if not data.startswith(b"\x89PNG"):
            if VERBOSE:
                print(f"[NOT PNG] {word} -> {img_url}")
            return None

        img_path.write_bytes(data)
        time.sleep(0.05)
        return {"word": word, "image": rel_path}
    except Exception as e:
        if VERBOSE:
            print(f"[FAIL image] {word} -> {img_url} | {type(e).__name__}: {e}")
        return None


def save_json(entries: list[dict]) -> None:
    entries_sorted = sorted(entries, key=lambda x: x["word"])
    OUTPUT_JSON.write_text(
        json.dumps({"words": entries_sorted}, indent=2),
        encoding="utf-8",
    )


def main():
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    targets = get_targets_from_all() if MODE == "all" else get_targets_from_list()
    print(f"Found {len(targets)} candidate words.")

    downloaded = []
    try:
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            futures = {pool.submit(download_one, w, pid): w for w, pid in targets}
            for i, fut in enumerate(as_completed(futures), 1):
                result = fut.result()
                if result:
                    downloaded.append(result)
                if i % 50 == 0 or i == len(targets):
                    print(f"[{i}/{len(targets)}] saved: {len(downloaded)}")
    finally:
        save_json(downloaded)
        print(f"Done. Wrote {len(downloaded)} words to {OUTPUT_JSON}.")


if __name__ == "__main__":
    main()