import io
import json
import tempfile
import urllib.error
import unittest
from pathlib import Path
from unittest import mock

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

import import_section as imp
import main as cli_main
from paper_agent.state import ensure_workspace, load_state, save_state, write_json
from paper_agent.tools import search as search_mod
from paper_agent.tools import verify_citations as vc_mod
from paper_agent.tools.search import HttpStatusError, verify_doi_crossref
from paper_agent.tools.verify_citations import verify_section
from paper_agent.workflow import (
    _topic_keywords,
    add_manual_evidence,
    download_selected,
    export_outputs,
    ingest_pdf,
    run_demo,
    verify_sections,
)


class _FakeResp:
    def __init__(self, data: bytes):
        self._data = data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self._data


def _http_error(url: str, code: int, retry_after: str | None = None):
    headers = {"Retry-After": retry_after} if retry_after is not None else {}
    return urllib.error.HTTPError(url, code, "err", hdrs=headers, fp=io.BytesIO(b""))


def _make_body_ref_pdf(path: Path, body_sentence: str, ref_sentence: str) -> Path:
    c = canvas.Canvas(str(path), pagesize=A4)
    _, height = A4
    c.setFont("Helvetica", 11)
    c.drawString(50, height - 60, body_sentence)
    c.showPage()
    c.setFont("Helvetica-Bold", 12)
    c.drawString(50, height - 60, "References")
    c.setFont("Helvetica", 11)
    c.drawString(50, height - 90, ref_sentence)
    c.save()
    return path


