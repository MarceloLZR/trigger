"""
ui.views.process_wizard_dialog
---------------------------------
Wizard visual de 5 pasos para crear o editar procesos SQL.

Reemplaza al viejo ProcessEditorDialog que pedía escribir JSON a mano.
El JSON de configuración se genera automáticamente por debajo.

Pasos:
  1. Información básica (nombre, módulo, descripción)
  2. SQL (pegar el query con DECLARE o {{}} — botón auto-detectar)
  3. Parámetros (auto-rellenado desde DECLARE, ajustable)
  4. Tablas de resultado (auto-detectadas desde ##TABLA, ajustable)
  5. Exportación y envío (toggles opcionales: Excel, CSV, email, SFTP, GPG)

Al guardar:
  - Genera el config_json internamente
  - Guarda en APP.PROCESOS
  - Crea/actualiza el SP en BD
"""
from __future__ import annotations

import json
from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QTextEdit, QComboBox, QCheckBox, QFormLayout,
    QGroupBox, QTableWidget, QTableWidgetItem, QHeaderView,
    QStackedWidget, QWidget, QMessageBox, QFrame, QScrollArea,
    QSizePolicy, QAbstractItemView, QFileDialog, QSpinBox,
)

from infrastructure.sql_parser import SqlParser


# ---------------------------------------------------------------------------
# Constantes de estilo
# ---------------------------------------------------------------------------
_STEP_TITLES = [
    "Información básica",
    "SQL del proceso",
    "Parámetros",
    "Tablas de resultado",
    "Exportación y envío",
]

_UI_TYPE_OPTIONS = [
    ("text", "Texto libre"),
    ("date", "Fecha"),
    ("month", "Mes (yyyyMM)"),
    ("number", "Número"),
    ("combo", "Lista desplegable"),
    ("checkbox", "Sí / No"),
]


