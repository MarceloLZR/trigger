"""
application.process_admin_service
------------------------------------
Servicio de administración de procesos: crear, editar, activar/desactivar
y consultar historial. Valida la estructura del JSON antes de persistir.

Uso:
    svc = ProcessAdminService(db_repo)
    ok, msg = svc.save_process(proceso_id, nombre, modulo, desc, config_json, sql_text, usuario)
    registros = svc.list_all()
    historia  = svc.get_history("CMR/Genera Base SMS PPFF")
"""
from __future__ import annotations

import json
import re
from typing import Optional


# Campos obligatorios que debe tener el JSON de configuración de un proceso
_REQUIRED_CONFIG_FIELDS = {"parameters", "final_tables"}

# Caracteres inválidos para proceso_id (solo letras, números, /, _ y espacio)
_VALID_ID_RE = re.compile(r"^[\w\s/\-\.]+$", re.UNICODE)


class ProcessAdminService:
    """
    Servicio de aplicación para administrar procesos almacenados en BD.

    Parámetros
    ----------
    db_repo : DbProcessRepository
        Repositorio de procesos en SQL Server.
    """

    def __init__(self, db_repo):
        self._repo = db_repo

    # ------------------------------------------------------------------
    # Guardar (crear o actualizar)
    # ------------------------------------------------------------------
    def save_process(
        self,
        proceso_id: str,
        nombre: str,
        modulo: str,
        descripcion: str,
        config_json: str,
        sql_text: str,
        usuario: Optional[str] = None,
        email_template_html: Optional[str] = None,
        create_sp: bool = True,
        sp_name: Optional[str] = None,
    ) -> tuple[bool, str]:
        """
        Valida y guarda un proceso en la BD.
        Si create_sp=True (por defecto), crea o actualiza el SP asociado.
        Si create_sp=False y se pasa `sp_name`, registra ese SP existente sin crear uno nuevo.

        Retorna (True, "") si todo fue bien, o (False, "mensaje de error") si no.
        """
        # --- Validaciones ---
        proceso_id = proceso_id.strip()
        nombre = nombre.strip()
        modulo = modulo.strip()

        if not proceso_id:
            return False, "El ID del proceso no puede estar vacío."
        if not _VALID_ID_RE.match(proceso_id):
            return False, "El ID del proceso solo puede contener letras, números, '/', '-', '_' y espacios."
        if not nombre:
            return False, "El nombre del proceso no puede estar vacío."
        if not modulo:
            return False, "El módulo no puede estar vacío."
        if not sql_text.strip():
            return False, "El SQL del proceso no puede estar vacío."

        # Validar que config_json sea JSON válido
        try:
            config = json.loads(config_json)
        except json.JSONDecodeError as exc:
            return False, f"El JSON de configuración no es válido: {exc}"

        # Verificar campos obligatorios
        missing = _REQUIRED_CONFIG_FIELDS - set(config.keys())
        if missing:
            return False, (
                f"El JSON de configuración debe incluir: {', '.join(sorted(missing))}.\n"
                "Consulta un proceso existente como referencia."
            )

        # Garantizar que name/module en el JSON coincidan con los campos del formulario
        config["name"] = nombre
        config["module"] = modulo
        config["description"] = descripcion
        config_json_final = json.dumps(config, ensure_ascii=False, indent=2)

        # Generar o conservar nombre del SP
        resolved_sp_name = (
            self._repo.generate_sp_name(proceso_id)
            if create_sp
            else (sp_name.strip() if sp_name and sp_name.strip() else None)
        )

        try:
            self._repo.save(
                proceso_id=proceso_id,
                nombre=nombre,
                modulo=modulo,
                descripcion=descripcion,
                config_json=config_json_final,
                sql_text=sql_text,
                usuario=usuario,
                sp_name=resolved_sp_name,
                email_template_html=email_template_html or None,
            )
        except Exception as exc:
            return False, f"Error al guardar en la base de datos: {exc}"

        # Crear o actualizar el SP en BD
        if create_sp:
            try:
                self._repo.create_or_alter_sp(proceso_id, sql_text)
            except Exception as exc:
                # No es fatal: el proceso quedó guardado, solo avisamos
                return True, f"Proceso guardado, pero error al crear SP: {exc}"

        return True, ""

    # ------------------------------------------------------------------
    # Activar / desactivar
    # ------------------------------------------------------------------
    def set_active(self, proceso_id: str, activo: bool, usuario: Optional[str] = None) -> tuple[bool, str]:
        try:
            self._repo.set_active(proceso_id, activo, usuario)
            estado = "activado" if activo else "desactivado"
            return True, f"Proceso {estado} correctamente."
        except Exception as exc:
            return False, f"Error al cambiar estado: {exc}"

    # ------------------------------------------------------------------
    # Consultas
    # ------------------------------------------------------------------
    def list_all(self) -> list[dict]:
        """Lista todos los procesos (activos e inactivos) con metadata de auditoría."""
        return self._repo.get_all_with_status()

    def get_raw(self, proceso_id: str) -> Optional[dict]:
        """Devuelve el registro completo de un proceso para edición."""
        return self._repo.get_raw(proceso_id)

    def get_history(self, proceso_id: str) -> list[dict]:
        """Devuelve el historial de versiones de un proceso."""
        return self._repo.get_history(proceso_id)

    # ------------------------------------------------------------------
    # Migrar procesos existentes a SPs
    # ------------------------------------------------------------------
    def generate_all_sps(self) -> tuple[int, list[str]]:
        """
        Genera SPs para todos los procesos activos que aún no tienen sp_name.
        Retorna (n_creados, lista_de_errores).
        """
        return self._repo.generate_all_sps()

    def sync_from_sp(self, proceso_id: str, usuario: Optional[str] = None) -> tuple[bool, str]:
        """
        Sincroniza sql_text desde el SP actual en BD (editado en SSMS).
        Retorna (True, nuevo_sql) o (False, mensaje_error).
        """
        return self._repo.sync_from_sp(proceso_id, usuario)

    def get_sp_name(self, proceso_id: str) -> str:
        """Devuelve el nombre del SP asociado al proceso."""
        return self._repo.generate_sp_name(proceso_id)

    def list_existing_sps(self) -> list[str]:
        """Lista los Stored Procedures existentes en la BD."""
        return self._repo.list_existing_sps()

    def get_sp_info(self, sp_name: str) -> tuple[bool, dict | str]:
        """Obtiene parámetros y SQL de un SP existente en la BD."""
        return self._repo.get_sp_info(sp_name)

    def register_scheduled_process(
        self,
        proceso_id: str,
        frecuencia: str,
        horas: str,
        dias_semana: str = "",
        dias_mes: str = "",
        fecha_especifica: str = "",
        fecha_inicio: str = "",
        fecha_fin: str = "",
        intervalo: Optional[int] = None,
        fecha_referencia: str = "",
        orden_ejecucion: int = 100,
        observacion: str = "",
        usuario: Optional[str] = None,
    ) -> tuple[bool, str]:
        """Registra una programación horaria mediante AUT.SP_REGISTRAR_PROCESO."""
        raw = self._repo.get_raw(proceso_id)
        if raw is None:
            return False, f"No se encontró el proceso '{proceso_id}'."

        sp_name = (raw.get("sp_name") or "").strip()
        if not sp_name:
            return False, "El proceso no tiene un SP asociado."

        if "." not in sp_name:
            return False, f"El SP '{sp_name}' debe incluir su esquema, por ejemplo CRM.SP_PROCESO."

        try:
            config = json.loads(raw.get("config_json") or "{}")
        except json.JSONDecodeError:
            config = {}

        required_params = [
            p.get("name") or p.get("label") or "?"
            for p in config.get("parameters", [])
            if p.get("required", True) and p.get("default") in (None, "")
        ]
        if required_params:
            return False, (
                "Este proceso requiere parámetros manuales y no puede registrarse "
                "para ejecución automática sin intervención:\n"
                + ", ".join(required_params)
            )

        if frecuencia not in {
            "DIARIO", "SEMANAL", "DIAS_HABILES", "FIN_SEMANA",
            "MENSUAL", "PRIMER_DIA_MES", "ULTIMO_DIA_MES",
            "FECHA_ESPECIFICA", "CADA_N_DIAS", "CADA_N_HORAS",
        }:
            return False, "La frecuencia seleccionada no es válida."

        hours = [h.strip() for h in horas.split(",") if h.strip()]
        if not hours:
            return False, "Debes indicar al menos una hora."
        if any(not h.isdigit() or not 0 <= int(h) <= 23 for h in hours):
            return False, "Las horas deben ser enteros separados por comas entre 0 y 23."
        normalized_hours = ",".join(str(int(h)) for h in sorted(set(int(h) for h in hours)))

        return self._repo.register_scheduled_process(
            nombre_proceso=raw["nombre"],
            sp_name=sp_name,
            frecuencia=frecuencia,
            horas=normalized_hours,
            dias_semana=dias_semana.strip(),
            dias_mes=dias_mes.strip(),
            fecha_especifica=fecha_especifica.strip(),
            fecha_inicio=fecha_inicio.strip(),
            fecha_fin=fecha_fin.strip(),
            intervalo=intervalo,
            fecha_referencia=fecha_referencia.strip(),
            orden_ejecucion=orden_ejecucion,
            observacion=observacion.strip(),
            usuario=usuario,
        )

    # ------------------------------------------------------------------
    # Migración desde archivos
    # ------------------------------------------------------------------
    def migrate_from_files(self, processes_root, usuario: str = "migracion") -> tuple[int, list[str]]:
        """
        Importa procesos desde /processes a la BD si la BD está vacía.
        Retorna (n_importados, lista_de_errores).
        """
        if not self._repo.is_empty():
            return 0, []
        return self._repo.migrate_from_files(processes_root, usuario=usuario)
