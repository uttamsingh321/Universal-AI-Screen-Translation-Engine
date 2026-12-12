"""Parse CC-CEDICT (cedict_ts.u8) into training-ready English-Chinese JSONL datasets."""

from __future__ import annotations

import json
import re
from pathlib import Path

CEDICT_LINE_RE = re.compile(r"^(\S+)\s+(\S+)\s+\[([^\]]+)\]\s+/(.+)/\s*$")


def parse_cedict_file(
    input_path: Path,
    dict_output_path: Path,
    pairs_output_path: Path,
) -> tuple[int, int]:
    """Convert raw CC-CEDICT entries into structured JSONL and (en, zh_cn) training pairs."""
    entry_count = 0
    pair_count = 0

    with (
        input_path.open("r", encoding="utf-8") as src,
        dict_output_path.open("w", encoding="utf-8") as dict_out,
        pairs_output_path.open("w", encoding="utf-8") as pairs_out,
    ):
        for raw_line in src:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue

            match = CEDICT_LINE_RE.match(line)
            if not match:
                continue

            zh_tw, zh_cn, pinyin, defs_raw = match.groups()
            definitions = [d.strip() for d in defs_raw.split("/") if d.strip()]
            if not definitions:
                continue

            entry = {
                "zh_cn": zh_cn,
                "zh_tw": zh_tw,
                "pinyin": pinyin,
                "en": definitions,
            }
            dict_out.write(json.dumps(entry, ensure_ascii=False) + "\n")
            entry_count += 1

            for definition in definitions:
                pair = {
                    "source_lang": "en",
                    "target_lang": "zh-CN",
                    "source": definition,
                    "target": zh_cn,
                }
                pairs_out.write(json.dumps(pair, ensure_ascii=False) + "\n")
                pair_count += 1

    return entry_count, pair_count


def main() -> None:
    base_dir = Path(__file__).resolve().parent.parent / "data" / "dictionary"
    raw_file = base_dir / "cedict_ts.u8"
    dict_jsonl = base_dir / "en_zh_dictionary.jsonl"
    pairs_jsonl = base_dir / "en_zh_training_pairs.jsonl"

    if not raw_file.exists():
        raise FileNotFoundError(f"Missing dictionary file: {raw_file}")

    entries, pairs = parse_cedict_file(raw_file, dict_jsonl, pairs_jsonl)
    print(f"Parsed {entries:,} dictionary entries and {pairs:,} (en -> zh-CN) training pairs.")
    print(f"Dictionary JSONL: {dict_jsonl}")
    print(f"Training pairs JSONL: {pairs_jsonl}")


if __name__ == "__main__":
    main()