# ---------------------------------------------------------------------------
class ProcessWizardDialog(QDialog):
    """Wizard de 5 pasos para crear o editar un proceso SQL."""

    def __init__(self, admin_service, raw_data: Optional[dict] = None, parent=None):
        super().__init__(parent)
        self._svc = admin_service
        self._raw = raw_data
        self._editing = raw_data is not None

        self.setWindowTitle("Editar proceso" if self._editing else "Nuevo proceso")
        self.resize(1000, 700)
        self.setMinimumSize(800, 550)

        self._current_step = 0
        self._detected_params = []
        self._detected_tables = []

        self._build_ui()

        if self._editing:
            self._populate(raw_data)

    # ==================================================================
    # UI principal
    # ==================================================================
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- Header con indicador de pasos ----
        self.header = QFrame()
        self.header.setStyleSheet(
            "QFrame { background-color: #FF6B00; padding: 12px 20px; }"
        )
        header_layout = QHBoxLayout(self.header)
        header_layout.setContentsMargins(20, 10, 20, 10)

        self.step_labels: list[QLabel] = []
        for i, title in enumerate(_STEP_TITLES):
            lbl = QLabel(f"  {i + 1}. {title}  ")
            lbl.setStyleSheet(
                "color: rgba(255,255,255,0.5); font-size: 12px; font-weight: 600; "
                "padding: 4px 8px; border-radius: 4px;"
            )
            self.step_labels.append(lbl)
            header_layout.addWidget(lbl)

        header_layout.addStretch()
        root.addWidget(self.header)

        # ---- Contenido (stacked) ----
        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_step_1())
        self.stack.addWidget(self._build_step_2())
        self.stack.addWidget(self._build_step_3())
        self.stack.addWidget(self._build_step_4())
        self.stack.addWidget(self._build_step_5())
        root.addWidget(self.stack, 1)

        # ---- Footer con navegación ----
        footer = QFrame()
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(20, 10, 20, 10)

        # Botón avanzado (JSON)
        self.json_btn = QPushButton("🔧  Ver JSON (avanzado)")
        self.json_btn.setObjectName("SecondaryButton")
        self.json_btn.clicked.connect(self._show_json_preview)
        footer_layout.addWidget(self.json_btn)

        footer_layout.addStretch()

        self.back_btn = QPushButton("← Anterior")
        self.back_btn.setObjectName("SecondaryButton")
        self.back_btn.clicked.connect(self._go_back)
        footer_layout.addWidget(self.back_btn)

        self.next_btn = QPushButton("Siguiente →")
        self.next_btn.setObjectName("PrimaryButton")
        self.next_btn.clicked.connect(self._go_next)
        footer_layout.addWidget(self.next_btn)

        self.save_btn = QPushButton("💾  Guardar proceso")
        self.save_btn.setObjectName("PrimaryButton")
        self.save_btn.clicked.connect(self._on_save)
        self.save_btn.setVisible(False)
        footer_layout.addWidget(self.save_btn)

        cancel_btn = QPushButton("Cancelar")
        cancel_btn.setObjectName("SecondaryButton")
        cancel_btn.clicked.connect(self.reject)
        footer_layout.addWidget(cancel_btn)

        root.addWidget(footer)

        self._update_step_indicator()

    # ==================================================================
    # Paso 1: Información básica
    # ==================================================================
    def _build_step_1(self) -> QWidget:
        page = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.viewport().setStyleSheet("background-color: transparent;")

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

        title = QLabel("Paso 1 · Información básica")
        title.setStyleSheet("font-size: 18px; font-weight: 700;")
        layout.addWidget(title)

        hint = QLabel(
            "Dale un nombre claro a tu proceso, elige el módulo y agrega una descripción corta."
        )
        hint.setStyleSheet("font-size: 12px;")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(10)
        form.setLabelAlignment(Qt.AlignRight)

        self.id_input = QLineEdit()
        self.id_input.setPlaceholderText("ej: CMR/Recomendación SSMM")
        if self._editing:
            self.id_input.setEnabled(False)
        form.addRow("ID del proceso *:", self.id_input)

        self.nombre_input = QLineEdit()
        self.nombre_input.setPlaceholderText("Nombre descriptivo del proceso")
        form.addRow("Nombre *:", self.nombre_input)

        self.modulo_input = QComboBox()
        self.modulo_input.setEditable(True)
        self.modulo_input.addItems(["CMR", "GobiernoDatos", "Modelos", "Riesgos", "Comercial"])
        self.modulo_input.setCurrentText("")
        self.modulo_input.lineEdit().setPlaceholderText("Selecciona o escribe un módulo")
        form.addRow("Módulo *:", self.modulo_input)

        self.desc_input = QTextEdit()
        self.desc_input.setPlaceholderText(
            "¿Qué hace este proceso? Describe brevemente para que tus compañeros lo entiendan."
        )
        self.desc_input.setMaximumHeight(80)
        form.addRow("Descripción:", self.desc_input)

        # SP generado (informativo)
        self.sp_label = QLabel("—")
        self.sp_label.setStyleSheet("font-size: 11px; font-family: Consolas;")
        self.id_input.textChanged.connect(self._update_sp_label)
        form.addRow("SP que se generará:", self.sp_label)

        layout.addLayout(form)
        layout.addStretch()

        scroll.setWidget(content)
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.addWidget(scroll)
        return page

    # ==================================================================
    # Paso 2: SQL
    # ==================================================================
    def _build_step_2(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(12)

        title = QLabel("Paso 2 · SQL del proceso")
        title.setStyleSheet("font-size: 18px; font-weight: 700;")
        layout.addWidget(title)

        hint = QLabel(
            "Pega aquí tu query tal cual lo tienes en SSMS.\n"
            "Si usas DECLARE @VAR al inicio, el sistema detectará los parámetros automáticamente.\n"
            "También soporta el formato legado {{VAR}}."
        )
        hint.setStyleSheet("font-size: 12px;")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.sql_editor = QTextEdit()
        self.sql_editor.setPlaceholderText(
            "DECLARE @COD_MES INT = 202611\n"
            "DECLARE @DIA_SEMINI VARCHAR(8) = '20261124'\n\n"
            "SELECT * FROM MI_TABLA\n"
            "WHERE COD_MES = @COD_MES\n"
            "  AND DIA_SEMINI = @DIA_SEMINI"
        )
        self.sql_editor.setFontFamily("Consolas")
        self.sql_editor.setFontPointSize(11)
        layout.addWidget(self.sql_editor, 1)

        # Barra de acciones
        actions = QHBoxLayout()

        self.detect_btn = QPushButton("🔍  Detectar parámetros y tablas")
        self.detect_btn.setObjectName("PrimaryButton")
        self.detect_btn.clicked.connect(self._on_detect)
        actions.addWidget(self.detect_btn)

        self.mode_label = QLabel("")
        self.mode_label.setStyleSheet("font-size: 11px;")
        actions.addWidget(self.mode_label)

        actions.addStretch()
        layout.addLayout(actions)

        return page

    # ==================================================================
    # Paso 3: Parámetros
    # ==================================================================
    def _build_step_3(self) -> QWidget:
        page = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.viewport().setStyleSheet("background-color: transparent;")

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(12)

        title = QLabel("Paso 3 · Parámetros del proceso")
        title.setStyleSheet("font-size: 18px; font-weight: 700;")
        layout.addWidget(title)

        hint = QLabel(
            "Estos son los parámetros que detectamos de tu SQL. Puedes ajustar la etiqueta,\n"
            "el tipo de control en el formulario, y si es obligatorio. También puedes agregar más."
        )
        hint.setStyleSheet("font-size: 12px;")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        # Tabla de parámetros
        self.params_table = QTableWidget(0, 7)
        self.params_table.setHorizontalHeaderLabels([
            "Variable SQL", "Etiqueta (label)", "Tipo control",
            "Valor por defecto", "Obligatorio", "Opciones (combo)", "Visible",
        ])
        self.params_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.params_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.params_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.params_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.params_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.params_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)
        self.params_table.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeToContents)
        self.params_table.verticalHeader().setVisible(False)
        self.params_table.setAlternatingRowColors(True)
        self.params_table.setMinimumHeight(200)
        layout.addWidget(self.params_table, 1)

        # Botones
        btn_row = QHBoxLayout()
        add_param_btn = QPushButton("＋  Agregar parámetro")
        add_param_btn.setObjectName("SecondaryButton")
        add_param_btn.clicked.connect(self._add_param_row)
        btn_row.addWidget(add_param_btn)

        del_param_btn = QPushButton("✕  Eliminar seleccionado")
        del_param_btn.setObjectName("SecondaryButton")
        del_param_btn.clicked.connect(self._del_param_row)
        btn_row.addWidget(del_param_btn)

        btn_row.addStretch()
        layout.addLayout(btn_row)

        layout.addStretch()

        scroll.setWidget(content)
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.addWidget(scroll)
        return page

    # ==================================================================
    # Paso 4: Tablas de resultado
    # ==================================================================
    def _build_step_4(self) -> QWidget:
        page = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.viewport().setStyleSheet("background-color: transparent;")

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(12)

        title = QLabel("Paso 4 · Tablas de resultado")
        title.setStyleSheet("font-size: 18px; font-weight: 700;")
        layout.addWidget(title)

        hint = QLabel(
            "Estas son las tablas ## que detectamos en tu SQL.\n"
            "Puedes ajustar la etiqueta y el nombre del archivo de exportación.\n"
            "También puedes agregar tablas manualmente."
        )
        hint.setStyleSheet("font-size: 12px;")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.tables_table = QTableWidget(0, 3)
        self.tables_table.setHorizontalHeaderLabels([
            "Tabla (##nombre)", "Etiqueta", "Nombre de archivo",
        ])
        self.tables_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.tables_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.tables_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.tables_table.verticalHeader().setVisible(False)
        self.tables_table.setAlternatingRowColors(True)
        self.tables_table.setMinimumHeight(200)
        layout.addWidget(self.tables_table, 1)

        btn_row = QHBoxLayout()
        add_btn = QPushButton("＋  Agregar tabla")
        add_btn.setObjectName("SecondaryButton")
        add_btn.clicked.connect(self._add_table_row)
        btn_row.addWidget(add_btn)

        del_btn = QPushButton("✕  Eliminar seleccionada")
        del_btn.setObjectName("SecondaryButton")
        del_btn.clicked.connect(self._del_table_row)
        btn_row.addWidget(del_btn)

        btn_row.addStretch()
        layout.addLayout(btn_row)

        layout.addStretch()

        scroll.setWidget(content)
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.addWidget(scroll)
        return page

    # ==================================================================
    # Paso 5: Exportación y envío
    # ==================================================================
    def _build_step_5(self) -> QWidget:
        page = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.viewport().setStyleSheet("background-color: transparent;")

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

        title = QLabel("Paso 5 · Exportación y envío")
        title.setStyleSheet("font-size: 18px; font-weight: 700;")
        layout.addWidget(title)

        hint = QLabel(
            "Activa solo lo que necesites. Todo es opcional.\n"
            "Si no activas nada, el proceso solo ejecuta el SQL y muestra los resultados."
        )
        hint.setStyleSheet("font-size: 12px;")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        # --- Excel ---
        self.excel_cb = QCheckBox("Exportar a Excel automáticamente")
        self.excel_cb.toggled.connect(lambda c: self.excel_folder.setVisible(c))
        layout.addWidget(self.excel_cb)

        self.excel_folder = self._folder_row("Ruta Excel:")
        self.excel_folder.setVisible(False)
        layout.addWidget(self.excel_folder)

        # --- CSV ---
        self.csv_cb = QCheckBox("Exportar a CSV automáticamente")
        self.csv_cb.toggled.connect(lambda c: self.csv_folder.setVisible(c))
        layout.addWidget(self.csv_cb)

        self.csv_folder = self._folder_row("Ruta CSV:")
        self.csv_folder.setVisible(False)
        layout.addWidget(self.csv_folder)

        # --- Separador ---
        sep1 = QFrame()
        sep1.setFrameShape(QFrame.HLine)
        layout.addWidget(sep1)

        # --- Email ---
        self.email_cb = QCheckBox("Enviar resultados por correo al finalizar")
        self.email_cb.toggled.connect(lambda c: self.email_group.setVisible(c))
        layout.addWidget(self.email_cb)

        self.email_group = QWidget()
        email_layout = QFormLayout(self.email_group)
        email_layout.setContentsMargins(20, 4, 0, 4)
        self.email_to = QLineEdit()
        self.email_to.setPlaceholderText("destinatario1@empresa.com; destinatario2@empresa.com")
        email_layout.addRow("Destinatarios:", self.email_to)
        self.email_subject = QLineEdit()
        self.email_subject.setPlaceholderText("Asunto del correo (ej: Resultados {proceso})")
        email_layout.addRow("Asunto:", self.email_subject)

        # Template HTML de correo
        tpl_header = QHBoxLayout()
        tpl_hint = QLabel(
            "Opcional. Variables: {proceso_nombre}, {fecha}, {filas}, {export_password}, "
            "{PARAMETRO}, {tabla_LABEL_filas}, {tabla_LABEL_ruta}"
        )
        tpl_hint.setStyleSheet("font-size: 11px;")
        tpl_hint.setWordWrap(True)
        tpl_header.addWidget(tpl_hint, 1)

        load_html_btn = QPushButton("📂  Cargar .html")
        load_html_btn.setObjectName("SecondaryButton")
        load_html_btn.clicked.connect(self._load_email_template_file)
        tpl_header.addWidget(load_html_btn)

        tpl_box = QVBoxLayout()
        tpl_box.setSpacing(4)
        tpl_box.addLayout(tpl_header)

        self.email_template_editor = QTextEdit()
        self.email_template_editor.setPlaceholderText(
            "<html>\n<body>\n"
            "  <p>Proceso <b>{proceso_nombre}</b> completado el {fecha}.</p>\n"
            "  <p>Filas generadas: {filas}</p>\n"
            "</body>\n</html>"
        )
        self.email_template_editor.setFontFamily("Consolas")
        self.email_template_editor.setFontPointSize(10)
        self.email_template_editor.setMinimumHeight(140)
        tpl_box.addWidget(self.email_template_editor)
        email_layout.addRow("Template HTML:", tpl_box)

        self.email_group.setVisible(False)
        layout.addWidget(self.email_group)

        # --- Separador ---
        sep2 = QFrame()
        sep2.setFrameShape(QFrame.HLine)
        layout.addWidget(sep2)

        # --- SFTP / Cuenta ---
        self.sftp_cb = QCheckBox("Subir archivos por SFTP / proveedor")
        self.sftp_cb.toggled.connect(lambda c: self.sftp_group.setVisible(c))
        layout.addWidget(self.sftp_cb)

        self.sftp_group = QWidget()
        sftp_layout = QFormLayout(self.sftp_group)
        sftp_layout.setContentsMargins(20, 4, 0, 4)
        self.sftp_type = QComboBox()
        self.sftp_type.addItems(["emblue", "sftp", "otro"])
        sftp_layout.addRow("Tipo de cuenta:", self.sftp_type)
        self.sftp_id = QLineEdit()
        self.sftp_id.setPlaceholderText("ID de cuenta (ej: 1)")
        sftp_layout.addRow("ID cuenta:", self.sftp_id)
        self.sftp_folder = QLineEdit()
        self.sftp_folder.setPlaceholderText("Carpeta remota (ej: upload)")
        sftp_layout.addRow("Carpeta:", self.sftp_folder)
        self.sftp_group.setVisible(False)
        layout.addWidget(self.sftp_group)

        # --- Separador ---
        sep3 = QFrame()
        sep3.setFrameShape(QFrame.HLine)
        layout.addWidget(sep3)

        # --- Contraseña ---
        self.pwd_cb = QCheckBox("Proteger archivos exportados con contraseña")
        self.pwd_cb.toggled.connect(lambda c: self.pwd_input.setVisible(c))
        layout.addWidget(self.pwd_cb)

        self.pwd_input = QLineEdit()
        self.pwd_input.setEchoMode(QLineEdit.Password)
        self.pwd_input.setPlaceholderText("Contraseña para proteger los archivos")
        self.pwd_input.setVisible(False)
        layout.addWidget(self.pwd_input)

        # --- GPG ---
        self.gpg_cb = QCheckBox("Cifrar archivos con GPG / Kleopatra")
        layout.addWidget(self.gpg_cb)

        # --- Preview ---
        self.preview_cb = QCheckBox("Cargar vista previa de resultados automáticamente")
        self.preview_cb.setChecked(True)
        layout.addWidget(self.preview_cb)

        layout.addStretch()

        scroll.setWidget(content)
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.addWidget(scroll)
        return page

    # ==================================================================
    # Helpers de UI
    # ==================================================================
    def _folder_row(self, label_text: str) -> QWidget:
        """Crea un widget con label + input + botón browse."""
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(20, 2, 0, 2)

        lbl = QLabel(label_text)
        lbl.setFixedWidth(80)
        layout.addWidget(lbl)

        input_field = QLineEdit()
        input_field.setPlaceholderText("C:\\ruta\\de\\exportación")
        layout.addWidget(input_field)

        browse_btn = QPushButton("...")
        browse_btn.setFixedWidth(30)
        browse_btn.clicked.connect(
            lambda: self._browse_for(input_field)
        )
        layout.addWidget(browse_btn)

        # Guardar referencia al input
        container.input_field = input_field
        return container

    def _browse_for(self, input_widget: QLineEdit):
        folder = QFileDialog.getExistingDirectory(
            self, "Seleccionar carpeta", input_widget.text()
        )
        if folder:
            input_widget.setText(folder)

    def _update_sp_label(self, text: str):
        try:
            from infrastructure.db_process_repository import DbProcessRepository
            sp = DbProcessRepository.generate_sp_name(text.strip()) if text.strip() else "—"
        except Exception:
            sp = "—"
        self.sp_label.setText(sp)

    def _update_step_indicator(self):
        """Actualiza el estilo de los indicadores de paso."""
        for i, lbl in enumerate(self.step_labels):
            if i == self._current_step:
                lbl.setStyleSheet(
                    "color: #FFFFFF; font-size: 12px; font-weight: 700; "
                    "background-color: rgba(0,0,0,0.25); padding: 4px 10px; "
                    "border-radius: 4px;"
                )
            elif i < self._current_step:
                lbl.setStyleSheet(
                    "color: rgba(255,255,255,0.85); font-size: 12px; font-weight: 600; "
                    "padding: 4px 8px; border-radius: 4px;"
                )
            else:
                lbl.setStyleSheet(
                    "color: rgba(255,255,255,0.45); font-size: 12px; font-weight: 500; "
                    "padding: 4px 8px; border-radius: 4px;"
                )

        # Botones
        self.back_btn.setVisible(self._current_step > 0)
        is_last = self._current_step == len(_STEP_TITLES) - 1
        self.next_btn.setVisible(not is_last)
        self.save_btn.setVisible(is_last)

    # ==================================================================
    # Navegación
    # ==================================================================
    def _go_next(self):
        # Validar paso actual antes de avanzar
        if not self._validate_step(self._current_step):
            return

        # Al salir del paso 2, auto-detectar si no se ha hecho
        if self._current_step == 1:
            self._auto_detect_if_empty()

        self._current_step = min(self._current_step + 1, len(_STEP_TITLES) - 1)
        self.stack.setCurrentIndex(self._current_step)
        self._update_step_indicator()

    def _go_back(self):
        self._current_step = max(self._current_step - 1, 0)
        self.stack.setCurrentIndex(self._current_step)
        self._update_step_indicator()

    def _validate_step(self, step: int) -> bool:
        """Valida el paso actual. Retorna True si puede avanzar."""
        if step == 0:
            if not self.id_input.text().strip():
                QMessageBox.warning(self, "Campo requerido", "El ID del proceso es obligatorio.")
                self.id_input.setFocus()
                return False
            if not self.nombre_input.text().strip():
                QMessageBox.warning(self, "Campo requerido", "El nombre del proceso es obligatorio.")
                self.nombre_input.setFocus()
                return False
            if not self.modulo_input.currentText().strip():
                QMessageBox.warning(self, "Campo requerido", "El módulo es obligatorio.")
                self.modulo_input.setFocus()
                return False

        if step == 1:
            sql = self.sql_editor.toPlainText().strip()
            if not sql:
                QMessageBox.warning(self, "SQL vacío", "Pega el SQL de tu proceso antes de continuar.")
                self.sql_editor.setFocus()
                return False
            self._maybe_unwrap_sp_in_editor()

        return True

    def _maybe_unwrap_sp_in_editor(self):
        """Si el usuario pegó un CREATE/ALTER PROCEDURE completo, ofrece convertirlo a DECLARE + cuerpo."""
        sql = self.sql_editor.toPlainText()
        if not SqlParser.is_stored_procedure(sql):
            return
        unwrapped = SqlParser.unwrap_stored_procedure(sql)
        if not unwrapped:
            return
        sp_name, body_sql = unwrapped
        resp = QMessageBox.question(
            self,
            "Stored Procedure detectado",
            f"Pegaste una definición completa de SP ({sp_name}).\n\n"
            "Para que la aplicación pueda parametrizarlo y ejecutarlo sin errores de sintaxis, "
            "se convertirá la cabecera en sentencias DECLARE y se mantendrá el cuerpo.\n\n"
            "¿Convertir ahora?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if resp == QMessageBox.Yes:
            self.sql_editor.setPlainText(body_sql)

    def _load_email_template_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Seleccionar plantilla HTML", "", "Archivos HTML (*.html *.htm);;Todos (*.*)"
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                self.email_template_editor.setPlainText(f.read())
        except Exception as exc:
            QMessageBox.warning(self, "Error al leer archivo", str(exc))

    # ==================================================================
    # Detección automática
    # ==================================================================
    def _on_detect(self):
        """Detecta parámetros y tablas del SQL y rellena los pasos 3 y 4."""
        sql = self.sql_editor.toPlainText()
        if not sql.strip():
            QMessageBox.warning(self, "SQL vacío", "Escribe o pega tu SQL primero.")
            return

        self._maybe_unwrap_sp_in_editor()
        sql = self.sql_editor.toPlainText()

        mode = SqlParser.detect_mode(sql)
        mode_text = {
            "declare": "✅ Modo DECLARE detectado — tus parámetros son @variables SQL nativas.",
            "template": "📋 Modo {{plantilla}} detectado — formato legado con {{VAR}}.",
            "mixed": "⚠️ Modo mixto: tiene DECLARE y {{}}. Se soportan ambos.",
            "none": "ℹ️ No se detectaron parámetros en el SQL.",
        }
        self.mode_label.setText(mode_text.get(mode, ""))

        # Detectar parámetros
        self._detected_params = SqlParser.detect_parameters(sql)
        self._fill_params_table(self._detected_params)

        # Si es modo template, extraer los {{VAR}} como parámetros
        if mode in ("template", "mixed"):
            import re
            template_vars = set(re.findall(r"\{\{\s*(\w+)\s*\}\}", sql))
            existing = {
                self.params_table.item(r, 0).text()
                for r in range(self.params_table.rowCount())
                if self.params_table.item(r, 0)
            }
            for var in sorted(template_vars - existing):
                self._add_param_row_data(var, var.replace("_", " ").title(), "text", "", True, "", True)

        # Detectar tablas
        self._detected_tables = SqlParser.detect_final_tables(sql)
        self._fill_tables_table(self._detected_tables)

        n_params = self.params_table.rowCount()
        n_tables = self.tables_table.rowCount()
        QMessageBox.information(
            self, "Detección completada",
            f"Se detectaron {n_params} parámetro(s) y {n_tables} tabla(s) de resultado.\n\n"
            "Revisa los pasos 3 y 4 para ajustar etiquetas, tipos y nombres de archivo."
        )

    def _auto_detect_if_empty(self):
        """Si los pasos 3 y 4 están vacíos, auto-detectar."""
        if self.params_table.rowCount() == 0 and self.tables_table.rowCount() == 0:
            sql = self.sql_editor.toPlainText()
            if sql.strip():
                mode = SqlParser.detect_mode(sql)
                mode_text = {
                    "declare": "✅ Modo DECLARE",
                    "template": "📋 Modo {{plantilla}}",
                    "mixed": "⚠️ Modo mixto",
                    "none": "ℹ️ Sin parámetros",
                }
                self.mode_label.setText(mode_text.get(mode, ""))

                self._detected_params = SqlParser.detect_parameters(sql)
                self._fill_params_table(self._detected_params)

                if mode in ("template", "mixed"):
                    import re
                    template_vars = set(re.findall(r"\{\{\s*(\w+)\s*\}\}", sql))
                    existing = {
                        self.params_table.item(r, 0).text()
                        for r in range(self.params_table.rowCount())
                        if self.params_table.item(r, 0)
                    }
                    for var in sorted(template_vars - existing):
                        self._add_param_row_data(
                            var, var.replace("_", " ").title(), "text", "", True, "", True
                        )

                self._detected_tables = SqlParser.detect_final_tables(sql)
                self._fill_tables_table(self._detected_tables)

    # ==================================================================
    # Tabla de parámetros
    # ==================================================================
    def _fill_params_table(self, params):
        """Rellena la tabla de parámetros desde la lista detectada."""
        self.params_table.setRowCount(0)
        for p in params:
            self._add_param_row_data(
                name=p.name,
                label=p.suggested_label,
                ui_type=p.suggested_ui_type,
                default=p.default_value or "",
                required=True,
                options="",
                visible=True,
            )

    def _add_param_row(self):
        """Agrega una fila vacía a la tabla de parámetros."""
        self._add_param_row_data("", "", "text", "", True, "", True)

    def _add_param_row_data(
        self, name: str, label: str, ui_type: str,
        default: str, required: bool, options: str, visible: bool,
    ):
        row = self.params_table.rowCount()
        self.params_table.insertRow(row)

        # Col 0: Variable SQL (editable)
        self.params_table.setItem(row, 0, QTableWidgetItem(name))

        # Col 1: Label
        self.params_table.setItem(row, 1, QTableWidgetItem(label))

        # Col 2: Tipo de control (combo)
        type_combo = QComboBox()
        for value, display in _UI_TYPE_OPTIONS:
            type_combo.addItem(display, value)
        # Seleccionar el tipo correcto
        for i in range(type_combo.count()):
            if type_combo.itemData(i) == ui_type:
                type_combo.setCurrentIndex(i)
                break
        self.params_table.setCellWidget(row, 2, type_combo)

        # Col 3: Valor por defecto
        self.params_table.setItem(row, 3, QTableWidgetItem(str(default)))

        # Col 4: Obligatorio (checkbox)
        req_cb = QCheckBox()
        req_cb.setChecked(required)
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setAlignment(Qt.AlignCenter)
        layout.addWidget(req_cb)
        self.params_table.setCellWidget(row, 4, container)

        # Col 5: Opciones (para combo)
        self.params_table.setItem(row, 5, QTableWidgetItem(options))

        # Col 6: Visible (checkbox)
        vis_cb = QCheckBox()
        vis_cb.setChecked(visible)
        container2 = QWidget()
        layout2 = QHBoxLayout(container2)
        layout2.setContentsMargins(0, 0, 0, 0)
        layout2.setAlignment(Qt.AlignCenter)
        layout2.addWidget(vis_cb)
        self.params_table.setCellWidget(row, 6, container2)

    def _del_param_row(self):
        row = self.params_table.currentRow()
        if row >= 0:
            self.params_table.removeRow(row)

    # ==================================================================
    # Tabla de tablas de resultado
    # ==================================================================
    def _fill_tables_table(self, tables):
        """Rellena la tabla de tablas detectadas."""
        self.tables_table.setRowCount(0)
        for t in tables:
            self._add_table_row_data(t.table, t.label, "")

    def _add_table_row(self):
        self._add_table_row_data("##", "", "")

    def _add_table_row_data(self, table: str, label: str, export_name: str):
        row = self.tables_table.rowCount()
        self.tables_table.insertRow(row)
        self.tables_table.setItem(row, 0, QTableWidgetItem(table))
        self.tables_table.setItem(row, 1, QTableWidgetItem(label))
        self.tables_table.setItem(row, 2, QTableWidgetItem(export_name))

    def _del_table_row(self):
        row = self.tables_table.currentRow()
        if row >= 0:
            self.tables_table.removeRow(row)

    # ==================================================================
    # Generar config_json
    # ==================================================================
    def _build_config(self) -> dict:
        """Construye el diccionario de configuración del proceso."""
        config = {
            "name": self.nombre_input.text().strip(),
            "module": self.modulo_input.currentText().strip(),
            "description": self.desc_input.toPlainText().strip(),
        }

        # Parámetros
        parameters = []
        for row in range(self.params_table.rowCount()):
            name_item = self.params_table.item(row, 0)
            label_item = self.params_table.item(row, 1)
            if not name_item or not name_item.text().strip():
                continue

            type_combo = self.params_table.cellWidget(row, 2)
            ui_type = type_combo.currentData() if type_combo else "text"

            default_item = self.params_table.item(row, 3)
            default_val = default_item.text().strip() if default_item else ""

            req_container = self.params_table.cellWidget(row, 4)
            required = True
            if req_container:
                cb = req_container.findChild(QCheckBox)
                if cb:
                    required = cb.isChecked()

            options_item = self.params_table.item(row, 5)
            options_text = options_item.text().strip() if options_item else ""
            options_list = [o.strip() for o in options_text.split(",") if o.strip()] if options_text else []

            vis_container = self.params_table.cellWidget(row, 6)
            visible = True
            if vis_container:
                cb = vis_container.findChild(QCheckBox)
                if cb:
                    visible = cb.isChecked()

            param = {
                "name": name_item.text().strip(),
                "label": label_item.text().strip() if label_item else name_item.text().strip(),
                "type": ui_type,
                "required": required,
                "visible": visible,
            }
            if default_val:
                # Detectar si es "current" o "today" (valores especiales)
                if default_val.lower() in ("current", "today", "today_iso", "now"):
                    param["default"] = default_val.lower()
                else:
                    param["default"] = default_val
            if options_list:
                param["options"] = options_list

            parameters.append(param)
        config["parameters"] = parameters

        # Tablas de resultado
        final_tables = []
        for row in range(self.tables_table.rowCount()):
            table_item = self.tables_table.item(row, 0)
            label_item = self.tables_table.item(row, 1)
            export_item = self.tables_table.item(row, 2)
            if not table_item or not table_item.text().strip():
                continue
            ft = {
                "table": table_item.text().strip(),
                "label": label_item.text().strip() if label_item else table_item.text().strip().lstrip("#"),
            }
            if export_item and export_item.text().strip():
                ft["export_name"] = export_item.text().strip()
            final_tables.append(ft)
        config["final_tables"] = final_tables

        # Opciones de exportación
        config["show_preview"] = self.preview_cb.isChecked()

        if self.excel_cb.isChecked():
            config["export_excel"] = True
            folder = self.excel_folder.input_field.text().strip()
            if folder:
                config["auto_export_folder"] = folder

        if self.csv_cb.isChecked():
            config["export_csv"] = True
            folder = self.csv_folder.input_field.text().strip()
            if folder:
                config["auto_export_csv_folder"] = folder

        if self.email_cb.isChecked():
            config["send_email"] = True
            if self.email_to.text().strip():
                config["email_default_to"] = self.email_to.text().strip()
            if self.email_subject.text().strip():
                config["email_subject"] = self.email_subject.text().strip()

        if self.sftp_cb.isChecked():
            config["send_sftp"] = True
            config["account_type"] = self.sftp_type.currentText()
            if self.sftp_id.text().strip():
                try:
                    config["account_id"] = int(self.sftp_id.text().strip())
                except ValueError:
                    config["account_id"] = self.sftp_id.text().strip()
            if self.sftp_folder.text().strip():
                config["account_folder"] = self.sftp_folder.text().strip()

        if self.pwd_cb.isChecked():
            config["export_password_enabled"] = True
            if self.pwd_input.text():
                config["export_password_default"] = self.pwd_input.text()

        if self.gpg_cb.isChecked():
            config["gpg_encrypt"] = True

        return config

    # ==================================================================
    # Guardar
    # ==================================================================
    def _on_save(self):
        """Valida todos los pasos y guarda el proceso."""
        # Validar pasos previos
        for step in range(len(_STEP_TITLES)):
            if not self._validate_step(step):
                # Ir al paso que falló
                self._current_step = step
                self.stack.setCurrentIndex(step)
                self._update_step_indicator()
                return

        # Confirmar si no hay tablas de resultado (válido para SPs que solo procesan en BD)
        if self.tables_table.rowCount() == 0:
            resp = QMessageBox.question(
                self,
                "Sin tablas de resultado",
                "No definiste tablas de salida en el Paso 4.\n\n"
                "¿Deseas guardar el proceso de todas formas (solo ejecución del SQL/SP sin preview ni exportación)?",
                QMessageBox.Yes | QMessageBox.No,
            )
            if resp != QMessageBox.Yes:
                self._current_step = 3
                self.stack.setCurrentIndex(3)
                self._update_step_indicator()
                return

        config = self._build_config()
        config_json = json.dumps(config, ensure_ascii=False, indent=2)
        sql_text = self.sql_editor.toPlainText()
        email_html = self.email_template_editor.toPlainText().strip() or None

        ok, msg = self._svc.save_process(
            proceso_id=self.id_input.text().strip(),
            nombre=self.nombre_input.text().strip(),
            modulo=self.modulo_input.currentText().strip(),
            descripcion=self.desc_input.toPlainText().strip(),
            config_json=config_json,
            sql_text=sql_text,
            email_template_html=email_html,
            create_sp=True,
        )

        if ok:
            sp_name = self._svc.get_sp_name(self.id_input.text().strip())
            detail = f"\nSP creado/actualizado: {sp_name}" if sp_name else ""
            if msg:
                QMessageBox.warning(self, "Guardado con advertencia", msg)
            else:
                QMessageBox.information(
                    self, "✅  Proceso guardado",
                    f"El proceso se guardó correctamente.{detail}\n\n"
                    "Ya puedes ejecutarlo desde la pantalla principal."
                )
            self.accept()
        else:
            QMessageBox.critical(self, "Error al guardar", msg)

    # ==================================================================
    # Previsualización JSON (modo avanzado)
    # ==================================================================
    def _show_json_preview(self):
        """Muestra el JSON generado para inspección / edición avanzada."""
        config = self._build_config()
        config_json = json.dumps(config, ensure_ascii=False, indent=2)

        dlg = QDialog(self)
        dlg.setWindowTitle("🔧  JSON generado (modo avanzado)")
        dlg.resize(700, 500)

        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(16, 12, 16, 12)

        hint = QLabel(
            "Este es el JSON de configuración que se generará.\n"
            "Puedes editarlo directamente si necesitas opciones avanzadas."
        )
        hint.setStyleSheet("font-size: 12px;")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        editor = QTextEdit()
        editor.setFontFamily("Consolas")
        editor.setFontPointSize(11)
        editor.setPlainText(config_json)
        layout.addWidget(editor, 1)

        btn_row = QHBoxLayout()
        copy_btn = QPushButton("📋  Copiar al portapapeles")
        copy_btn.setObjectName("SecondaryButton")
        copy_btn.clicked.connect(lambda: (
            __import__("PySide6.QtWidgets", fromlist=["QApplication"]).QApplication.clipboard().setText(editor.toPlainText()),
            QMessageBox.information(dlg, "Copiado", "JSON copiado al portapapeles.")
        ))
        btn_row.addWidget(copy_btn)

        apply_btn = QPushButton("💾  Aplicar cambios al wizard")
        apply_btn.setObjectName("PrimaryButton")
        apply_btn.clicked.connect(lambda: self._apply_json_to_wizard(editor.toPlainText(), dlg))
        btn_row.addWidget(apply_btn)

        btn_row.addStretch()

        close_btn = QPushButton("Cerrar")
        close_btn.setObjectName("SecondaryButton")
        close_btn.clicked.connect(dlg.accept)
        btn_row.addWidget(close_btn)

        layout.addLayout(btn_row)
        dlg.exec()

    def _apply_json_to_wizard(self, json_text: str, dlg: QDialog):
        """Aplica un JSON editado manualmente al wizard."""
        try:
            config = json.loads(json_text)
        except json.JSONDecodeError as exc:
            QMessageBox.warning(dlg, "JSON inválido", f"Error: {exc}")
            return

        # Re-poblar el wizard desde el config
        self._populate_from_config(config)
        QMessageBox.information(dlg, "Aplicado", "Los cambios del JSON se aplicaron al wizard.")
        dlg.accept()

    # ==================================================================
    # Poblado desde datos existentes (edición)
    # ==================================================================
    def _populate(self, raw: dict):
        """Pre-rellena el wizard desde un registro existente de APP.PROCESOS."""
        self.id_input.setText(raw.get("proceso_id", ""))
        self.nombre_input.setText(raw.get("nombre", ""))
        self.modulo_input.setCurrentText(raw.get("modulo", ""))
        self.desc_input.setPlainText(raw.get("descripcion", ""))

        sp = raw.get("sp_name") or "—"
        self.sp_label.setText(sp)

        # SQL y Email Template
        self.sql_editor.setPlainText(raw.get("sql_text", ""))
        self.email_template_editor.setPlainText(raw.get("email_template_html", ""))

        # Parsear config_json
        try:
            config = json.loads(raw.get("config_json", "{}"))
        except Exception:
            config = {}

        self._populate_from_config(config)

    def _populate_from_config(self, config: dict):
        """Rellena los pasos 3, 4 y 5 desde un diccionario de configuración."""
        # Paso 3: Parámetros
        self.params_table.setRowCount(0)
        for p in config.get("parameters", []):
            self._add_param_row_data(
                name=p.get("name", ""),
                label=p.get("label", p.get("name", "")),
                ui_type=p.get("type", "text"),
                default=str(p.get("default", "")),
                required=p.get("required", True),
                options=", ".join(p.get("options", [])),
                visible=p.get("visible", True),
            )

        # Paso 4: Tablas
        self.tables_table.setRowCount(0)
        for ft in config.get("final_tables", []):
            self._add_table_row_data(
                table=ft.get("table", ""),
                label=ft.get("label", ""),
                export_name=ft.get("export_name", ""),
            )

        # Paso 5: Exportación
        self.preview_cb.setChecked(config.get("show_preview", True))
        self.excel_cb.setChecked(config.get("export_excel", False))
        if config.get("auto_export_folder"):
            self.excel_folder.input_field.setText(config["auto_export_folder"])
            self.excel_folder.setVisible(True)

        self.csv_cb.setChecked(config.get("export_csv", False))
        if config.get("auto_export_csv_folder"):
            self.csv_folder.input_field.setText(config["auto_export_csv_folder"])
            self.csv_folder.setVisible(True)

        self.email_cb.setChecked(config.get("send_email", False))
        if config.get("email_default_to"):
            self.email_to.setText(config["email_default_to"])
        if config.get("email_subject"):
            self.email_subject.setText(config["email_subject"])
        if config.get("send_email"):
            self.email_group.setVisible(True)

        self.sftp_cb.setChecked(config.get("send_sftp", config.get("send_emblue", False)))
        if config.get("account_type"):
            self.sftp_type.setCurrentText(config["account_type"])
        if config.get("account_id") or config.get("emblue_id_cuenta"):
            self.sftp_id.setText(str(config.get("account_id", config.get("emblue_id_cuenta", ""))))
        if config.get("account_folder") or config.get("emblue_carpeta"):
            self.sftp_folder.setText(config.get("account_folder", config.get("emblue_carpeta", "")))
        if self.sftp_cb.isChecked():
            self.sftp_group.setVisible(True)

        self.pwd_cb.setChecked(config.get("export_password_enabled", False))
        if config.get("export_password_default"):
            self.pwd_input.setText(config["export_password_default"])
            self.pwd_input.setVisible(True)

        self.gpg_cb.setChecked(config.get("gpg_encrypt", False))


# ---------------------------------------------------------------------------
class RegisterExistingSpDialog(QDialog):
    """
    Registro rápido de un Stored Procedure que ya existe en BD.
    Solo pide el nombre del SP, módulo, nombre e ID del proceso, sin consultas pesadas.
    """

    def __init__(self, admin_service, parent=None):
        super().__init__(parent)
        self._svc = admin_service
        self._id_edited_manually = False
        self._name_edited_manually = False

        self.setWindowTitle("⚡  Registrar SP existente")
        self.resize(540, 360)
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        title = QLabel("⚡  Registrar Stored Procedure existente")
        title.setStyleSheet("font-size: 17px; font-weight: 700;")
        root.addWidget(title)

        hint = QLabel(
            "Escribe el nombre del SP que ya existe en SQL Server para registrarlo como proceso.\n"
            "Se ejecutará directo con EXEC sin duplicar objetos en BD."
        )
        hint.setStyleSheet("font-size: 12px;")
        hint.setWordWrap(True)
        root.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(10)
        form.setLabelAlignment(Qt.AlignRight)

        self.sp_input = QLineEdit()
        self.sp_input.setPlaceholderText("ej: CRM.sp_mi_proceso")
        self.sp_input.textChanged.connect(self._on_sp_text_changed)
        form.addRow("Nombre del SP *:", self.sp_input)

        self.modulo_input = QComboBox()
        self.modulo_input.setEditable(True)
        self.modulo_input.addItems(["CMR", "GobiernoDatos", "Modelos", "Riesgos", "Comercial"])
        self.modulo_input.setCurrentText("CMR")
        self.modulo_input.currentTextChanged.connect(self._sync_auto_id)
        form.addRow("Módulo *:", self.modulo_input)

        self.nombre_input = QLineEdit()
        self.nombre_input.setPlaceholderText("Nombre visible en la app")
        self.nombre_input.textEdited.connect(self._on_name_edited)
        self.nombre_input.textChanged.connect(self._sync_auto_id)
        form.addRow("Nombre del proceso *:", self.nombre_input)

        self.id_input = QLineEdit()
        self.id_input.setPlaceholderText("ej: CMR/Mi Proceso")
        self.id_input.textEdited.connect(self._on_id_edited)
        form.addRow("ID del proceso *:", self.id_input)

        self.desc_input = QLineEdit()
        self.desc_input.setPlaceholderText("Descripción breve (opcional)")
        form.addRow("Descripción:", self.desc_input)

        root.addLayout(form)

        self.detect_params_cb = QCheckBox(
            "Detectar parámetros y tablas ## del SP en BD (opcional; desmarcar para registro directo)"
        )
        self.detect_params_cb.setChecked(False)
        root.addWidget(self.detect_params_cb)

        root.addStretch()

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        save_btn = QPushButton("💾  Registrar SP")
        save_btn.setObjectName("PrimaryButton")
        save_btn.clicked.connect(self._on_save)
        btn_row.addWidget(save_btn)

        cancel_btn = QPushButton("Cancelar")
        cancel_btn.setObjectName("SecondaryButton")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)
        root.addLayout(btn_row)

    def _on_name_edited(self):
        self._name_edited_manually = bool(self.nombre_input.text().strip())

    def _on_id_edited(self):
        self._id_edited_manually = bool(self.id_input.text().strip())

    def _on_sp_text_changed(self, text: str):
        sp = text.strip()
        if not sp or self._name_edited_manually:
            return
        short = sp.split(".")[-1].strip("[]")
        pretty = short.replace("sp_", "", 1).replace("_", " ").strip().title() or short
        self.nombre_input.blockSignals(True)
        self.nombre_input.setText(pretty)
        self.nombre_input.blockSignals(False)
        self._sync_auto_id()

    def _sync_auto_id(self):
        if self._id_edited_manually:
            return
        mod = self.modulo_input.currentText().strip()
        nom = self.nombre_input.text().strip()
        if mod and nom:
            self.id_input.blockSignals(True)
            self.id_input.setText(f"{mod}/{nom}")
            self.id_input.blockSignals(False)

    def _on_save(self):
        sp_name = self.sp_input.text().strip()
        modulo = self.modulo_input.currentText().strip()
        nombre = self.nombre_input.text().strip()
        proceso_id = self.id_input.text().strip()
        descripcion = self.desc_input.text().strip()

        if not sp_name:
            QMessageBox.warning(self, "Campo requerido", "Ingresa el nombre del SP.")
            self.sp_input.setFocus()
            return
        if not modulo or not nombre or not proceso_id:
            QMessageBox.warning(self, "Campos requeridos", "Módulo, Nombre e ID son obligatorios.")
            return

        sql_text = f"EXEC {sp_name};"
        parameters = []
        final_tables = []

        if self.detect_params_cb.isChecked() and hasattr(self._svc, "get_sp_info"):
            try:
                ok, info = self._svc.get_sp_info(sp_name)
                if not ok:
                    resp = QMessageBox.question(
                        self,
                        "SP no verificado",
                        f"{info}\n\n¿Deseas registrarlo igualmente como 'EXEC {sp_name};'?",
                        QMessageBox.Yes | QMessageBox.No,
                    )
                    if resp != QMessageBox.Yes:
                        return
                else:
                    sql_text = info.get("exec_sql") or sql_text
                    for p in SqlParser.detect_parameters(sql_text):
                        param_dict = {
                            "name": p.name,
                            "label": p.suggested_label,
                            "type": p.suggested_ui_type,
                            "required": True,
                            "visible": True,
                        }
                        if p.default_value:
                            param_dict["default"] = p.default_value
                        parameters.append(param_dict)

                    definition = info.get("definition") or ""
                    if definition:
                        for t in SqlParser.detect_final_tables(definition):
                            final_tables.append({"table": t.table, "label": t.label})
            except Exception as exc:
                QMessageBox.warning(self, "Aviso", f"No se pudo inspeccionar el SP: {exc}")

        config = {
            "name": nombre,
            "module": modulo,
            "description": descripcion,
            "parameters": parameters,
            "final_tables": final_tables,
            "show_preview": bool(final_tables),
        }

        ok, msg = self._svc.save_process(
            proceso_id=proceso_id,
            nombre=nombre,
            modulo=modulo,
            descripcion=descripcion,
            config_json=json.dumps(config, ensure_ascii=False, indent=2),
            sql_text=sql_text,
            create_sp=False,
            sp_name=sp_name,
        )

        if ok:
            QMessageBox.information(
                self,
                "✅  SP registrado",
                f"Se registró '{nombre}' apuntando a '{sp_name}'.",
            )
            self.accept()
        else:
            QMessageBox.critical(self, "Error al registrar", msg)


