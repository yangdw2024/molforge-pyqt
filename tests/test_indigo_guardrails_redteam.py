"""
test_indigo_guardrails_redteam.py - Phase 0 & Phase 1 严格全量红队回归测试
==========================================================================
覆盖：
  1. 元素幻觉拦截（Fl/Mc/Og/Ts/U/Fe）与白名单切换
  2. 片段/试剂/不相连盐/非法 SMILES 拦截
  3. 纯数字标签防误匹配（10/13/15/补充分子_10）
  4. 小写芳香原子泄漏检出 + Cl/Br/Si/Se 零误报
  5. 分子式/分子量/环数偏差拦截 + Provenance 溯源门禁
  6. Indigo 1.49.0 中文带括号路径四件套导出 + .cdxml 往返 InChIKey 字节级一致
  7. 聚合物 n-mer 拼接（[*]、α-噻吩、歧义拒绝、越界拒绝、n=3->n=4 InChIKey 自证）
  8. 50 个内置 OPV 母核全量门禁 + Y6->Y7 原子突变精确 InChIKey 匹配
  9. 版本号全链路一致校验（0.8.0）
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from rdkit import Chem
from rdkit.Chem import Descriptors

import molforge
from molforge.io.indigo_adapter import (
    adaptive_canvas_size,
    canonicalize_kekule,
    export_bundle,
    has_lowercase_aromatic_atoms,
    indigo_version,
    read_cdxml_to_kekule,
)
from molforge.domain.validator import (
    ALLOW_METALS_ELEMENTS,
    is_suspicious_label,
    validate_smiles,
)
from molforge.domain.polymer_builder import (
    AmbiguousEndpointError,
    build_oligomer,
    upgrade_oligomer_n,
)
from molforge.domain.provenance import ProvenanceGraph, ProvenanceKind
from molforge.domain.scaffold_library import get_scaffold, list_scaffolds, mutate_scaffold


# ============================================================
# 1. 元素幻觉红队
# ============================================================
@pytest.mark.parametrize("bad_smi,elem", [
    ("C1=CC([Fl])=CC=C1", "Fl"),
    ("C1=CC([Mc])=CC=C1", "Mc"),
    ("C1=CC([Og])=CC=C1", "Og"),
    ("C1=CC([Ts])=CC=C1", "Ts"),
    ("C1=CC([U])=CC=C1", "U"),
    ("C1=CC([Fe])=CC=C1", "Fe"),
])
def test_redteam_blocks_hallucinated_and_disallowed_elements(bad_smi, elem):
    rep = validate_smiles(bad_smi, role="small_molecule", min_mw=0, min_rings=0)
    assert not rep.passed, f"{elem} should be blocked by default organic whitelist!"
    assert any(g.gate == "element_whitelist" and not g.passed for g in rep.gates)


def test_redteam_allows_metal_only_when_opted_in():
    rep_block = validate_smiles("C1=CC([Fe])=CC=C1", role="small_molecule", min_mw=0, min_rings=0)
    assert not rep_block.passed
    rep_ok = validate_smiles(
        "C1=CC([Fe])=CC=C1",
        role="small_molecule",
        min_mw=0,
        min_rings=0,
        allowed_elements=ALLOW_METALS_ELEMENTS,
    )
    assert rep_ok.passed


# ============================================================
# 2. 片段 / 盐 / 非法 SMILES 红队
# ============================================================
@pytest.mark.parametrize("bad_smi", [
    "",
    "   ",
    "NOT_A_SMILES!!!",
    "C1CC",                 # 未闭合环
    "C(C)(C)(C)(C)C",       # 五价碳
])
def test_redteam_rejects_unparseable_smiles(bad_smi):
    rep = validate_smiles(bad_smi, role="nfa")
    assert not rep.passed


def test_redteam_rejects_low_mw_fragment_and_salts():
    # MW < 500 合成中间体在 NFA 角色下必须被拦
    rep_frag = validate_smiles("C1=CC=C(C=C1)Br", role="nfa")
    assert not rep_frag.passed
    assert any(g.gate == "fragment_filter" and not g.passed for g in rep_frag.gates)

    # 双片段混拼（疑似盐/溶剂）必须被拦
    y6 = get_scaffold("Y6")
    rep_salt = validate_smiles(f"{y6.smiles}.Cl", role="nfa")
    assert not rep_salt.passed
    assert any("不相连片段" in e for e in rep_salt.errors)


# ============================================================
# 3. 标签防误匹配红队
# ============================================================
@pytest.mark.parametrize("bad_label", ["10", "13", "15", "12a", "补充分子_10", "compound_3", "fig-1", "-", ""])
def test_redteam_blocks_suspicious_numeric_labels(bad_label):
    is_bad, msg = is_suspicious_label(bad_label)
    assert is_bad, f"Expected suspicious label: {bad_label!r}"
    assert msg


@pytest.mark.parametrize("good_label", ["Y6", "BTP-eC9", "ITIC-4F", "PM6", "D18-Cl"])
def test_redteam_allows_valid_opv_labels(good_label):
    is_bad, _ = is_suspicious_label(good_label)
    assert not is_bad


# ============================================================
# 4. 小写芳香泄漏检测 + 零误报红队
# ============================================================
@pytest.mark.parametrize("arom_smi", ["c1ccccc1", "c1ccc2sccc2c1", "c1cc[nH]c1", "c1ccoc1"])
def test_redteam_detects_lowercase_aromatic_leak(arom_smi):
    assert has_lowercase_aromatic_atoms(arom_smi)
    rep = validate_smiles(arom_smi, role="small_molecule", min_mw=0, min_rings=0, require_kekule=True)
    assert not rep.passed
    assert any("小写芳香原子" in e for e in rep.errors)


@pytest.mark.parametrize("clean_smi", [
    "ClC1=C(Br)C=C([Si](C)(C)C)C([Se]C)=C1",
    "FC1=CC(Cl)=C(Br)C=C1",
])
def test_redteam_no_false_positive_on_two_letter_elements(clean_smi):
    assert not has_lowercase_aromatic_atoms(clean_smi)


# ============================================================
# 5. 分子式/分子量/环数偏差拦截 + Provenance 门禁
# ============================================================
def test_redteam_formula_mw_ring_mismatch_and_provenance():
    y6 = get_scaffold("Y6")
    y7 = get_scaffold("Y7")
    # 故意拿 Y7 的分子式和分子量校验 Y6，必须拦截
    rep_bad = validate_smiles(
        y6.smiles,
        label="Y6",
        role="nfa",
        expected_formula=y7.formula,
        expected_mw=y7.mol_weight,
        expected_rings=y6.num_rings + 1,
    )
    assert not rep_bad.passed
    assert any("分子式不符" in e for e in rep_bad.errors)
    assert any("分子量偏差超限" in e for e in rep_bad.errors)
    assert any("环数不符" in e for e in rep_bad.errors)

    # 开启溯源但未给 source_type -> 拦截
    pg = ProvenanceGraph()
    rep_no_src = validate_smiles(y6.smiles, label="Y6", role="nfa", provenance=pg)
    assert not rep_no_src.passed

    # 提供完整溯源 -> 通过并生成 SHA-256 记录
    rep_ok = validate_smiles(
        y6.smiles,
        label="Y6",
        role="nfa",
        expected_formula=y6.formula,
        expected_rings=y6.num_rings,
        expected_mw=y6.mol_weight,
        source_type="indigo_kekule_verified",
        source_ref="WOS-00001/Fig.1",
        provenance=pg,
        provenance_kind=ProvenanceKind.COMPUTED,
    )
    assert rep_ok.passed
    assert rep_ok.provenance_record_id
    rec = pg.get(rep_ok.provenance_record_id)
    assert len(rec.sha256) == 64


# ============================================================
# 6. Indigo 1.49.0 中文路径四件套导出 + CDXML 往返 InChIKey
# ============================================================
@pytest.mark.skipif(not indigo_version(), reason="Indigo not installed")
@pytest.mark.parametrize("mol_name", ["Y6", "ITIC", "PM6"])
def test_redteam_indigo_chinese_path_bundle_and_cdxml_roundtrip(tmp_path: Path, mol_name: str):
    entry = get_scaffold(mol_name)
    out_dir = tmp_path / "中文路径测试 (v0.8.0)" / "分子结构"
    written = export_bundle(entry.smiles, out_dir, f"{mol_name}_核验", subdir_by_format=True)

    assert set(written.keys()) == {"cdxml", "mol", "svg", "png"}
    assert "<CDXML" in written["cdxml"].read_text(encoding="utf-8")
    mol_txt = written["mol"].read_text(encoding="utf-8")
    assert ("V2000" in mol_txt) or ("V3000" in mol_txt)
    assert b"<svg" in written["svg"].read_bytes()
    assert written["png"].read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

    # 往返读回 .cdxml 校验 InChIKey 完全一致（零丢键、零芳香泄漏）
    rt = read_cdxml_to_kekule(written["cdxml"])
    assert not rt.has_lowercase_aromatic
    assert rt.formula == entry.formula
    assert rt.inchikey == entry.inchikey


def test_adaptive_canvas_sizes():
    assert adaptive_canvas_size(30) == (440, 260)
    assert adaptive_canvas_size(100) == (580, 260)
    assert adaptive_canvas_size(250) == (760, 260)


# ============================================================
# 7. 聚合物 n-mer 拼接与反向自证红队
# ============================================================
def test_redteam_polymer_builder_dummy_and_alpha_thiophene():
    # [*] 双占位符拼接噻吩 -> 4-mer（四噻吩）
    res_d = build_oligomer("*C1=CC=C(S1)*", n=4)
    assert res_d.degree_n == 4
    assert res_d.formula == "C16H10S4"
    assert res_d.stoichiometry_ok

    # 无占位符且恰好 2 个 α-噻吩 CH（3-hexylthiophene? 3-己基噻吩恰有 2 个 α-CH！）
    res_a = build_oligomer("CCCCCCC1=CSC=C1", n=4)
    assert res_a.degree_n == 4
    assert res_a.num_rings == 4
    assert res_a.stoichiometry_ok


def test_redteam_polymer_refuses_ambiguous_endpoints():
    # 0 个 α-噻吩 CH（苯环）
    with pytest.raises(AmbiguousEndpointError) as e0:
        build_oligomer("C1=CC=CC=C1", n=4)
    assert len(e0.value.candidates) == 0

    # 4 个 α-噻吩 CH（联二噻吩有两个 α-CH 在两端，但 2,2'-联噻吩外侧 2 个 + 内侧 0 个 -> 用含两个独立噻吩侧链的分子测试 >2 个）
    # 3,3'-二噻吩基噻吩 含 4+ 个 α-噻吩 CH
    with pytest.raises(AmbiguousEndpointError) as e4:
        build_oligomer("C1=CSC(C2=C(C3=CC=CS3)C=CS2)=C1", n=4)
    assert len(e4.value.candidates) > 2


def test_redteam_polymer_boundary_errors():
    with pytest.raises(ValueError):
        build_oligomer("*C1=CC=C(S1)*", n=0)
    with pytest.raises(ValueError):
        build_oligomer("*C1=CC=C(S1)*", n=13)
    with pytest.raises(ValueError):
        build_oligomer("C1=CC=C(S1)", n=4, head_atom=0, tail_atom=0)
    with pytest.raises(ValueError):
        build_oligomer("C1=CC=C(S1)", n=4, head_atom=0, tail_atom=999)
    with pytest.raises(ValueError):
        upgrade_oligomer_n("C1=CC=CC=C1", from_n=3, to_n=4)  # 非均一/不可整除或无桥键


def test_redteam_polymer_upgrade_n3_to_n4_self_verified():
    # 用 3-mer（三噻吩）升级到 4-mer（四噻吩），强制 InChIKey 反向自证
    m3 = build_oligomer("*C1=CC=C(S1)*", n=3)
    m4 = upgrade_oligomer_n(m3.smiles, from_n=3, to_n=4)
    assert m4.self_verified_inchikey is True
    assert m4.degree_n == 4
    assert m4.formula == "C16H10S4"
    assert m4.stoichiometry_ok
    # 与直接从单体拼出的 n=4 InChIKey 完全一致
    direct4 = build_oligomer("*C1=CC=C(S1)*", n=4)
    assert m4.inchikey == direct4.inchikey


# ============================================================
# 8. 内置 50 个 OPV 母核全量门禁 + Y6 -> Y7 突变自证
# ============================================================
def test_redteam_all_50_builtin_scaffolds_pass_guardrails():
    scaffolds = list_scaffolds()
    assert len(scaffolds) == 50
    for sc in scaffolds:
        rep = validate_smiles(
            sc.smiles,
            label=sc.name,
            role=sc.role,
            expected_formula=sc.formula,
            expected_rings=sc.num_rings,
            expected_mw=sc.mol_weight,
            require_kekule=True,
        )
        assert rep.passed, f"Scaffold {sc.name} failed guardrails: {rep.errors}"


def test_redteam_mutate_y6_to_y7_exact_inchikey():
    y7 = get_scaffold("Y7")
    mut_kek, rep = mutate_scaffold("Y6", atom_swaps={"F": "Cl"}, validate=True)
    assert rep is not None and rep.passed
    assert mut_kek.formula == y7.formula
    assert abs(mut_kek.mol_weight - y7.mol_weight) < 0.05
    assert mut_kek.inchikey == y7.inchikey

    with pytest.raises(KeyError):
        get_scaffold("NON_EXISTENT_SCAFFOLD_XYZ")
    with pytest.raises(ValueError):
        mutate_scaffold("Y6", atom_swaps={"F": "INVALID_EL"})


# ============================================================
# 9. 全链路版本号一致性校验 (0.8.0)
# ============================================================
def test_redteam_version_sync_0_8_0():
    repo_root = Path(__file__).resolve().parents[1]
    assert molforge.__version__ == "0.8.0"
    assert 'version = "0.8.0"' in (repo_root / "pyproject.toml").read_text(encoding="utf-8")
    assert 'version="0.8.0"' in (repo_root / "setup.py").read_text(encoding="utf-8")
    pkg = json.loads((repo_root / "npm" / "package.json").read_text(encoding="utf-8"))
    assert pkg["version"] == "0.8.0"
