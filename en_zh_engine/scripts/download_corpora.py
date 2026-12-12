"""Download 10 open-source Chinese dictionaries + 1 full Chinese encyclopedia,
parse EN -> zh-CN pairs, and merge them into data/corpora/merged_en_zh_training_pairs.jsonl.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import zipfile
from pathlib import Path
import httpx

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CORPORA_DIR = PROJECT_ROOT / "data" / "corpora"
MERGED_PAIRS_PATH = CORPORA_DIR / "merged_en_zh_training_pairs.jsonl"
CEDICT_PAIRS_PATH = PROJECT_ROOT / "data" / "dictionary" / "en_zh_training_pairs.jsonl"

SOURCES = [
    ("01_ecdict_sqlite.zip", "https://github.com/skywind3000/ECDICT/releases/download/1.0.28/ecdict-sqlite-28.zip"),
    ("02_xinhua_idiom.json", "https://raw.githubusercontent.com/pwxcoo/chinese-xinhua/master/data/idiom.json"),
    ("03_xinhua_ci.json", "https://raw.githubusercontent.com/pwxcoo/chinese-xinhua/master/data/ci.json"),
    ("04_xinhua_word.json", "https://raw.githubusercontent.com/pwxcoo/chinese-xinhua/master/data/word.json"),
    ("05_thuocl_it.txt", "https://raw.githubusercontent.com/thunlp/THUOCL/master/data/THUOCL_IT.txt"),
    ("06_thuocl_finance.txt", "https://raw.githubusercontent.com/thunlp/THUOCL/master/data/THUOCL_caijing.txt"),
    ("07_thuocl_law.txt", "https://raw.githubusercontent.com/thunlp/THUOCL/master/data/THUOCL_law.txt"),
    ("08_thuocl_medical.txt", "https://raw.githubusercontent.com/thunlp/THUOCL/master/data/THUOCL_medical.txt"),
    ("09_opencc_st_phrases.txt", "https://raw.githubusercontent.com/BYVoid/OpenCC/master/data/dictionary/STPhrases.txt"),
    ("10a_cldr_zh_territories.json", "https://raw.githubusercontent.com/unicode-org/cldr-json/main/cldr-json/cldr-localenames-full/main/zh-Hans/territories.json"),
    ("10b_cldr_en_territories.json", "https://raw.githubusercontent.com/unicode-org/cldr-json/main/cldr-json/cldr-localenames-full/main/en/territories.json"),
    ("10c_cldr_zh_languages.json", "https://raw.githubusercontent.com/unicode-org/cldr-json/main/cldr-json/cldr-localenames-full/main/zh-Hans/languages.json"),
    ("10d_cldr_en_languages.json", "https://raw.githubusercontent.com/unicode-org/cldr-json/main/cldr-json/cldr-localenames-full/main/en/languages.json"),
    ("11_encyclopedia_kaikki_chinese.jsonl", "https://kaikki.org/dictionary/Chinese/kaikki.org-dictionary-Chinese.jsonl"),
]

_POS_PREFIX_RE = re.compile(r"^(?:[a-z]+\.\s*)+", re.IGNORECASE)
_BRACKET_RE = re.compile(r"\[[^\]]*\]|\([^)]*\)")


def download_file(client: httpx.Client, filename: str, url: str) -> Path:
    dest = CORPORA_DIR / filename
    if dest.exists() and dest.stat().st_size > 0:
        print(f"  [SKIP] {filename} already exists ({dest.stat().st_size:,} bytes)")
        return dest

    t0 = time.perf_counter()
    print(f"  [DL]   {filename} <- {url}")
    tmp = dest.with_suffix(dest.suffix + ".part")
    with client.stream("GET", url) as resp:
        resp.raise_for_status()
        total = 0
        with tmp.open("wb") as fh:
            for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                fh.write(chunk)
                total += len(chunk)
    tmp.replace(dest)
    print(f"  [OK]   {filename} ({total:,} bytes in {time.perf_counter() - t0:.1f}s)")
    return dest


def extract_ecdict_pairs(zip_path: Path, out_fh) -> int:
    """Extract clean EN -> zh-CN pairs from ECDICT stardict.db inside zip."""
    db_dir = CORPORA_DIR / "ecdict_extracted"
    db_dir.mkdir(parents=True, exist_ok=True)
    db_file = None
    with zipfile.ZipFile(zip_path, "r") as zf:
        for name in zf.namelist():
            if name.endswith(".db"):
                zf.extract(name, db_dir)
                db_file = db_dir / name
                break
    if db_file is None or not db_file.exists():
        print("  [WARN] No .db found in ECDICT zip")
        return 0

    count = 0
    conn = sqlite3.connect(str(db_file))
    cur = conn.execute("SELECT word, translation FROM stardict WHERE translation IS NOT NULL")
    for word, trans in cur:
        en = str(word or "").strip()
        if not en or len(en) > 80 or not any("a" <= c.lower() <= "z" for c in en):
            continue
        # ECDICT translation lines often look like "n. 订单\nvt. 命令"
        for line in str(trans).splitlines():
            cleaned = _POS_PREFIX_RE.sub("", line).strip()
            cleaned = _BRACKET_RE.sub("", cleaned).strip()
            for part in re.split(r"[;；,，/]", cleaned):
                zh = part.strip()
                if zh and any("\u4e00" <= c <= "\u9fff" for c in zh) and len(zh) <= 24:
                    out_fh.write(json.dumps({"source_lang": "en", "target_lang": "zh-CN", "source": en, "target": zh}, ensure_ascii=False) + "\n")
                    count += 1
                    break  # Keep primary translation per POS line to avoid noise
    conn.close()
    return count


def extract_cldr_pairs(out_fh) -> int:
    count = 0
    for zh_name, en_name, key in [
        ("10a_cldr_zh_territories.json", "10b_cldr_en_territories.json", "territories"),
        ("10c_cldr_zh_languages.json", "10d_cldr_en_languages.json", "languages"),
    ]:
        zh_path = CORPORA_DIR / zh_name
        en_path = CORPORA_DIR / en_name
        if not zh_path.exists() or not en_path.exists():
            continue
        zh_data = json.loads(zh_path.read_text(encoding="utf-8"))["main"]["zh-Hans"]["localeDisplayNames"][key]
        en_data = json.loads(en_path.read_text(encoding="utf-8"))["main"]["en"]["localeDisplayNames"][key]
        for code, en_val in en_data.items():
            zh_val = zh_data.get(code)
            if en_val and zh_val and not code.endswith("-alt-variant"):
                out_fh.write(json.dumps({"source_lang": "en", "target_lang": "zh-CN", "source": en_val, "target": zh_val}, ensure_ascii=False) + "\n")
                count += 1
    return count


def extract_kaikki_pairs(jsonl_path: Path, out_fh) -> int:
    count = 0
    with jsonl_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            zh = str(row.get("word", "")).strip()
            if not zh or not any("\u4e00" <= c <= "\u9fff" for c in zh) or len(zh) > 24:
                continue
            for sense in row.get("senses", []):
                for gloss in sense.get("glosses", []):
                    en = str(gloss).strip()
                    if en and len(en) <= 100:
                        out_fh.write(json.dumps({"source_lang": "en", "target_lang": "zh-CN", "source": en, "target": zh}, ensure_ascii=False) + "\n")
                        count += 1
    return count


def main() -> None:
    CORPORA_DIR.mkdir(parents=True, exist_ok=True)
    print("=== Step 1: Downloading 10 Chinese Dictionaries + 1 Encyclopedia ===")
    with httpx.Client(follow_redirects=True, timeout=120.0) as client:
        for fname, url in SOURCES:
            download_file(client, fname, url)

    print("\n=== Step 2: Parsing & Merging EN -> zh-CN Training Corpus ===")
    counts: dict[str, int] = {}
    with MERGED_PAIRS_PATH.open("w", encoding="utf-8") as out_fh:
        # 1. Existing CC-CEDICT pairs
        cedict_cnt = 0
        if CEDICT_PAIRS_PATH.exists():
            with CEDICT_PAIRS_PATH.open("r", encoding="utf-8") as cfh:
                for line in cfh:
                    if line.strip():
                        out_fh.write(line)
                        cedict_cnt += 1
        counts["cc_cedict"] = cedict_cnt

        # 2. ECDICT
        counts["ecdict"] = extract_ecdict_pairs(CORPORA_DIR / "01_ecdict_sqlite.zip", out_fh)

        # 3. CLDR
        counts["cldr"] = extract_cldr_pairs(out_fh)

        # 4. Kaikki Chinese Encyclopedia & Dictionary
        counts["kaikki_encyclopedia"] = extract_kaikki_pairs(CORPORA_DIR / "11_encyclopedia_kaikki_chinese.jsonl", out_fh)

    total = sum(counts.values())
    print("Merged pair counts:", json.dumps(counts, indent=2))
    print(f"Total merged EN -> zh-CN training pairs: {total:,} -> {MERGED_PAIRS_PATH}")


if __name__ == "__main__":
    main()