class IntegrityFixTests(unittest.TestCase):
    def test_429_stops_immediately_without_retry(self):
        url = "https://api.example.org/works?q=test"
        with mock.patch.object(
            search_mod.urllib.request, "urlopen", side_effect=_http_error(url, 429, "0")
        ) as m_open, mock.patch.object(search_mod.time, "sleep") as m_sleep:
            with self.assertRaises(RuntimeError) as ctx:
                search_mod._request_text(url, retries=2)
            self.assertIn("HTTP 429", str(ctx.exception))
            self.assertEqual(m_open.call_count, 1)
            m_sleep.assert_not_called()

        # verify_doi_crossref 对 429 同样只请求一次，且降级为未完成而非 DOI 不存在
        with mock.patch.object(
            search_mod.urllib.request, "urlopen", side_effect=_http_error("https://x", 429)
        ) as m_open2:
            res = verify_doi_crossref("10.1234/abc", "Some Title")
            self.assertIsNone(res["ok"])
            self.assertEqual(m_open2.call_count, 1)

    def test_5xx_still_retries_and_404_is_not_retried(self):
        url = "https://api.example.org/works?q=test"
        with mock.patch.object(
            search_mod.urllib.request, "urlopen", side_effect=_http_error(url, 503)
        ) as m_open, mock.patch.object(search_mod.time, "sleep"):
            with self.assertRaises(HttpStatusError) as ctx:
                search_mod._request_text(url, retries=2)
            self.assertEqual(ctx.exception.code, 503)
            self.assertEqual(m_open.call_count, 3)

        with mock.patch.object(
            search_mod.urllib.request, "urlopen", side_effect=_http_error(url, 404)
        ) as m_open2:
            res = verify_doi_crossref("10.9999/missing", "Missing Paper")
            self.assertFalse(res["ok"])
            self.assertIn("404", res["message"])
            self.assertEqual(m_open2.call_count, 1)

    def test_download_fallback_manifest_and_abstract_only_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ensure_workspace(root, topic="fallback test")
            st = load_state(root)
            st["candidates"] = [
                {
                    "candidate_id": "C001", "title": "Paper A", "doi": "10.1/a",
                    "pdf_url": "https://pub.example/landing", "arxiv_id": "2401.00001",
                    "url": "https://doi.org/10.1/a", "abstract": "abs A",
                },
                {
                    "candidate_id": "C002", "title": "Paper B", "doi": "10.1/b",
                    "pdf_url": "https://pub.example/broken", "url": "https://doi.org/10.1/b",
                    "abstract": "abs B",
                },
                {
                    "candidate_id": "C003", "title": "Paper C", "doi": "10.1/c",
                    "url": "https://doi.org/10.1/c", "abstract": "abs C",
                },
            ]
            st["selected_ids"] = ["C001", "C002", "C003"]
            save_state(root, st)
            requested = []

            def fake_urlopen(req, timeout=None):
                requested.append(req.full_url)
                if req.full_url == "https://pub.example/landing":
                    return _FakeResp(b"<html>landing page</html>")
                if req.full_url == "https://arxiv.org/pdf/2401.00001":
                    return _FakeResp(b"%PDF-1.4\nfake pdf body")
                raise urllib.error.URLError("HTTP 403")

            with mock.patch("paper_agent.workflow.urllib.request.urlopen", side_effect=fake_urlopen):
                res = download_selected(root)

            self.assertEqual(res["downloaded"], ["C001"])
            self.assertIn("https://arxiv.org/pdf/2401.00001", requested)
            manifest = json.loads((root / "download_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["C001"]["status"], "downloaded")
            self.assertEqual(manifest["C001"]["downloaded_url"], "https://arxiv.org/pdf/2401.00001")
            self.assertIn("sha256", manifest["C001"])
            self.assertEqual(manifest["C002"]["status"], "failed")

            notes = json.loads((root / "abstract_only_notes.json").read_text(encoding="utf-8"))
            note_ids = {n["candidate_id"] for n in notes}
            self.assertEqual(note_ids, {"C002", "C003"})
            for n in notes:
                self.assertEqual(n["scope"], "abstract_only_unverified_fulltext")
            st_after = load_state(root)
            self.assertEqual(st_after["papers"], {})
            self.assertEqual(st_after["evidence"], [])

    def test_references_excluded_and_manual_page_overwritten(self):
        body_sentence = "Body finding shows photosynthesis efficiency improved under treatment conditions."
        ref_sentence = "Reference only conclusion about carbon flux is definitely not body evidence."
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ensure_workspace(root, topic="t")
            st = load_state(root)
            st["candidates"] = [{"candidate_id": "C001", "title": "P", "doi": "10.1/t"}]
            save_state(root, st)
            # 预先存在该候选的 abstract_only 记录
            write_json(
                root / "abstract_only_notes.json",
                [{"candidate_id": "C001", "doi": "10.1/t", "scope": "abstract_only_unverified_fulltext"}],
            )
            pdf = _make_body_ref_pdf(Path(tmp) / "src.pdf", body_sentence, ref_sentence)
            ing = ingest_pdf(root, pdf, title="P", doi="10.1/t", candidate_id="C001", keywords=["photosynthesis"])
            pid = ing["paper_id"]
            pages_cached = json.loads((root / "papers" / f"{pid}_pages.json").read_text(encoding="utf-8"))
            self.assertEqual(len(pages_cached), 1)
            self.assertEqual(
                json.loads((root / "abstract_only_notes.json").read_text(encoding="utf-8")), []
            )

            # 参考文献区引文无法手工入库
            ref_res = add_manual_evidence(root, [{"paper_id": pid, "claim": "x", "quote": ref_sentence}])
            self.assertEqual(ref_res["added"], 0)

            # 手填错误页码会被程序真实页码覆盖
            manual = add_manual_evidence(
                root, [{"paper_id": pid, "claim": "x", "quote": body_sentence, "page": 99}]
            )
            self.assertEqual(manual["added"], 1)
            st2 = load_state(root)
            card = next(e for e in st2["evidence"] if e["evidence_id"] == manual["evidence_ids"][0])
            self.assertEqual(card["page"], 1)

    def test_verify_strips_legacy_reference_cache(self):
        ref_quote = "Reference list conclusion about carbon export that should never be verified as body text."
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "papers").mkdir(parents=True)
            write_json(
                root / "papers" / "P001_pages.json",
                ["Valid body text only.", f"References\n[1] {ref_quote}"],
            )
            state = {
                "sections": {"S1": {"markdown": f"## 1 引言\n\n转述结论[E0001]\n"}},
                "outline": [{"section_id": "S1", "title": "1 引言", "evidence_ids": ["E0001"]}],
                "evidence": [
                    {"evidence_id": "E0001", "paper_id": "P001", "quote": ref_quote, "claim": "x", "page": 2}
                ],
                "papers": {"P001": {"paper_id": "P001", "title": "T", "doi": ""}},
            }
            rep = verify_section(state, "S1", root)
            self.assertFalse(rep["ok"])
            self.assertIn("quote_not_found", [i["code"] for i in rep["issues"]])

    def test_doi_404_error_network_warning_and_missing_doi_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_demo(root)
            st = load_state(root)
            st["outline"] = [{"section_id": "S1", "title": "1 引言", "evidence_ids": [st["evidence"][0]["evidence_id"]]}]
            eid = st["evidence"][0]["evidence_id"]
            st["sections"] = {"S1": {"markdown": f"## 1 引言\n\n有据结论[{eid}]\n"}}
            pid = st["evidence"][0]["paper_id"]

            st["papers"][pid]["doi"] = "10.9999/notexist"
            with mock.patch("paper_agent.tools.search._request_text", side_effect=HttpStatusError(404, "u")):
                rep404 = verify_section(st, "S1", root, check_doi=True)
            self.assertFalse(rep404["ok"])
            self.assertIn("doi_mismatch", [i["code"] for i in rep404["issues"]])
            self.assertEqual(rep404["content_sha256"], verify_section(st, "S1", root)["content_sha256"])

            with mock.patch("paper_agent.tools.search._request_text", side_effect=RuntimeError("timeout")):
                repnet = verify_section(st, "S1", root, check_doi=True)
            self.assertTrue(repnet["ok"])
            self.assertIn("doi_check_unavailable", [i["code"] for i in repnet["issues"]])

            st["papers"][pid]["doi"] = ""
            repnodoi = verify_section(st, "S1", root, check_doi=True)
            self.assertTrue(repnodoi["ok"])
            self.assertIn("doi_missing", [i["code"] for i in repnodoi["issues"]])

    def test_export_gate_partial_stale_unwritten_unknown_and_doi_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_demo(root)
            # 基线：全量新鲜核验 -> verified
            out0 = export_outputs(root)
            self.assertEqual(out0["status"], "exported_verified_draft")
            self.assertNotIn("工作草稿", Path(out0["paper_md"]).read_text(encoding="utf-8"))

            # 只核验 S1，其余章节未核验 -> draft
            st = load_state(root)
            st["reviews"] = {}
            save_state(root, st)
            verify_sections(root, section_id="S1")
            self.assertEqual(export_outputs(root)["status"], "exported_draft")

            # 改稿后不重新核验 -> draft
            verify_sections(root)
            st = load_state(root)
            sid0 = st["outline"][0]["section_id"]
            st["sections"][sid0]["markdown"] += "\n补充了一段未核验的新表述。\n"
            save_state(root, st)
            out_stale = export_outputs(root)
            self.assertEqual(out_stale["status"], "exported_draft")
            self.assertIn("工作草稿", Path(out_stale["paper_md"]).read_text(encoding="utf-8"))

            # 即使伪造了 content_sha256 与 ok=True，未知证据标记仍强制 draft
            st = load_state(root)
            import hashlib

            md_bad = st["sections"][sid0]["markdown"] + "\n伪造引用 [E9999]\n"
            st["sections"][sid0]["markdown"] = md_bad
            digest = hashlib.sha256(md_bad.encode("utf-8")).hexdigest()
            for r in st["reviews"].values():
                r["ok"] = True
                r["content_sha256"] = digest
            save_state(root, st)
            out_unk = export_outputs(root)
            self.assertEqual(out_unk["status"], "exported_draft")
            self.assertIn("[未核验证据 E9999]", Path(out_unk["paper_md"]).read_text(encoding="utf-8"))

        # 提纲含未写章节 -> draft
        with tempfile.TemporaryDirectory() as tmp2:
            root2 = Path(tmp2)
            run_demo(root2)
            st = load_state(root2)
            unwritten_sid = "S99"
            st["outline"].append({"section_id": unwritten_sid, "title": "未写章节", "goal": "", "evidence_ids": []})
            save_state(root2, st)
            self.assertEqual(export_outputs(root2)["status"], "exported_draft")

    def test_export_require_doi_check_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_demo(root)  # demo reviews check_doi=False
            self.assertEqual(export_outputs(root, require_doi_check=True)["status"], "exported_draft")
            with mock.patch.object(
                vc_mod,
                "verify_doi_crossref",
                return_value={"checked": True, "ok": True, "message": "ok"},
            ):
                verify_sections(root, check_doi=True)
            self.assertEqual(export_outputs(root, require_doi_check=True)["status"], "exported_verified_draft")

    def test_cli_verify_and_import_section_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_demo(root)
            rc_ok = cli_main.main(["--workspace", str(root), "verify"])
            self.assertEqual(rc_ok, 0)
            st = load_state(root)
            sid = next(iter(st["sections"]))
            st["sections"][sid]["markdown"] = "## S1\n\n坏引用 [E9999]\n"
            save_state(root, st)
            self.assertEqual(cli_main.main(["--workspace", str(root), "verify"]), 1)

            md_file = Path(tmp) / "sec.md"
            md_file.write_text("## 1 引言\n\n坏引用 [E9999]\n", encoding="utf-8")
            rc_imp_bad = imp.main([
                "--workspace", str(root), "--section", sid, "--file", str(md_file), "--title", "1 引言", "--verify"
            ])
            self.assertEqual(rc_imp_bad, 1)

            good_eid = st["evidence"][0]["evidence_id"]
            md_file.write_text(f"## 1 引言\n\n正文证据[{good_eid}]\n", encoding="utf-8")
            rc_imp_ok = imp.main([
                "--workspace", str(root), "--section", sid, "--file", str(md_file), "--title", "1 引言", "--verify"
            ])
            self.assertEqual(rc_imp_ok, 0)

    def test_unmatched_number_uses_union_of_paragraph_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "papers").mkdir(parents=True)
            q1 = "Alpha beta gamma delta epsilon zeta eta theta."
            q2 = "The sampling duration was 37 days in total across sites."
            write_json(root / "papers" / "P001_pages.json", [q1 + " " + q2])
            base = {
                "sections": {"S1": {"markdown": f"## 1 引言\n\n观测期为 37 天[E0001][E0002]。\n"}},
                "outline": [{"section_id": "S1", "title": "1 引言", "evidence_ids": ["E0001", "E0002"]}],
                "evidence": [
                    {"evidence_id": "E0001", "paper_id": "P001", "quote": q1, "claim": "c1", "page": 1},
                    {"evidence_id": "E0002", "paper_id": "P001", "quote": q2, "claim": "c2", "page": 1},
                ],
                "papers": {"P001": {"paper_id": "P001", "title": "T", "doi": ""}},
            }
            rep_ok = verify_section(base, "S1", root)
            self.assertNotIn("unmatched_number", [i["code"] for i in rep_ok["issues"]])

            base["sections"]["S1"]["markdown"] = "## 1 引言\n\n观测期为 37 天，效率提升 58.5%[E0001][E0002]。\n"
            rep_warn = verify_section(base, "S1", root)
            num_warns = [i for i in rep_warn["issues"] if i["code"] == "unmatched_number"]
            self.assertEqual(len(num_warns), 1)
            self.assertIn("58.5%", num_warns[0]["message"])

    def test_domain_keywords_file_override_and_explicit_empty_keywords(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ensure_workspace(root, topic="城市碳排放核算与生命周期评价")
            write_json(root / "domain_keywords.json", ["生命周期", "碳排放"])
            st = load_state(root)
            kws = _topic_keywords(st, root=root)
            self.assertIn("生命周期", kws)
            self.assertIn("碳排放", kws)
            self.assertNotIn("渤海湾", kws)


if __name__ == "__main__":
    unittest.main()
