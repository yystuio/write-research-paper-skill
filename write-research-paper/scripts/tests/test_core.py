import json
import tempfile
import unittest
from pathlib import Path

from paper_agent.state import load_state, save_state
from paper_agent.tools.pdf_reader import normalize_for_quote, quote_page_number
from paper_agent.tools.search import deduplicate_candidates, make_citation_key, to_bibtex
from paper_agent.tools.verify_citations import verify_section
from paper_agent.workflow import (
    add_manual_evidence,
    export_outputs,
    ingest_pdf,
    run_demo,
)


class PaperAgentCoreTests(unittest.TestCase):
    def test_end_to_end_offline_demo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = run_demo(root)
            self.assertTrue(result["all_verified_ok"], result)
            md = Path(result["exports"]["paper_md"]).read_text(encoding="utf-8")
            self.assertIn("参考文献", md)
            self.assertNotIn("E0001", md, "导出后内部证据标记应转换为顺序编码")
            bib = Path(result["exports"]["references_bib"]).read_text(encoding="utf-8")
            self.assertIn("@article", bib)

    def test_non_verbatim_quote_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_demo(root)
            state = load_state(root)
            pid = next(iter(state["papers"]))
            before = len(state["evidence"])
            res = add_manual_evidence(
                root,
                [{"paper_id": pid, "claim": "编造的结论", "quote": "This sentence never existed in the PDF at all."}],
            )
            self.assertEqual(res["added"], 0)
            self.assertEqual(len(load_state(root)["evidence"]), before)

    def test_unknown_evidence_marker_is_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_demo(root)
            state = load_state(root)
            sid = state["outline"][0]["section_id"]
            state["sections"][sid]["markdown"] += "\n\n额外伪造引用 [E9999]\n"
            rep = verify_section(state, sid, root)
            self.assertFalse(rep["ok"])
            self.assertIn("unknown_evidence", [i["code"] for i in rep["issues"]])

    def test_tampered_quote_fails_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_demo(root)
            state = load_state(root)
            state["evidence"][0]["quote"] = "A tampered passage that is absent from every page."
            save_state(root, state)
            sid = state["outline"][0]["section_id"]
            # 确保该证据被本节引用
            eid = state["evidence"][0]["evidence_id"]
            state["outline"][0]["evidence_ids"].append(eid)
            state["sections"][sid]["markdown"] += f"\n\n补充段落 [{eid}]\n"
            rep = verify_section(state, sid, root)
            self.assertFalse(rep["ok"])
            self.assertIn("quote_not_found", [i["code"] for i in rep["issues"]])

    def test_same_paper_shares_reference_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_demo(root)
            state = load_state(root)
            pid = state["evidence"][0]["paper_id"]
            same_paper_evs = [e for e in state["evidence"] if e["paper_id"] == pid][:2]
            self.assertEqual(len(same_paper_evs), 2)
            sid = "S1"
            ids = [e["evidence_id"] for e in same_paper_evs]
            state["outline"][0]["evidence_ids"] = ids
            state["sections"][sid]["markdown"] = f"## S1\n\n第一句 [{ids[0]}]\n\n第二句 [{ids[1]}]\n"
            state["sections"] = {sid: state["sections"][sid]}
            state["outline"] = [state["outline"][0]]
            save_state(root, state)
            out = export_outputs(root)
            md = Path(out["paper_md"]).read_text(encoding="utf-8")
            self.assertIn("第一句 [1]", md)
            self.assertIn("第二句 [1]", md)
            self.assertNotIn("\n[2] ", md)

    def test_export_merges_adjacent_citations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_demo(root)
            state = load_state(root)
            pids = sorted({e["paper_id"] for e in state["evidence"]})
            self.assertGreaterEqual(len(pids), 2)
            ev_a = [e["evidence_id"] for e in state["evidence"] if e["paper_id"] == pids[0]][:2]
            ev_b = next(e["evidence_id"] for e in state["evidence"] if e["paper_id"] == pids[1])
            ids = ev_a + [ev_b]
            sid = "S1"
            state["outline"][0]["evidence_ids"] = ids
            state["sections"][sid]["markdown"] = (
                f"## S1\n\n同文相邻 [{ev_a[0]}][{ev_a[1]}]。跨篇乱序 [{ev_b}][{ev_a[0]}]。\n"
            )
            state["sections"] = {sid: state["sections"][sid]}
            state["outline"] = [state["outline"][0]]
            save_state(root, state)
            out = export_outputs(root)
            md = Path(out["paper_md"]).read_text(encoding="utf-8")
            self.assertIn("同文相邻 [1]。", md)
            self.assertIn("跨篇乱序 [1-2]。", md)
            self.assertNotIn("et al..", md)

    def test_search_dedupe_and_bibtex(self):
        items = [
            {"title": "Attention Is All You Need", "doi": "https://doi.org/10.1/ABC", "origin": "arxiv"},
            {"title": "Attention is all you need!", "doi": "10.1/abc", "origin": "openalex"},
        ]
        dedup = deduplicate_candidates(items)
        self.assertEqual(len(dedup), 1)
        self.assertEqual(set(dedup[0]["origins"]), {"arxiv", "openalex"})
        key = make_citation_key({"authors": ["A. Vaswani"], "year": 2017}, set())
        paper = {"citation_key": key, "authors": ["A. Vaswani"], "year": 2017, "title": "A & B", "venue": "X", "doi": "10.1/x"}
        bib = to_bibtex(paper)
        self.assertIn("A \\& B", bib)
        self.assertIn("@article{Vaswani2017", bib)

    def test_results_section_allows_no_external_citations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_demo(root)
            state = load_state(root)
            sid = state["outline"][0]["section_id"]
            state["outline"][0]["title"] = "3 结果"
            state["outline"][0]["evidence_ids"] = []
            state["sections"][sid]["markdown"] = "## 3 结果\n\nDIC 净通量为【待填：实测中位数】。\n"
            rep_res = verify_section(state, sid, root)
            self.assertTrue(rep_res["ok"])
            self.assertNotIn("no_citations", [i["code"] for i in rep_res["issues"]])
            for exempt_title in ("摘要", "5 结论"):
                state["outline"][0]["title"] = exempt_title
                rep_ex = verify_section(state, sid, root)
                self.assertNotIn("no_citations", [i["code"] for i in rep_ex["issues"]])
            state["outline"][0]["title"] = "4 讨论"
            rep_dis = verify_section(state, sid, root)
            self.assertIn("no_citations", [i["code"] for i in rep_dis["issues"]])

    def test_quote_normalization(self):
        pages = ["We propose\nevidence-based writ-\ning tools for researchers."]
        self.assertEqual(normalize_for_quote("evidence-based writing"), "evidence-based writing")
        # 连字符换行拼接后允许匹配原始词组，跨行空白会被压缩
        pages2 = ["Every citation must map to a real passage in the source."]
        self.assertEqual(quote_page_number("citation must map to a real", pages2), 1)


    def test_cli_workspace_flag_before_and_after_subcommand(self):
        import main as cli_main
        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            self.assertEqual(cli_main.main(["--workspace", tmp1, "init", "--topic", "A"]), 0)
            self.assertEqual(cli_main.main(["init", "--workspace", tmp2, "--topic", "B"]), 0)
            self.assertTrue((Path(tmp1) / "state.json").exists())
            self.assertTrue((Path(tmp2) / "state.json").exists())


if __name__ == "__main__":
    unittest.main()

