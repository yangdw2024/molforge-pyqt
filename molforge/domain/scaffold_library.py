"""
domain/scaffold_library.py - 内置已核验 OPV 核心母核库与声明式突变引擎
========================================================================
零本地路径硬编码：母核数据打包于同目录 opv_scaffolds.json（来源：已双向核验的 Indigo Kekulé 终版库）。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from rdkit import Chem

from ..io.indigo_adapter import canonicalize_kekule, KekuleResult
from .validator import validate_smiles, ValidationReport

_DATA_FILE = Path(__file__).with_name("opv_scaffolds.json")


@dataclass(frozen=True)
class ScaffoldEntry:
    name: str
    role: str
    family: str
    smiles: str
    formula: str
    mol_weight: float
    num_rings: int
    inchikey: str
    model_type: str
    source: str


_CACHE: dict[str, ScaffoldEntry] | None = None


def _load_cache() -> dict[str, ScaffoldEntry]:
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    if not _DATA_FILE.exists():
        _CACHE = {}
        return _CACHE
    raw = json.loads(_DATA_FILE.read_text(encoding="utf-8"))
    cache: dict[str, ScaffoldEntry] = {}
    for item in raw.get("scaffolds", []):
        entry = ScaffoldEntry(
            name=item["name"],
            role=item["role"],
            family=item.get("family", ""),
            smiles=item["smiles"],
            formula=item["formula"],
            mol_weight=float(item["mol_weight"]),
            num_rings=int(item["num_rings"]),
            inchikey=item["inchikey"],
            model_type=item.get("model_type", ""),
            source=item.get("source", ""),
        )
        cache[entry.name.lower()] = entry
    _CACHE = cache
    return _CACHE


def list_scaffolds(role: Optional[str] = None, family: Optional[str] = None) -> list[ScaffoldEntry]:
    """列出内置母核库（可按角色 donor/acceptor 或家族过滤）。"""
    items = list(_load_cache().values())
    if role:
        rk = role.lower().strip()
        items = [x for x in items if x.role.lower() == rk]
    if family:
        fk = family.lower().strip()
        items = [x for x in items if fk in x.family.lower()]
    return sorted(items, key=lambda x: (x.role, x.name))


def get_scaffold(name: str) -> ScaffoldEntry:
    """按名称（大小写不敏感）获取内置母核；不存在时抛出 KeyError。"""
    key = str(name or "").strip().lower()
    cache = _load_cache()
    if key not in cache:
        raise KeyError(f"内置母核库中未找到 '{name}'。可用母核数量: {len(cache)}")
    return cache[key]


def mutate_scaffold(
    name: str,
    *,
    atom_swaps: Optional[dict[str, str]] = None,
    validate: bool = True,
) -> tuple[KekuleResult, Optional[ValidationReport]]:
    """对内置母核执行确定性原子替换突变（例如 {'F': 'Cl'} 实现 Y6→Y7），
    并经 Indigo Kekulé 规范化与可选的 5 道科学门禁校验。
    """
    entry = get_scaffold(name)
    mol = Chem.MolFromSmiles(entry.smiles)
    if mol is None:
        raise ValueError(f"母核 '{entry.name}' SMILES 无法解析")

    rw = Chem.RWMol(mol)
    if atom_swaps:
        pt = Chem.GetPeriodicTable()
        for src_sym, dst_sym in atom_swaps.items():
            dst_sym_clean = str(dst_sym).strip()
            try:
                dst_z = pt.GetAtomicNumber(dst_sym_clean)
            except RuntimeError as exc:
                raise ValueError(f"无效的目标元素符号: {dst_sym_clean}") from exc
            if dst_z <= 0:
                raise ValueError(f"无效的目标元素符号: {dst_sym_clean}")
            for atom in rw.GetAtoms():
                if atom.GetSymbol() == str(src_sym).strip():
                    atom.SetAtomicNum(dst_z)

    out_mol = rw.GetMol()
    Chem.SanitizeMol(out_mol)
    kek = canonicalize_kekule(out_mol)
    report = None
    if validate:
        report = validate_smiles(
            kek.smiles,
            label=f"{entry.name}_mutated",
            role=entry.role,
            require_kekule=True,
        )
    return kek, report
