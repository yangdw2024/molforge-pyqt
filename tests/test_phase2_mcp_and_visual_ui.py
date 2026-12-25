"""
test_phase2_mcp_and_visual_ui.py - Phase 2 MCP 2.0 高阶化学工具 & 双向视觉核验 UI 红队测试
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from molforge.ai.mcp.mcp_server import MolForgeMCPServer
from molforge.domain.scaffold_library import get_scaffold


def _rpc(server: MolForgeMCPServer, method: str, params: dict | None = None, req_id: int = 1) -> dict:
    return server.handle_request({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}})


def _call_tool(server: MolForgeMCPServer, name: str, arguments: dict) -> tuple[bool, dict | str]:
    resp = _rpc(server, "tools/call", {"name": name, "arguments": arguments})
    assert "result" in resp, f"Expected result in RPC response, got: {resp}"
    res = resp["result"]
    txt = res["content"][0]["text"]
    try:
        payload = json.loads(txt)
    except Exception:
        payload = txt
    return bool(res["isError"]), payload


def test_mcp2_lists_all_five_new_high_level_tools():
    srv = MolForgeMCPServer()
    resp = _rpc(srv, "tools/list")
    names = {t["name"] for t in resp["result"]["tools"]}
    expected = {
        "canonicalize_indigo_kekule",
        "validate_chemical_guardrails",
        "mutate_from_scaffold",
        "build_polymer_oligomer",
        "enumerate_r_groups",
    }
    assert expected.issubset(names), f"Missing MCP 2.0 tools: {expected - names}"


def test_mcp2_canonicalize_indigo_kekule_and_chinese_export(tmp_path: Path):
    srv = MolForgeMCPServer()
    out_dir = tmp_path / "MCP中文导出 (v0.8.0)"
    is_err, data = _call_tool(srv, "canonicalize_indigo_kekule", {
        "smiles": "c1ccc2sccc2c1",
        "export_dir": str(out_dir),
        "stem": "苯并噻吩",
        "formats": ["cdxml", "mol", "svg", "png"],
        "subdir_by_format": True,
    })
    assert not is_err
    assert data["has_lowercase_aromatic"] is False
    assert data["formula"] == "C8H6S"
    assert set(data["exported_files"].keys()) == {"cdxml", "mol", "svg", "png"}
    for p in data["exported_files"].values():
        assert Path(p).exists() and Path(p).stat().st_size > 50


def test_mcp2_validate_chemical_guardrails_positive_and_negative():
    srv = MolForgeMCPServer()
    y6 = get_scaffold("Y6")

    # 正样本通过
    is_err, ok_rep = _call_tool(srv, "validate_chemical_guardrails", {
        "smiles": y6.smiles,
        "label": "Y6",
        "role": "nfa",
        "expected_formula": y6.formula,
        "expected_rings": y6.num_rings,
    })
    assert not is_err
    assert ok_rep["passed"] is True

    # 负样本：Fl 超重元素幻觉拦截（返回结构化诊断，passed=False）
    is_err, bad_rep = _call_tool(srv, "validate_chemical_guardrails", {
        "smiles": "C1=CC([Fl])=CC=C1",
        "label": "10",
        "role": "nfa",
    })
    assert not is_err
    assert bad_rep["passed"] is False
    assert len(bad_rep["errors"]) >= 3  # label + Fl + fragment MW/rings


def test_mcp2_mutate_from_scaffold_y6_to_y7_and_missing_error():
    srv = MolForgeMCPServer()
    y7 = get_scaffold("Y7")
    is_err, data = _call_tool(srv, "mutate_from_scaffold", {
        "scaffold_id": "Y6",
        "atom_swaps": {"F": "Cl"},
        "validate": True,
    })
    assert not is_err
    assert data["kekule"]["inchikey"] == y7.inchikey
    assert data["validation"]["passed"] is True

    # 不存在母核必须返回 isError=True
    is_err_missing, _ = _call_tool(srv, "mutate_from_scaffold", {
        "scaffold_id": "NO_SUCH_SCAFFOLD_999",
    })
    assert is_err_missing is True


def test_mcp2_build_polymer_oligomer_and_upgrade_self_verify():
    srv = MolForgeMCPServer()
    is_err, m3 = _call_tool(srv, "build_polymer_oligomer", {
        "smiles": "*C1=CC=C(S1)*",
        "n": 3,
    })
    assert not is_err
    assert m3["formula"] == "C12H8S3"

    is_err, m4 = _call_tool(srv, "build_polymer_oligomer", {
        "smiles": m3["smiles"],
        "n": 4,
        "upgrade_from_n": 3,
    })
    assert not is_err
    assert m4["self_verified_inchikey"] is True
    assert m4["formula"] == "C16H10S4"

    # 歧义端点必须拒绝
    is_err_amb, _ = _call_tool(srv, "build_polymer_oligomer", {
        "smiles": "C1=CC=CC=C1",
        "n": 4,
    })
    assert is_err_amb is True


def test_mcp2_enumerate_r_groups_bounded_and_deduplicated():
    srv = MolForgeMCPServer()
    # 对位双取代苯 *C1=CC=C(*)C=C1 x [F, Cl] -> 去重后 3 个产物 (F/F, F/Cl, Cl/Cl)
    is_err, data = _call_tool(srv, "enumerate_r_groups", {
        "core_smiles": "*C1=CC=C(*)C=C1",
        "substituents": ["F", "Cl"],
        "role": "small_molecule",
        "max_products": 10,
    })
    assert not is_err
    assert data["num_sites"] == 2
    assert data["count"] == 3
    formulas = sorted(p["formula"] for p in data["products"])
    assert formulas == ["C6H4Cl2", "C6H4ClF", "C6H4F2"]
    assert all(p["guardrails_passed"] for p in data["products"])

    # 无 [*] 占位符必须报错
    is_err_bad, _ = _call_tool(srv, "enumerate_r_groups", {
        "core_smiles": "C1=CC=CC=C1",
        "substituents": ["F"],
    })
    assert is_err_bad is True


def test_visual_verify_dialog_offscreen_approve_and_reject(tmp_path: Path):
    from PyQt6.QtWidgets import QApplication
    from molforge.io.indigo_adapter import render_image_bytes
    from molforge.ui.visual_verify_dialog import VisualVerifyDialog

    app = QApplication.instance() or QApplication([])
    y6 = get_scaffold("Y6")

    # 生成一张测试用 Fig.1 图片绑定左屏
    fig_path = tmp_path / "Fig1_Y6_测试.png"
    fig_path.write_bytes(render_image_bytes(y6.smiles, fmt="png"))

    approved_events = []
    dlg_ok = VisualVerifyDialog(
        label="Y6",
        smiles=y6.smiles,
        role="nfa",
        fig_image_path=fig_path,
        expected_formula=y6.formula,
        expected_rings=y6.num_rings,
        expected_mw=y6.mol_weight,
        source_ref="WOS-TEST/Fig.1",
    )
    dlg_ok.approved.connect(lambda lbl, smi: approved_events.append((lbl, smi)))
    assert dlg_ok.report is not None and dlg_ok.report.passed is True
    assert dlg_ok.btn_approve.isEnabled() is True
    assert dlg_ok.gates_table.rowCount() == 5
    assert dlg_ok.left_img_lbl.pixmap() is not None and not dlg_ok.left_img_lbl.pixmap().isNull()
    assert dlg_ok.right_img_lbl.pixmap() is not None and not dlg_ok.right_img_lbl.pixmap().isNull()
    dlg_ok._on_approve()
    assert dlg_ok.decision == "approved"
    assert len(approved_events) == 1

    # 负样本：幻觉分子 Fl 必须禁用通过按钮并支持退回信号
    rejected_events = []
    dlg_bad = VisualVerifyDialog(
        label="10",
        smiles="C1=CC([Fl])=CC=C1",
        role="nfa",
    )
    dlg_bad.rejected.connect(lambda lbl, reason: rejected_events.append((lbl, reason)))
    assert dlg_bad.report is not None and dlg_bad.report.passed is False
    assert dlg_bad.btn_approve.isEnabled() is False
    assert "未通过" in dlg_bad.status_badge.text()
    dlg_bad._on_reject()
    assert dlg_bad.decision == "rejected"
    assert len(rejected_events) == 1
    assert app is not None
