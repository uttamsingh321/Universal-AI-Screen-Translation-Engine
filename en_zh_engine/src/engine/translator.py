"""Central Translation Memory + Enterprise Glossary + Model Inference Service."""

from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_DICT_CANDIDATES = (
    PROJECT_ROOT / "data" / "dictionary" / "en_zh_dictionary.jsonl",
    PROJECT_ROOT.parent / "en_zh_dictionary.jsonl",
)
DEFAULT_DICT_PATH = next((p for p in _DICT_CANDIDATES if p.exists()), _DICT_CANDIDATES[0])
DEFAULT_MODEL_DIR = PROJECT_ROOT / "models" / "en_zh_model"

_PAREN_RE = re.compile(r"\([^)]*\)")
_PREFIX_NOISE_RE = re.compile(r"^(?:to\s+|a\s+|an\s+|the\s+|lit\.\s*|fig\.\s*)+", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[a-z0-9']+")
_PII_PATTERNS = [
    ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("ID", re.compile(r"\b(?:EMP|ORD|INV|DOC|USR)-\d{3,10}\b", re.IGNORECASE)),
    ("PHONE", re.compile(r"(?:\+\d{1,3}[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b")),
]


def normalize_en(text: str) -> str:
    cleaned = _PAREN_RE.sub(" ", text).strip()
    cleaned = _PREFIX_NOISE_RE.sub("", cleaned).strip()
    return re.sub(r"\s+", " ", cleaned).lower()


def tokenize_en(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def normalize_locale(locale: str) -> str:
    cleaned = (locale or "zh-CN").strip().replace("_", "-")
    parts = cleaned.split("-")
    base = parts[0].lower()
    if base == "zh":
        region = parts[1].upper() if len(parts) > 1 else "CN"
        return "zh-TW" if region in ("TW", "HK", "MO", "HANT") else "zh-CN"
    return base or "zh-CN"


class PhraseNMTInference:
    """Inference wrapper for the trained model in ``models/en_zh_model/``."""

    def __init__(self, model_dir: Path | str = DEFAULT_MODEL_DIR) -> None:
        self.model_dir = Path(model_dir)
        self.meta: dict[str, Any] = {}
        self.idf: dict[str, float] = {}
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.RLock()
        self._hf_model = None
        self._hf_tokenizer = None
        self._load()

    def _load(self) -> None:
        meta_path = self.model_dir / "model_meta.json"
        if not meta_path.exists():
            raise FileNotFoundError(
                f"Trained model metadata not found at {meta_path}. Run scripts/train_en_zh_model.py first."
            )
        self.meta = json.loads(meta_path.read_text(encoding="utf-8"))

        if self.meta.get("model_type") == "hf_lora":
            from peft import PeftModel  # type: ignore
            from transformers import AutoModelForSeq2SeqLM, AutoTokenizer  # type: ignore

            base_name = self.meta["base_model"]
            self._hf_tokenizer = AutoTokenizer.from_pretrained(str(self.model_dir))
            base = AutoModelForSeq2SeqLM.from_pretrained(base_name)
            self._hf_model = PeftModel.from_pretrained(base, str(self.model_dir))
            self._hf_model.eval()
            return

        db_path = self.model_dir / "phrase_model.db"
        if not db_path.exists():
            raise FileNotFoundError(f"Phrase model DB not found at {db_path}")
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row

        idf_path = self.model_dir / "idf_vocab.json"
        if idf_path.exists():
            self.idf = json.loads(idf_path.read_text(encoding="utf-8"))

    def _lookup_exact(self, norm: str) -> str | None:
        if self._conn is None or not norm:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT zh_cn FROM phrase_table WHERE en_norm = ? LIMIT 1",
                (norm,),
            ).fetchone()
            return str(row["zh_cn"]) if row else None

    def _translate_compositional(self, text: str) -> str | None:
        """Greedy longest n-gram compositional translation preserving {{PII_n}}/{{DNT_n}}."""
        segments = re.split(r"(\{\{(?:PII|DNT)_\d+\}\})", text)
        out_segments: list[str] = []
        any_matched = False

        for seg in segments:
            if not seg:
                continue
            if re.fullmatch(r"\{\{(?:PII|DNT)_\d+\}\}", seg):
                out_segments.append(seg)
                continue

            tokens = tokenize_en(seg)
            if not tokens:
                continue

            parts: list[str] = []
            i = 0
            while i < len(tokens):
                found: str | None = None
                step = 1
                for span in range(min(4, len(tokens) - i), 0, -1):
                    ngram = " ".join(tokens[i : i + span])
                    candidate = self._lookup_exact(ngram)
                    if candidate is not None:
                        found = candidate
                        step = span
                        any_matched = True
                        break
                parts.append(found if found is not None else tokens[i])
                i += step

            seg_out = ""
            for p in parts:
                if not seg_out:
                    seg_out = p
                elif p.isascii() and seg_out[-1].isascii():
                    seg_out += " " + p
                elif p.isascii() or seg_out[-1].isascii():
                    seg_out += " " + p
                else:
                    seg_out += p
            out_segments.append(seg_out)

        if not any_matched:
            return None

        out = ""
        for seg in out_segments:
            if not out:
                out = seg
            elif seg.startswith("{{") or out.endswith("}}"):
                out += " " + seg
            else:
                out += seg
        return out

    def _translate_tfidf_nn(self, text: str) -> str | None:
        """TF-IDF cosine nearest-neighbor fallback over indexed phrases."""
        if self._conn is None:
            return None
        q_tokens = [t for t in set(tokenize_en(text)) if len(t) >= 3]
        if not q_tokens:
            return None
        q_vec = {t: self.idf.get(t, 1.0) for t in q_tokens}
        q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0
        top_tokens = sorted(q_tokens, key=lambda t: q_vec[t], reverse=True)[:2]

        with self._lock:
            placeholders = ",".join("?" for _ in top_tokens)
            rows = self._conn.execute(
                f"""
                SELECT DISTINCT p.en_norm, p.zh_cn, p.score
                FROM token_index ti
                JOIN phrase_table p ON p.id = ti.phrase_id
                WHERE ti.token IN ({placeholders})
                LIMIT 50
                """,
                top_tokens,
            ).fetchall()

        best_zh: str | None = None
        best_sim = 0.0
        for row in rows:
            d_tokens = set(tokenize_en(row["en_norm"]))
            if not d_tokens:
                continue
            dot = sum(q_vec[t] * self.idf.get(t, 1.0) for t in d_tokens if t in q_vec)
            d_norm = math.sqrt(sum(self.idf.get(t, 1.0) ** 2 for t in d_tokens)) or 1.0
            sim = (dot / (q_norm * d_norm)) + 0.01 * float(row["score"])
            if sim > best_sim:
                best_sim = sim
                best_zh = str(row["zh_cn"])
        return best_zh if best_sim >= 0.45 else None

    def translate(self, text: str, target_lang: str = "zh-CN") -> str:
        if not text or not text.strip():
            return text
        if self._hf_model is not None and self._hf_tokenizer is not None:
            import torch  # type: ignore

            inputs = self._hf_tokenizer([text], return_tensors="pt", truncation=True)
            with torch.no_grad():
                out_ids = self._hf_model.generate(**inputs, max_new_tokens=64)
            return str(self._hf_tokenizer.decode(out_ids[0], skip_special_tokens=True))

        norm = normalize_en(text)
        exact = self._lookup_exact(norm)
        if exact is not None:
            return exact

        comp = self._translate_compositional(text)
        if comp is not None:
            return comp

        nn = self._translate_tfidf_nn(text)
        if nn is not None:
            return nn

        return f"[{target_lang}] {text}"


class CentralTranslator:
    """Seed Dictionary + Enterprise Glossary + L1 TM + Trained Model Inference."""

    def __init__(
        self,
        dict_path: Path | str = DEFAULT_DICT_PATH,
        model_dir: Path | str = DEFAULT_MODEL_DIR,
        l1_max_size: int = 10000,
    ) -> None:
        self.dict_path = Path(dict_path)
        self.model_dir = Path(model_dir)
        self.l1_max_size = l1_max_size
        self._lock = threading.RLock()

        # L1 Central TM cache: (norm_text, target_lang, role) -> translated_text
        self._tm_l1: OrderedDict[tuple[str, str, str], str] = OrderedDict()
        # Seed dictionary: norm_en -> (zh_cn, zh_tw)
        self._seed_dict: dict[str, tuple[str, str]] = {}
        # Enterprise Glossary: DNT terms and Forced terms
        self._dnt_terms: list[str] = ["SAP GUI", "ACME Corp", "API", "PDF", "KPI", "ERP"]
        self._forced_terms: dict[tuple[str, str], str] = {
            ("purchase order", "zh-CN"): "采购订单",
            ("purchase order", "zh-TW"): "採購訂單",
        }
        self._role_terms: dict[tuple[str, str, str], str] = {
            ("order", "zh-CN", "button"): "下单",
            ("order", "zh-CN", "table_header"): "订单",
            ("order", "zh-CN", "menu"): "订单管理",
            ("check", "zh-CN", "button"): "检查",
            ("check", "zh-CN", "table_header"): "核对",
            ("run", "zh-CN", "button"): "运行",
        }

        self.stats = {"tm_l1_hits": 0, "glossary_hits": 0, "dict_hits": 0, "model_hits": 0}
        self._load_seed_dictionary()
        try:
            self.model: PhraseNMTInference | None = PhraseNMTInference(self.model_dir)
        except FileNotFoundError:
            self.model = None

    def _load_seed_dictionary(self) -> None:
        if not self.dict_path.exists():
            return
        with self.dict_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                row = json.loads(line)
                zh_cn = str(row.get("zh_cn", "")).strip()
                zh_tw = str(row.get("zh_tw", zh_cn)).strip()
                if not zh_cn:
                    continue
                for en_gloss in row.get("en", []):
                    norm = normalize_en(str(en_gloss))
                    if norm and norm not in self._seed_dict:
                        self._seed_dict[norm] = (zh_cn, zh_tw)

    @staticmethod
    def _mask_pii(text: str) -> tuple[str, dict[str, str], bool]:
        mapping: dict[str, str] = {}
        masked = text
        idx = 0
        for _, pat in _PII_PATTERNS:
            def _repl(match: re.Match[str]) -> str:
                nonlocal idx
                ph = f"{{{{PII_{idx}}}}}"
                idx += 1
                mapping[ph] = match.group(0)
                return ph
            masked = pat.sub(_repl, masked)
        return masked, mapping, len(mapping) > 0

    @staticmethod
    def _unmask_pii(text: str, mapping: dict[str, str]) -> str:
        out = text
        for ph, orig in mapping.items():
            out = out.replace(ph, orig)
        return out

    def _mask_dnt(self, text: str) -> tuple[str, dict[str, str], bool]:
        mapping: dict[str, str] = {}
        masked = text
        for i, term in enumerate(sorted(self._dnt_terms, key=len, reverse=True)):
            pat = re.compile(rf"\b{re.escape(term)}\b", re.IGNORECASE)
            if pat.search(masked):
                ph = f"{{{{DNT_{i}}}}}"
                mapping[ph] = term
                masked = pat.sub(ph, masked)
        return masked, mapping, len(mapping) > 0

    def translate_text(
        self,
        text: str,
        target_lang: str = "zh-CN",
        role: str = "generic",
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        norm_lang = normalize_locale(target_lang)
        if not text or not text.strip():
            return {"translatedText": text, "sourceTier": "TM_L1", "piiMasked": False, "glossaryApplied": False, "latencyMs": 0.0}

        # 1. PII Masking
        pii_text, pii_map, had_pii = self._mask_pii(text)
        # 2. DNT Glossary Masking
        gloss_text, dnt_map, had_dnt = self._mask_dnt(pii_text)
        norm = normalize_en(gloss_text)

        # 3. Role-aware / Forced Glossary exact match
        if role != "generic" and (norm, norm_lang, role) in self._role_terms:
            res = self._role_terms[(norm, norm_lang, role)]
            self.stats["glossary_hits"] += 1
            return {
                "translatedText": self._unmask_pii(res, pii_map),
                "sourceTier": "GLOSSARY",
                "piiMasked": had_pii,
                "glossaryApplied": True,
                "latencyMs": round((time.perf_counter() - t0) * 1000.0, 3),
            }

        if (norm, norm_lang) in self._forced_terms:
            res = self._forced_terms[(norm, norm_lang)]
            self.stats["glossary_hits"] += 1
            return {
                "translatedText": self._unmask_pii(res, pii_map),
                "sourceTier": "GLOSSARY",
                "piiMasked": had_pii,
                "glossaryApplied": True,
                "latencyMs": round((time.perf_counter() - t0) * 1000.0, 3),
            }

        if had_dnt and re.fullmatch(r"(?:\{\{DNT_\d+\}\}|\s)+", gloss_text.strip()):
            res = gloss_text
            for ph, orig in dnt_map.items():
                res = res.replace(ph, orig)
            self.stats["glossary_hits"] += 1
            return {
                "translatedText": self._unmask_pii(res, pii_map),
                "sourceTier": "GLOSSARY",
                "piiMasked": had_pii,
                "glossaryApplied": True,
                "latencyMs": round((time.perf_counter() - t0) * 1000.0, 3),
            }

        # 4. Central TM L1 Cache
        tm_key = (norm, norm_lang, role)
        with self._lock:
            if tm_key in self._tm_l1:
                self._tm_l1.move_to_end(tm_key)
                core = self._tm_l1[tm_key]
                self.stats["tm_l1_hits"] += 1
                tier = "TM_L1"
                for ph, orig in dnt_map.items():
                    core = core.replace(ph, orig)
                return {
                    "translatedText": self._unmask_pii(core, pii_map),
                    "sourceTier": tier,
                    "piiMasked": had_pii,
                    "glossaryApplied": had_dnt,
                    "latencyMs": round((time.perf_counter() - t0) * 1000.0, 3),
                }

        # 5. Seed Dictionary Lookup (CC-CEDICT)
        seed_hit = self._seed_dict.get(norm)
        if seed_hit is not None:
            core = seed_hit[1] if norm_lang == "zh-TW" else seed_hit[0]
            self.stats["dict_hits"] += 1
            tier = "DICT_SEED"
        else:
            # 6. Trained Model Fallback (or compositional _seed_dict fallback when model DB is absent)
            if self.model is not None:
                core = self.model.translate(gloss_text, target_lang=norm_lang)
            else:
                core = self._translate_from_seed_compositional(gloss_text, norm_lang)
            self.stats["model_hits"] += 1
            tier = "MODEL"

        with self._lock:
            self._tm_l1[tm_key] = core
            if len(self._tm_l1) > self.l1_max_size:
                self._tm_l1.popitem(last=False)

        for ph, orig in dnt_map.items():
            core = core.replace(ph, orig)

        return {
            "translatedText": self._unmask_pii(core, pii_map),
            "sourceTier": tier,
            "piiMasked": had_pii,
            "glossaryApplied": had_dnt,
            "latencyMs": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    def translate_elements(
        self,
        app_id: str,
        locale_source: str,
        locale_target: str,
        elements: list[dict[str, Any] | str],
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        norm_target = normalize_locale(locale_target)
        out_elements: list[dict[str, Any]] = []
        cache_hits = 0
        batch_dedup: dict[tuple[str, str], dict[str, Any]] = {}

        for idx, el in enumerate(elements):
            if isinstance(el, str):
                el_id, text, role, bounds, source = f"el_{idx}", el, "generic", None, "dom"
            else:
                el_id = str(el.get("id", f"el_{idx}"))
                text = str(el.get("text", ""))
                role = str(el.get("role", "generic"))
                bounds = el.get("bounds")
                source = str(el.get("source", "dom"))

            dedup_key = (normalize_en(text), role)
            if dedup_key in batch_dedup:
                res = dict(batch_dedup[dedup_key])
                res["sourceTier"] = "TM_L1"
                res["latencyMs"] = 0.0
            else:
                res = self.translate_text(text, target_lang=norm_target, role=role)
                batch_dedup[dedup_key] = res

            if res["sourceTier"] == "TM_L1":
                cache_hits += 1

            item: dict[str, Any] = {
                "id": el_id,
                "sourceText": text,
                "translatedText": res["translatedText"],
                "source": source,
                "role": role,
                "sourceTier": res["sourceTier"],
                "piiMasked": res["piiMasked"],
                "glossaryApplied": res["glossaryApplied"],
                "latencyMs": res["latencyMs"],
            }
            if bounds is not None:
                item["bounds"] = bounds
            out_elements.append(item)

        return {
            "appId": app_id,
            "localeSource": locale_source,
            "localeTarget": norm_target,
            "elements": out_elements,
            "uniqueStrings": len(batch_dedup),
            "cacheHits": cache_hits,
            "totalLatencyMs": round((time.perf_counter() - t0) * 1000.0, 3),
        }
