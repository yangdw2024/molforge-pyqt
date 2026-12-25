"""
domain/polymer_builder.py - 聚合物 n-mer 精确拼接与反向自证引擎
================================================================
严格遵循“零幻觉、不猜端位”原则：
  - 支持显式 [*] 双占位符连接；
  - 支持显式指定 (head_atom, tail_atom) 原子索引连接；
  - 仅在未取代 α-噻吩/硒吩 CH 碳恰为 2 个时允许自动识别端位，否则抛出 AmbiguousEndpointError；
  - 支持 n=3 → n=4（或任意 from_n → to_n）拆解重拼，强制校验重建 from_n 的 InChIKey 与原结构字节级一致；
  - 输出统一经 Indigo 1.49.0 Kekulé 规范化。
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Optional

from rdkit import Chem
from rdkit.Chem import Descriptors

from ..io.indigo_adapter import canonicalize_kekule, KekuleResult

_H_MASS = 1.00794


class AmbiguousEndpointError(ValueError):
    """当聚合物单体端位无法无歧义自动识别时抛出（拒绝瞎猜键位）。"""

    def __init__(self, message: str, candidates: list[int] | None = None):
        super().__init__(message)
        self.candidates = list(candidates or [])


@dataclass
class OligomerResult:
    smiles: str
    formula: str
    mol_weight: float
    exact_mass: float
    num_heavy_atoms: int
    num_rings: int
    inchikey: str
    degree_n: int
    head_atom: int
    tail_atom: int
    stoichiometry_ok: bool
    self_verified_inchikey: Optional[bool]
    engine: str

    def to_dict(self) -> dict:
        return asdict(self)


def find_alpha_thiophene_endpoints(mol: Chem.Mol) -> list[int]:
    """返回所有未取代的 α-噻吩/硒吩 CH 芳香碳原子索引。"""
    rings = mol.GetRingInfo().AtomRings()
    hits: list[int] = []
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() == 6 and atom.GetIsAromatic() and atom.GetTotalNumHs() >= 1:
            idx = atom.GetIdx()
            adj_chalcogen = any(nbr.GetAtomicNum() in (16, 34) for nbr in atom.GetNeighbors())
            in_5_chalcogen_ring = any(
                idx in r and len(r) == 5 and any(mol.GetAtomWithIdx(i).GetAtomicNum() in (16, 34) for i in r)
                for r in rings
            )
            if adj_chalcogen and in_5_chalcogen_ring:
                hits.append(idx)
    return hits


def _find_dummy_endpoints(mol: Chem.Mol) -> tuple[list[int], list[int]]:
    """返回 (dummy_indices, neighbor_real_atom_indices)。"""
    dummies = [a.GetIdx() for a in mol.GetAtoms() if a.GetAtomicNum() == 0]
    neighbors = []
    for di in dummies:
        nbrs = mol.GetAtomWithIdx(di).GetNeighbors()
        if len(nbrs) != 1:
            raise ValueError(f"占位符 [*] (原子 {di}) 必须恰好连接 1 个重原子，实际={len(nbrs)}")
        neighbors.append(nbrs[0].GetIdx())
    return dummies, neighbors


def _stitch_linear(mol: Chem.Mol, idx_a: int, idx_b: int, n: int) -> Chem.Mol:
    if n < 1 or n > 12:
        raise ValueError(f"聚合度 n={n} 超出安全范围 [1, 12]")
    if idx_a == idx_b:
        raise ValueError("head_atom 与 tail_atom 不能是同一个原子")
    if n == 1:
        out = Chem.Mol(mol)
        Chem.SanitizeMol(out)
        return out

    rw = Chem.RWMol(mol)
    d1 = rw.AddAtom(Chem.Atom(0))
    d2 = rw.AddAtom(Chem.Atom(0))
    rw.AddBond(idx_a, d1, Chem.BondType.SINGLE)
    rw.AddBond(idx_b, d2, Chem.BondType.SINGLE)
    Chem.SanitizeMol(rw)

    combo = Chem.RWMol(rw)
    n_atoms = rw.GetNumAtoms()
    for k in range(1, n):
        combo.InsertMol(rw)
        combo.AddBond((k - 1) * n_atoms + idx_b, k * n_atoms + idx_a, Chem.BondType.SINGLE)

    for di in sorted([a.GetIdx() for a in combo.GetAtoms() if a.GetAtomicNum() == 0], reverse=True):
        combo.RemoveAtom(di)

    out = combo.GetMol()
    Chem.SanitizeMol(out)
    return out


def build_oligomer(
    monomer_smiles: str,
    n: int = 4,
    *,
    head_atom: Optional[int] = None,
    tail_atom: Optional[int] = None,
) -> OligomerResult:
    """将单体 SMILES 精确拼接为 n-mer 低聚体并输出 Indigo Kekulé 结果。"""
    if n < 1 or n > 12:
        raise ValueError(f"聚合度 n={n} 超出安全范围 [1, 12]")

    raw = str(monomer_smiles or "").strip()
    mol = Chem.MolFromSmiles(raw)
    if mol is None:
        raise ValueError(f"RDKit 无法解析单体 SMILES: {raw[:80]}")

    dummies, d_nbrs = _find_dummy_endpoints(mol)
    if head_atom is not None and tail_atom is not None:
        if dummies:
            raise ValueError("已存在 [*] 占位符时请勿同时传 head_atom/tail_atom")
        ia, ib = int(head_atom), int(tail_atom)
        n_heavy = mol.GetNumAtoms()
        if not (0 <= ia < n_heavy and 0 <= ib < n_heavy):
            raise ValueError(f"原子索引越界: head={ia}, tail={ib}, num_atoms={n_heavy}")
        clean_mono = mol
    elif len(dummies) == 2:
        # Remove dummies cleanly and remap neighbor indices
        d_sorted = sorted(dummies, reverse=True)
        remap = lambda idx: idx - sum(1 for di in d_sorted if di < idx)
        ia, ib = remap(d_nbrs[0]), remap(d_nbrs[1])
        rw = Chem.RWMol(mol)
        for di in d_sorted:
            rw.RemoveAtom(di)
        clean_mono = rw.GetMol()
        Chem.SanitizeMol(clean_mono)
    elif len(dummies) != 0:
        raise AmbiguousEndpointError(f"占位符 [*] 数量为 {len(dummies)}（必须为 0 或 2）", dummies)
    else:
        cands = find_alpha_thiophene_endpoints(mol)
        if len(cands) != 2:
            raise AmbiguousEndpointError(
                f"未取代 α-噻吩/硒吩 CH 数量为 {len(cands)}（仅在恰为 2 时允许自动拼接，请显式指定 head_atom 与 tail_atom）",
                candidates=cands,
            )
        ia, ib = cands[0], cands[1]
        clean_mono = mol

    mw1 = float(Descriptors.MolWt(clean_mono))
    oligo = _stitch_linear(clean_mono, ia, ib, n)
    kek: KekuleResult = canonicalize_kekule(oligo)
    expected_mw = n * mw1 - 2 * (n - 1) * _H_MASS
    stoich_ok = abs(kek.mol_weight - expected_mw) < 0.15
    if not stoich_ok:
        raise AssertionError(
            f"n={n} 化学计量比校验失败: 实际 MW={kek.mol_weight:.2f} vs 预期 {expected_mw:.2f}"
        )

    return OligomerResult(
        smiles=kek.smiles,
        formula=kek.formula,
        mol_weight=kek.mol_weight,
        exact_mass=kek.exact_mass,
        num_heavy_atoms=kek.num_heavy_atoms,
        num_rings=kek.num_rings,
        inchikey=kek.inchikey,
        degree_n=n,
        head_atom=ia,
        tail_atom=ib,
        stoichiometry_ok=stoich_ok,
        self_verified_inchikey=None,
        engine=kek.engine,
    )


def upgrade_oligomer_n(
    oligomer_smiles: str,
    from_n: int,
    to_n: int,
) -> OligomerResult:
    """从已知 n=from_n 的均聚/交替低聚体中精确拆出中间单元，
    反向重建 from_n 并断言 InChIKey 字节级一致后，再拼接为 to_n。
    """
    if from_n < 3:
        raise ValueError("拆解中间重复单元至少需要 from_n >= 3")
    if to_n < 1 or to_n > 12:
        raise ValueError(f"目标聚合度 to_n={to_n} 超出安全范围 [1, 12]")

    mol = Chem.MolFromSmiles(str(oligomer_smiles or "").strip())
    if mol is None:
        raise ValueError("无法解析源低聚体 SMILES")

    n_heavy = mol.GetNumAtoms()
    if n_heavy % from_n != 0:
        raise ValueError(f"重原子数 {n_heavy} 不能被 from_n={from_n} 整除，疑似非均一重复单元")
    unit_sz = n_heavy // from_n
    orig_ik = Chem.MolToInchiKey(mol)

    # 查找所有可将分子恰好切分成 (k*unit_sz, (from_n-k)*unit_sz) 的非环芳香-芳香单键
    bridge_bonds = []
    for bond in mol.GetBonds():
        if bond.IsInRing() or bond.GetBondType() != Chem.BondType.SINGLE:
            continue
        if bond.GetBeginAtom().GetIsAromatic() and bond.GetEndAtom().GetIsAromatic():
            fm = Chem.FragmentOnBonds(mol, [bond.GetIdx()], addDummies=False)
            sizes = sorted(len(f) for f in Chem.GetMolFrags(fm))
            if all(s % unit_sz == 0 for s in sizes) and len(sizes) == 2:
                bridge_bonds.append(bond.GetIdx())

    if len(bridge_bonds) != from_n - 1:
        raise AmbiguousEndpointError(
            f"期望找到 {from_n - 1} 条单元间连接键，实际找到 {len(bridge_bonds)} 条",
            candidates=bridge_bonds,
        )

    fm = Chem.FragmentOnBonds(mol, bridge_bonds, addDummies=True)
    frags = Chem.GetMolFrags(fm, asMols=True, sanitizeFrags=True)
    mid_mol = None
    mid_nbrs = []
    for fmol in frags:
        dummies = [a for a in fmol.GetAtoms() if a.GetAtomicNum() == 0]
        if len(dummies) == 2:
            mid_mol = fmol
            mid_nbrs = [d.GetNeighbors()[0].GetIdx() for d in dummies]
            break

    if mid_mol is None or len(mid_nbrs) != 2:
        raise ValueError("未能从断裂片段中提取含 2 个 [*] 端位的中间重复单元")

    d_sorted = sorted([a.GetIdx() for a in mid_mol.GetAtoms() if a.GetAtomicNum() == 0], reverse=True)
    remap = lambda idx: idx - sum(1 for di in d_sorted if di < idx)
    ia, ib = remap(mid_nbrs[0]), remap(mid_nbrs[1])
    rw = Chem.RWMol(mid_mol)
    for di in d_sorted:
        rw.RemoveAtom(di)
    mono = rw.GetMol()
    Chem.SanitizeMol(mono)

    # Mandatory byte-for-byte identity self-verification
    rebuilt_src = _stitch_linear(mono, ia, ib, from_n)
    rebuilt_ik = Chem.MolToInchiKey(rebuilt_src)
    if rebuilt_ik != orig_ik:
        raise AssertionError(
            f"反向自证失败：重建 from_n={from_n} 的 InChIKey 与源结构不一致！\n"
            f"  orig:    {orig_ik}\n  rebuilt: {rebuilt_ik}"
        )

    target_mol = _stitch_linear(mono, ia, ib, to_n)
    kek = canonicalize_kekule(target_mol)
    mw1 = float(Descriptors.MolWt(mono))
    expected_mw = to_n * mw1 - 2 * (to_n - 1) * _H_MASS
    stoich_ok = abs(kek.mol_weight - expected_mw) < 0.15
    if not stoich_ok:
        raise AssertionError(
            f"to_n={to_n} 化学计量比校验失败: 实际 MW={kek.mol_weight:.2f} vs 预期 {expected_mw:.2f}"
        )

    return OligomerResult(
        smiles=kek.smiles,
        formula=kek.formula,
        mol_weight=kek.mol_weight,
        exact_mass=kek.exact_mass,
        num_heavy_atoms=kek.num_heavy_atoms,
        num_rings=kek.num_rings,
        inchikey=kek.inchikey,
        degree_n=to_n,
        head_atom=ia,
        tail_atom=ib,
        stoichiometry_ok=stoich_ok,
        self_verified_inchikey=True,
        engine=kek.engine,
    )
