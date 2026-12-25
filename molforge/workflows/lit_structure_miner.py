"""
workflows/lit_structure_miner.py - 三路融合文献分子结构提取与审计流水线
========================================================================
绝不信任单一 OCSR 预测，严格执行“定位切图 + 母核核对 + 五道科学门禁 + 双向视觉终审”：
  Track 1: PDF Fig.1 / Scheme 1 自动定位与高清切图（200 DPI，中文路径安全）+ 简称定义提取
  Track 2: 内置已核验 50 个 OPV 核心母核精确匹配（严格拦截纯数字/泛化噪声标签）
  Track 3: 外部 OCSR / VLM / PubChem 候选 SMILES 统一过 Indigo 1.49.0 Kekulé 与 5 道门禁分级：
           - verified_scaffold_match  (命中已双向核验母核且 InChIKey 一致)
           - needs_visual_verify      (通过化学门禁，等待 VisualVerifyDialog 左右对比终审)
           - rejected_guardrail       (被元素幻觉 / 片段过滤 / 标签守卫 / 公式偏差拦截)
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Iterable, Optional

from ..domain.scaffold_library import get_scaffold
from ..domain.validator import is_suspicious_label, validate_smiles
from ..io.indigo_adapter import canonicalize_kekule

_FIG_RE = re.compile(r"\b(?:Fig(?:ure)?\.?\s*1|Scheme\s*1)\b", re.IGNORECASE)
_ABBR_RE = re.compile(
    r"\b([A-Z]{2,5})\s*(?:=|stands\s+for|denotes|represents)\s*([0-9][0-9a-zA-Z,\-\s]{3,40}?)(?=\s+(?:and|or|while|where)\b|[,.;:)]|$)",
    re.IGNORECASE,
)


@dataclass
class CandidateAudit:
    label: str
    role: str
    source: str
    status: str  # verified_scaffold_match | needs_visual_verify | rejected_guardrail
    raw_smiles: str
    kekule_smiles: str = ""
    formula: str = ""
    mol_weight: float = 0.0
    num_rings: int = 0
    inchikey: str = ""
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    fig_image_path: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def extract_abbreviations_from_text(text: str) -> dict[str, str]:
    """从论文正文/图注中提取烷基支链等简称定义（如 DT = 2-decyltetradecyl）。"""
    found: dict[str, str] = {}
    for m in _ABBR_RE.finditer(text or ""):
        key = m.group(1).strip()
        val = re.sub(r"\s+", " ", m.group(2).strip(" ,.;:()"))
        if key and val and key not in found:
            found[key] = val
    return found


def locate_and_crop_figures(
    pdf_path: str | Path,
    out_dir: str | Path,
    *,
    dpi: int = 200,
    max_pages: int = 4,
) -> tuple[list[Path], dict[str, str]]:
    """定位 PDF 中包含 Fig. 1 / Scheme 1 的页面并导出高清 PNG（中文路径安全）。"""
    try:
        import fitz  # PyMuPDF
    except ImportError as exc:
        raise RuntimeError("需要安装 pymupdf (fitz) 以定位并切图 PDF 结构页。") from exc

    pdf_p = Path(pdf_path)
    if not pdf_p.exists():
        raise FileNotFoundError(f"PDF 文件不存在: {pdf_p}")

    out_p = Path(out_dir)
    out_p.mkdir(parents=True, exist_ok=True)
    saved: list[Path] = []
    abbrevs: dict[str, str] = {}

    doc = fitz.open(str(pdf_p))
    try:
        zoom = float(dpi) / 72.0
        mat = fitz.Matrix(zoom, zoom)
        for page_idx in range(len(doc)):
            page = doc[page_idx]
            txt = page.get_text("text") or ""
            for k, v in extract_abbreviations_from_text(txt).items():
                abbrevs.setdefault(k, v)
            if _FIG_RE.search(txt) and len(saved) < max_pages:
                pix = page.get_pixmap(matrix=mat, alpha=False)
                out_file = out_p / f"{pdf_p.stem}_fig_page_{page_idx + 1}.png"
                out_file.write_bytes(pix.tobytes("png"))
                saved.append(out_file)
    finally:
        doc.close()
    return saved, abbrevs


def match_known_scaffold(label: str):
    """安全匹配内置 OPV 母核库；纯数字/噪声标签直接拒绝匹配。"""
    bad, _ = is_suspicious_label(label)
    if bad:
        return None
    try:
        return get_scaffold(label)
    except KeyError:
        return None


def audit_candidate_smiles(
    *,
    label: str,
    smiles: str,
    role: str = "nfa",
    source: str = "ocsr_draft",
    expected_formula: Optional[str] = None,
    expected_rings: Optional[int] = None,
    expected_mw: Optional[float] = None,
    fig_image_path: str = "",
) -> CandidateAudit:
    """对单条候选结构执行母核比对 + Indigo Kekulé 规范化 + 5 道门禁分级。"""
    bad_lbl, lbl_msg = is_suspicious_label(label)
    if bad_lbl:
        return CandidateAudit(
            label=label,
            role=role,
            source=source,
            status="rejected_guardrail",
            raw_smiles=str(smiles or ""),
            errors=[lbl_msg],
            fig_image_path=fig_image_path,
        )

    raw_smi = str(smiles or "").strip()
    sc = match_known_scaffold(label)

    # 先尝试规范化为 Kekulé（如果 SMILES 可解析）
    kek_smi = raw_smi
    kek_err = ""
    if raw_smi:
        try:
            kek = canonicalize_kekule(raw_smi)
            kek_smi = kek.smiles
        except Exception as exc:
            kek_err = str(exc)

    rep = validate_smiles(
        kek_smi if not kek_err else raw_smi,
        label=label,
        role=role,
        expected_formula=expected_formula or (sc.formula if sc and not raw_smi else None),
        expected_rings=expected_rings,
        expected_mw=expected_mw,
        require_kekule=True,
    )
    if kek_err:
        rep.errors.append(f"Indigo Kekulé 规范化失败: {kek_err}")
        rep.passed = False

    if not rep.passed:
        return CandidateAudit(
            label=label,
            role=role,
            source=source,
            status="rejected_guardrail",
            raw_smiles=raw_smi,
            kekule_smiles="",
            formula=rep.metrics.get("formula", ""),
            mol_weight=rep.metrics.get("mol_weight", 0.0),
            num_rings=rep.metrics.get("num_rings", 0),
            inchikey=rep.metrics.get("inchikey", ""),
            errors=rep.errors,
            warnings=rep.warnings,
            fig_image_path=fig_image_path,
        )

    ik = rep.metrics.get("inchikey", "")
    if sc is not None and ik and ik == sc.inchikey:
        status = "verified_scaffold_match"
    else:
        status = "needs_visual_verify"

    return CandidateAudit(
        label=label,
        role=role,
        source=source,
        status=status,
        raw_smiles=raw_smi,
        kekule_smiles=kek_smi,
        formula=rep.metrics.get("formula", ""),
        mol_weight=rep.metrics.get("mol_weight", 0.0),
        num_rings=rep.metrics.get("num_rings", 0),
        inchikey=ik,
        errors=[],
        warnings=rep.warnings,
        fig_image_path=fig_image_path,
    )


def mine_paper_candidates(
    *,
    paper_id: str,
    candidates: Iterable[dict],
    pdf_path: Optional[str | Path] = None,
    out_dir: Optional[str | Path] = None,
) -> dict:
    """对单篇论文的候选分子执行三路融合分级，并可选导出 audit JSON 与 Fig.1 切图。"""
    fig_paths: list[Path] = []
    abbrevs: dict[str, str] = {}
    if pdf_path and out_dir:
        fig_paths, abbrevs = locate_and_crop_figures(pdf_path, out_dir)

    primary_fig = str(fig_paths[0]) if fig_paths else ""
    audited: list[CandidateAudit] = []
    for item in candidates:
        aud = audit_candidate_smiles(
            label=str(item.get("label", "")),
            smiles=str(item.get("smiles", "")),
            role=str(item.get("role", "nfa")),
            source=str(item.get("source", "ocsr_draft")),
            expected_formula=item.get("expected_formula"),
            expected_rings=item.get("expected_rings"),
            expected_mw=item.get("expected_mw"),
            fig_image_path=str(item.get("fig_image_path") or primary_fig),
        )
        audited.append(aud)

    counts = {
        "verified_scaffold_match": sum(1 for a in audited if a.status == "verified_scaffold_match"),
        "needs_visual_verify": sum(1 for a in audited if a.status == "needs_visual_verify"),
        "rejected_guardrail": sum(1 for a in audited if a.status == "rejected_guardrail"),
    }
    report = {
        "paper_id": paper_id,
        "figure_crops": [str(p) for p in fig_paths],
        "abbreviations": abbrevs,
        "summary": counts,
        "candidates": [a.to_dict() for a in audited],
    }

    if out_dir:
        out_p = Path(out_dir)
        out_p.mkdir(parents=True, exist_ok=True)
        (out_p / f"{paper_id}_mining_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return report
