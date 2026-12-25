"""
test_phase3_lit_miner.py - Phase 3 混合式文献结构提取流水线红队测试
"""
from __future__ import annotations

import json
from pathlib import Path

from molforge.domain.scaffold_library import get_scaffold
from molforge.workflows.lit_structure_miner import (
    audit_candidate_smiles,
    extract_abbreviations_from_text,
    match_known_scaffold,
    mine_paper_candidates,
)


def test_extract_abbreviations():
    txt = "where DT = 2-decyltetradecyl and BO stands for 2-butyloctyl."
    ab = extract_abbreviations_from_text(txt)
    assert ab["DT"] == "2-decyltetradecyl"
    assert ab["BO"] == "2-butyloctyl"


def test_numeric_label_never_matches_scaffold():
    assert match_known_scaffold("10") is None
    assert match_known_scaffold("补充分子_13") is None
    assert match_known_scaffold("Y6") is not None


def test_audit_candidate_three_way_triage():
    y6 = get_scaffold("Y6")
    y7 = get_scaffold("Y7")

    # 1. Exact known scaffold match -> verified_scaffold_match
    a_ok = audit_candidate_smiles(label="Y6", smiles=y6.smiles, role="nfa", source="local_library")
    assert a_ok.status == "verified_scaffold_match"
    assert a_ok.inchikey == y6.inchikey

    # 2. Valid new/mutated molecule not matching Y6's scaffold -> needs_visual_verify
    a_new = audit_candidate_smiles(label="Y6-NewDeriv", smiles=y7.smiles, role="nfa", source="ocsr_draft")
    assert a_new.status == "needs_visual_verify"
    assert a_new.formula == y7.formula

    # 3. Hallucinated element Fl -> rejected_guardrail
    a_fl = audit_candidate_smiles(label="BadMol", smiles="C1=CC([Fl])=CC=C1", role="nfa", source="ocsr_draft")
    assert a_fl.status == "rejected_guardrail"
    assert any("Fl" in e for e in a_fl.errors)

    # 4. Numeric label mismatch -> rejected_guardrail
    a_num = audit_candidate_smiles(label="15", smiles=y6.smiles, role="nfa", source="ocsr_draft")
    assert a_num.status == "rejected_guardrail"

    # 5. Low-MW fragment -> rejected_guardrail
    a_frag = audit_candidate_smiles(label="FragA", smiles="C1=CC=C(C=C1)Br", role="nfa", source="ocsr_draft")
    assert a_frag.status == "rejected_guardrail"


def test_mine_paper_candidates_exports_json_chinese_path(tmp_path: Path):
    y6 = get_scaffold("Y6")
    y7 = get_scaffold("Y7")
    out_dir = tmp_path / "文献审计输出 (WOS-TEST)"
    rep = mine_paper_candidates(
        paper_id="WOS-TEST",
        candidates=[
            {"label": "Y6", "smiles": y6.smiles, "role": "nfa", "source": "local_library"},
            {"label": "Y7-Like", "smiles": y7.smiles, "role": "nfa", "source": "ocsr_draft"},
            {"label": "10", "smiles": y6.smiles, "role": "nfa", "source": "ocsr_draft"},
            {"label": "HallucMc", "smiles": "C1=CC([Mc])=CC=C1", "role": "nfa", "source": "ocsr_draft"},
        ],
        out_dir=out_dir,
    )
    assert rep["summary"] == {
        "verified_scaffold_match": 1,
        "needs_visual_verify": 1,
        "rejected_guardrail": 2,
    }
    jf = out_dir / "WOS-TEST_mining_report.json"
    assert jf.exists()
    loaded = json.loads(jf.read_text(encoding="utf-8"))
    assert loaded["paper_id"] == "WOS-TEST"
    assert len(loaded["candidates"]) == 4
