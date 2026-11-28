"""
infrastructure.sql_parser
----------------------------
Utilidades para analizar scripts SQL y extraer automáticamente:

  1. Parámetros: líneas DECLARE @VAR TIPO = valor
  2. Tablas de resultado: patrones SELECT ... INTO ##TABLA

Esto permite que el wizard de creación de procesos auto-detecte
parámetros y tablas sin que el usuario tenga que escribir JSON.

Uso:
    from infrastructure.sql_parser import SqlParser

    params = SqlParser.detect_parameters(sql_text)
    # [{"name": "COD_MES", "sql_type": "INT", "default": "202611"}, ...]

    tables = SqlParser.detect_final_tables(sql_text)
    # [{"table": "##EMAIL_SI_TC_WONG", "label": "EMAIL_SI_TC_WONG"}, ...]
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional


# ---------------------------------------------------------------------------
# Resultado de detección de un parámetro DECLARE
# ---------------------------------------------------------------------------
@dataclass
class DetectedParameter:
    """Un parámetro @VAR detectado en una línea DECLARE."""
    name: str                    # nombre sin @, ej: "COD_MES"
    sql_type: str                # tipo SQL original, ej: "INT", "VARCHAR(8)"
    default_value: Optional[str] = None  # valor por defecto como string
    comment: str = ""            # comentario de la misma línea (-- ...)
    line_number: int = 0         # línea donde se encontró
    suggested_ui_type: str = "text"      # tipo de widget sugerido para la UI
    suggested_label: str = ""    # etiqueta sugerida para el formulario


# ---------------------------------------------------------------------------
# Resultado de detección de una tabla ##
# ---------------------------------------------------------------------------
@dataclass
class DetectedTable:
    """Una tabla temporal global ## detectada en un SELECT INTO."""
    table: str           # nombre completo, ej: "##EMAIL_SI_TC_WONG"
    label: str           # nombre limpio para mostrar, ej: "EMAIL_SI_TC_WONG"
    line_number: int = 0


# ---------------------------------------------------------------------------
# Patrones regex
# ---------------------------------------------------------------------------

# DECLARE @nombre TIPO = valor  -- comentario opcional
# Soporta múltiples DECLARE en una línea separados por coma, pero nosotros
# recomendamos un DECLARE por línea para mayor claridad.
_RE_DECLARE = re.compile(
    r"DECLARE\s+"
    r"@(\w+)\s+"                       # @nombre
    r"((?:VARCHAR|NVARCHAR|CHAR|NCHAR)\s*\(\s*\w+\s*\)"  # tipo con tamaño
    r"|INT|BIGINT|SMALLINT|TINYINT"
    r"|DECIMAL\s*\(\s*\d+\s*(?:,\s*\d+\s*)?\)"
    r"|NUMERIC\s*\(\s*\d+\s*(?:,\s*\d+\s*)?\)"
    r"|FLOAT|REAL"
    r"|BIT"
    r"|DATE|DATETIME|DATETIME2|SMALLDATETIME"
    r"|MONEY|SMALLMONEY"
    r"|[\w\(\)\s,]+?"                  # fallback: cualquier tipo
    r")"
    r"(?:\s*=\s*(.+?))?"               # = valor (opcional)
    r"\s*;?\s*(?:--(.*))?$",           # ; y comentario opcionales
    re.IGNORECASE | re.MULTILINE,
)

# SET @nombre = valor  (captura el valor para actualizar defaults)
_RE_SET = re.compile(
    r"^\s*SET\s+@(\w+)\s*=\s*(.+?)\s*(?:--.*)?$",
    re.IGNORECASE | re.MULTILINE,
)

# SELECT ... INTO ##TABLA  o  SELECT ... INTO #TABLA
_RE_INTO_TABLE = re.compile(
    r"INTO\s+(##?\w+)",
    re.IGNORECASE,
)

# Para limpiar comillas de valores por defecto: 'valor' -> valor
_RE_QUOTED = re.compile(r"^'(.*)'$")


# ---------------------------------------------------------------------------
# Heurísticas de tipo SQL → tipo de widget UI
# ---------------------------------------------------------------------------
_TYPE_MAP_EXACT = {
    "DATE":          "date",
    "DATETIME":      "date",
    "DATETIME2":     "date",
    "SMALLDATETIME": "date",
    "BIT":           "checkbox",
    "FLOAT":         "number",
    "REAL":          "number",
    "MONEY":         "number",
    "SMALLMONEY":    "number",
}

_NAME_HINTS_DATE = {"FECHA", "FEC_", "DIA_", "DIA", "DATE", "INICIO", "FIN", "SEMINI"}
_NAME_HINTS_MONTH = {"COD_MES", "MES", "MONTH", "PERIODO", "ANOMES"}


def _infer_ui_type(name: str, sql_type: str) -> str:
    """Infiere el tipo de widget de UI a partir del nombre y tipo SQL."""
    base_type = sql_type.split("(")[0].strip().upper()
    name_upper = name.upper()

    # Coincidencia exacta por tipo SQL
    if base_type in _TYPE_MAP_EXACT:
        return _TYPE_MAP_EXACT[base_type]

    # Tipos numéricos
    if base_type in ("INT", "BIGINT", "SMALLINT", "TINYINT"):
        # Si el nombre sugiere mes → widget de mes
        for hint in _NAME_HINTS_MONTH:
            if hint in name_upper:
                return "month"
        return "number"

    if base_type in ("DECIMAL", "NUMERIC"):
        return "number"

    # VARCHAR/NVARCHAR: depende del nombre
    if base_type in ("VARCHAR", "NVARCHAR", "CHAR", "NCHAR"):
        # Si tiene tamaño 6-8 y nombre sugiere fecha
        for hint in _NAME_HINTS_DATE:
            if hint in name_upper:
                return "date"
        for hint in _NAME_HINTS_MONTH:
            if hint in name_upper:
                return "month"

    return "text"


