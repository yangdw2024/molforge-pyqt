"""
domain/mlip_optimizer.py - 统一多引擎 MLIP / 力场几何优化器（与 Rust molforge-studio 功能对齐）
============================================================================================
支持引擎：
  - 力场/半经验: mmff94s, uff (RDKit), gfnff, gfn2 (本机 xtb)
  - 机器学习势 (MLIP via ASE): aimnet2, mace_off, mace_mp, orb_v3, uma
严禁伪造数值：未安装目标引擎时诚实抛出 RuntimeError 提示。
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Optional

from rdkit import Chem
from rdkit.Chem import AllChem

_EV_PER_HARTREE = 27.211_386_245_988
_KCAL_PER_HARTREE = 627.509_474_063_1


@dataclass
class MlipOptResult:
    ok: bool
    engine: str
    energy_hartree: Optional[float]
    energy_ev: Optional[float]
    energy_kcal_mol: Optional[float]
    fmax_ev_ang: Optional[float]
    steps: Optional[int]
    converged: bool
    elapsed_ms: int
    positions: list[list[float]]

    def to_dict(self) -> dict:
        return asdict(self)


def probe_mlip_engines() -> dict:
    def _has(mod: str) -> bool:
        try:
            __import__(mod)
            return True
        except Exception:
            return False

    xtb_path = shutil.which("xtb")
    has_torch = _has("torch")
    cuda = False
    if has_torch:
        try:
            import torch
            cuda = bool(torch.cuda.is_available())
        except Exception:
            pass
    has_ase = _has("ase")
    has_rdkit = _has("rdkit")
    return {
        "ok": True,
        "runtime": {
            "torch": has_torch,
            "cuda": cuda,
            "ase": has_ase,
            "rdkit": has_rdkit,
            "xtb_path": xtb_path,
        },
        "engines": [
            {"id": "gfnff", "label": "GFN-FF (xTB)", "available": bool(xtb_path)},
            {"id": "gfn2", "label": "GFN2-xTB", "available": bool(xtb_path)},
            {"id": "mmff94s", "label": "MMFF94s (RDKit)", "available": has_rdkit},
            {"id": "uff", "label": "UFF (RDKit)", "available": has_rdkit},
            {"id": "aimnet2", "label": "AIMNet2 (ωB97M-D3)", "available": has_ase and (_has("aimnet2calc") or _has("aimnet2"))},
            {"id": "mace_off", "label": "MACE-OFF23", "available": has_ase and _has("mace")},
            {"id": "mace_mp", "label": "MACE-MP-0b", "available": has_ase and _has("mace")},
            {"id": "orb_v3", "label": "Orb-v3", "available": has_ase and _has("orb_models")},
            {"id": "uma", "label": "UMA / eSEN (OMol25)", "available": has_ase and _has("fairchem")},
        ],
    }


def optimize_smiles(
    smiles: str,
    engine: str = "mmff94s",
    *,
    fmax: float = 0.05,
    max_steps: int = 200,
    charge: int = 0,
    mult: int = 1,
) -> MlipOptResult:
    eng = engine.strip().lower()
    t0 = time.perf_counter()

    mol = Chem.MolFromSmiles(str(smiles or "").strip())
    if mol is None:
        raise ValueError(f"无法解析 SMILES: {smiles[:80]}")
    mol = Chem.AddHs(mol)
    params = AllChem.ETKDGv3()
    params.randomSeed = 42
    if AllChem.EmbedMolecule(mol, params) != 0:
        raise RuntimeError("RDKit 3D 初始构象生成失败")

    if eng in ("mmff94s", "mmff", "uff"):
        if eng == "uff":
            ff = AllChem.UFFGetMoleculeForceField(mol)
            lbl = "rdkit-uff"
        else:
            props = AllChem.MMFFGetMoleculeProperties(mol, mmffVariant="MMFF94s")
            if props is None:
                raise RuntimeError("MMFF94s 不支持当前分子元素/价态，请改用 UFF 或 GFN-FF")
            ff = AllChem.MMFFGetMoleculeForceField(mol, props)
            lbl = "rdkit-mmff94s"
        rc = ff.Minimize(maxIts=max_steps)
        e_kcal = float(ff.CalcEnergy())
        c = mol.GetConformer()
        pos = [[float(c.GetAtomPosition(i).x), float(c.GetAtomPosition(i).y), float(c.GetAtomPosition(i).z)] for i in range(mol.GetNumAtoms())]
        return MlipOptResult(
            ok=True,
            engine=lbl,
            energy_hartree=e_kcal / _KCAL_PER_HARTREE,
            energy_ev=e_kcal / 23.0605419453,
            energy_kcal_mol=e_kcal,
            fmax_ev_ang=None,
            steps=max_steps,
            converged=(rc == 0),
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
            positions=pos,
        )

    if eng in ("gfnff", "gfn-ff", "gfn2", "gfn2-xtb", "xtb"):
        xtb = shutil.which("xtb")
        if not xtb:
            raise RuntimeError("未检测到本机 xtb 可执行程序")
        method = "--gfnff" if "ff" in eng else "--gfn2"
        with tempfile.TemporaryDirectory() as td:
            xyz_p = Path(td) / "mol.xyz"
            xyz_p.write_text(Chem.MolToXYZBlock(mol), encoding="utf-8")
            cmd = [xtb, str(xyz_p), method, "--opt", "--chrg", str(charge), "--uhf", str(max(0, mult - 1))]
            proc = subprocess.run(cmd, cwd=td, capture_output=True, text=True, timeout=180)
            e_ha = None
            for line in proc.stdout.splitlines():
                if "TOTAL ENERGY" in line:
                    for tok in line.split():
                        try:
                            e_ha = float(tok)
                            break
                        except ValueError:
                            pass
            opt_xyz = Path(td) / "xtbopt.xyz"
            pos = []
            if opt_xyz.exists():
                for ln in opt_xyz.read_text(encoding="utf-8").splitlines()[2:]:
                    parts = ln.split()
                    if len(parts) >= 4:
                        pos.append([float(parts[1]), float(parts[2]), float(parts[3])])
            return MlipOptResult(
                ok=(proc.returncode == 0 and e_ha is not None),
                engine=f"xtb-{method.lstrip('-')}",
                energy_hartree=e_ha,
                energy_ev=(e_ha * _EV_PER_HARTREE if e_ha is not None else None),
                energy_kcal_mol=(e_ha * _KCAL_PER_HARTREE if e_ha is not None else None),
                fmax_ev_ang=None,
                steps=None,
                converged=(proc.returncode == 0 and opt_xyz.exists()),
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
                positions=pos,
            )

    # ASE MLIP backends
    import numpy as np
    from ase import Atoms
    from ase.optimize import BFGS

    conf = mol.GetConformer()
    at = Atoms(
        numbers=[a.GetAtomicNum() for a in mol.GetAtoms()],
        positions=[[float(conf.GetAtomPosition(i).x), float(conf.GetAtomPosition(i).y), float(conf.GetAtomPosition(i).z)] for i in range(mol.GetNumAtoms())],
    )
    at.info["charge"] = charge
    at.info["spin"] = mult

    device = "cpu"
    try:
        import torch
        if torch.cuda.is_available():
            device = "cuda"
    except Exception:
        pass

    if eng in ("mace_off", "mace-off", "mace_off23"):
        from mace.calculators import mace_off
        calc = mace_off(model="medium", device=device)
        lbl = f"mace-off23 ({device})"
    elif eng in ("mace_mp", "mace-mp"):
        from mace.calculators import mace_mp
        calc = mace_mp(model="medium", device=device)
        lbl = f"mace-mp-0b ({device})"
    elif eng == "aimnet2":
        from aimnet2calc import AIMNet2ASE
        calc = AIMNet2ASE("aimnet2")
        lbl = "aimnet2-wb97m-d3"
    elif eng in ("orb_v3", "orb"):
        from orb_models.forcefield import pretrained
        from orb_models.forcefield.calculator import ORBCalculator
        calc = ORBCalculator(pretrained.orb_v3_direct_20_omat(device=device), device=device)
        lbl = f"orb-v3 ({device})"
    elif eng in ("uma", "fairchem"):
        from fairchem.core import pretrained_mlip, FAIRChemCalculator
        calc = FAIRChemCalculator(pretrained_mlip.get_predict_unit("uma-s-1", device=device), task_name="omol")
        lbl = f"uma-omol25 ({device})"
    else:
        raise ValueError(f"未知 MLIP/力场引擎: {eng}")

    at.calc = calc
    opt = BFGS(at, logfile=None)
    conv = bool(opt.run(fmax=fmax, steps=max_steps))
    e_ev = float(at.get_potential_energy())
    forces = at.get_forces()
    cur_fmax = float(np.linalg.norm(forces, axis=1).max()) if len(forces) else 0.0
    pos = [[float(r[0]), float(r[1]), float(r[2])] for r in at.get_positions()]
    return MlipOptResult(
        ok=True,
        engine=lbl,
        energy_hartree=e_ev / _EV_PER_HARTREE,
        energy_ev=e_ev,
        energy_kcal_mol=e_ev * 23.0605419453,
        fmax_ev_ang=cur_fmax,
        steps=int(opt.nsteps),
        converged=conv,
        elapsed_ms=int((time.perf_counter() - t0) * 1000),
        positions=pos,
    )
