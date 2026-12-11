"""
infrastructure.sql_parameter_injector
-----------------------------------------
Motor de inyección de parámetros para scripts SQL con sintaxis DECLARE.

Reemplaza los valores por defecto de las líneas DECLARE @VAR por los
valores proporcionados desde la UI, sin tocar el cuerpo del SQL.
Soporta:
  - DECLARE @VAR TIPO = valor
  - DECLARE @VAR AS TIPO = valor
  - DECLARE @VAR TIPO (sin valor inicial)
  - Múltiples variables en un solo DECLARE (@A INT = 1, @B DATE = '20261201')
  - Fallback al formato legado {{VAR}}
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Optional

from core.interfaces import ISqlTemplateEngine
from infrastructure.sql_parser import SqlParser, split_top_level_commas


_RE_SINGLE_DECLARE_ITEM = re.compile(
    r"^@(\w+)\s+"
    r"(?:(AS)\s+)?"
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
    r"\s*(;)?\s*$",
    re.IGNORECASE,
)


class SqlParameterInjector(ISqlTemplateEngine):
    """
    Motor híbrido de inyección de parámetros.

    - Si el SQL tiene DECLARE @VAR: reemplaza los valores en las líneas DECLARE.
    - Si el SQL tiene {{VAR}}: delega al SqlTemplateEngine clásico.
    - Si tiene ambos (mixed): usa DECLARE y además reemplaza {{VAR}} remanentes.
    """

    def __init__(self, template_fallback: Optional[ISqlTemplateEngine] = None):
        self._template = template_fallback

    def render(self, sql_text: str, params: dict[str, Any]) -> str:
        mode = SqlParser.detect_mode(sql_text)

        if mode == "template":
            if self._template:
                return self._template.render(sql_text, params)
            raise RuntimeError(
                "El SQL usa {{}} pero no hay SqlTemplateEngine configurado."
            )

        if mode == "none":
            return sql_text

        result = self._inject_declares(sql_text, params)

        if mode == "mixed" and self._template:
            result = self._template.render(result, params)

        return result

    def _inject_declares(self, sql_text: str, params: dict[str, Any]) -> str:
        """Recorre línea por línea y reemplaza valores en las DECLARE."""
        lines = sql_text.split("\n")
        result_lines: list[str] = []

        for line in lines:
            result_lines.append(self._try_inject_line(line, params))

        return "\n".join(result_lines)

    def _try_inject_line(self, line: str, params: dict[str, Any]) -> str:
        """Intenta inyectar valores de params en una línea DECLARE (simple o múltiple)."""
        stripped = line.strip()
        upper = stripped.upper()
        if not (upper.startswith("DECLARE ") or upper.startswith("DECLARE\t")):
            return line

        indent = line[: len(line) - len(line.lstrip())]

        body_part = stripped[len("DECLARE"):].strip()
        comment = ""
        in_q = False
        for idx in range(len(body_part) - 1):
            if body_part[idx] == "'":
                in_q = not in_q
            elif not in_q and body_part[idx : idx + 2] == "--":
                comment = " " + body_part[idx:].strip()
                body_part = body_part[:idx].strip()
                break

        has_semicolon = body_part.endswith(";")
        if has_semicolon:
            body_part = body_part[:-1].strip()

        chunks = split_top_level_commas(body_part)
        if not chunks:
            return line

        rebuilt_chunks: list[str] = []
        changed = False

        for chunk in chunks:
            m = _RE_SINGLE_DECLARE_ITEM.match(chunk.strip())
            if not m:
                rebuilt_chunks.append(chunk.strip())
                continue

            var_name = m.group(1)
            as_kw = (m.group(2) + " ") if m.group(2) else ""
            sql_type = m.group(3).strip()

            if var_name not in params or params[var_name] is None:
                rebuilt_chunks.append(chunk.strip())
                continue

            formatted = self._format_value(params[var_name], sql_type)
            rebuilt_chunks.append(f"@{var_name} {as_kw}{sql_type} = {formatted}")
            changed = True

        if not changed:
            return line

        semi = ";" if has_semicolon else ""
        return f"{indent}DECLARE {', '.join(rebuilt_chunks)}{semi}{comment}"

    @staticmethod
    def _format_value(value: Any, sql_type: str) -> str:
        """
        Formatea un valor de Python a su representación SQL usando el tipo
        de la variable DECLARE para decidir si lleva comillas.
        """
        upper_type = sql_type.upper()
        is_string_type = any(
            t in upper_type
            for t in ("VARCHAR", "NVARCHAR", "CHAR", "NCHAR", "DATE", "TIME")
        )

        if isinstance(value, (date, datetime)):
            formatted = value.strftime("%Y%m%d")
            return f"'{formatted}'" if is_string_type else formatted

        if isinstance(value, bool):
            return "1" if value else "0"

        if isinstance(value, str):
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                value = value.replace("-", "")
            elif re.fullmatch(r"\d{4}-\d{2}", value):
                value = value.replace("-", "")

            if is_string_type:
                escaped = value.replace("'", "''")
                return f"'{escaped}'"
            return value

        if isinstance(value, (int, float)):
            if is_string_type:
                return f"'{value}'"
            return str(value)

        if is_string_type:
            escaped = str(value).replace("'", "''")
            return f"'{escaped}'"
        return str(value)
