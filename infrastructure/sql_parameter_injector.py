"""
infrastructure.sql_parameter_injector
-----------------------------------------
Motor de inyección de parámetros para scripts SQL con sintaxis DECLARE.

Reemplaza los valores por defecto de las líneas DECLARE @VAR por los
valores proporcionados desde la UI, sin tocar el cuerpo del SQL.

Si el SQL usa el formato legado {{VAR}}, delega al SqlTemplateEngine.

Ejemplo:
    Entrada SQL:
        DECLARE @COD_MES INT = 202611
        SELECT * FROM TABLA WHERE COD_MES = @COD_MES

    Con params = {"COD_MES": "202612"}

    Salida SQL:
        DECLARE @COD_MES INT = 202612
        SELECT * FROM TABLA WHERE COD_MES = @COD_MES

Uso:
    injector = SqlParameterInjector(template_engine_fallback)
    rendered = injector.render(sql_text, params)
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Optional

from core.interfaces import ISqlTemplateEngine
from infrastructure.sql_parser import SqlParser


# Patrón para encontrar y reemplazar el valor en una línea DECLARE
# DECLARE @nombre TIPO = valor_viejo  -- comentario
_RE_DECLARE_LINE = re.compile(
    r"(DECLARE\s+@(\w+)\s+[\w\s\(\),]+?)"  # Grupo 1: todo hasta antes del =
    r"(\s*=\s*)"                             # Grupo 3: el = con espacios
    r"(.+?)"                                 # Grupo 4: valor actual
    r"(\s*;?\s*(?:--.*)?)$",                 # Grupo 5: ; y comentario al final
    re.IGNORECASE,
)

# Mismo patrón pero sin valor (DECLARE sin = ) para inyectar uno
_RE_DECLARE_NO_DEFAULT = re.compile(
    r"(DECLARE\s+@(\w+)\s+[\w\s\(\),]+?)"   # todo el DECLARE sin =
    r"(\s*;?\s*(?:--.*)?)$",                  # ;, comentario o fin de línea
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
            # Modo legado puro: delegar
            if self._template:
                return self._template.render(sql_text, params)
            raise RuntimeError(
                "El SQL usa {{}} pero no hay SqlTemplateEngine configurado."
            )

        if mode == "none":
            # Sin parámetros: devolver tal cual
            return sql_text

        # Modo 'declare' o 'mixed': inyectar en las líneas DECLARE
        result = self._inject_declares(sql_text, params)

        # Si es mixed, además reemplazar {{VAR}} remanentes
        if mode == "mixed" and self._template:
            result = self._template.render(result, params)

        return result

    def _inject_declares(self, sql_text: str, params: dict[str, Any]) -> str:
        """Recorre línea por línea y reemplaza valores en las DECLARE."""
        lines = sql_text.split("\n")
        result_lines: list[str] = []

        for line in lines:
            new_line = self._try_inject_line(line, params)
            result_lines.append(new_line)

        return "\n".join(result_lines)

    def _try_inject_line(self, line: str, params: dict[str, Any]) -> str:
        """Intenta inyectar un valor de params en una línea DECLARE."""
        stripped = line.strip()
        if not stripped.upper().startswith("DECLARE"):
            return line

        # Intentar con patrón que tiene = valor
        m = _RE_DECLARE_LINE.match(stripped)
        if m:
            var_name = m.group(2)
            if var_name not in params:
                return line  # No hay valor para esta variable

            value = params[var_name]
            if value is None:
                return line

            formatted = self._format_value(value, stripped)

            # Reconstruir la línea preservando indentación original
            indent = line[:len(line) - len(line.lstrip())]
            prefix = m.group(1)   # DECLARE @VAR TIPO
            equals = m.group(3)   # = (con espacios)
            suffix = m.group(5)   # comentario

            return f"{indent}{prefix}{equals}{formatted}{suffix}"

        # Intentar con DECLARE sin = (añadir el valor)
        m2 = _RE_DECLARE_NO_DEFAULT.match(stripped)
        if m2:
            var_name = m2.group(2)
            if var_name not in params:
                return line

            value = params[var_name]
            if value is None:
                return line

            formatted = self._format_value(value, stripped)
            indent = line[:len(line) - len(line.lstrip())]
            prefix = m2.group(1)
            suffix = m2.group(3)

            return f"{indent}{prefix} = {formatted}{suffix}"

        return line

    @staticmethod
    def _format_value(value: Any, declare_line: str) -> str:
        """
        Formatea un valor de Python a su representación SQL,
        usando el contexto de la línea DECLARE para decidir
        si necesita comillas o no.
        """
        # Detectar si el tipo es string (VARCHAR, NVARCHAR, CHAR, etc.)
        upper_line = declare_line.upper()
        is_string_type = any(
            t in upper_line
            for t in ("VARCHAR", "NVARCHAR", "CHAR", "NCHAR")
        )

        # Fechas Python → formato yyyyMMdd
        if isinstance(value, (date, datetime)):
            formatted = value.strftime("%Y%m%d")
            return f"'{formatted}'" if is_string_type else formatted

        if isinstance(value, bool):
            return "1" if value else "0"

        if isinstance(value, str):
            # Si viene como fecha ISO (YYYY-MM-DD), convertir a YYYYMMDD
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                value = value.replace("-", "")

            # Si viene como mes (YYYY-MM), convertir a YYYYMM
            if re.fullmatch(r"\d{4}-\d{2}", value):
                value = value.replace("-", "")

            if is_string_type:
                return f"'{value}'"
            return value

        if isinstance(value, (int, float)):
            if is_string_type:
                return f"'{value}'"
            return str(value)

        # Fallback
        if is_string_type:
            return f"'{value}'"
        return str(value)
