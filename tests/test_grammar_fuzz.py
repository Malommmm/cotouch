"""Adversarial grammar fuzzing & ddmin shrinking tests for cotouch micro-parsers."""
from __future__ import annotations

import random
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = REPO_ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from cotouch.contracts import _extract_jvm_fields, strip_comments_preserve_strings  # noqa: E402
from cotouch.fuzz_harness import (  # noqa: E402
    ddmin_shrink,
    generate_hostile_java_unit,
    generate_hostile_ts_vue_unit,
    run_parser_fuzz_campaign,
)


class GrammarFuzzTest(unittest.TestCase):
    def test_ddmin_shrinks_composite_failure_to_1_minimal_subset(self) -> None:
        clauses = [f"noise_{i}" for i in range(18)] + ["BUG_A", "BUG_B"]
        rng = random.Random(42)
        rng.shuffle(clauses)
        minimized = ddmin_shrink(clauses, lambda sub: "BUG_A" in sub and "BUG_B" in sub)
        self.assertEqual(sorted(minimized), ["BUG_A", "BUG_B"])

    def test_ddmin_handles_edge_cases(self) -> None:
        self.assertEqual(ddmin_shrink([], lambda sub: False), [])
        self.assertEqual(ddmin_shrink(["a", "b"], lambda sub: False), ["a", "b"])
        self.assertEqual(ddmin_shrink(["only"], lambda sub: sub == ["only"]), ["only"])

    def test_hostile_generators_emit_ground_truth_and_hostile_tokens(self) -> None:
        rng = random.Random(20261227)
        j_samples = [generate_hostile_java_unit(rng, i) for i in range(40)]
        self.assertTrue(any("record " in s["source"] for s in j_samples))
        self.assertTrue(any("@JsonFormat" in s["source"] and "https://" in s["source"] for s in j_samples))
        self.assertTrue(any("Boolean.TRUE" in s["source"] for s in j_samples))
        self.assertTrue(any('"""' in s["source"] for s in j_samples))
        ts_samples = [generate_hostile_ts_vue_unit(rng, i) for i in range(40)]
        self.assertTrue(any(s["rel"].endswith(".vue") and "Don't" in s["source"] for s in ts_samples))
        self.assertTrue(any("Record<string," in s["source"] for s in ts_samples))
        self.assertTrue(any("data:" in s["source"] for s in ts_samples))

    def test_seeded_fuzz_campaign_zero_oracle_mismatches(self) -> None:
        report = run_parser_fuzz_campaign(seeds=250, base_seed=20261227)
        self.assertTrue(report["ok"], f"Fuzz mismatches found: {report['failures'][:2]}")
        self.assertEqual(report["failures"], [])
        self.assertEqual(report["javaTrials"], 250)
        self.assertEqual(report["tsVueTrials"], 250)

    def test_regression_java_text_block_does_not_leak_fields_or_braces(self) -> None:
        src = (
            "package com.acme.orders.model;\n"
            "public class OrderTemplateDO {\n"
            '    private static final String TEMPLATE = """\n'
            "        {\n"
            "            @NotNull\n"
            "            @JsonIgnore\n"
            "            private String fakeFieldInTextBlock;\n"
            "        }\n"
            '        """;\n'
            '    @TableField("order_code")\n'
            "    private String orderCode;\n"
            "}\n"
        )
        clean = strip_comments_preserve_strings(src)
        fields = _extract_jvm_fields(clean, None)
        names = [f["name"] for f in fields]
        self.assertEqual(names, ["orderCode"])
        self.assertEqual(fields[0]["column"], "order_code")
        self.assertFalse(fields[0].get("required", False))
        self.assertFalse(fields[0].get("jsonIgnore", False))

    def test_fuzz_corpus_persistence_and_automatic_replay(self) -> None:
        import tempfile
        from cotouch.fuzz_harness import replay_fuzz_corpus, save_fuzz_failure_corpus

        with tempfile.TemporaryDirectory() as td:
            cdir = Path(td) / "corpus"
            saved = save_fuzz_failure_corpus(
                cdir,
                [{
                    "seedIdx": 0,
                    "baseSeed": 20261227,
                    "lang": "java",
                    "rel": "src/main/java/com/acme/orders/vo/OrderRecord0VO.java",
                    "errors": ["synthetic test failure"],
                    "minimalClauseIds": ["rec_0"],
                }],
            )
            self.assertEqual(len(saved), 1)
            self.assertTrue(saved[0].is_file())
            replayed = replay_fuzz_corpus(cdir)
            self.assertEqual(replayed["replayedCount"], 1)
            self.assertTrue(replayed["ok"], replayed)
            camp = run_parser_fuzz_campaign(seeds=10, base_seed=20261227, corpus_dir=cdir)
            self.assertTrue(camp["ok"])
            self.assertEqual(camp["corpusReplayed"], 1)


if __name__ == "__main__":
    unittest.main()
