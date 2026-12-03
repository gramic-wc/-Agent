from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from eqagent.retrieve.hybrid import Hit, Retriever, _tokens


def _write_chunks(path: Path, rows: list[dict]) -> None:
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows),
        encoding="utf-8",
    )


class LiteralTokenTests(unittest.TestCase):
    def test_preserves_model_and_alarm_code_tokens(self):
        tokens = _tokens("GA55报E-201，ALM 2021；YE3-160M")

        self.assertIn("ga55", tokens)
        self.assertIn("e-201", tokens)
        self.assertIn("alm", tokens)
        self.assertIn("2021", tokens)
        self.assertIn("ye3-160m", tokens)


class ExactCandidateTests(unittest.TestCase):
    def test_exact_returns_text_literal_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chunks.jsonl"
            _write_chunks(
                path,
                [
                    {
                        "chunk_id": "vmc:p2:text:1",
                        "doc_id": "VMC850_manual",
                        "doc_title": "VMC850_manual",
                        "device_model": "VMC850",
                        "page": 2,
                        "block_type": "text",
                        "text": "VMC850 换刀逻辑说明",
                    }
                ],
            )

            hits = Retriever(path)._exact("VMC850", 5, None, None)

            self.assertEqual([hit.chunk_id for hit in hits], ["vmc:p2:text:1"])

    def test_exact_does_not_treat_metadata_only_match_as_text_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chunks.jsonl"
            _write_chunks(
                path,
                [
                    {
                        "chunk_id": "vmc:p2:text:1",
                        "doc_id": "VMC850_manual",
                        "doc_title": "VMC850_manual",
                        "device_model": "VMC850",
                        "page": 2,
                        "block_type": "text",
                        "text": "换刀逻辑说明",
                    }
                ],
            )

            hits = Retriever(path)._exact("VMC850", 5, None, None)

            self.assertEqual(hits, [])

    def test_search_keeps_exact_candidate_when_rerank_prefers_other(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chunks.jsonl"
            rows = [
                {
                    "chunk_id": "vmc:p2:text:1",
                    "doc_id": "VMC850_manual",
                    "doc_title": "VMC850_manual",
                    "device_model": "VMC850",
                    "page": 2,
                    "block_type": "text",
                    "text": "VMC850 换刀逻辑说明",
                },
                {
                    "chunk_id": "other:p1:text:1",
                    "doc_id": "other_manual",
                    "doc_title": "other_manual",
                    "device_model": "VMC850",
                    "page": 1,
                    "block_type": "text",
                    "text": "换刀逻辑说明",
                },
            ]
            _write_chunks(path, rows)
            retriever = Retriever(path)
            other = Hit(
                rows[1]["chunk_id"],
                rows[1]["text"],
                rows[1],
                1.0,
                "dense",
            )
            retriever._dense = lambda *args, **kwargs: [other]
            retriever._sparse = lambda *args, **kwargs: [other]

            with patch("eqagent.retrieve.hybrid.llm.rerank", return_value=[(0, 0.99)]):
                hits = retriever.search("VMC850", top_k=1)

            self.assertEqual(hits[0].chunk_id, "vmc:p2:text:1")

    def test_search_keeps_exact_candidate_when_rerank_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chunks.jsonl"
            rows = [
                {
                    "chunk_id": "vmc:p2:text:1",
                    "doc_id": "VMC850_manual",
                    "doc_title": "VMC850_manual",
                    "device_model": "VMC850",
                    "page": 2,
                    "block_type": "text",
                    "text": "VMC850 换刀逻辑说明",
                },
                {
                    "chunk_id": "other:p1:text:1",
                    "doc_id": "other_manual",
                    "doc_title": "other_manual",
                    "device_model": "VMC850",
                    "page": 1,
                    "block_type": "text",
                    "text": "换刀逻辑说明",
                },
            ]
            _write_chunks(path, rows)
            retriever = Retriever(path)
            other = Hit(
                rows[1]["chunk_id"],
                rows[1]["text"],
                rows[1],
                1.0,
                "dense",
            )
            retriever._dense = lambda *args, **kwargs: [other]
            retriever._sparse = lambda *args, **kwargs: [other]

            with patch("eqagent.retrieve.hybrid.llm.rerank", return_value=[]):
                hits = retriever.search("VMC850", top_k=1)

            self.assertEqual(hits[0].chunk_id, "vmc:p2:text:1")

    def test_search_keeps_all_exact_candidates_at_front(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chunks.jsonl"
            rows = [
                {
                    "chunk_id": "exact-1",
                    "doc_id": "VMC850_manual",
                    "doc_title": "VMC850_manual",
                    "device_model": "VMC850",
                    "page": 1,
                    "block_type": "text",
                    "text": "VMC850 第一页",
                },
                {
                    "chunk_id": "exact-2",
                    "doc_id": "VMC850_manual",
                    "doc_title": "VMC850_manual",
                    "device_model": "VMC850",
                    "page": 2,
                    "block_type": "text",
                    "text": "VMC850 第二页",
                },
                {
                    "chunk_id": "other",
                    "doc_id": "other_manual",
                    "doc_title": "other_manual",
                    "device_model": "VMC850",
                    "page": 3,
                    "block_type": "text",
                    "text": "普通换刀说明",
                },
            ]
            _write_chunks(path, rows)
            retriever = Retriever(path)
            other = Hit("other", rows[2]["text"], rows[2], 1.0, "dense")
            retriever._dense = lambda *args, **kwargs: [other]
            retriever._sparse = lambda *args, **kwargs: [other]
            with patch(
                "eqagent.retrieve.hybrid.llm.rerank",
                return_value=[(0, 0.9), (1, 0.8), (2, 0.7)],
            ):
                hits = retriever.search("VMC850", top_k=3)

            ids = {hit.chunk_id for hit in hits}
            self.assertTrue({"exact-1", "exact-2"}.issubset(ids))


if __name__ == "__main__":
    unittest.main()
