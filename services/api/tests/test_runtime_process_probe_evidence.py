from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import httpx

from runtime_process_probe import process_evidence, response_framing_is_valid


class RuntimeProcessProbeEvidenceTests(unittest.TestCase):
    def test_check_only_skips_private_evidence_read_and_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory) / "missing"
            process_evidence({"runtime": "ok"}, {"bff": "ok"}, write=False, check_only=True, evidence_dir=evidence)
            self.assertFalse(evidence.exists())

    def test_write_and_compare_modes_keep_deterministic_evidence_contract(self) -> None:
        runtime = {"runtime": "ok"}
        bff = {"bff": "ok"}
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory) / "evidence"
            process_evidence(runtime, bff, write=True, check_only=False, evidence_dir=evidence)
            self.assertEqual(json.loads((evidence / "runtime-process-summary.json").read_text("utf-8")), runtime)
            self.assertEqual(json.loads((evidence / "bff-network-summary.json").read_text("utf-8")), bff)
            process_evidence(runtime, bff, write=False, check_only=False, evidence_dir=evidence)

            (evidence / "runtime-process-summary.json").write_text('{"runtime":"changed"}\n', encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "EVIDENCE_MISMATCH:runtime-process-summary.json"):
                process_evidence(runtime, bff, write=False, check_only=False, evidence_dir=evidence)

    def test_framing_accepts_exactly_one_of_matching_length_or_chunked(self) -> None:
        cases = (
            ({"content-length": "2"}, True),
            ({"transfer-encoding": "chunked"}, True),
            ({"content-length": "3"}, False),
            ({"content-length": "2", "transfer-encoding": "chunked"}, False),
            ({"transfer-encoding": "gzip"}, False),
            ({}, False),
        )
        for headers, expected in cases:
            with self.subTest(headers=headers):
                self.assertIs(response_framing_is_valid(httpx.Headers(headers), b"{}"), expected)


if __name__ == "__main__":
    unittest.main()
