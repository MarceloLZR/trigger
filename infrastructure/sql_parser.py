"""
infrastructure.sql_parser
----------------------------
Utilidades para analizar scripts SQL y extraer automáticamente:

  1. Parámetros: líneas DECLARE @VAR [AS] TIPO [= valor]
     (incluyendo múltiples variables en una línea, comentarios /* */,
      SET NOCOUNT ON previo, o cabeceras CREATE PROCEDURE).
  2. Tablas de resultado: patrones SELECT ... INTO ##TABLA o SCHEMA.TABLA.

Esto permite que el wizard de creación de procesos auto-detecte
parámetros y tablas sin que el usuario tenga que escribir JSON.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional


@dataclass
class DetectedParameter:
    """Un parámetro @VAR detectado en una línea DECLARE."""
    name: str
    sql_type: str
    default_value: Optional[str] = None
    comment: str = ""
    line_number: int = 0
    suggested_ui_type: str = "text"
    suggested_label: str = ""


@dataclass
class DetectedTable:
    """Una tabla de resultado detectada en un SELECT INTO."""
    table: str
    label: str
    line_number: int = 0


# ---------------------------------------------------------------------------
# Patrones regex
# ---------------------------------------------------------------------------

# Declara una sola variable (sin la palabra clave DECLARE):
#   @nombre [AS] TIPO [= valor] [-- comentario]
_RE_SINGLE_VAR = re.compile(
    r"^@(\w+)\s+"
    r"(?:AS\s+)?"
    r"("
    r"(?:VARCHAR|NVARCHAR|CHAR|NCHAR|VARBINARY|BINARY)\s*\(\s*(?:\w+|\d+)\s*\)"
    r"|DECIMAL\s*\(\s*\d+\s*(?:,\s*\d+\s*)?\)"
    r"|NUMERIC\s*\(\s*\d+\s*(?:,\s*\d+\s*)?\)"
    r"|DATETIME2\s*(?:\(\s*\d+\s*\))?"
    r"|INT|BIGINT|SMALLINT|TINYINT|FLOAT|REAL|BIT"
    r"|DATE|DATETIME|SMALLDATETIME|TIME|MONEY|SMALLMONEY|UNIQUEIDENTIFIER"
    r"|[\w\[\]\(\)\s,]+?"
    r")"
    r"(?:\s*=\s*(.+?))?"
    r"\s*;?\s*(?:--(.*))?$",
    re.IGNORECASE,
)

# SET @nombre = valor
_RE_SET_VAR = re.compile(
    r"^\s*SET\s+@(\w+)\s*=\s*(.+?)\s*;?\s*(?:--.*)?$",
    re.IGNORECASE,
)

# SELECT ... INTO <tabla> (captura ##tabla, #tabla o schema.tabla)
# Evita coincidir con INSERT INTO ...
_RE_SELECT_INTO = re.compile(
    r"(?<!INSERT\s)\bINTO\s+(##?\w+|\[?\w+\]?\.\[?\w+\]?)",
    re.IGNORECASE,
)

# Cabecera de procedimiento almacenado:
# CREATE [OR ALTER] PROCEDURE|PROC [schema.]name ... AS ...
_RE_CREATE_PROC = re.compile(
    r"^\s*(?:CREATE\s+(?:OR\s+ALTER\s+)?|ALTER\s+)PROC(?:EDURE)?\s+"
    r"([\[\]\w\.]+)\s*(.*?)"
    r"(?<![A-Za-z0-9_])AS(?=\s*(?:--[^\n]*)?(?:\r?\n|\b(?:BEGIN|SET|DECLARE|SELECT|WITH|IF|DROP|CREATE|INSERT|UPDATE|DELETE|TRUNCATE|EXEC|EXECUTE|PRINT|MERGE)\b))"
    r"(.*)$",
    re.IGNORECASE | re.DOTALL,
)

_RE_QUOTED = re.compile(r"^N?'(.*)'$", re.DOTALL)


# ---------------------------------------------------------------------------
# Heurísticas de tipo SQL -> tipo de widget UI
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
    clean_type = re.sub(r"^\s*AS\s+", "", sql_type, flags=re.IGNORECASE).strip()
    base_type = clean_type.split("(")[0].strip().strip("[]").upper()
    name_upper = name.upper()

    if base_type in _TYPE_MAP_EXACT:
        return _TYPE_MAP_EXACT[base_type]

    if base_type in ("INT", "BIGINT", "SMALLINT", "TINYINT"):
        for hint in _NAME_HINTS_MONTH:
            if hint in name_upper:
                return "month"
        return "number"

    if base_type in ("DECIMAL", "NUMERIC"):
        return "number"

    if base_type in ("VARCHAR", "NVARCHAR", "CHAR", "NCHAR"):
        for hint in _NAME_HINTS_DATE:
            if hint in name_upper:
                return "date"
        for hint in _NAME_HINTS_MONTH:
            if hint in name_upper:
                return "month"

    return "text"


def _humanize_name(name: str) -> str:
    return name.replace("_", " ").title()


def split_top_level_commas(text: str) -> list[str]:
    """Divide `text` por comas fuera de paréntesis y comillas simples."""
    parts: list[str] = []
    current: list[str] = []
    depth = 0
    in_quote = False
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "'":
            current.append(ch)
            if in_quote and i + 1 < len(text) and text[i + 1] == "'":
                current.append(text[i + 1])
                i += 1
            else:
                in_quote = not in_quote
        elif not in_quote:
            if ch == "(":
                depth += 1
                current.append(ch)
            elif ch == ")":
                depth = max(0, depth - 1)
                current.append(ch)
            elif ch == "," and depth == 0:
                part = "".join(current).strip()
                if part:
                    parts.append(part)
                current = []
                i += 1
                continue
            else:
                current.append(ch)
        else:
            current.append(ch)
        i += 1

    tail = "".join(current).strip()
    if tail:
        parts.append(tail)
    return parts


def _strip_comments_from_header(text: str) -> str:
    """Elimina comentarios -- y /* */ manteniendo saltos de línea básicos."""
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.DOTALL)
    text = re.sub(r"--[^\n]*", "", text)
    return text


def _strip_quotes(raw_default: str) -> str:
    val = raw_default.strip().rstrip(";").strip()
    if val.upper() == "NULL":
        return ""
    m = _RE_QUOTED.match(val)
    return m.group(1) if m else val


# ---------------------------------------------------------------------------
# Clase principal
# ---------------------------------------------------------------------------
class SqlParser:
    """Analiza un script SQL para extraer parámetros, tablas y SPs."""

    @staticmethod
    def is_stored_procedure(sql_text: str) -> bool:
        """Retorna True si el script comienza con CREATE/ALTER PROCEDURE."""
        cleaned = _strip_comments_from_header(sql_text).lstrip()
        return bool(
            re.match(
                r"^(?:CREATE\s+(?:OR\s+ALTER\s+)?|ALTER\s+)PROC(?:EDURE)?\b",
                cleaned,
                re.IGNORECASE,
            )
        )

    @staticmethod
    def unwrap_stored_procedure(sql_text: str) -> Optional[tuple[str, str]]:
        """
        Si `sql_text` es un CREATE/ALTER PROCEDURE completo, devuelve
        `(sp_name, unwrapped_sql)` con los parámetros convertidos a DECLARE
        y el cuerpo del SP listo para ejecutarse. Si no es un SP, retorna None.
        """
        m_start = re.search(
            r"(?:CREATE\s+(?:OR\s+ALTER\s+)?|ALTER\s+)PROC(?:EDURE)?\b",
            sql_text,
            re.IGNORECASE,
        )
        if not m_start:
            return None

        prefix = _strip_comments_from_header(sql_text[: m_start.start()]).strip()
        for line in prefix.splitlines():
            u = line.strip().upper()
            if u and not u.startswith(("USE ", "SET ", "GO")):
                return None

        m = _RE_CREATE_PROC.match(sql_text[m_start.start() :])
        if not m:
            return None

        sp_name = m.group(1).strip()
        raw_params = m.group(2).strip()
        raw_body = m.group(3).strip()

        if raw_params.startswith("(") and raw_params.endswith(")"):
            raw_params = raw_params[1:-1].strip()

        clean_params = _strip_comments_from_header(raw_params)
        declare_lines: list[str] = []
        for item in split_top_level_commas(clean_params):
            item_clean = re.sub(r"\s+(?:OUT(?:PUT)?|READONLY)\s*$", "", item.strip(), flags=re.IGNORECASE)
            if item_clean.startswith("@"):
                declare_lines.append(f"DECLARE {item_clean}")

        body = raw_body
        m_begin = re.match(r"^\s*BEGIN\b(.*)\bEND\s*;?\s*(?:GO\s*)?$", body, re.IGNORECASE | re.DOTALL)
        if m_begin:
            body = m_begin.group(1).strip()
        body = re.sub(r"^\s*SET\s+NOCOUNT\s+ON\s*;?\s*\n?", "", body, flags=re.IGNORECASE)

        parts: list[str] = []
        if declare_lines:
            parts.append("\n".join(declare_lines))
        if body:
            parts.append(body.strip())

        return sp_name, "\n\n".join(parts)

    @staticmethod
    def detect_parameters(sql_text: str) -> list[DetectedParameter]:
        """
        Detecta parámetros DECLARE @VAR [AS] TIPO [= valor] [-- comentario]
        (incluyendo múltiples declaraciones separadas por coma) y SET @VAR = valor
        en el bloque inicial del script.

        Si el script es un CREATE/ALTER PROCEDURE completo, también extrae
        los parámetros de la firma del SP.
        """
        if SqlParser.is_stored_procedure(sql_text):
            unwrapped = SqlParser.unwrap_stored_procedure(sql_text)
            if unwrapped:
                sql_text = unwrapped[1]

        params: dict[str, DetectedParameter] = {}
        lines = sql_text.split("\n")

        past_declare = False
        in_block_comment = False

        for i, line in enumerate(lines, 1):
            stripped = line.strip()

            if in_block_comment:
                if "*/" in stripped:
                    in_block_comment = False
                    stripped = stripped.split("*/", 1)[1].strip()
                else:
                    continue

            if stripped.startswith("/*"):
                if "*/" in stripped:
                    stripped = stripped.split("*/", 1)[1].strip()
                else:
                    in_block_comment = True
                    continue

            if not stripped or stripped.startswith("--"):
                continue

            upper = stripped.upper()

            if upper in ("GO", ";") or upper.startswith("USE "):
                continue

            if upper.startswith("SET "):
                m_set = _RE_SET_VAR.match(stripped)
                if m_set:
                    name = m_set.group(1)
                    raw_val = m_set.group(2).strip()
                    if name in params and params[name].default_value in (None, ""):
                        params[name].default_value = _strip_quotes(raw_val)
                    continue
                continue

            if upper.startswith("DECLARE ") or upper.startswith("DECLARE\t"):
                past_declare = True
                line_comment = ""
                body_part = stripped[len("DECLARE"):].strip()
                in_q = False
                for idx in range(len(body_part) - 1):
                    if body_part[idx] == "'":
                        in_q = not in_q
                    elif not in_q and body_part[idx:idx + 2] == "--":
                        line_comment = body_part[idx + 2:].strip()
                        body_part = body_part[:idx].strip()
                        break

                for chunk in split_top_level_commas(body_part):
                    m = _RE_SINGLE_VAR.match(chunk.strip())
                    if not m:
                        continue
                    name = m.group(1)
                    sql_type = m.group(2).strip()
                    raw_default = (m.group(3) or "").strip()
                    comment = (m.group(4) or "").strip() or line_comment
                    default = _strip_quotes(raw_default) if raw_default else None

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

            if past_declare:
                break

            if any(
                upper.startswith(kw) or f" {kw}" in upper
                for kw in (
                    "SELECT", "INSERT", "UPDATE", "DELETE", "DROP",
                    "CREATE", "ALTER", "IF ", "BEGIN", "EXEC", "WITH",
                )
            ):
                break

        return list(params.values())

    @staticmethod
    def detect_final_tables(sql_text: str) -> list[DetectedTable]:
        """
        Detecta tablas de salida generadas con SELECT ... INTO:
          - Tablas temporales globales (##TABLA)
          - Tablas físicas con schema (SCHEMA.TABLA) si no son #locales

        Ignora tablas temporales locales (#TABLA) e INSERT INTO.
        """
        seen: set[str] = set()
        tables: list[DetectedTable] = []
        lines = sql_text.split("\n")

        for i, line in enumerate(lines, 1):
            stripped = line.strip()
            if stripped.startswith("--"):
                continue
            if re.match(r"^\s*INSERT\s+INTO\b", line, re.IGNORECASE):
                continue

            for m in _RE_SELECT_INTO.finditer(line):
                table_name = m.group(1).strip()
                if table_name.startswith("#") and not table_name.startswith("##"):
                    continue
                if table_name in seen:
                    continue
                seen.add(table_name)
                label = table_name.lstrip("#").replace("[", "").replace("]", "")
                if "." in label:
                    label = label.split(".", 1)[1]
                tables.append(DetectedTable(
                    table=table_name,
                    label=label,
                    line_number=i,
                ))

        return tables

    @staticmethod
    def has_declare_params(sql_text: str) -> bool:
        return len(SqlParser.detect_parameters(sql_text)) > 0

    @staticmethod
    def has_template_params(sql_text: str) -> bool:
        return bool(re.search(r"\{\{\s*\w+\s*\}\}", sql_text))

    @staticmethod
    def detect_mode(sql_text: str) -> str:
        """
        Detecta el modo de parametrización del SQL:
          - 'declare'  : usa DECLARE @VAR (nuevo)
          - 'template' : usa {{VAR}} (legado)
          - 'mixed'    : tiene ambos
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
