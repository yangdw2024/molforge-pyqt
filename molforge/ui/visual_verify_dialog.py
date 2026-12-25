"""
ui/visual_verify_dialog.py - 双向视觉 Diff 核验工作台对话框
================================================================
左屏展示文献原文 Fig. 1 / Scheme 切图，右屏展示 Indigo 1.49.0 Kekulé 实时渲染 2D 图，
底部展示 5 道零幻觉科学门禁状态与分子式 / MW / 环数 / InChIKey / Kekulé SMILES，
提供「通过并入库」「导出四件套」「加载到画布」「退回重核」一键动作。
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPixmap
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
)

from ..domain.validator import ValidationReport, validate_smiles
from ..io.indigo_adapter import export_bundle, render_image_bytes


class VisualVerifyDialog(QDialog):
    """原文 Fig.1 与 Indigo Kekulé 2D 双向视觉核验对话框。"""

    approved = pyqtSignal(str, str)        # (label, kekule_smiles)
    rejected = pyqtSignal(str, str)        # (label, reason)
    load_requested = pyqtSignal(str, str)  # (label, kekule_smiles)

    def __init__(
        self,
        *,
        label: str,
        smiles: str,
        role: str = "nfa",
        fig_image_path: Optional[str | Path] = None,
        expected_formula: Optional[str] = None,
        expected_rings: Optional[int] = None,
        expected_mw: Optional[float] = None,
        source_ref: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.mol_label = str(label or "").strip()
        self.mol_smiles = str(smiles or "").strip()
        self.mol_role = str(role or "any").strip()
        self.fig_image_path = Path(fig_image_path) if fig_image_path else None
        self.expected_formula = expected_formula
        self.expected_rings = expected_rings
        self.expected_mw = expected_mw
        self.source_ref = source_ref
        self.decision: str = "pending"
        self.report: Optional[ValidationReport] = None

        self.setWindowTitle(f"MolForge 双向视觉核验 — {self.mol_label or '未命名分子'}")
        self.resize(1120, 740)
        self._build_ui()
        self.refresh_verification()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # 顶部标题与来源信息
        header = QHBoxLayout()
        title_lbl = QLabel(f"分子：{self.mol_label or '未命名'}    |    角色：{self.mol_role}    |    来源：{self.source_ref or '未注明'}")
        title_lbl.setFont(QFont("Microsoft YaHei", 11, QFont.Weight.Bold))
        self.status_badge = QLabel("核验中…")
        self.status_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_badge.setMinimumWidth(130)
        self.status_badge.setStyleSheet("padding:4px 10px; border-radius:4px; font-weight:bold; background:#E2E8F0; color:#1E293B;")
        header.addWidget(title_lbl, 1)
        header.addWidget(self.status_badge)
        root.addLayout(header)

        # 中部左右分屏 Diff
        splitter = QSplitter(Qt.Orientation.Horizontal)

        left_frame = self._make_image_panel("原文 Fig. 1 / Scheme 切图", "left")
        right_frame = self._make_image_panel("Indigo 1.49.0 Kekulé 渲染图", "right")
        splitter.addWidget(left_frame)
        splitter.addWidget(right_frame)
        splitter.setSizes([540, 540])
        root.addWidget(splitter, 3)

        # 指标摘要栏
        self.metrics_lbl = QLabel("")
        self.metrics_lbl.setStyleSheet("background:#F8FAFC; border:1px solid #CBD5E1; border-radius:4px; padding:6px 10px;")
        self.metrics_lbl.setWordWrap(True)
        root.addWidget(self.metrics_lbl)

        # SMILES 显示区
        self.smiles_box = QTextEdit()
        self.smiles_box.setReadOnly(True)
        self.smiles_box.setMaximumHeight(64)
        self.smiles_box.setFont(QFont("Consolas", 9))
        self.smiles_box.setPlainText(self.mol_smiles)
        root.addWidget(self.smiles_box)

        # 5 道门禁状态表
        self.gates_table = QTableWidget(0, 3)
        self.gates_table.setHorizontalHeaderLabels(["科学门禁", "结果", "诊断详情"])
        self.gates_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.gates_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.gates_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.gates_table.setMaximumHeight(175)
        self.gates_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        root.addWidget(self.gates_table)

        # 底部操作按钮
        btn_bar = QHBoxLayout()
        self.btn_approve = QPushButton("通过并入库")
        self.btn_approve.setStyleSheet("background:#15803D; color:white; font-weight:bold; padding:6px 16px; border-radius:4px;")
        self.btn_export = QPushButton("导出四件套 (.cdxml/.mol/.svg/.png)")
        self.btn_load = QPushButton("加载到画布")
        self.btn_reject = QPushButton("退回重核")
        self.btn_reject.setStyleSheet("background:#B91C1C; color:white; padding:6px 14px; border-radius:4px;")
        self.btn_close = QPushButton("关闭")

        self.btn_approve.clicked.connect(self._on_approve)
        self.btn_export.clicked.connect(self._on_export)
        self.btn_load.clicked.connect(self._on_load_canvas)
        self.btn_reject.clicked.connect(self._on_reject)
        self.btn_close.clicked.connect(self.close)

        btn_bar.addWidget(self.btn_approve)
        btn_bar.addWidget(self.btn_export)
        btn_bar.addWidget(self.btn_load)
        btn_bar.addStretch(1)
        btn_bar.addWidget(self.btn_reject)
        btn_bar.addWidget(self.btn_close)
        root.addLayout(btn_bar)

    def _make_image_panel(self, title: str, side: str) -> QFrame:
        frame = QFrame()
        frame.setFrameShape(QFrame.Shape.StyledPanel)
        frame.setStyleSheet("QFrame { background:#FFFFFF; border:1px solid #CBD5E1; border-radius:6px; }")
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(8, 8, 8, 8)
        cap = QLabel(title)
        cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cap.setStyleSheet("border:none; font-weight:bold; color:#334155;")
        img_lbl = QLabel()
        img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        img_lbl.setMinimumSize(320, 220)
        img_lbl.setStyleSheet("border:none; background:#FFFFFF;")
        lay.addWidget(cap)
        lay.addWidget(img_lbl, 1)
        if side == "left":
            self.left_img_lbl = img_lbl
        else:
            self.right_img_lbl = img_lbl
        return frame

    def refresh_verification(self) -> None:
        """重新执行 5 道门禁校验并刷新左右图像。"""
        self.report = validate_smiles(
            self.mol_smiles,
            label=self.mol_label,
            role=self.mol_role,
            expected_formula=self.expected_formula,
            expected_rings=self.expected_rings,
            expected_mw=self.expected_mw,
            require_kekule=True,
        )

        # 左图：原文 Fig. 1 切图
        if self.fig_image_path and self.fig_image_path.exists():
            pix_l = QPixmap(str(self.fig_image_path))
            if not pix_l.isNull():
                self.left_img_lbl.setPixmap(pix_l.scaled(500, 340, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            else:
                self.left_img_lbl.setText(f"无法读取切图：\n{self.fig_image_path.name}")
        else:
            self.left_img_lbl.setText("未绑定原文 Fig. 1 切图")

        # 右图：Indigo Kekulé 实时内存渲染
        try:
            png_bytes = render_image_bytes(self.mol_smiles, fmt="png")
            pix_r = QPixmap()
            pix_r.loadFromData(png_bytes, "PNG")
            if not pix_r.isNull():
                self.right_img_lbl.setPixmap(pix_r.scaled(500, 340, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            else:
                self.right_img_lbl.setText("Indigo 渲染为空")
        except Exception as exc:
            self.right_img_lbl.setText(f"Indigo 渲染失败：\n{exc}")

        # 状态徽标
        if self.report.passed:
            self.status_badge.setText("门禁全部通过")
            self.status_badge.setStyleSheet("padding:4px 10px; border-radius:4px; font-weight:bold; background:#DCFCE7; color:#166534;")
            self.btn_approve.setEnabled(True)
        else:
            self.status_badge.setText(f"未通过 ({len(self.report.errors)} 项)")
            self.status_badge.setStyleSheet("padding:4px 10px; border-radius:4px; font-weight:bold; background:#FEE2E2; color:#991B1B;")
            self.btn_approve.setEnabled(False)

        m = self.report.metrics
        if m:
            self.metrics_lbl.setText(
                f"分子式：{m.get('formula', '-')}    |    MW：{m.get('mol_weight', '-')} g/mol    |    "
                f"环数：{m.get('num_rings', '-')}    |    重原子：{m.get('num_heavy_atoms', '-')}    |    "
                f"InChIKey：{m.get('inchikey', '-')}"
            )
        else:
            self.metrics_lbl.setText("分子解析失败，无可用指标。")

        # 填充门禁表格
        self.gates_table.setRowCount(len(self.report.gates))
        for row_i, g in enumerate(self.report.gates):
            self.gates_table.setItem(row_i, 0, QTableWidgetItem(g.gate))
            st_item = QTableWidgetItem("通过" if g.passed else "拦截")
            st_item.setBackground(QColor("#DCFCE7" if g.passed else "#FEE2E2"))
            st_item.setForeground(QColor("#166534" if g.passed else "#991B1B"))
            st_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.gates_table.setItem(row_i, 1, st_item)
            self.gates_table.setItem(row_i, 2, QTableWidgetItem(g.message))

    def _on_approve(self) -> None:
        if not self.report or not self.report.passed:
            return
        self.decision = "approved"
        self.approved.emit(self.mol_label, self.mol_smiles)
        self.accept()

    def _on_reject(self) -> None:
        self.decision = "rejected"
        reason = "; ".join(self.report.errors) if (self.report and self.report.errors) else "人工视觉核验退回"
        self.rejected.emit(self.mol_label, reason)
        self.reject()

    def _on_load_canvas(self) -> None:
        self.load_requested.emit(self.mol_label, self.mol_smiles)

    def _on_export(self) -> None:
        out_dir = QFileDialog.getExistingDirectory(self, "选择四件套导出目录")
        if not out_dir:
            return
        try:
            paths = export_bundle(
                self.mol_smiles,
                Path(out_dir),
                self.mol_label or "molecule",
                subdir_by_format=True,
            )
            QMessageBox.information(
                self,
                "导出成功",
                "已安全导出四件套：\n" + "\n".join(f"{k}: {v}" for k, v in paths.items()),
            )
        except Exception as exc:
            QMessageBox.critical(self, "导出失败", str(exc))
