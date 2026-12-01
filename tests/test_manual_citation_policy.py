from __future__ import annotations

import unittest
from unittest.mock import patch

from eqagent.agent import graph


def _citation(source_type: str, page: int = 0) -> dict:
    return {
        "source_type": source_type,
        "doc_id": "case:C0001" if source_type == "case" else "GA55_user_manual",
        "doc_title": "历史工单 C0001" if source_type == "case" else "GA55_user_manual",
        "page": page,
        "block_type": "sop" if source_type == "case" else "text",
        "quote": "测试引用",
    }


def _state(citations: list[dict], tries: int = 0) -> dict:
    return {
        "device_model": "GA55",
        "evidence": [{"id": "E1"}],
        "causes": [
            {
                "cause": "测试原因",
                "confidence": 0.8,
                "citations": citations,
            }
        ],
        "tries": tries,
        "trace": [],
    }


class ManualCitationPolicyTests(unittest.TestCase):
    def test_render_evidence_marks_manual_and_case_sources(self):
        rendered = graph._render_evidence(
            [
                {
                    "id": "E1",
                    "source_type": "manual",
                    "doc_title": "GA55_user_manual",
                    "page": 14,
                    "block_type": "figure",
                    "figure_no": "4.3",
                    "text": "手册证据",
                },
                {
                    "id": "E2",
                    "source_type": "case",
                    "doc_title": "历史工单 C0001",
                    "page": 0,
                    "block_type": "sop",
                    "text": "工单证据",
                },
            ]
        )

        self.assertIn("[E1] 手册", rendered)
        self.assertIn("[E2] 历史工单", rendered)
        self.assertNotIn("第0页", rendered)

    @patch("eqagent.agent.graph.tools.search_cases")
    @patch("eqagent.agent.graph.tools.search_manual")
    def test_retrieve_assigns_source_type_to_every_evidence(
        self, search_manual, search_cases
    ):
        search_manual.return_value = [
            {
                "chunk_id": "chunk-1",
                "doc_id": "GA55_user_manual",
                "doc_title": "GA55_user_manual",
                "page": 14,
                "block_type": "text",
                "text": "手册证据",
            }
        ]
        search_cases.return_value = [
            {
                "case_id": "C0001",
                "symptom": "高温",
                "cause": "冷却器堵塞",
                "solution": "清洗",
                "man_hours": 2,
            }
        ]

        result = graph.retrieve(
            {"symptom": "高温", "device_model": "GA55", "trace": []}
        )

        self.assertEqual([ev["source_type"] for ev in result["evidence"]], [
            "manual",
            "case",
        ])

    def test_to_citation_preserves_source_type(self):
        citation = graph._to_citation(
            {
                "source_type": "case",
                "doc_id": "case:C0001",
                "doc_title": "历史工单 C0001",
                "page": 0,
                "block_type": "sop",
                "text": "工单证据",
            }
        )

        self.assertEqual(citation.source_type, "case")

    def test_self_check_retries_when_cause_only_has_case_citation(self):
        result = graph.self_check(_state([_citation("case")], tries=0))

        self.assertEqual(result["status"], "retry")
        self.assertEqual(result["manual_citation_coverage"], 0.0)

    def test_self_check_escalates_after_retry_without_manual_citation(self):
        result = graph.self_check(_state([_citation("case")], tries=1))

        self.assertEqual(result["status"], "human")
        self.assertEqual(result["human_reason"], "部分结论缺少手册页码引用")
        self.assertEqual(result["manual_citation_coverage"], 0.0)

    def test_manual_citation_requires_positive_page(self):
        result = graph.self_check(_state([_citation("manual", page=0)], tries=1))

        self.assertEqual(result["status"], "human")
        self.assertEqual(result["manual_citation_coverage"], 0.0)

    def test_finalize_propagates_manual_citation_coverage(self):
        state = _state([_citation("manual", page=14)], tries=1)
        state.update(
            {
                "status": "ok",
                "plan": {"steps": [], "tools": [], "spare_parts": []},
                "evidence_completeness": 1.0,
                "manual_citation_coverage": 1.0,
            }
        )

        result = graph.finalize(state)

        self.assertEqual(result["workcard"]["manual_citation_coverage"], 1.0)


if __name__ == "__main__":
    unittest.main()
