"""
indigo_adapter.py - Indigo 1.49.0 Kekulé 规范化与无损全格式引擎
================================================================
吸收 EPAM Indigo 在大稠环共轭分子 / 聚合物低聚体 / ChemDraw (.cdxml) 往返中的优势：
- 强制 dearomatize-verification=True，输出零小写芳香原子的 Canonical Kekulé SMILES；
- 所有导出均走内存缓冲 (cdxml() / molfile() / renderToBuffer()) + Path.write_bytes/write_text，
  彻底避免 Windows 中文路径下底层 C/C++ 库写入崩溃；
- 按重原子数自适应 2D 画布尺寸（常规 / 中宽 / n=4 大低聚体宽画布）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Iterable, Optional

from rdkit import Chem
from rdkit.Chem import Descriptors, rdMolDescriptors

# 匹配 SMILES 中的二字母元素符号，防止 Cl/Br/Si/Se/Sn/Sb/Sc/Cs/Os/Hs 等误判为小写芳香原子
_TWO_LETTER_ELEMENTS = re.compile(
    r"Cl|Br|Si|Se|Sn|Sb|Sc|Cs|Os|Hs|Ds|Cn|Fl|Mc|Nh|Ts|Og|Pt|Pd|Rh|Ru|Re|"
    r"In|Ir|Bi|Pb|Po|Fe|Co|Ni|Cu|Zn|Mn|Cr|Ti|Na|Ca|Mg|Al|Li|Ag|Au|Hg|Ga|Ge|"
    r"As|Te|Sr|Ba|Zr|Nb|Mo|Cd|Hf|Ta|La|Ce|Nd|Sm|Eu|Gd|Tb|Dy|Ho|Er|Tm|Yb|Lu"
)
_LOWER_AROM_RE = re.compile(r"[cnopsb]")


def has_lowercase_aromatic_atoms(smiles: str) -> bool:
    """检查 SMILES 中是否残留小写芳香原子（如 c, n, o, p, s, b 或 [nH]）。"""
    if not smiles:
        return False
    stripped = _TWO_LETTER_ELEMENTS.sub("", smiles)
    return bool(_LOWER_AROM_RE.search(stripped))


def _load_indigo(
    *,
    dearomatize_verification: bool = True,
    smart_layout: bool = True,
    layout_orientation: str = "horizontal",
):
    try:
        from indigo import Indigo
        from indigo.renderer import IndigoRenderer
    except ImportError as exc:
        raise RuntimeError(
            "未检测到 indigo Python 包（pip install epam.indigo）。"
        ) from exc

    ind = Indigo()
    rnd = IndigoRenderer(ind)
    ind.setOption("dearomatize-verification", dearomatize_verification)
    ind.setOption("smart-layout", smart_layout)
    ind.setOption("layout-orientation", layout_orientation)
    ind.setOption("render-background-color", "1.0, 1.0, 1.0")
    ind.setOption("render-coloring", True)
    ind.setOption("render-relative-thickness", 1.25)
    ind.setOption("render-bond-line-width", 1.8)
    ind.setOption("render-label-mode", "hetero")
    ind.setOption("render-margins", 8, 8)
    return ind, rnd


def indigo_version() -> str:
    """返回本地 Indigo 版本号；未安装时返回空字符串。"""
    try:
        ind, _ = _load_indigo()
        return str(ind.version())
    except RuntimeError:
        return ""


def adaptive_canvas_size(num_heavy_atoms: int) -> tuple[int, int]:
    """根据重原子数自动选择 2D 渲染画布尺寸。"""
    if num_heavy_atoms >= 140:
        return (760, 260)
    if num_heavy_atoms >= 80:
        return (580, 260)
    return (440, 260)


def _to_rdkit_mol(smiles_or_mol: str | Chem.Mol) -> Chem.Mol:
    if isinstance(smiles_or_mol, Chem.Mol):
        mol = Chem.Mol(smiles_or_mol)
        Chem.SanitizeMol(mol)
        return mol
    raw = str(smiles_or_mol or "").strip()
    if not raw:
        raise ValueError("输入 SMILES 不能为空。")
    mol = Chem.MolFromSmiles(raw)
    if mol is None:
        raise ValueError(f"RDKit 无法解析输入 SMILES: {raw[:80]}")
    return mol


def _to_indigo_mol(ind, smiles_or_mol: str | Chem.Mol, *, dearomatize: bool = True, layout: bool = False):
    rmol = _to_rdkit_mol(smiles_or_mol)
    try:
        if isinstance(smiles_or_mol, str) and "M  END" not in smiles_or_mol:
            imol = ind.loadMolecule(smiles_or_mol.strip())
        else:
            imol = ind.loadMolecule(Chem.MolToMolBlock(rmol))
    except Exception:
        imol = ind.loadMolecule(Chem.MolToMolBlock(rmol))
    if dearomatize:
        imol.dearomatize()
    if layout:
        imol.layout()
    return imol, rmol


@dataclass
class KekuleResult:
    smiles: str
    formula: str
    mol_weight: float
    exact_mass: float
    num_heavy_atoms: int
    num_rings: int
    inchikey: str
    has_lowercase_aromatic: bool
    engine: str

    def to_dict(self) -> dict:
        return asdict(self)


def canonicalize_kekule(
    smiles_or_mol: str | Chem.Mol,
    *,
    allow_rdkit_fallback: bool = True,
) -> KekuleResult:
    """将输入分子转换为零小写芳香原子的 Canonical Kekulé SMILES 并计算完整指标。"""
    rmol = _to_rdkit_mol(smiles_or_mol)
    engine = "indigo"
    smi = ""
    try:
        ind, _ = _load_indigo(dearomatize_verification=True)
        imol, rmol = _to_indigo_mol(ind, smiles_or_mol, dearomatize=True, layout=False)
        smi = imol.canonicalSmiles()
        chk = Chem.MolFromSmiles(smi)
        if chk is None or has_lowercase_aromatic_atoms(smi):
            raise RuntimeError("Indigo dearomatize 输出未通过 RDKit Kekulé 复检")
        engine = f"indigo-{ind.version()}"
        rmol = chk
    except Exception:
        if not allow_rdkit_fallback:
            raise
        mol_copy = Chem.Mol(rmol)
        Chem.Kekulize(mol_copy, clearAromaticFlags=True)
        smi = Chem.MolToSmiles(mol_copy, kekuleSmiles=True, canonical=True)
        chk = Chem.MolFromSmiles(smi)
        if chk is None:
            raise ValueError(f"RDKit Kekulé 回退也无法解析: {smi[:80]}")
        engine = "rdkit-kekule-fallback"
        rmol = chk

    return KekuleResult(
        smiles=smi,
        formula=rdMolDescriptors.CalcMolFormula(rmol),
        mol_weight=round(float(Descriptors.MolWt(rmol)), 4),
        exact_mass=round(float(Descriptors.ExactMolWt(rmol)), 6),
        num_heavy_atoms=int(rmol.GetNumHeavyAtoms()),
        num_rings=int(rdMolDescriptors.CalcNumRings(rmol)),
        inchikey=Chem.MolToInchiKey(rmol),
        has_lowercase_aromatic=has_lowercase_aromatic_atoms(smi),
        engine=engine,
    )


def export_cdxml_text(smiles_or_mol: str | Chem.Mol) -> str:
    """导出 ChemDraw 可编辑 .cdxml 文本（纯内存生成，安全兼容中文路径）。"""
    ind, _ = _load_indigo()
    imol, _ = _to_indigo_mol(ind, smiles_or_mol, dearomatize=True, layout=True)
    return imol.cdxml()


def export_molfile_text(smiles_or_mol: str | Chem.Mol) -> str:
    """导出 Kekulé .mol (V2000/V3000) 文本。"""
    ind, _ = _load_indigo()
    imol, _ = _to_indigo_mol(ind, smiles_or_mol, dearomatize=True, layout=True)
    return imol.molfile()


def render_image_bytes(
    smiles_or_mol: str | Chem.Mol,
    fmt: str = "png",
    *,
    width: Optional[int] = None,
    height: Optional[int] = None,
) -> bytes:
    """将分子渲染为 PNG/SVG 字节流（零磁盘路径依赖，彻底规避 Windows 中文路径问题）。"""
    fmt_l = fmt.lower().strip()
    if fmt_l not in ("png", "svg"):
        raise ValueError(f"不支持的渲染格式: {fmt}（仅支持 'png' 或 'svg'）")
    ind, rnd = _load_indigo()
    imol, rmol = _to_indigo_mol(ind, smiles_or_mol, dearomatize=True, layout=True)
    aw, ah = adaptive_canvas_size(rmol.GetNumHeavyAtoms())
    ind.setOption("render-output-format", fmt_l)
    ind.setOption("render-image-width", int(width or aw))
    ind.setOption("render-image-height", int(height or ah))
    return bytes(rnd.renderToBuffer(imol))


def read_cdxml_to_kekule(path_or_text: str | Path) -> KekuleResult:
    """读取 .cdxml 文件或文本并转换为 Canonical Kekulé 结果（中文路径安全）。"""
    if isinstance(path_or_text, Path) or (
        isinstance(path_or_text, str) and "<CDXML" not in path_or_text and Path(path_or_text).exists()
    ):
        text = Path(path_or_text).read_text(encoding="utf-8", errors="replace")
    else:
        text = str(path_or_text)
    if not text.strip():
        raise ValueError("CDXML 内容为空。")
    ind, _ = _load_indigo()
    imol = ind.loadMolecule(text)
    imol.dearomatize()
    smi = imol.canonicalSmiles()
    return canonicalize_kekule(smi)


def export_bundle(
    smiles_or_mol: str | Chem.Mol,
    out_dir: str | Path,
    stem: str,
    *,
    formats: Iterable[str] = ("cdxml", "mol", "svg", "png"),
    subdir_by_format: bool = False,
) -> dict[str, Path]:
    """一键导出四件套（.cdxml / .mol / .svg / .png），全流程内存缓冲安全写入中文路径。"""
    base = Path(out_dir)
    base.mkdir(parents=True, exist_ok=True)
    safe_stem = re.sub(r'[\\/:*?"<>|\s]+', "_", stem.strip())[:80]
    if not safe_stem:
        raise ValueError("导出文件名 stem 不能为空。")

    ind, rnd = _load_indigo()
    imol, rmol = _to_indigo_mol(ind, smiles_or_mol, dearomatize=True, layout=True)
    aw, ah = adaptive_canvas_size(rmol.GetNumHeavyAtoms())

    written: dict[str, Path] = {}
    for fmt in formats:
        f = fmt.lower().strip()
        target_dir = (base / f) if subdir_by_format else base
        target_dir.mkdir(parents=True, exist_ok=True)
        out_path = target_dir / f"{safe_stem}.{f}"
        if f == "cdxml":
            out_path.write_text(imol.cdxml(), encoding="utf-8")
        elif f == "mol":
            out_path.write_text(imol.molfile(), encoding="utf-8")
        elif f in ("svg", "png"):
            ind.setOption("render-output-format", f)
            ind.setOption("render-image-width", aw)
            ind.setOption("render-image-height", ah)
            out_path.write_bytes(bytes(rnd.renderToBuffer(imol)))
        else:
            raise ValueError(f"不支持的导出格式: {f}")
        written[f] = out_path
    return written
