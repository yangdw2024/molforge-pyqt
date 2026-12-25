"""
molforge/ai/mcp/mcp_server.py - 工业标准 Model Context Protocol (MCP) 服务端
========================================================================
遵循 Anthropic / Open Protocol 标准 (JSON-RPC 2.0 stdio):
  - 允许外部 AI Agent (Claude 3.7/3.5, Gemini 2.0, DeepSeek R1, GPT-4o, Cursor, Antigravity)
    作为智能大脑直接通过 MCP 协议感知并控制 MolForge！
  - 导出四大核心能力：
    1. Tools: 分子几何感知、原子编辑(加/删/连键)、精确内坐标微调、CalChem 原生量化计算、Linux Slurm HPC 任务打包
    2. Resources: 当前活动分子结构 (molecule://active/json, molecule://active/xyz)
    3. Prompts: 预置化学家专家提示词 (DFT计算向导、构象搜索、机理推导)
"""

from __future__ import annotations

import json
import sys
from typing import Any, Callable, Dict, List, Optional
import numpy as np

# 强制 UTF-8 标准输入输出 (MCP 工业协议规范强制要求)
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
        sys.stdin.reconfigure(encoding="utf-8")
    except Exception:
        pass

from ... import __version__
MCP_PROTOCOL_VERSION = "2024-11-05"