def _humanize_name(name: str) -> str:
    """Convierte NOMBRE_VARIABLE en una etiqueta legible."""
    # COD_MES → Cod mes, DIA_SEMINI → Dia semini
    return name.replace("_", " ").title()


# ---------------------------------------------------------------------------
# Clase principal
# ---------------------------------------------------------------------------
class SqlParser:
    """Analiza un script SQL para extraer parámetros y tablas."""

    @staticmethod
    def detect_parameters(sql_text: str) -> list[DetectedParameter]:
        """
        Detecta líneas DECLARE @VAR TIPO [= valor] [-- comentario]
        y SET @VAR = valor en el SQL.

        Solo se consideran parámetros las variables que aparecen
        en el BLOQUE INICIAL de DECLAREs (antes de cualquier
        SELECT/INSERT/UPDATE/DELETE/DROP), ya que las variables
        declaradas más abajo suelen ser internas del script.
        """
        params: dict[str, DetectedParameter] = {}
        lines = sql_text.split("\n")

        # Fase 1: extraer DECLAREs del bloque inicial
        past_header = False
        for i, line in enumerate(lines, 1):
            stripped = line.strip()

            # Ignorar líneas vacías y comentarios
            if not stripped or stripped.startswith("--") or stripped.startswith("/*"):
                continue

            # Si encontramos una sentencia que NO es DECLARE/SET, ya salimos
            # del bloque de parámetros
            upper = stripped.upper()
            if not upper.startswith("DECLARE") and not upper.startswith("SET"):
                # Permitir que haya SET intercalados con DECLARE
                if past_header:
                    break
                # Todavía no hemos visto ningún DECLARE: seguir buscando
                # (puede haber comentarios de cabecera)
                if any(kw in upper for kw in (
                    "SELECT", "INSERT", "UPDATE", "DELETE", "DROP",
                    "CREATE", "ALTER", "IF ", "BEGIN", "EXEC",
                )):
                    if past_header:
                        break
                    continue
                continue

            past_header = True

            # Intentar parsear DECLARE
            m = _RE_DECLARE.search(stripped)
            if m:
                name = m.group(1)
                sql_type = m.group(2).strip()
                raw_default = (m.group(3) or "").strip()
                comment = (m.group(4) or "").strip()

                # Limpiar comillas del default
                default = _RE_QUOTED.sub(r"\1", raw_default) if raw_default else None

                params[name] = DetectedParameter(
                    name=name,
                    sql_type=sql_type,
                    default_value=default,
                    comment=comment,
                    line_number=i,
                    suggested_ui_type=_infer_ui_type(name, sql_type),
                    suggested_label=comment if comment else _humanize_name(name),
                )
                continue

            # Intentar parsear SET @VAR = valor (actualizar default si ya existe)
            m_set = _RE_SET.search(stripped)
            if m_set:
                name = m_set.group(1)
                raw_val = m_set.group(2).strip().rstrip(";")
                if name in params and not params[name].default_value:
                    params[name].default_value = _RE_QUOTED.sub(r"\1", raw_val)

        return list(params.values())

    @staticmethod
    def detect_final_tables(sql_text: str) -> list[DetectedTable]:
        """
        Detecta patrones SELECT ... INTO ##TABLA en todo el SQL.
        Solo devuelve tablas temporales globales (##) ya que son las
        que se usan como resultado final.
        """
        seen: set[str] = set()
        tables: list[DetectedTable] = []
        lines = sql_text.split("\n")

        for i, line in enumerate(lines, 1):
            for m in _RE_INTO_TABLE.finditer(line):
                table_name = m.group(1)
                # Solo tablas globales ##
                if not table_name.startswith("##"):
                    continue
                if table_name in seen:
                    continue
                seen.add(table_name)
                # Label: quitar los ## del inicio
                label = table_name.lstrip("#")
                tables.append(DetectedTable(
                    table=table_name,
                    label=label,
                    line_number=i,
                ))

        return tables

    @staticmethod
    def has_declare_params(sql_text: str) -> bool:
        """Retorna True si el SQL tiene al menos un DECLARE @VAR en el bloque inicial."""
        return len(SqlParser.detect_parameters(sql_text)) > 0

    @staticmethod
    def has_template_params(sql_text: str) -> bool:
        """Retorna True si el SQL tiene al menos un {{PARAM}} placeholder."""
        return bool(re.search(r"\{\{\s*\w+\s*\}\}", sql_text))

    @staticmethod
    def detect_mode(sql_text: str) -> str:
        """
        Detecta el modo de parametrización del SQL:
          - 'declare'  : usa DECLARE @VAR (nuevo)
          - 'template' : usa {{VAR}} (legado)
          - 'mixed'    : tiene ambos (caso raro, posible error)
          - 'none'     : no tiene parámetros
        """
        has_declare = SqlParser.has_declare_params(sql_text)
        has_template = SqlParser.has_template_params(sql_text)

        if has_declare and has_template:
            return "mixed"
        if has_declare:
            return "declare"
        if has_template:
            return "template"
        return "none"
