"""Unit tests for the translation_core package."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from shared_contracts import (
    BoundingBox,
    FrameDeltaRequest,
    GlossaryRule,
    TextBlock,
    WindowContext,
)
from translation_core import (
    AIOrchestrator,
    CentralTMStore,
    GlossaryEnforcer,
    PIIRedactor,
    TranslationPipeline,
)


class TestPIIRedactor(unittest.TestCase):
    def setUp(self) -> None:
        self.redactor = PIIRedactor()

    def test_masks_and_unmasks_all_pii_types(self) -> None:
        text = (
            "Contact alice@acme.com or +1-555-234-5678, SSN 123-45-6789, "
            "Card 4111-1111-1111-1111, Key sk-proj-abc123456789xyz, "
            "IDs EMP-12345 and ORD-9981."
        )
        masked, mapping, had_pii = self.redactor.mask(text)

        self.assertTrue(had_pii)
        self.assertNotIn("alice@acme.com", masked)
        self.assertNotIn("555-234-5678", masked)
        self.assertNotIn("123-45-6789", masked)
        self.assertNotIn("4111-1111-1111-1111", masked)
        self.assertNotIn("sk-proj-abc123456789xyz", masked)
        self.assertNotIn("EMP-12345", masked)
        self.assertNotIn("ORD-9981", masked)
        self.assertIn("{{PII_0}}", masked)
        self.assertEqual(len(mapping), 7)

        restored = self.redactor.unmask(masked, mapping)
        self.assertEqual(restored, text)

    def test_no_pii_returns_unchanged(self) -> None:
        text = "View Document in Dashboard"
        masked, mapping, had_pii = self.redactor.mask(text)
        self.assertFalse(had_pii)
        self.assertEqual(mapping, {})
        self.assertEqual(masked, text)


class TestGlossaryEnforcer(unittest.TestCase):
    def setUp(self) -> None:
        self.glossary = GlossaryEnforcer(db_path=":memory:")

    def tearDown(self) -> None:
        self.glossary.close()

    def test_default_dnt_and_forced_rules(self) -> None:
        text = "Open Purchase Order in SAP GUI for ACME Corp"
        masked, p_map, rule_ids = self.glossary.apply_pre_translation(text, "es")

        self.assertEqual(len(rule_ids), 3)
        self.assertIn("{{GLOSS_0}}", masked)
        self.assertIn("{{GLOSS_1}}", masked)
        self.assertIn("{{GLOSS_2}}", masked)

        restored = self.glossary.apply_post_translation(masked, p_map)
        self.assertIn("Orden de Compra", restored)
        self.assertIn("SAP GUI", restored)
        self.assertIn("ACME Corp", restored)

    def test_custom_rule_crud(self) -> None:
        rule = GlossaryRule(
            id="custom-1",
            source_term="Cost Center",
            target_lang="de",
            target_term="Kostenstelle",
            rule_type="FORCED",
        )
        self.glossary.add_rule(rule)
        masked, p_map, rule_ids = self.glossary.apply_pre_translation("Select Cost Center", "de")
        self.assertIn("custom-1", rule_ids)
        self.assertEqual(
            self.glossary.apply_post_translation(masked, p_map), "Select Kostenstelle"
        )

        self.glossary.toggle_rule("custom-1", False)
        _, _, rule_ids_off = self.glossary.apply_pre_translation("Select Cost Center", "de")
        self.assertNotIn("custom-1", rule_ids_off)

        self.assertTrue(self.glossary.delete_rule("custom-1"))


class TestCentralTMStore(unittest.TestCase):
    def setUp(self) -> None:
        self.tm = CentralTMStore(db_path=":memory:", l1_max_size=2)

    def tearDown(self) -> None:
        self.tm.close()

    def test_three_tier_lookup_and_lru(self) -> None:
        self.tm.store("Save", "es", "Guardar")

        # L1 hit
        entry1, tier1 = self.tm.lookup("  save ", "es")
        self.assertIsNotNone(entry1)
        self.assertEqual(tier1, "L1")
        self.assertEqual(entry1.translated_text, "Guardar")

        # Clear L1 -> L2 hit
        self.tm.clear_l1()
        entry2, tier2 = self.tm.lookup("Save", "es")
        self.assertIsNotNone(entry2)
        self.assertEqual(tier2, "L2")

        # Clear L1 & L2 -> L3 hit
        self.tm.clear_l1_and_l2()
        entry3, tier3 = self.tm.lookup("Save", "es")
        self.assertIsNotNone(entry3)
        self.assertEqual(tier3, "L3")

        # Stats tracked separately
        stats = self.tm.get_stats()
        self.assertEqual(stats["l1_hits"], 1)
        self.assertEqual(stats["l2_hits"], 1)
        self.assertEqual(stats["l3_hits"], 1)

    def test_l3_fuzzy_match(self) -> None:
        self.tm.store("Submit Purchase Request Form", "fr", "Soumettre le formulaire")
        self.tm.clear_l1_and_l2()

        entry, tier = self.tm.lookup("Submit Purchase Request Forms", "fr")
        self.assertIsNotNone(entry)
        self.assertEqual(tier, "L3")
        self.assertEqual(entry.translated_text, "Soumettre le formulaire")

    def test_locked_entry_cannot_be_overwritten_by_ai(self) -> None:
        stored = self.tm.store("Approve", "es", "Aprobar", status="Locked", from_ai=False)
        self.assertEqual(stored.status, "Locked")

        after_ai = self.tm.store("Approve", "es", "Aprobar AI", status="Auto-Translated", from_ai=True)
        self.assertEqual(after_ai.translated_text, "Aprobar")
        self.assertEqual(after_ai.status, "Locked")

    def test_status_update_and_csv_roundtrip(self) -> None:
        e = self.tm.store("Dashboard", "de", "Dashboard")
        updated = self.tm.update_status(e.id, "Approved")
        self.assertIsNotNone(updated)
        self.assertEqual(updated.status, "Approved")

        csv_text = self.tm.export_csv()
        self.assertIn("Dashboard", csv_text)

        tm2 = CentralTMStore(db_path=":memory:")
        try:
            imported = tm2.import_csv(csv_text)
            self.assertEqual(imported, 1)
            found, _ = tm2.lookup("Dashboard", "de")
            self.assertIsNotNone(found)
            self.assertEqual(found.status, "Approved")
        finally:
            tm2.close()


class TestAIOrchestrator(unittest.TestCase):
    def test_dictionary_fallback_and_rtl(self) -> None:
        ai = AIOrchestrator(routing_tier="fast", max_token_budget=500)

        res_es = ai.translate("View Document", "es")
        self.assertEqual(res_es.translated_text, "Ver Documento")
        self.assertEqual(res_es.direction, "LTR")

        res_ar = ai.translate("Dashboard", "ar")
        self.assertEqual(res_ar.translated_text, "لوحة التحكم")
        self.assertEqual(res_ar.direction, "RTL")

        res_he = ai.translate("Custom Widget", "he")
        self.assertEqual(res_he.translated_text, "[he] Custom Widget")
        self.assertEqual(res_he.direction, "RTL")

        self.assertGreater(ai.tokens_used, 0)
        self.assertLess(ai.remaining_budget, 500)

    def test_token_budget_enforced(self) -> None:
        ai = AIOrchestrator(routing_tier="high_accuracy", max_token_budget=5)
        with self.assertRaises(RuntimeError):
            ai.translate("This is a longer sentence that exceeds five tokens", "fr")


class TestTranslationPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        db_path = str(Path(self.tmp_dir.name) / "test_m15.db")
        self.pipeline = TranslationPipeline(db_path=db_path)

    def tearDown(self) -> None:
        self.pipeline.glossary.close()
        self.pipeline.tm_store.close()
        self.tmp_dir.cleanup()

    def test_end_to_end_block_and_cache_hit(self) -> None:
        bbox = BoundingBox(x=10, y=20, width=200, height=30)
        block = TextBlock(
            block_id="b1",
            text="Employee Name: EMP-12345 in SAP GUI",
            bbox=bbox,
        )

        first = self.pipeline.translate_block(block, target_lang="es", app_context="sap")
        self.assertTrue(first.pii_masked)
        self.assertTrue(first.glossary_applied)
        self.assertEqual(first.source_tier, "AI")
        self.assertIn("EMP-12345", first.translated_text)
        self.assertIn("SAP GUI", first.translated_text)
        self.assertIn("Nombre del Empleado", first.translated_text)

        # Verify raw PII is NOT stored in TM
        entries = self.pipeline.tm_store.list_entries(target_lang="es")
        self.assertTrue(all("EMP-12345" not in e.source_text for e in entries))

        # Second call with a different employee ID hits L1 TM because PII template matches
        block2 = TextBlock(
            block_id="b2",
            text="Employee Name: EMP-99999 in SAP GUI",
            bbox=bbox,
        )
        second = self.pipeline.translate_block(block2, target_lang="es", app_context="sap")
        self.assertEqual(second.source_tier, "L1")
        self.assertIn("EMP-99999", second.translated_text)
        self.assertIn("SAP GUI", second.translated_text)

    def test_translate_frame(self) -> None:
        bbox = BoundingBox(x=0, y=0, width=100, height=24)
        req = FrameDeltaRequest(
            window=WindowContext(
                window_id="w1",
                app_name="ERP",
                process_name="erp.exe",
                title="ERP Home",
            ),
            target_lang="ar",
            blocks=[
                TextBlock(block_id="b1", text="Save", bbox=bbox),
                TextBlock(block_id="b2", text="Save", bbox=bbox),
            ],
        )
        resp = self.pipeline.translate_frame(req)
        self.assertEqual(len(resp.blocks), 2)
        self.assertEqual(resp.ai_calls, 1)
        self.assertEqual(resp.cache_hits, 1)
        self.assertEqual(resp.blocks[0].direction, "RTL")
        self.assertEqual(resp.blocks[0].translated_text, "حفظ")


if __name__ == "__main__":
    unittest.main()