# ---------------------------------------------------------------------------
class ScheduleProcessDialog(QDialog):
    """Configura una ejecución automática para un proceso respaldado por SP."""

    FREQUENCIES = [
        "DIARIO",
        "SEMANAL",
        "DIAS_HABILES",
        "FIN_SEMANA",
        "MENSUAL",
        "PRIMER_DIA_MES",
        "ULTIMO_DIA_MES",
        "FECHA_ESPECIFICA",
        "CADA_N_DIAS",
        "CADA_N_HORAS",
    ]

    def __init__(self, admin_service, proceso_id: str, raw_data: dict, parent=None):
        super().__init__(parent)
        self._svc = admin_service
        self._proceso_id = proceso_id
        self._raw = raw_data

        self.setWindowTitle("Programar ejecución automática")
        self.resize(620, 560)
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        title = QLabel("🕑  Programar ejecución automática")
        title.setStyleSheet("font-size: 17px; font-weight: 700;")
        root.addWidget(title)

        hint = QLabel(
            f"Proceso: {self._raw.get('nombre', '')}\n"
            f"SP: {self._raw.get('sp_name', '')}"
        )
        hint.setStyleSheet("font-family: Consolas; font-size: 11px;")
        hint.setTextInteractionFlags(Qt.TextSelectableByMouse)
        root.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(8)

        self.frequency_input = QComboBox()
        self.frequency_input.addItems(self.FREQUENCIES)
        self.frequency_input.currentTextChanged.connect(self._update_fields)
        form.addRow("Frecuencia *:", self.frequency_input)

        self.hours_input = QLineEdit()
        self.hours_input.setPlaceholderText("Ej: 8,12,17")
        form.addRow("Horas *:", self.hours_input)

        self.weekdays_input = QLineEdit()
        self.weekdays_input.setPlaceholderText("LUNES,MIERCOLES,VIERNES")
        form.addRow("Días de semana:", self.weekdays_input)

        self.monthdays_input = QLineEdit()
        self.monthdays_input.setPlaceholderText("Ej: 8,11,16,22,26")
        form.addRow("Días del mes:", self.monthdays_input)

        self.specific_date_input = QLineEdit()
        self.specific_date_input.setPlaceholderText("YYYY-MM-DD")
        form.addRow("Fecha específica:", self.specific_date_input)

        self.start_date_input = QLineEdit()
        self.start_date_input.setPlaceholderText("YYYY-MM-DD (opcional)")
        form.addRow("Fecha inicio:", self.start_date_input)

        self.end_date_input = QLineEdit()
        self.end_date_input.setPlaceholderText("YYYY-MM-DD (opcional)")
        form.addRow("Fecha fin:", self.end_date_input)

        self.interval_input = QSpinBox()
        self.interval_input.setRange(1, 23)
        self.interval_input.setValue(3)
        form.addRow("Intervalo:", self.interval_input)

        self.reference_input = QLineEdit()
        self.reference_input.setPlaceholderText("YYYY-MM-DDTHH:MM:SS")
        form.addRow("Fecha de referencia:", self.reference_input)

        self.order_input = QSpinBox()
        self.order_input.setRange(0, 9999)
        self.order_input.setValue(100)
        form.addRow("Orden de ejecución:", self.order_input)

        self.observation_input = QTextEdit()
        self.observation_input.setMaximumHeight(70)
        self.observation_input.setPlaceholderText("Nota opcional")
        form.addRow("Observación:", self.observation_input)

        root.addLayout(form)

        warning = QLabel(
            "Solo se permiten SP sin parámetros obligatorios sin valor predeterminado.\n"
            "El Job ejecutará la programación en el horario más cercano disponible."
        )
        warning.setStyleSheet("color: #7A7268; font-size: 11px;")
        warning.setWordWrap(True)
        root.addWidget(warning)

        root.addStretch()

        button_row = QHBoxLayout()
        button_row.addStretch()
        save_btn = QPushButton("💾  Registrar programación")
        save_btn.setObjectName("PrimaryButton")
        save_btn.clicked.connect(self._on_save)
        button_row.addWidget(save_btn)
        cancel_btn = QPushButton("Cancelar")
        cancel_btn.setObjectName("SecondaryButton")
        cancel_btn.clicked.connect(self.reject)
        button_row.addWidget(cancel_btn)
        root.addLayout(button_row)

        self._update_fields()

    def _update_fields(self):
        frequency = self.frequency_input.currentText()
        self.weekdays_input.setEnabled(frequency == "SEMANAL")
        self.monthdays_input.setEnabled(frequency == "MENSUAL")
        self.specific_date_input.setEnabled(frequency == "FECHA_ESPECIFICA")
        interval_enabled = frequency in ("CADA_N_DIAS", "CADA_N_HORAS")
        self.interval_input.setEnabled(interval_enabled)
        self.reference_input.setEnabled(interval_enabled)

    def _on_save(self):
        frequency = self.frequency_input.currentText()
        hours = self.hours_input.text().strip()
        weekdays = self.weekdays_input.text().strip().upper() if frequency == "SEMANAL" else ""
        monthdays = self.monthdays_input.text().strip() if frequency == "MENSUAL" else ""
        specific_date = self.specific_date_input.text().strip() if frequency == "FECHA_ESPECIFICA" else ""
        interval = self.interval_input.value() if frequency in ("CADA_N_DIAS", "CADA_N_HORAS") else None
        reference = self.reference_input.text().strip() if interval is not None else ""

        if not hours:
            QMessageBox.warning(self, "Campo requerido", "Ingresa al menos una hora.")
            self.hours_input.setFocus()
            return
        if frequency == "SEMANAL" and not weekdays:
            QMessageBox.warning(self, "Campo requerido", "Ingresa los días de la semana.")
            self.weekdays_input.setFocus()
            return
        if frequency == "MENSUAL" and not monthdays:
            QMessageBox.warning(self, "Campo requerido", "Ingresa los días del mes.")
            self.monthdays_input.setFocus()
            return
        if frequency == "FECHA_ESPECIFICA" and not specific_date:
            QMessageBox.warning(self, "Campo requerido", "Ingresa la fecha específica.")
            self.specific_date_input.setFocus()
            return
        if frequency in ("CADA_N_DIAS", "CADA_N_HORAS") and not reference:
            QMessageBox.warning(self, "Campo requerido", "Ingresa la fecha de referencia.")
            self.reference_input.setFocus()
            return

        ok, message = self._svc.register_scheduled_process(
            proceso_id=self._proceso_id,
            frecuencia=frequency,
            horas=hours,
            dias_semana=weekdays,
            dias_mes=monthdays,
            fecha_especifica=specific_date,
            fecha_inicio=self.start_date_input.text().strip(),
            fecha_fin=self.end_date_input.text().strip(),
            intervalo=interval,
            fecha_referencia=reference,
            orden_ejecucion=self.order_input.value(),
            observacion=self.observation_input.toPlainText().strip(),
        )

        if ok:
            QMessageBox.information(
                self,
                "Programación registrada",
                f"✅ {message}",
            )
            self.accept()
        else:
            QMessageBox.critical(self, "Error al registrar", message)
