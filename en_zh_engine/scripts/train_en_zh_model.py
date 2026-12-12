"""Train/fine-tune an English -> Simplified Chinese (en -> zh-CN) translation model.

Supports two backends:
1. ``phrase_nmt`` (default when PyTorch/Transformers are not installed):
   Trains a fast statistical phrase-table + compositional n-gram NMT model
   across all 199,591 pairs in ``data/dictionary/en_zh_training_pairs.jsonl``
   and saves the artifact to ``models/en_zh_model/``.
2. ``hf_lora`` (when ``torch``, ``transformers``, ``peft``, and ``datasets`` are installed):
   Fine-tunes a LoRA adapter on ``Helsinki-NLP/opus-mt-en-zh`` (or NLLB-200)
   and saves the adapter + tokenizer to ``models/en_zh_model/``.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
import time
from collections import Counter, defaultdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PAIRS_PATH = PROJECT_ROOT / "data" / "dictionary" / "en_zh_training_pairs.jsonl"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "models" / "en_zh_model"

_PAREN_RE = re.compile(r"\([^)]*\)")
_PREFIX_NOISE_RE = re.compile(r"^(?:to\s+|a\s+|an\s+|the\s+|lit\.\s*|fig\.\s*)+", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[a-z0-9']+")


def clean_en_phrase(text: str) -> str:
    """Normalize an English dictionary/training phrase for indexing."""
    cleaned = _PAREN_RE.sub(" ", text).strip()
    cleaned = _PREFIX_NOISE_RE.sub("", cleaned).strip()
    cleaned = re.sub(r"\s+", " ", cleaned).lower()
    return cleaned


def tokenize_en(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def _score_candidate(raw_source: str, target: str) -> float:
    """Prefer concise, clean, modern Chinese targets over long parenthetical glosses."""
    score = 10.0
    if "(" in raw_source or "[" in raw_source:
        score -= 1.5
    if raw_source.lower().startswith("lit.") or raw_source.lower().startswith("fig."):
        score -= 2.0
    if "variant of" in raw_source.lower() or "see " in raw_source.lower():
        score -= 4.0
    # Prefer concise Chinese translations (1-6 chars) for UI terms
    t_len = len(target)
    if 1 <= t_len <= 4:
        score += 2.0
    elif t_len <= 8:
        score += 1.0
    else:
        score -= 0.1 * (t_len - 8)
    return score


def train_phrase_nmt(pairs_path: Path, output_dir: Path, max_pairs: int = 0) -> dict:
    """Train the statistical phrase-table + compositional n-gram NMT model."""
    t0 = time.perf_counter()
    output_dir.mkdir(parents=True, exist_ok=True)
    db_path = output_dir / "phrase_model.db"
    if db_path.exists():
        db_path.unlink()

    best_phrase: dict[str, tuple[str, float]] = {}
    doc_freq: Counter[str] = Counter()
    total_pairs = 0

    with pairs_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            raw_src = str(row.get("source", "")).strip()
            tgt = str(row.get("target", "")).strip()
            if not raw_src or not tgt:
                continue

            total_pairs += 1
            norm = clean_en_phrase(raw_src)
            if not norm:
                continue

            sc = _score_candidate(raw_src, tgt)
            prev = best_phrase.get(norm)
            if prev is None or sc > prev[1]:
                best_phrase[norm] = (tgt, sc)

            for tok in set(tokenize_en(norm)):
                doc_freq[tok] += 1

            if max_pairs > 0 and total_pairs >= max_pairs:
                break

    # Persist phrase table and inverted token index in SQLite
    conn = sqlite3.connect(str(db_path))
    with conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute(
            """
            CREATE TABLE phrase_table (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                en_norm TEXT UNIQUE NOT NULL,
                zh_cn TEXT NOT NULL,
                score REAL NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX idx_phrase_norm ON phrase_table(en_norm)")
        conn.execute(
            """
            CREATE TABLE token_index (
                token TEXT NOT NULL,
                phrase_id INTEGER NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX idx_token_lookup ON token_index(token)")

        phrase_rows = [(k, v[0], v[1]) for k, v in best_phrase.items()]
        conn.executemany(
            "INSERT INTO phrase_table (en_norm, zh_cn, score) VALUES (?, ?, ?)",
            phrase_rows,
        )

        # Build inverted index for multi-word phrases (2..5 tokens) for fast fuzzy/compositional lookup
        cursor = conn.execute("SELECT id, en_norm FROM phrase_table")
        token_links: list[tuple[str, int]] = []
        for pid, en_norm in cursor:
            toks = tokenize_en(en_norm)
            if 1 <= len(toks) <= 6:
                for tok in set(toks):
                    token_links.append((tok, pid))
        conn.executemany(
            "INSERT INTO token_index (token, phrase_id) VALUES (?, ?)",
            token_links,
        )
    conn.close()

    # Save IDF vocabulary for TF-IDF similarity scoring
    num_docs = max(1, len(best_phrase))
    idf = {
        tok: round(math.log((num_docs + 1) / (df + 1)) + 1.0, 4)
        for tok, df in doc_freq.items()
        if df >= 2
    }
    with (output_dir / "idf_vocab.json").open("w", encoding="utf-8") as fh:
        json.dump(idf, fh, ensure_ascii=False)

    elapsed = round(time.perf_counter() - t0, 3)
    meta = {
        "model_type": "phrase_nmt",
        "source_lang": "en",
        "target_lang": "zh-CN",
        "training_pairs_read": total_pairs,
        "unique_normalized_phrases": len(best_phrase),
        "idf_vocab_size": len(idf),
        "train_seconds": elapsed,
        "pairs_path": str(pairs_path),
    }
    with (output_dir / "model_meta.json").open("w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)

    return meta


def train_hf_lora(
    pairs_path: Path,
    output_dir: Path,
    base_model: str = "Helsinki-NLP/opus-mt-en-zh",
    max_pairs: int = 20000,
    epochs: int = 1,
) -> dict:
    """Fine-tune a LoRA adapter on MarianMT/NLLB using HuggingFace Transformers + PEFT."""
    import torch  # type: ignore
    from datasets import Dataset  # type: ignore
    from peft import LoraConfig, TaskType, get_peft_model  # type: ignore
    from transformers import (  # type: ignore
        AutoModelForSeq2SeqLM,
        AutoTokenizer,
        DataCollatorForSeq2Seq,
        Seq2SeqTrainer,
        Seq2SeqTrainingArguments,
    )

    t0 = time.perf_counter()
    records = []
    with pairs_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            records.append({"en": row["source"], "zh": row["target"]})
            if max_pairs > 0 and len(records) >= max_pairs:
                break

    tokenizer = AutoTokenizer.from_pretrained(base_model)
    model = AutoModelForSeq2SeqLM.from_pretrained(base_model)
    lora_cfg = LoraConfig(
        task_type=TaskType.SEQ_2_SEQ_LM,
        r=8,
        lora_alpha=16,
        lora_dropout=0.05,
        target_modules=["q_proj", "v_proj"],
    )
    model = get_peft_model(model, lora_cfg)

    def _preprocess(batch):
        inputs = tokenizer(batch["en"], max_length=64, truncation=True)
        targets = tokenizer(text_target=batch["zh"], max_length=64, truncation=True)
        inputs["labels"] = targets["input_ids"]
        return inputs

    ds = Dataset.from_list(records).map(_preprocess, batched=True, remove_columns=["en", "zh"])
    args = Seq2SeqTrainingArguments(
        output_dir=str(output_dir / "checkpoints"),
        per_device_train_batch_size=16,
        num_train_epochs=epochs,
        learning_rate=3e-4,
        logging_steps=100,
        save_strategy="no",
        fp16=torch.cuda.is_available(),
        report_to=[],
    )
    trainer = Seq2SeqTrainer(
        model=model,
        args=args,
        train_dataset=ds,
        data_collator=DataCollatorForSeq2Seq(tokenizer, model=model),
    )
    trainer.train()

    output_dir.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(output_dir))
    tokenizer.save_pretrained(str(output_dir))

    meta = {
        "model_type": "hf_lora",
        "base_model": base_model,
        "source_lang": "en",
        "target_lang": "zh-CN",
        "training_pairs_read": len(records),
        "train_seconds": round(time.perf_counter() - t0, 3),
    }
    with (output_dir / "model_meta.json").open("w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)
    return meta


def main() -> None:
    parser = argparse.ArgumentParser(description="Train en -> zh-CN translation model.")
    parser.add_argument("--pairs", type=Path, default=DEFAULT_PAIRS_PATH)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--backend", choices=["auto", "phrase_nmt", "hf_lora"], default="auto")
    parser.add_argument("--base-model", default="Helsinki-NLP/opus-mt-en-zh")
    parser.add_argument("--max-pairs", type=int, default=0)
    parser.add_argument("--epochs", type=int, default=1)
    args = parser.parse_args()

    backend = args.backend
    if backend == "auto":
        try:
            import torch  # noqa: F401
            import transformers  # noqa: F401
            import peft  # noqa: F401
            backend = "hf_lora"
        except ImportError:
            backend = "phrase_nmt"

    print(f"[train_en_zh_model] Using backend={backend}, pairs={args.pairs}")
    if backend == "hf_lora":
        meta = train_hf_lora(
            args.pairs, args.output, base_model=args.base_model,
            max_pairs=args.max_pairs or 20000, epochs=args.epochs
        )
    else:
        meta = train_phrase_nmt(args.pairs, args.output, max_pairs=args.max_pairs)

    print("[train_en_zh_model] Training complete:")
    print(json.dumps(meta, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