class MolForgeMCPServer:
    """基于标准 JSON-RPC 2.0 的 MolForge MCP 服务端。"""

    def __init__(self, document=None, command_bus=None, viewport_capture_cb=None):
        self.document = document
        self.command_bus = command_bus
        self._viewport_capture_cb = viewport_capture_cb
        self._tools: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {}
        self._register_default_tools()

    def set_context(self, document, command_bus=None):
        self.document = document
        self.command_bus = command_bus

    def _aid_at_1based(self, idx: int):
        if not self.document:
            return None
        atoms = list(self.document.topology.atom_ids)
        return next((aid for aid in atoms if aid.value + 1 == idx), None)

    def _register_default_tools(self) -> None:
        self._tools["get_molecule_info"] = self._tool_get_molecule_info
        self._tools["add_atom"] = self._tool_add_atom
        self._tools["delete_atom"] = self._tool_delete_atom
        self._tools["add_bond"] = self._tool_add_bond
        self._tools["modify_internal_coordinate"] = self._tool_modify_internal_coordinate
        self._tools["run_calchem_scf"] = self._tool_run_calchem_scf
        self._tools["run_calchem_opt"] = self._tool_run_calchem_opt
        self._tools["generate_hpc_slurm_script"] = self._tool_generate_hpc_slurm_script
        self._tools["run_planarity"] = self._tool_run_planarity
        self._tools["run_rest_scf"] = self._tool_run_rest_scf
        self._tools["build_from_smiles"] = self._tool_build_from_smiles
        self._tools["add_ring"] = self._tool_add_ring
        self._tools["change_element"] = self._tool_change_element
        self._tools["change_bond_order"] = self._tool_change_bond_order
        self._tools["clean_geometry_3d"] = self._tool_clean_geometry_3d
        self._tools["set_atom_charge"] = self._tool_set_atom_charge
        self._tools["undo_last"] = self._tool_undo_last
        self._tools["redo_last"] = self._tool_redo_last
        self._tools["open_file"] = self._tool_open_file
        self._tools["save_file"] = self._tool_save_file
        self._tools["capture_viewport_png"] = self._tool_capture_viewport_png
        self._tools["canonicalize_indigo_kekule"] = self._tool_canonicalize_indigo_kekule
        self._tools["validate_chemical_guardrails"] = self._tool_validate_chemical_guardrails
        self._tools["mutate_from_scaffold"] = self._tool_mutate_from_scaffold
        self._tools["build_polymer_oligomer"] = self._tool_build_polymer_oligomer
        self._tools["enumerate_r_groups"] = self._tool_enumerate_r_groups
        self._tools["run_mlip_optimize"] = self._tool_run_mlip_optimize
        self._tools["probe_mlip_engines"] = self._tool_probe_mlip_engines

    def get_tool_definitions(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": "get_molecule_info",
                "description": "获取 MolForge 当前活动分子的完整化学信息（化学式、原子序数、3D 坐标、点群、电荷与自旋）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                },
            },
            {
                "name": "add_atom",
                "description": "在指定已有原子附近添加一个新原子，或在指定 3D 坐标处添加原子（通过命令总线执行，支持可撤销）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "near_atom": {"type": "integer", "description": "参考原子的 1-based 序号", "minimum": 1},
                        "atomic_num": {"type": "integer", "description": "新原子的原子序数 (1~118)", "minimum": 1, "maximum": 118},
                        "x": {"type": "number", "description": "可选绝对 X 坐标 (Å)"},
                        "y": {"type": "number", "description": "可选绝对 Y 坐标 (Å)"},
                        "z": {"type": "number", "description": "可选绝对 Z 坐标 (Å)"},
                    },
                    "required": ["atomic_num"],
                },
            },
            {
                "name": "delete_atom",
                "description": "删除指定 1-based 序号的原子及其相关化学键（通过命令总线执行，支持可撤销）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "atom_index": {"type": "integer", "description": "要删除原子的 1-based 序号", "minimum": 1},
                    },
                    "required": ["atom_index"],
                },
            },
            {
                "name": "add_bond",
                "description": "在两个已有原子之间添加化学键（通过命令总线执行，支持可撤销）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "atom_a": {"type": "integer", "description": "第一个原子 1-based 序号", "minimum": 1},
                        "atom_b": {"type": "integer", "description": "第二个原子 1-based 序号", "minimum": 1},
                    },
                    "required": ["atom_a", "atom_b"],
                },
            },
            {
                "name": "modify_internal_coordinate",
                "description": "严格保序精确修改分子的内坐标（键长/键角/二面角），自动联动旋转连通子图刚体几何，保持其他键长不变（可撤销）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "coord_type": {
                            "type": "string",
                            "enum": ["bond_length", "bond_angle", "dihedral"],
                            "description": "内坐标类型",
                        },
                        "atoms": {
                            "type": "array",
                            "items": {"type": "integer"},
                            "description": "原子编号列表 (1-based序号)。键长需2个，键角需3个(中间为顶点)，二面角需4个。",
                        },
                        "target_value": {
                            "type": "number",
                            "description": "目标数值（键长单位为 Å，键角/二面角单位为度 °）",
                        },
                    },
                    "required": ["coord_type", "atoms", "target_value"],
                },
            },
            {
                "name": "run_calchem_scf",
                "description": "调用 CalChem 纯 Rust 内核秒级执行从头算 RHF 自洽场计算，获取精确总能量、HOMO/LUMO 能级、能隙与偶极矩。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "basis": {
                            "type": "string",
                            "enum": ["sto-3g", "6-31g", "6-31g(d)", "6-31g(d,p)", "lanl2dz"],
                            "default": "sto-3g",
                            "description": "量化计算基组",
                        },
                    },
                },
            },
            {
                "name": "run_calchem_opt",
                "description": "调用 CalChem 纯 Rust BFGS 算法执行高精度 3D 几何构象优化，并自动通过命令总线回填更新视口（支持可撤销）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "basis": {"type": "string", "default": "sto-3g"},
                        "max_steps": {"type": "integer", "default": 50},
                    },
                },
            },
            {
                "name": "generate_hpc_slurm_script",
                "description": "为当前分子生成可直接提交至远程 Linux 超算集群运行的 Slurm 批处理计算脚本 (Gaussian/ORCA/GROMACS/CalChem)。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "engine": {"type": "string", "enum": ["g16", "orca", "gromacs", "xtb", "calchem"]},
                        "job_name": {"type": "string", "default": "chem_calc"},
                        "n_cores": {"type": "integer", "default": 16},
                        "memory_mb": {"type": "integer", "default": 32000},
                        "walltime": {"type": "string", "default": "24:00:00"},
                    },
                    "required": ["engine"],
                },
            },
            {
                "name": "run_planarity",
                "description": "对当前分子计算重原子最佳拟合平面的平面度 RMSD（MPP）与最大离面距离。",
                "inputSchema": {
                    "type": "object",
                    "properties": {},
                },
            },
            {
                "name": "run_rest_scf",
                "description": "在 WSL2 环境中调用复旦大学 REST (Rust-based Electronic Structure Toolkit) 原生执行真实 DFT/双杂化 SCF 计算，获取总能量、Mulliken 电荷与轨道能隙。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "xc": {
                            "type": "string",
                            "enum": ["b3lyp", "hf", "pbe0", "wb97xd", "cam-b3lyp", "xyg3", "xygjos", "r-xdh7"],
                            "default": "b3lyp",
                            "description": "交换相关泛函或双杂化方法",
                        },
                        "basis": {
                            "type": "string",
                            "enum": ["STO-3G", "def2-SVP", "def2-TZVP", "6-31G*", "cc-pVDZ"],
                            "default": "def2-SVP",
                            "description": "基组名称",
                        },
                    },
                },
            },
            {
                "name": "build_from_smiles",
                "description": "根据 SMILES 字符串一键生成带 3D 构象的分子或片段，追加到当前画布（通过命令总线执行，支持可撤销）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "smiles": {"type": "string", "description": "有效 SMILES，如 c1ccccc1、CC(=O)O、O"},
                        "name": {"type": "string", "description": "可选分子名称"},
                    },
                    "required": ["smiles"],
                },
            },
            {
                "name": "add_ring",
                "description": "在画布中添加环系（苯环、噻吩、吡啶、环己烷等），可选接枝到已有原子上（可撤销）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "size": {"type": "integer", "default": 6, "minimum": 3, "maximum": 12},
                        "aromatic": {"type": "boolean", "default": True},
                        "attach_to": {"type": "integer", "description": "可选接枝锚点原子的 1-based 序号", "minimum": 1},
                    },
                },
            },
            {
                "name": "change_element",
                "description": "将指定原子替换为新元素（如将 C 替换为 N/O/S/F 等，可撤销）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "atom_index": {"type": "integer", "description": "原子 1-based 序号", "minimum": 1},
                        "new_atomic_num": {"type": "integer", "description": "新原子序数 (1~118)", "minimum": 1, "maximum": 118},
                    },
                    "required": ["atom_index", "new_atomic_num"],
                },
            },
            {
                "name": "change_bond_order",
                "description": "修改两个原子之间的键级（1=单键, 2=双键, 3=三键, 4=芳香键），若尚未成键则自动新建（可撤销）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "atom_a": {"type": "integer", "minimum": 1},
                        "atom_b": {"type": "integer", "minimum": 1},
                        "order": {"type": "integer", "enum": [1, 2, 3, 4], "default": 2},
                    },
                    "required": ["atom_a", "atom_b", "order"],
                },
            },
            {
                "name": "clean_geometry_3d",
                "description": "执行 3D 分子力场几何弛豫优化 (MMFF94/UFF)；对 OPV 大共轭体系可开启 freeze_conjugated=true 冻结共轭骨架仅松弛烷基侧链（可撤销）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "freeze_conjugated": {"type": "boolean", "default": False, "description": "是否冻结环系/共轭骨架重原子仅松弛柔性侧链"},
                        "max_iters": {"type": "integer", "default": 120, "minimum": 10, "maximum": 2000},
                    },
                },
            },
            {
                "name": "set_atom_charge",
                "description": "设置指定原子的形式电荷（可撤销）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "atom_index": {"type": "integer", "minimum": 1},
                        "formal_charge": {"type": "integer", "minimum": -4, "maximum": 4},
                    },
                    "required": ["atom_index", "formal_charge"],
                },
            },
            {
                "name": "undo_last",
                "description": "撤销上一步分子编辑操作。",
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "redo_last",
                "description": "重做上一步被撤销的分子编辑操作。",
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "open_file",
                "description": "从磁盘加载分子结构文件（支持 .gjf/.com/.xyz/.mol/.sdf/.pdb/.mol2 等）为当前活动分子文档。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "分子文件绝对路径"},
                    },
                    "required": ["path"],
                },
            },
            {
                "name": "save_file",
                "description": "将当前活动分子导出保存到磁盘文件（支持 .gjf/.xyz/.mol/.sdf/.pdb 等）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "输出文件绝对路径"},
                    },
                    "required": ["path"],
                },
            },
            {
                "name": "capture_viewport_png",
                "description": "抓取当前 3D 分子视口截图为 PNG（无 GUI 时自动使用离线正交 3D 球棍渲染兜底）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "输出 PNG 绝对路径（留空则写入临时目录）"},
                        "width": {"type": "integer", "default": 1280, "minimum": 320, "maximum": 3840},
                        "height": {"type": "integer", "default": 800, "minimum": 240, "maximum": 2160},
                    },
                },
            },
            {
                "name": "canonicalize_indigo_kekule",
                "description": "使用 Indigo 1.49.0 执行严格 Kekulé 去芳构化规范化（零小写芳香原子），可选一键安全导出 .cdxml/.mol/.svg/.png 四件套（兼容 Windows 中文路径）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "smiles": {"type": "string", "description": "输入 SMILES 字符串"},
                        "export_dir": {"type": "string", "description": "可选：导出目录绝对路径"},
                        "stem": {"type": "string", "description": "可选：导出文件名前缀"},
                        "formats": {
                            "type": "array",
                            "items": {"type": "string", "enum": ["cdxml", "mol", "svg", "png"]},
                            "default": ["cdxml", "mol", "svg", "png"],
                        },
                        "subdir_by_format": {"type": "boolean", "default": False},
                    },
                    "required": ["smiles"],
                },
            },
            {
                "name": "validate_chemical_guardrails",
                "description": "执行 5 道零幻觉科学门禁校验（元素白名单拦截 Fl/Mc、片段/盐过滤、纯数字标签防误配、零小写芳香/分子式/环数核验、溯源校验）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "smiles": {"type": "string", "description": "待校验 SMILES"},
                        "label": {"type": "string", "default": "", "description": "材料名称/标签"},
                        "role": {
                            "type": "string",
                            "enum": ["any", "nfa", "acceptor", "donor", "polymer", "small_molecule", "additive"],
                            "default": "any",
                        },
                        "allow_metals": {"type": "boolean", "default": False},
                        "require_kekule": {"type": "boolean", "default": True},
                        "reject_disconnected": {"type": "boolean", "default": True},
                        "expected_formula": {"type": "string"},
                        "expected_rings": {"type": "integer"},
                        "expected_mw": {"type": "number"},
                        "mw_tol": {"type": "number", "default": 0.25},
                    },
                    "required": ["smiles"],
                },
            },
            {
                "name": "mutate_from_scaffold",
                "description": "基于内置 50 个已核验 OPV 核心母核（如 Y6/Y7/L8-BO/ITIC/PM6/D18）执行声明式原子替换突变（如 {'F':'Cl'} 实现 Y6→Y7），自动过 Indigo Kekulé 与 5 道门禁。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "scaffold_id": {"type": "string", "description": "内置母核名称（大小写不敏感），如 Y6、ITIC、PM6"},
                        "atom_swaps": {
                            "type": "object",
                            "description": "原子替换映射，如 {\"F\": \"Cl\"}",
                        },
                        "validate": {"type": "boolean", "default": True},
                        "load_into_canvas": {"type": "boolean", "default": False},
                    },
                    "required": ["scaffold_id"],
                },
            },
            {
                "name": "build_polymer_oligomer",
                "description": "精确拼接聚合物 n-mer 低聚体（支持 [*] 双占位符、显式 head_atom/tail_atom、或恰好 2 个 α-噻吩 CH 端位自动拼接），或使用 upgrade_from_n 对现有 n=3 等低聚体拆解升级并执行 InChIKey 反向自证。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "smiles": {"type": "string", "description": "单体或源低聚体 SMILES"},
                        "n": {"type": "integer", "default": 4, "minimum": 1, "maximum": 12},
                        "head_atom": {"type": "integer", "description": "可选：显式头端原子 0-based 索引"},
                        "tail_atom": {"type": "integer", "description": "可选：显式尾端原子 0-based 索引"},
                        "upgrade_from_n": {"type": "integer", "description": "可选：从已知 n>=3 的低聚体拆解重拼至目标 n（带 InChIKey 反向自证）"},
                        "load_into_canvas": {"type": "boolean", "default": False},
                    },
                    "required": ["smiles"],
                },
            },
            {
                "name": "enumerate_r_groups",
                "description": "围绕含 [*] 占位符的骨架 SMILES 执行安全有界 R-group 枚举（上限 64 个产物），自动执行 Indigo Kekulé 规范化与 5 道门禁校验。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "core_smiles": {"type": "string", "description": "含 [*] 连接位点的核心骨架 SMILES"},
                        "substituents": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "取代基 SMILES 列表（可带或不带 [*]；如 ['F', 'Cl', 'C', 'OC']）",
                        },
                        "role": {"type": "string", "default": "small_molecule"},
                        "max_products": {"type": "integer", "default": 32, "minimum": 1, "maximum": 64},
                    },
                    "required": ["core_smiles", "substituents"],
                },
            },
            {
                "name": "probe_mlip_engines",
                "description": "探测本机可用的 MLIP 机器学习势函数与力场引擎（GFN-FF / GFN2-xTB / MMFF94s / UFF / AIMNet2 / MACE-OFF23 / MACE-MP-0b / Orb-v3 / UMA）。",
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "run_mlip_optimize",
                "description": "使用 MLIP 机器学习势函数或经典力场对 SMILES 执行 3D 几何优化（支持 mmff94s/uff/gfnff/gfn2/aimnet2/mace_off/mace_mp/orb_v3/uma，未安装时诚实报错）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "smiles": {"type": "string"},
                        "engine": {"type": "string", "default": "mmff94s"},
                        "fmax": {"type": "number", "default": 0.05},
                        "max_steps": {"type": "integer", "default": 200},
                        "charge": {"type": "integer", "default": 0},
                        "mult": {"type": "integer", "default": 1},
                    },
                    "required": ["smiles"],
                },
            },
        ]

    # ---------- 具体工具逻辑实现 ----------
    def _tool_get_molecule_info(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.document:
            return {"error": "当前未加载分子文档"}
        doc = self.document
        atom_ids = list(doc.topology.atom_ids)
        atoms = []
        for aid in atom_ids:
            a = doc.topology.get_atom(aid)
            pos = doc.get_atom_3d_pos(aid) if doc.has_3d else None
            atoms.append({
                "index": aid.value + 1,
                "atomic_num": a.atomic_num,
                "symbol": getattr(a, "symbol", "X"),
                "xyz": pos.tolist() if pos is not None else None,
            })
        return {
            "name": doc.name,
            "num_atoms": doc.num_atoms,
            "num_bonds": doc.topology.num_bonds,
            "has_3d": doc.has_3d,
            "formula": doc.formula if hasattr(doc, "formula") else "",
            "atoms": atoms,
        }

    def _tool_add_atom(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.document:
            return {"error": "未找到当前分子"}
        from ...application.builtin_commands import AddAtomCommand
        near_atom = args.get("near_atom")
        aid = self._aid_at_1based(near_atom) if near_atom is not None else None
        if near_atom is not None and aid is None:
            return {"error": f"参考原子 #{near_atom} 越界", "success": False}
        x = args.get("x")
        y = args.get("y")
        z = args.get("z")
        bus = self.command_bus
        if not bus:
            from ...application.command_bus import CommandBus
            bus = CommandBus(self.document)
        res = bus.execute(AddAtomCommand(
            atomic_num=args.get("atomic_num", 6),
            x=x, y=y, z=z,
            bond_to=aid,
        ))
        if not getattr(res, "success", True):
            return {"error": getattr(res, "message", "添加原子失败"), "success": False}
        return {
            "success": True,
            "message": getattr(res, "message", ""),
            "num_atoms": self.document.num_atoms,
        }

    def _tool_delete_atom(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.document:
            return {"error": "未找到当前分子"}
        from ...application.builtin_commands import DeleteAtomCommand
        aid = self._aid_at_1based(args["atom_index"])
        if aid is None:
            return {"error": f"原子 #{args['atom_index']} 越界"}
        bus = self.command_bus
        if not bus:
            from ...application.command_bus import CommandBus
            bus = CommandBus(self.document)
        res = bus.execute(DeleteAtomCommand(aid))
        return {
            "success": getattr(res, "success", True),
            "message": getattr(res, "message", ""),
            "num_atoms": self.document.num_atoms,
        }

    def _tool_add_bond(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.document:
            return {"error": "未找到当前分子"}
        from ...application.builtin_commands import AddBondCommand
        a = self._aid_at_1based(args["atom_a"])
        b = self._aid_at_1based(args["atom_b"])
        if a is None or b is None:
            return {"error": "成键原子编号越界"}
        bus = self.command_bus
        if not bus:
            from ...application.command_bus import CommandBus
            bus = CommandBus(self.document)
        res = bus.execute(AddBondCommand(a, b, order=1))
        return {
            "success": getattr(res, "success", True),
            "message": getattr(res, "message", ""),
            "num_bonds": self.document.topology.num_bonds,
        }

    def _ensure_bus(self):
        if self.command_bus is not None:
            return self.command_bus
        from ...application.command_bus import CommandBus
        return CommandBus(self.document)

    def _tool_build_from_smiles(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.document:
            return {"error": "未找到当前分子"}
        smiles = str(args.get("smiles", "")).strip()
        if not smiles:
            return {"error": "SMILES 不能为空"}
        from ...io.rdkit_adapter import create_molecule_from_smiles
        from ...application.builtin_commands import AppendMoleculeCommand
        sub_doc = create_molecule_from_smiles(smiles, name=str(args.get("name") or smiles))
        res = self._ensure_bus().execute(AppendMoleculeCommand(sub_doc))
        return {"success": getattr(res, "success", True), "message": getattr(res, "message", ""), "num_atoms": self.document.num_atoms, "num_bonds": self.document.topology.num_bonds}

    def _tool_add_ring(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.document:
            return {"error": "未找到当前分子"}
        from ...application.builtin_commands import AddRingCommand
        attach_idx = args.get("attach_to")
        attach_aid = self._aid_at_1based(int(attach_idx)) if attach_idx else None
        if attach_idx and attach_aid is None:
            return {"error": f"接枝原子 #{attach_idx} 越界"}
        res = self._ensure_bus().execute(AddRingCommand(
            size=int(args.get("size", 6)),
            aromatic=bool(args.get("aromatic", True)),
            attach_to=attach_aid,
        ))
        return {"success": getattr(res, "success", True), "message": getattr(res, "message", ""), "num_atoms": self.document.num_atoms}

    def _tool_change_element(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.document:
            return {"error": "未找到当前分子"}
        from ...application.builtin_commands import ChangeElementCommand
        aid = self._aid_at_1based(int(args["atom_index"]))
        if aid is None:
            return {"error": f"原子 #{args['atom_index']} 越界"}
        res = self._ensure_bus().execute(ChangeElementCommand(aid, int(args["new_atomic_num"])))
        return {"success": getattr(res, "success", True), "message": getattr(res, "message", "")}

    def _tool_change_bond_order(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.document:
            return {"error": "未找到当前分子"}
        from ...application.builtin_commands import ChangeBondOrderCommand, AddBondCommand
        a = self._aid_at_1based(int(args["atom_a"]))
        b = self._aid_at_1based(int(args["atom_b"]))
        if a is None or b is None:
            return {"error": "原子编号越界"}
        order = int(args.get("order", 2))
        bid = self.document.topology.bond_between(a, b)
        cmd = ChangeBondOrderCommand(bid, order) if bid is not None else AddBondCommand(a, b, order=order)
        res = self._ensure_bus().execute(cmd)
        return {"success": getattr(res, "success", True), "message": getattr(res, "message", "")}

    def _tool_clean_geometry_3d(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.document:
            return {"error": "未找到当前分子"}
        from ...application.builtin_commands import CleanGeometry3DCommand
        freeze_conj = bool(args.get("freeze_conjugated", False))
        max_iters = int(args.get("max_iters", 120))
        res = self._ensure_bus().execute(
            CleanGeometry3DCommand(max_iters=max_iters, freeze_conjugated=freeze_conj)
        )
        return {"success": getattr(res, "success", True), "message": getattr(res, "message", "")}

    def _tool_open_file(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from pathlib import Path
        from ...io import rdkit_adapter as ra
        from ...io.registry import read_file
        from ...application.command_bus import CommandBus

        p = Path(args["path"])
        if not p.exists():
            return {"error": f"文件不存在: {p}"}
        ext = p.suffix.lower()
        if ext in (".gjf", ".com"):
            doc = ra.parse_gjf_to_document(p)
        elif ext == ".xyz":
            doc = ra.parse_xyz_to_document(p)
        elif ext == ".mol2":
            doc = ra.parse_mol2_to_document(p)
        elif ext in (".mol", ".sdf"):
            doc = ra.parse_mol_or_sdf_to_document(p)
        elif ext in (".pdb", ".ent"):
            doc = ra.parse_pdb_to_document(p)
        elif ext == ".cif":
            doc = ra.parse_cif_to_document(p)
        else:
            legacy_mol = read_file(p)
            doc = ra.mol_from_rdkit(legacy_mol.rdkit_mol, name=legacy_mol.name or p.stem)
            doc.properties.update(getattr(legacy_mol, "properties", {}) or {})
        self.document = doc
        self.command_bus = CommandBus(doc)
        return {
            "success": True,
            "path": str(p),
            "name": doc.name,
            "num_atoms": doc.num_atoms,
            "num_bonds": doc.topology.num_bonds,
            "has_3d": bool(doc.has_3d),
        }

    def _tool_save_file(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.document:
            return {"error": "未找到当前分子"}
        from pathlib import Path
        p = Path(args["path"])
        p.parent.mkdir(parents=True, exist_ok=True)
        ext = p.suffix.lower()
        doc = self.document
        if ext == ".xyz":
            from ...application.calculators.qc_input_generator import export_document_to_xyz
            export_document_to_xyz(doc, str(p))
        elif ext in (".gjf", ".com"):
            charge = int(doc.properties.get("charge", 0) or 0)
            mult = int(doc.properties.get("multiplicity", 1) or 1)
            route = doc.properties.get("route") or "#p B3LYP/6-31G(d) sp"
            coords = doc.coordinates.current.coords if (doc.has_3d and doc.coordinates.current is not None) else None
            lines = [f"%chk={p.stem}.chk", route, "", doc.name or p.stem, "", f"{charge} {mult}"]
            for i, aid in enumerate(doc.topology.atom_ids):
                a = doc.topology.get_atom(aid)
                sym = getattr(a, "symbol", "C")
                c = coords[i] if coords is not None and i < len(coords) else (0.0, 0.0, 0.0)
                lines.append(f" {sym:<2} {float(c[0]):>14.8f} {float(c[1]):>14.8f} {float(c[2]):>14.8f}")
            lines.extend(["", ""])
            p.write_text("\n".join(lines), encoding="utf-8")
        else:
            from ...io.rdkit_adapter import doc_to_rdkit
            from ...core.molecule import Molecule
            from ...io.registry import write_file
            rdmol, _, _ = doc_to_rdkit(doc, sanitize=False, strict=False)
            legacy_mol = Molecule.from_rdkit(rdmol, name=doc.name or p.stem)
            write_file(legacy_mol, p)
        return {"success": True, "path": str(p), "num_atoms": doc.num_atoms}

    def _tool_capture_viewport_png(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.document:
            return {"error": "未找到当前分子"}
        import tempfile
        from pathlib import Path
        out_path = Path(args.get("path") or Path(tempfile.gettempdir()) / "molforge_viewport.png")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        w = int(args.get("width", 1280))
        h = int(args.get("height", 800))
        if callable(self._viewport_capture_cb):
            self._viewport_capture_cb(str(out_path), w, h)
            return {"success": True, "path": str(out_path), "width": w, "height": h, "mode": "live_viewport"}

        # Headless 3D orthographic ball-and-stick fallback renderer (PIL / matplotlib)
        doc = self.document
        if not doc.has_3d or doc.coordinates.current is None:
            return {"error": "当前分子缺少 3D 坐标，无法渲染视口截图"}
        coords = np.asarray(doc.coordinates.current.coords, dtype=np.float64)
        atom_ids = list(doc.topology.atom_ids)
        id2idx = {aid: i for i, aid in enumerate(atom_ids)}
        center = coords.mean(axis=0)
        rel = coords - center
        span = max(float(np.ptp(rel[:, 0])), float(np.ptp(rel[:, 1])), 1.0)
        scale = min(w, h) * 0.80 / span

        cpk = {
            1: (230, 230, 230), 6: (64, 64, 64), 7: (48, 80, 248), 8: (255, 13, 13),
            9: (144, 224, 80), 16: (255, 220, 48), 17: (31, 240, 31), 35: (166, 41, 41),
        }
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (w, h), (248, 250, 252))
        draw = ImageDraw.Draw(img)
        pts = [(w * 0.5 + rel[i, 0] * scale, h * 0.5 - rel[i, 1] * scale) for i in range(len(atom_ids))]
        for bid in list(doc.topology.bond_ids):
            b = doc.topology.get_bond(bid)
            if b.begin in id2idx and b.end in id2idx:
                ia, ib = id2idx[b.begin], id2idx[b.end]
                draw.line([pts[ia], pts[ib]], fill=(100, 116, 139), width=max(2, int(scale * 0.08)))
        order = np.argsort(rel[:, 2])
        for i in order:
            a = doc.topology.get_atom(atom_ids[i])
            r = max(4, int(scale * (0.22 if a.atomic_num == 1 else 0.36)))
            x, y = pts[i]
            col = cpk.get(a.atomic_num, (128, 128, 128))
            draw.ellipse([x - r, y - r, x + r, y + r], fill=col, outline=(30, 41, 59), width=1)
        img.save(str(out_path))
        return {"success": True, "path": str(out_path), "width": w, "height": h, "mode": "headless_3d_ortho"}

    def _tool_set_atom_charge(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.document:
            return {"error": "未找到当前分子"}
        from ...application.builtin_commands import ChangeAtomStyleCommand
        aid = self._aid_at_1based(int(args["atom_index"]))
        if aid is None:
            return {"error": f"原子 #{args['atom_index']} 越界"}
        res = self._ensure_bus().execute(ChangeAtomStyleCommand([aid], formal_charge=int(args["formal_charge"])))
        return {"success": getattr(res, "success", True), "message": getattr(res, "message", "")}

    def _tool_undo_last(self, args: Dict[str, Any]) -> Dict[str, Any]:
        res = self._ensure_bus().undo()
        return {"success": getattr(res, "success", True), "message": getattr(res, "message", ""), "num_atoms": self.document.num_atoms if self.document else 0}

    def _tool_redo_last(self, args: Dict[str, Any]) -> Dict[str, Any]:
        res = self._ensure_bus().redo()
        return {"success": getattr(res, "success", True), "message": getattr(res, "message", ""), "num_atoms": self.document.num_atoms if self.document else 0}

    def _tool_run_calchem_scf(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.document:
            return {"error": "未找到当前分子"}
        from ...io.calchem_bridge import run_calchem_single_point
        basis = args.get("basis", "sto-3g")
        res = run_calchem_single_point(self.document, basis=basis)
        if not res.get("success"):
            return {"error": res.get("error", "计算失败")}
        return {
            "converged": res["converged"],
            "total_energy_hartree": res["total_energy_hartree"],
            "homo_energy_hartree": res["homo_energy_hartree"],
            "lumo_energy_hartree": res["lumo_energy_hartree"],
            "gap_ev": res["gap_ev"],
            "dipole_debye": res["dipole_debye"],
        }

    def _tool_run_calchem_opt(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.document:
            return {"error": "未找到当前分子"}
        from ...io.calchem_bridge import run_calchem_optimization
        basis = args.get("basis", "sto-3g")
        max_steps = args.get("max_steps", 50)
        res = run_calchem_optimization(self.document, basis=basis, max_steps=max_steps)
        if not res.get("success"):
            return {"error": res.get("error", "优化失败")}
        if self.command_bus and "command" in res:
            self.command_bus.execute(res["command"])
        return {
            "converged": res["converged"],
            "steps": res["steps"],
            "final_energy_hartree": res["energy_hartree"],
            "applied_to_viewport": bool(self.command_bus),
        }

    def _tool_modify_internal_coordinate(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.document:
            return {"error": "未找到当前分子"}
        from ...domain.ids import AtomId
        ctype = args["coord_type"]
        atoms = [AtomId(x - 1) for x in args["atoms"]]
        val = float(args["target_value"])

        if ctype == "bond_length" and len(atoms) == 2:
            from ...application.builtin_commands import ModifyBondLength3DCommand
            bid = self.document.topology.bond_between(atoms[0], atoms[1])
            if bid is None:
                return {"error": f"原子 #{args['atoms'][0]} 与 #{args['atoms'][1]} 之间不存在化学键"}
            cmd = ModifyBondLength3DCommand(bid, val)
        elif ctype == "bond_angle" and len(atoms) == 3:
            from ...application.internal_coordinates import ModifyAngle3DCommand
            cmd = ModifyAngle3DCommand(atoms[0], atoms[1], atoms[2], val)
        elif ctype == "dihedral" and len(atoms) == 4:
            from ...application.internal_coordinates import ModifyDihedral3DCommand
            cmd = ModifyDihedral3DCommand(atoms[0], atoms[1], atoms[2], atoms[3], val)
        else:
            return {"error": f"不合法的内坐标修改参数 (type={ctype}, atoms={args['atoms']})"}

        bus = self.command_bus
        if not bus:
            from ...application.command_bus import CommandBus
            bus = CommandBus(self.document)
        r = bus.execute(cmd)
        return {"success": r.success, "message": r.message}

    def _tool_generate_hpc_slurm_script(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from ...infrastructure.hpc.slurm_generator import SlurmScriptGenerator, JobSpec
        from ...infrastructure.hpc.cluster_config import ClusterProfile
        eng = args["engine"]
        job = JobSpec(
            job_name=args.get("job_name", "chem_job"),
            engine=eng,
            input_file=f"input.{'gjf' if eng == 'g16' else 'inp'}",
            output_file=f"output.{'log' if eng == 'g16' else 'out'}",
            n_cores=args.get("n_cores", 16),
            memory_mb=args.get("memory_mb", 32000),
            walltime=args.get("walltime", "24:00:00"),
        )
        script = SlurmScriptGenerator.generate(job, ClusterProfile())
        return {"engine": eng, "slurm_script": script}

    def _tool_run_planarity(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.document:
            return {"error": "未找到当前分子"}
        from ...application.calculators.qc_input_generator import export_document_to_xyz
        from ...workflows.planarity_analysis import run_planarity_workflow
        import tempfile, os
        tmp = os.path.join(tempfile.gettempdir(), "molforge_mcp_plane.xyz")
        export_document_to_xyz(self.document, tmp)
        out = run_planarity_workflow(tmp, tempfile.gettempdir())
        summary_path = os.path.join(str(out), "planarity.json")
        with open(summary_path, encoding="utf-8") as fh:
            return json.load(fh)

    def _tool_run_rest_scf(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.document:
            return {"error": "未找到当前分子"}
        from ...application.calculators.rest_engine import RestEngine
        engine = RestEngine()
        if not engine.probe():
            return {"error": "未检测到本地 WSL2 REST 虚拟环境 (/home/administrator/miniforge3/envs/rest-py311/bin/rest)"}
        xc = args.get("xc", "b3lyp")
        basis = args.get("basis", "def2-SVP")
        res = engine.run_calculation(self.document, xc=xc, basis=basis)
        if not res.get("ok"):
            return {"error": "REST 计算未正常收敛或执行失败", "details": res}
        return res

    # ---------- Phase 2 高阶化学原语工具 (MCP 2.0) ----------
    def _tool_canonicalize_indigo_kekule(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from ...io.indigo_adapter import canonicalize_kekule, export_bundle
        smi = str(args.get("smiles", "")).strip()
        if not smi:
            return {"error": "smiles 不能为空"}
        kek = canonicalize_kekule(smi)
        out = kek.to_dict()
        export_dir = args.get("export_dir")
        if export_dir:
            stem = str(args.get("stem") or kek.inchikey[:14]).strip()
            formats = args.get("formats") or ["cdxml", "mol", "svg", "png"]
            subdir = bool(args.get("subdir_by_format", False))
            paths = export_bundle(kek.smiles, export_dir, stem, formats=formats, subdir_by_format=subdir)
            out["exported_files"] = {k: str(v) for k, v in paths.items()}
        return out

    def _tool_validate_chemical_guardrails(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from ...domain.validator import (
            ALLOW_METALS_ELEMENTS,
            DEFAULT_ORGANIC_OPV_ELEMENTS,
            validate_smiles,
        )
        smi = str(args.get("smiles", "")).strip()
        allowed = ALLOW_METALS_ELEMENTS if args.get("allow_metals") else DEFAULT_ORGANIC_OPV_ELEMENTS
        rep = validate_smiles(
            smi,
            label=str(args.get("label", "")),
            role=str(args.get("role", "any")),
            allowed_elements=allowed,
            require_kekule=bool(args.get("require_kekule", True)),
            reject_disconnected=bool(args.get("reject_disconnected", True)),
            expected_formula=args.get("expected_formula"),
            expected_rings=args.get("expected_rings"),
            expected_mw=args.get("expected_mw"),
            mw_tol=float(args.get("mw_tol", 0.25)),
        )
        return rep.to_dict()

    def _tool_mutate_from_scaffold(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from ...domain.scaffold_library import mutate_scaffold
        scaffold_id = str(args.get("scaffold_id", "")).strip()
        if not scaffold_id:
            return {"error": "scaffold_id 不能为空"}
        atom_swaps = args.get("atom_swaps") or None
        do_val = bool(args.get("validate", True))
        kek, rep = mutate_scaffold(scaffold_id, atom_swaps=atom_swaps, validate=do_val)
        res = {"scaffold_id": scaffold_id, "kekule": kek.to_dict()}
        if rep is not None:
            res["validation"] = rep.to_dict()
        if args.get("load_into_canvas") and self.document and self.command_bus:
            self._tool_build_from_smiles({"smiles": kek.smiles, "name": f"{scaffold_id}_mut"})
            res["loaded_into_canvas"] = True
        return res

    def _tool_build_polymer_oligomer(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from ...domain.polymer_builder import build_oligomer, upgrade_oligomer_n
        smi = str(args.get("smiles", "")).strip()
        if not smi:
            return {"error": "smiles 不能为空"}
        n = int(args.get("n", 4))
        up_from = args.get("upgrade_from_n")
        if up_from is not None:
            oligo = upgrade_oligomer_n(smi, from_n=int(up_from), to_n=n)
        else:
            oligo = build_oligomer(
                smi,
                n=n,
                head_atom=args.get("head_atom"),
                tail_atom=args.get("tail_atom"),
            )
        res = oligo.to_dict()
        if args.get("load_into_canvas") and self.document and self.command_bus:
            self._tool_build_from_smiles({"smiles": oligo.smiles, "name": f"oligomer_n{n}"})
            res["loaded_into_canvas"] = True
        return res

    def _tool_enumerate_r_groups(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from itertools import product as _iter_product
        from rdkit import Chem
        from ...io.indigo_adapter import canonicalize_kekule
        from ...domain.validator import validate_smiles

        core_smi = str(args.get("core_smiles", "")).strip()
        subs_raw = list(args.get("substituents") or [])
        role = str(args.get("role", "small_molecule"))
        max_products = max(1, min(64, int(args.get("max_products", 32))))

        if not core_smi or not subs_raw:
            return {"error": "core_smiles 与 substituents 均不能为空"}
        core = Chem.MolFromSmiles(core_smi)
        if core is None:
            return {"error": f"core_smiles 无法解析: {core_smi[:80]}"}
        dummy_idxs = [a.GetIdx() for a in core.GetAtoms() if a.GetAtomicNum() == 0]
        if not dummy_idxs:
            return {"error": "core_smiles 必须至少包含 1 个 [*] 连接占位符"}

        parsed_subs = []
        for s in subs_raw:
            ss = str(s).strip()
            if not ss:
                continue
            if "*" in ss:
                sm = Chem.MolFromSmiles(ss)
                if sm is None:
                    return {"error": f"取代基 SMILES 无法解析: {ss}"}
                sd = [a.GetIdx() for a in sm.GetAtoms() if a.GetAtomicNum() == 0]
                if len(sd) != 1:
                    return {"error": f"取代基必须恰好含 1 个 [*] 占位符: {ss}"}
                nbr = sm.GetAtomWithIdx(sd[0]).GetNeighbors()[0].GetIdx()
                rw = Chem.RWMol(sm)
                rw.RemoveAtom(sd[0])
                attach = nbr - (1 if sd[0] < nbr else 0)
                parsed_subs.append((ss, rw.GetMol(), attach))
            else:
                sm = Chem.MolFromSmiles(ss)
                if sm is None:
                    return {"error": f"取代基 SMILES 无法解析: {ss}"}
                parsed_subs.append((ss, sm, 0))

        products = []
        seen_ik = set()
        for combo in _iter_product(parsed_subs, repeat=len(dummy_idxs)):
            if len(products) >= max_products:
                break
            rw = Chem.RWMol(core)
            # 记录每个 [*] 的邻居重原子，先连键再倒序删 [*]
            d_nbrs = [rw.GetAtomWithIdx(di).GetNeighbors()[0].GetIdx() for di in dummy_idxs]
            for nbr_idx, (_s_lbl, smol, attach_idx) in zip(d_nbrs, combo):
                offset = rw.GetNumAtoms()
                rw.InsertMol(smol)
                rw.AddBond(nbr_idx, offset + attach_idx, Chem.BondType.SINGLE)
            for di in sorted(dummy_idxs, reverse=True):
                rw.RemoveAtom(di)
            mol_p = rw.GetMol()
            Chem.SanitizeMol(mol_p)
            kek = canonicalize_kekule(mol_p)
            if kek.inchikey in seen_ik:
                continue
            seen_ik.add(kek.inchikey)
            rep = validate_smiles(kek.smiles, role=role, require_kekule=True)
            products.append({
                "substituents": [c[0] for c in combo],
                "smiles": kek.smiles,
                "formula": kek.formula,
                "mol_weight": kek.mol_weight,
                "num_rings": kek.num_rings,
                "inchikey": kek.inchikey,
                "guardrails_passed": rep.passed,
                "errors": rep.errors,
            })

        return {
            "core_smiles": core_smi,
            "num_sites": len(dummy_idxs),
            "count": len(products),
            "products": products,
        }

    def _tool_probe_mlip_engines(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from ...domain.mlip_optimizer import probe_mlip_engines
        return probe_mlip_engines()

    def _tool_run_mlip_optimize(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from ...domain.mlip_optimizer import optimize_smiles
        smi = str(args.get("smiles", "")).strip()
        if not smi:
            return {"error": "smiles 不能为空"}
        res = optimize_smiles(
            smi,
            engine=str(args.get("engine", "mmff94s")),
            fmax=float(args.get("fmax", 0.05)),
            max_steps=int(args.get("max_steps", 200)),
            charge=int(args.get("charge", 0)),
            mult=int(args.get("mult", 1)),
        )
        return res.to_dict()

    # ---------- JSON-RPC 2.0 协议主分发器 ----------
    def handle_request(self, req: Dict[str, Any]) -> Dict[str, Any]:
        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params", {})

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "serverInfo": {"name": "molforge-mcp-server", "version": __version__},
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "prompts": {"listChanged": False},
                    },
                },
            }
        elif method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": self.get_tool_definitions()},
            }
        elif method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments", {})
            if name in self._tools:
                try:
                    res = self._tools[name](arguments)
                    is_err = bool(res.get("error"))
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "isError": is_err,
                            "content": [
                                {"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}
                            ],
                        },
                    }
                except Exception as e:
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "isError": True,
                            "content": [{"type": "text", "text": f"Tool execution failed: {str(e)}"}],
                        },
                    }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method/Tool '{name}' not found"},
            }
        elif method == "resources/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "resources": [
                        {
                            "uri": "molecule://active/json",
                            "name": "Current Active Molecule JSON",
                            "mimeType": "application/json",
                        },
                        {
                            "uri": "molecule://active/xyz",
                            "name": "Current Active Molecule XYZ",
                            "mimeType": "chemical/x-xyz",
                        },
                    ]
                },
            }
        elif method == "resources/read":
            uri = params.get("uri", "")
            if not self.document:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": "No active molecule loaded"},
                }
            if uri == "molecule://active/json":
                from ...io.mforge_storage import serialize_document_to_dict
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "contents": [
                            {
                                "uri": uri,
                                "mimeType": "application/json",
                                "text": json.dumps(serialize_document_to_dict(self.document), ensure_ascii=False, indent=2),
                            }
                        ]
                    },
                }
            elif uri == "molecule://active/xyz":
                from ...application.calculators.qc_input_generator import extract_xyz_lines
                lines = extract_xyz_lines(self.document)
                xyz_text = f"{self.document.num_atoms}\n{self.document.name}\n" + "\n".join(lines) + "\n"
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "contents": [
                            {
                                "uri": uri,
                                "mimeType": "chemical/x-xyz",
                                "text": xyz_text,
                            }
                        ]
                    },
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": f"Resource URI '{uri}' not found"},
            }
        elif method == "prompts/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "prompts": [
                        {
                            "name": "dft_optimization_guide",
                            "description": "量子化学 DFT 几何构型优化向导提示词",
                        },
                        {
                            "name": "conformer_search_advisor",
                            "description": "分子柔性构象搜索与低能构象聚类向导",
                        },
                    ]
                },
            }
        elif method == "prompts/get":
            pname = params.get("name", "")
            if pname == "dft_optimization_guide":
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "description": "量子化学 DFT 几何构型优化向导",
                        "messages": [
                            {
                                "role": "user",
                                "content": {
                                    "type": "text",
                                    "text": "你是一位资深计算化学家。请检查当前分子的 3D 构象合理性，建议合适的 DFT 泛函与基组（如 B3LYP-D3BJ/def2-SVP），并通过 modify_internal_coordinate 或 run_calchem_opt 协助用户完成预优化。",
                                },
                            }
                        ],
                    },
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": f"Prompt '{pname}' not found"},
            }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Unsupported MCP method: {method}"},
        }

    def run_stdio_loop(self) -> None:
        """从标准输入读取 JSON-RPC 消息并写入标准输出。"""
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
                resp = self.handle_request(req)
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
            except Exception as e:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {str(e)}"},
                }
                sys.stdout.write(json.dumps(err_resp) + "\n")
                sys.stdout.flush()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="MolForge MCP JSON-RPC stdio server")
    parser.add_argument("--desktop", action="store_true", help="转发到已启动的 MolForge 桌面 MCP 服务")
    parser.add_argument("--connection", help="desktop.json 路径；默认使用 MOLFORGE_DATA_DIR/mcp/desktop.json")
    args = parser.parse_args()
    if args.desktop:
        from .desktop_client import run_desktop_stdio_loop
        from ...runtime import data_dir
        run_desktop_stdio_loop(args.connection or (data_dir() / "mcp" / "desktop.json"))
    else:
        from ...io.rdkit_adapter import create_sample_molecule
        from ...application.command_bus import CommandBus
        print("MolForge MCP standalone mode: using a separate sample molecule, not the desktop document.", file=sys.stderr)
        doc = create_sample_molecule("咖啡因")
        bus = CommandBus(doc)
        server = MolForgeMCPServer(doc, bus)
        server.run_stdio_loop()

