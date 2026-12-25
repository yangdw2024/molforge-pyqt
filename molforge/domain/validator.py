"""
domain/validator.py - 零幻觉科学门禁引擎 (Chemical Guardrails)
================================================================
在任何 OCSR / PubChem / AI 生成 / 批量导入结构写入数据库前执行 5 道硬门禁：
  1. 元素白名单拦截（彻底封杀 Fl/Mc/Og 等超重元素幻觉）
  2. 片段/试剂过滤（按角色校验最小分子量与最小环数）
  3. 标签防误配守卫（拒绝纯数字 '10'/'13'/'15' 与 '补充分子_10' 类噪声标签）
  4. Kekulé 与化学完整性校验（Sanitize / 零小写芳香原子 / 分子式 / 环数 / 盐片段）
  5. 溯源记录绑定（可选接入 domain.provenance.ProvenanceGraph）
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, asdict
from typing import Iterable, Optional

from rdkit import Chem
from rdkit.Chem import Descriptors, rdMolDescriptors

from ..io.indigo_adapter import has_lowercase_aromatic_atoms
from .provenance import ProvenanceGraph, ProvenanceKind, ProvenanceRecord

# 有机光电默认元素白名单（严禁超重人工合成元素与随机金属幻觉）
DEFAULT_ORGANIC_OPV_ELEMENTS: frozenset[str] = frozenset({
    "H", "B", "C", "N", "O", "F", "Si", "P", "S", "Cl", "Ge", "Se", "Br", "Sn", "Te", "I",
})

# 可选：配位/金属有机模式白名单
ALLOW_METALS_ELEMENTS: frozenset[str] = DEFAULT_ORGANIC_OPV_ELEMENTS | frozenset({
    "Li", "Na", "K", "Mg", "Ca", "Ti", "V", "Cr", "Mn", "Fe", "Co", "Ni", "Cu", "Zn",
    "Zr", "Nb", "Mo", "Ru", "Rh", "Pd", "Ag", "Cd", "Pt", "Au", "Hg", "Bi",
})

# 明确标记的高危幻觉元素（OCSR 历史真实案例：Fl, Mc）
HALLUCINATED_SUPERHEAVY_ELEMENTS: frozenset[str] = frozenset({
    "Rf", "Db", "Sg", "Bh", "Hs", "Mt", "Ds", "Rg", "Cn", "Nh", "Fl", "Mc", "Lv", "Ts", "Og",
})

# 角色默认过滤阈值：(min_mw, min_rings)
ROLE_DEFAULTS: dict[str, tuple[float, int]] = {
    "nfa": (500.0, 3),
    "acceptor": (500.0, 3),
    "donor": (400.0, 3),
    "polymer": (400.0, 3),
    "small_molecule": (100.0, 0),
    "additive": (50.0, 0),
    "any": (0.0, 0),
}

_PURE_NUMERIC_LABEL = re.compile(r"^\d+[a-z]?$", re.IGNORECASE)
_GENERIC_SUPPLEMENT_LABEL = re.compile(r"^(补充分子|分子|化合物|compound|mol|item|fig|scheme)[_\-\s]*\d+$", re.IGNORECASE)


def is_suspicious_label(label: str) -> tuple[bool, str]:
    """检查材料名称/标签是否容易导致本地库数字误匹配。"""
    s = str(label or "").strip()
    if not s:
        return True, "标签为空"
    if _PURE_NUMERIC_LABEL.match(s):
        return True, f"纯数字/编号标签 '{s}' 禁止与本地库模糊匹配"
    if _GENERIC_SUPPLEMENT_LABEL.match(s):
        return True, f"泛化编号标签 '{s}' 易导致数字误匹配"
    if len(s) == 1 and not s.isalpha():
        return True, f"异常单字符标签 '{s}'"
    return False, ""


@dataclass
class GateResult:
    gate: str
    passed: bool
    message: str


@dataclass
class ValidationReport:
    passed: bool
    gates: list[GateResult] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    provenance_record_id: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def validate_smiles(
    smiles: str,
    *,
    label: str = "",
    role: str = "any",
    allowed_elements: Optional[Iterable[str]] = None,
    min_mw: Optional[float] = None,
    min_rings: Optional[int] = None,
    require_kekule: bool = True,
    reject_disconnected: bool = True,
    expected_formula: Optional[str] = None,
    expected_rings: Optional[int] = None,
    expected_mw: Optional[float] = None,
    mw_tol: float = 0.25,
    source_type: str = "unknown",
    source_ref: str = "",
    provenance: Optional[ProvenanceGraph] = None,
    provenance_kind: ProvenanceKind = ProvenanceKind.COMPUTED,
) -> ValidationReport:
    """对输入 SMILES 执行 5 道零幻觉科学门禁并返回结构化诊断报告。"""
    gates: list[GateResult] = []
    errors: list[str] = []
    warnings: list[str] = []
    metrics: dict = {}

    raw_smi = str(smiles or "").strip()
    role_key = role.lower().strip()
    def_mw, def_rings = ROLE_DEFAULTS.get(role_key, (0.0, 0))
    eff_min_mw = def_mw if min_mw is None else float(min_mw)
    eff_min_rings = def_rings if min_rings is None else int(min_rings)
    whitelist = frozenset(allowed_elements) if allowed_elements is not None else DEFAULT_ORGANIC_OPV_ELEMENTS

    # ---- Gate 3 (pre-check): 标签防误配 ----
    if label:
        bad_lbl, lbl_msg = is_suspicious_label(label)
        if bad_lbl:
            gates.append(GateResult("label_guard", False, lbl_msg))
            errors.append(lbl_msg)
        else:
            gates.append(GateResult("label_guard", True, f"标签 '{label}' 合法"))
    else:
        gates.append(GateResult("label_guard", True, "未提供标签（跳过）"))

    # ---- Gate 4a: 解析与化学合法性 ----
    mol = Chem.MolFromSmiles(raw_smi) if raw_smi else None
    if mol is None:
        msg = f"SMILES 无法通过 RDKit 解析与化学价校验: {raw_smi[:80]}"
        gates.append(GateResult("kekule_and_integrity", False, msg))
        errors.append(msg)
        return ValidationReport(passed=False, gates=gates, errors=errors, warnings=warnings, metrics=metrics)

    formula = rdMolDescriptors.CalcMolFormula(mol)
    mw = round(float(Descriptors.MolWt(mol)), 4)
    n_rings = int(rdMolDescriptors.CalcNumRings(mol))
    n_frags = len(Chem.GetMolFrags(mol))
    has_lower = has_lowercase_aromatic_atoms(raw_smi)
    elements = sorted({a.GetSymbol() for a in mol.GetAtoms()})
    metrics.update({
        "formula": formula,
        "mol_weight": mw,
        "num_rings": n_rings,
        "num_fragments": n_frags,
        "num_heavy_atoms": int(mol.GetNumHeavyAtoms()),
        "elements": elements,
        "has_lowercase_aromatic": has_lower,
        "inchikey": Chem.MolToInchiKey(mol),
    })

    # ---- Gate 1: 元素白名单 ----
    superheavy = sorted(e for e in elements if e in HALLUCINATED_SUPERHEAVY_ELEMENTS)
    disallowed = sorted(e for e in elements if e not in whitelist and e != "*")
    if superheavy:
        msg = f"检测到高危超重元素幻觉: {superheavy}"
        gates.append(GateResult("element_whitelist", False, msg))
        errors.append(msg)
    elif disallowed:
        msg = f"检测到不在白名单中的元素: {disallowed}"
        gates.append(GateResult("element_whitelist", False, msg))
        errors.append(msg)
    else:
        gates.append(GateResult("element_whitelist", True, f"全部元素均在白名单内: {elements}"))

    # ---- Gate 2: 片段 / 试剂过滤 ----
    frag_errs = []
    if mw < eff_min_mw:
        frag_errs.append(f"分子量 {mw:.2f} < 阈值 {eff_min_mw:.2f} (role={role_key})")
    if n_rings < eff_min_rings:
        frag_errs.append(f"环数 {n_rings} < 阈值 {eff_min_rings} (role={role_key})")
    if reject_disconnected and n_frags > 1:
        frag_errs.append(f"包含 {n_frags} 个不相连片段（疑似盐/溶剂/多组分混拼）")
    if frag_errs:
        msg = "; ".join(frag_errs)
        gates.append(GateResult("fragment_filter", False, msg))
        errors.append(msg)
    else:
        gates.append(GateResult("fragment_filter", True, f"MW={mw:.2f}, rings={n_rings}, frags={n_frags}"))

    # ---- Gate 4b: Kekulé / 分子式 / 环数 / 分子量核验 ----
    int_errs = []
    if require_kekule and has_lower:
        int_errs.append("残留小写芳香原子 (c/n/o/p/s)，未通过 Kekulé 规范化门禁")
    elif has_lower:
        warnings.append("SMILES 含小写芳香原子（当前未强制拦截）")
    if expected_formula and formula != expected_formula.strip():
        int_errs.append(f"分子式不符: 实际={formula} vs 预期={expected_formula}")
    if expected_rings is not None and n_rings != int(expected_rings):
        int_errs.append(f"环数不符: 实际={n_rings} vs 预期={expected_rings}")
    if expected_mw is not None and abs(mw - float(expected_mw)) > float(mw_tol):
        int_errs.append(f"分子量偏差超限: 实际={mw:.2f} vs 预期={float(expected_mw):.2f} (tol={mw_tol})")

    if int_errs:
        msg = "; ".join(int_errs)
        gates.append(GateResult("kekule_and_integrity", False, msg))
        errors.append(msg)
    else:
        gates.append(GateResult("kekule_and_integrity", True, f"分子式={formula}, 环数={n_rings}, Kekulé={not has_lower}"))

    # ---- Gate 5: 溯源记录绑定 ----
    prov_id = ""
    if provenance is not None:
        if not source_type or source_type == "unknown":
            msg = "开启溯源绑定时必须提供明确的 source_type"
            gates.append(GateResult("provenance", False, msg))
            errors.append(msg)
        else:
            rec: ProvenanceRecord = provenance.add(
                artifact=label or metrics["inchikey"],
                payload=raw_smi,
                source=source_ref or source_type,
                method="validate_smiles:5-gate",
                params={"role": role_key, "formula": formula, "mw": mw, "rings": n_rings},
                kind=provenance_kind,
            )
            prov_id = rec.record_id
            gates.append(GateResult("provenance", True, f"已写入溯源图 record_id={prov_id}"))
    else:
        gates.append(GateResult("provenance", True, "未启用图谱绑定（可选）"))

    return ValidationReport(
        passed=(len(errors) == 0),
        gates=gates,
        errors=errors,
        warnings=warnings,
        metrics=metrics,
        provenance_record_id=prov_id,
    )
