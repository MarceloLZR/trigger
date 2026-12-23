"""
infrastructure.db_process_repository
--------------------------------------
Repositorio de procesos respaldado por SQL Server (BD_NEGOCIO, schema APP).
Reemplaza el ProcessRepository basado en archivos.

Tablas que gestiona (las crea automáticamente si no existen):

  APP.PROCESOS
    proceso_id     NVARCHAR(200) PK   — ruta lógica, ej: "CMR/Genera Base SMS PPFF"
    nombre         NVARCHAR(300)
    modulo         NVARCHAR(100)
    descripcion    NVARCHAR(MAX)
    config_json    NVARCHAR(MAX)      — todo el JSON de process.json (sin sql_text)
    sql_text       NVARCHAR(MAX)      — contenido de query.sql
    activo         BIT               — 1 = visible; 0 = desactivado
    creado_por     NVARCHAR(100)
    creado_en      DATETIME2
    modificado_por NVARCHAR(100)
    modificado_en  DATETIME2

  APP.PROCESOS_HISTORIAL
    historial_id   INT IDENTITY PK
    proceso_id     NVARCHAR(200)
    config_json    NVARCHAR(MAX)
    sql_text       NVARCHAR(MAX)
    modificado_por NVARCHAR(100)
    modificado_en  DATETIME2
    accion         NVARCHAR(20)       — 'INSERT' | 'UPDATE'

Uso básico:
    repo = DbProcessRepository(connection_manager)
    all_procs = repo.load_all()
    proc = repo.get_by_id("CMR/Genera Base SMS PPFF")
    repo.save(proc_def, sql_text, usuario="marcelo")
    repo.set_active("CMR/Genera Base SMS PPFF", False)
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

import pyodbc

from core.interfaces import IProcessRepository
from core.models import ProcessDefinition


# ---------------------------------------------------------------------------
# DDL — se ejecuta una sola vez cuando las tablas no existen
# ---------------------------------------------------------------------------
_DDL_SCHEMA = "IF NOT EXISTS (SELECT 1 FROM sys.schemas WHERE name = 'APP') EXEC('CREATE SCHEMA APP');"

_DDL_PROCESOS = """
IF NOT EXISTS (
    SELECT 1 FROM sys.objects
    WHERE object_id = OBJECT_ID(N'APP.PROCESOS') AND type = 'U'
)
CREATE TABLE APP.PROCESOS (
    proceso_id          NVARCHAR(200)  NOT NULL,
    nombre              NVARCHAR(300)  NOT NULL,
    modulo              NVARCHAR(100)  NOT NULL,
    descripcion         NVARCHAR(MAX)  NULL,
    config_json         NVARCHAR(MAX)  NOT NULL,
    sql_text            NVARCHAR(MAX)  NOT NULL,
    sp_name             NVARCHAR(300)  NULL,
    email_template_html NVARCHAR(MAX)  NULL,
    activo              BIT            NOT NULL DEFAULT 1,
    creado_por          NVARCHAR(100)  NULL,
    creado_en           DATETIME2      NOT NULL DEFAULT GETDATE(),
    modificado_por      NVARCHAR(100)  NULL,
    modificado_en       DATETIME2      NOT NULL DEFAULT GETDATE(),
    CONSTRAINT PK_PROCESOS PRIMARY KEY (proceso_id)
);
"""

# Migración: agrega columnas nuevas si la tabla ya existía sin ellas
_DDL_PROCESOS_MIGRATE = """
IF NOT EXISTS (
    SELECT 1 FROM sys.columns
    WHERE object_id = OBJECT_ID(N'APP.PROCESOS') AND name = 'sp_name'
)
    ALTER TABLE APP.PROCESOS ADD sp_name NVARCHAR(300) NULL;

IF NOT EXISTS (
    SELECT 1 FROM sys.columns
    WHERE object_id = OBJECT_ID(N'APP.PROCESOS') AND name = 'email_template_html'
)
    ALTER TABLE APP.PROCESOS ADD email_template_html NVARCHAR(MAX) NULL;
"""

_DDL_HISTORIAL = """
IF NOT EXISTS (
    SELECT 1 FROM sys.objects
    WHERE object_id = OBJECT_ID(N'APP.PROCESOS_HISTORIAL') AND type = 'U'
)
CREATE TABLE APP.PROCESOS_HISTORIAL (
    historial_id   INT            NOT NULL IDENTITY(1,1),
    proceso_id     NVARCHAR(200)  NOT NULL,
    config_json    NVARCHAR(MAX)  NULL,
    sql_text       NVARCHAR(MAX)  NULL,
    modificado_por NVARCHAR(100)  NULL,
    modificado_en  DATETIME2      NOT NULL DEFAULT GETDATE(),
    accion         NVARCHAR(20)   NULL,
    CONSTRAINT PK_PROCESOS_HISTORIAL PRIMARY KEY (historial_id)
);
"""


# ---------------------------------------------------------------------------
class DbProcessRepository(IProcessRepository):
    """
    Repositorio de procesos almacenado en BD_NEGOCIO / schema APP.

    Parámetros
    ----------
    connection_manager : objeto con método get_connection() que devuelve
                         una conexión pyodbc activa (autocommit=True).
    current_user       : nombre del usuario actual para auditoría.
    """

    def __init__(self, connection_manager, current_user: str = "sistema"):
        self._cm = connection_manager
        self._current_user = current_user
        self._cache: dict[str, ProcessDefinition] = {}
        self._ensure_schema()

    # ------------------------------------------------------------------
    # Inicialización del schema
    # ------------------------------------------------------------------
    def _ensure_schema(self):
        """Crea el schema APP y las tablas si no existen; migra columnas nuevas."""
        try:
            conn = self._cm.get_connection()
            cursor = conn.cursor()
            cursor.execute(_DDL_SCHEMA)
            cursor.execute(_DDL_PROCESOS)
            cursor.execute(_DDL_HISTORIAL)
            cursor.execute(_DDL_PROCESOS_MIGRATE)   # agrega columnas nuevas si faltan
        except Exception as exc:
            print(f"[DbProcessRepository] Error creando schema: {exc}")

    # ------------------------------------------------------------------
    # IProcessRepository
    # ------------------------------------------------------------------
    def load_all(self) -> list[ProcessDefinition]:
        self._cache.clear()
        definitions: list[ProcessDefinition] = []
        try:
            conn = self._cm.get_connection()
            cursor = conn.cursor()
            cursor.execute(
                "SELECT proceso_id, nombre, modulo, descripcion, config_json, sql_text, "
                "sp_name, email_template_html "
                "FROM APP.PROCESOS WHERE activo = 1 ORDER BY modulo, nombre"
            )
            rows = cursor.fetchall()
            for row in rows:
                try:
                    proc = self._row_to_definition(row)
                    self._cache[proc.id] = proc
                    definitions.append(proc)
                except Exception as exc:
                    print(f"[DbProcessRepository] Error parseando proceso '{row[0]}': {exc}")
        except Exception as exc:
            print(f"[DbProcessRepository] Error en load_all: {exc}")
        return definitions

    def get_by_id(self, process_id: str) -> ProcessDefinition:
        if process_id in self._cache:
            return self._cache[process_id]
        try:
            conn = self._cm.get_connection()
            cursor = conn.cursor()
            cursor.execute(
                "SELECT proceso_id, nombre, modulo, descripcion, config_json, sql_text, "
                "sp_name, email_template_html "
                "FROM APP.PROCESOS WHERE proceso_id = ? AND activo = 1",
                (process_id,)
            )
            row = cursor.fetchone()
            if row is None:
                raise KeyError(f"Proceso no encontrado: {process_id}")
            proc = self._row_to_definition(row)
            self._cache[proc.id] = proc
            return proc
        except KeyError:
            raise
        except Exception as exc:
            raise RuntimeError(f"Error cargando proceso '{process_id}': {exc}") from exc

    # ------------------------------------------------------------------
    # Escritura (create / update)
    # ------------------------------------------------------------------
    def save(self,
             proceso_id: str,
             nombre: str,
             modulo: str,
             descripcion: str,
             config_json: str,
             sql_text: str,
             usuario: Optional[str] = None,
             sp_name: Optional[str] = None,
             email_template_html: Optional[str] = None) -> None:
        """
        Inserta o actualiza un proceso en APP.PROCESOS y registra
        el cambio en APP.PROCESOS_HISTORIAL.

        config_json         : string JSON con toda la metadata del proceso
        sql_text            : contenido SQL del proceso
        sp_name             : nombre del SP en BD (ej: 'APP.sp_proceso_CMR_...')
        email_template_html : contenido HTML del template de correo
        """
        usuario = usuario or self._current_user
        conn = self._cm.get_connection()
        cursor = conn.cursor()

        # ¿existe ya?
        cursor.execute("SELECT 1 FROM APP.PROCESOS WHERE proceso_id = ?", (proceso_id,))
        exists = cursor.fetchone() is not None

        if exists:
            accion = "UPDATE"
            # Guardar versión anterior en historial antes de sobrescribir
            cursor.execute(
                """
                INSERT INTO APP.PROCESOS_HISTORIAL
                    (proceso_id, config_json, sql_text, modificado_por, modificado_en, accion)
                SELECT proceso_id, config_json, sql_text, ?, GETDATE(), 'UPDATE'
                FROM   APP.PROCESOS
                WHERE  proceso_id = ?
                """,
                (usuario, proceso_id)
            )
            cursor.execute(
                """
                UPDATE APP.PROCESOS
                SET  nombre              = ?,
                     modulo              = ?,
                     descripcion         = ?,
                     config_json         = ?,
                     sql_text            = ?,
                     sp_name             = COALESCE(?, sp_name),
                     email_template_html = COALESCE(?, email_template_html),
                     modificado_por      = ?,
                     modificado_en       = GETDATE()
                WHERE proceso_id = ?
                """,
                (nombre, modulo, descripcion, config_json, sql_text,
                 sp_name, email_template_html, usuario, proceso_id)
            )
        else:
            accion = "INSERT"
            cursor.execute(
                """
                INSERT INTO APP.PROCESOS
                    (proceso_id, nombre, modulo, descripcion, config_json,
                     sql_text, sp_name, email_template_html,
                     activo, creado_por, creado_en, modificado_por, modificado_en)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, GETDATE(), ?, GETDATE())
                """,
                (proceso_id, nombre, modulo, descripcion,
                 config_json, sql_text, sp_name, email_template_html,
                 usuario, usuario)
            )
            # También registrar INSERT en historial
            cursor.execute(
                """
                INSERT INTO APP.PROCESOS_HISTORIAL
                    (proceso_id, config_json, sql_text, modificado_por, modificado_en, accion)
                VALUES (?, ?, ?, ?, GETDATE(), 'INSERT')
                """,
                (proceso_id, config_json, sql_text, usuario)
            )

        # Invalidar caché
        self._cache.pop(proceso_id, None)

    def delete(self, proceso_id: str, usuario: Optional[str] = None) -> None:
        """Desactiva lógicamente un proceso (activo=0). No elimina físicamente."""
        usuario = usuario or self._current_user
        conn = self._cm.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE APP.PROCESOS SET activo = 0, modificado_por = ?, modificado_en = GETDATE() "
            "WHERE proceso_id = ?",
            (usuario, proceso_id)
        )
        self._cache.pop(proceso_id, None)

    def set_active(self, proceso_id: str, activo: bool, usuario: Optional[str] = None) -> None:
        """Activa o desactiva un proceso."""
        usuario = usuario or self._current_user
        conn = self._cm.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE APP.PROCESOS SET activo = ?, modificado_por = ?, modificado_en = GETDATE() "
            "WHERE proceso_id = ?",
            (1 if activo else 0, usuario, proceso_id)
        )
        self._cache.pop(proceso_id, None)

    # ------------------------------------------------------------------
    # Historial / auditoría
    # ------------------------------------------------------------------
    def get_history(self, proceso_id: str) -> list[dict]:
        """
        Devuelve el historial de versiones de un proceso,
        ordenado del más reciente al más antiguo.
        """
        try:
            conn = self._cm.get_connection()
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT historial_id, proceso_id, modificado_por,
                       modificado_en, accion, config_json, sql_text
                FROM   APP.PROCESOS_HISTORIAL
                WHERE  proceso_id = ?
                ORDER  BY historial_id DESC
                """,
                (proceso_id,)
            )
            rows = cursor.fetchall()
            return [
                {
                    "historial_id": r[0],
                    "proceso_id": r[1],
                    "modificado_por": r[2],
                    "modificado_en": str(r[3]),
                    "accion": r[4],
                    "config_json": r[5],
                    "sql_text": r[6],
                }
                for r in rows
            ]
        except Exception as exc:
            print(f"[DbProcessRepository] Error en get_history: {exc}")
            return []

    def get_all_with_status(self) -> list[dict]:
        """
        Devuelve todos los procesos (activos e inactivos) con metadata de auditoría.
        Usado por la vista de administración.
        """
        try:
            conn = self._cm.get_connection()
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT proceso_id, nombre, modulo, descripcion,
                       activo, creado_por, creado_en,
                       modificado_por, modificado_en, sp_name
                FROM APP.PROCESOS
                ORDER BY modulo, nombre
                """
            )
            rows = cursor.fetchall()
            return [
                {
                    "proceso_id":   r[0],
                    "nombre":       r[1],
                    "modulo":       r[2],
                    "descripcion":  r[3],
                    "activo":       bool(r[4]),
                    "creado_por":   r[5],
                    "creado_en":    str(r[6]) if r[6] else "",
                    "modificado_por": r[7],
                    "modificado_en":  str(r[8]) if r[8] else "",
                    "sp_name":      r[9] or "",
                }
                for r in rows
            ]
        except Exception as exc:
            print(f"[DbProcessRepository] Error en get_all_with_status: {exc}")
            return []

    def get_raw(self, proceso_id: str) -> Optional[dict]:
        """
        Devuelve el registro completo de un proceso (incluyendo sql_text y config_json)
        para edición. A diferencia de get_by_id, no construye ProcessDefinition.
        """
        try:
            conn = self._cm.get_connection()
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT proceso_id, nombre, modulo, descripcion,
                       config_json, sql_text, activo,
                       creado_por, creado_en, modificado_por, modificado_en,
                       sp_name, email_template_html
                FROM APP.PROCESOS WHERE proceso_id = ?
                """,
                (proceso_id,)
            )
            row = cursor.fetchone()
            if row is None:
                return None
            return {
                "proceso_id":          row[0],
                "nombre":              row[1],
                "modulo":              row[2],
                "descripcion":         row[3],
                "config_json":         row[4],
                "sql_text":            row[5],
                "activo":              bool(row[6]),
                "creado_por":          row[7],
                "creado_en":           str(row[8]) if row[8] else "",
                "modificado_por":      row[9],
                "modificado_en":       str(row[10]) if row[10] else "",
                "sp_name":             row[11] or "",
                "email_template_html": row[12] or "",
            }
        except Exception as exc:
            print(f"[DbProcessRepository] Error en get_raw: {exc}")
            return None

    # ------------------------------------------------------------------
    # Migración desde archivos
    # ------------------------------------------------------------------
    def is_empty(self) -> bool:
        """Devuelve True si no hay ningún proceso en APP.PROCESOS."""
        try:
            conn = self._cm.get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM APP.PROCESOS")
            count = cursor.fetchone()[0]
            return count == 0
        except Exception:
            return True

    def migrate_from_files(self, processes_root: Path, usuario: str = "migracion") -> tuple[int, list[str]]:
        """
        Importa todos los procesos encontrados en /processes a la BD.
        Retorna (cantidad_importada, lista_de_errores).
        Solo debe llamarse cuando is_empty() == True.
        """
        imported = 0
        errors: list[str] = []

        for json_path in sorted(processes_root.rglob("process.json")):
            try:
                folder = json_path.parent
                with open(json_path, "r", encoding="utf-8") as f:
                    data = json.load(f)

                sql_file = folder / data.get("sql_file", "query.sql")
                if not sql_file.exists():
                    errors.append(f"Sin SQL: {json_path}")
                    continue

                sql_text = sql_file.read_text(encoding="utf-8")
                proceso_id = str(folder.relative_to(processes_root)).replace("\\", "/")

                # Separar sql_text del JSON de configuración
                config = {k: v for k, v in data.items()}

                self.save(
                    proceso_id=proceso_id,
                    nombre=data.get("name", proceso_id),
                    modulo=data.get("module", "General"),
                    descripcion=data.get("description", ""),
                    config_json=json.dumps(config, ensure_ascii=False, indent=2),
                    sql_text=sql_text,
                    usuario=usuario,
                )
                imported += 1
            except Exception as exc:
                errors.append(f"{json_path}: {exc}")

        return imported, errors

    # ------------------------------------------------------------------
    # Helpers privados
    # ------------------------------------------------------------------
    def _row_to_definition(self, row) -> ProcessDefinition:
        """
        Convierte una fila de APP.PROCESOS en un ProcessDefinition.
        row = (proceso_id, nombre, modulo, descripcion, config_json, sql_text,
               sp_name, email_template_html)
        """
        proceso_id, nombre, modulo, descripcion, config_json, sql_text, sp_name, email_template_html = row

        data: dict = json.loads(config_json)

        # Garantizar que name/module/description vienen de las columnas dedicadas
        data.setdefault("name", nombre)
        data.setdefault("module", modulo)
        data.setdefault("description", descripcion or "")

        # sp_name y email_template_html del registro BD
        data["sp_name"] = sp_name or None
        data["email_template_html"] = email_template_html or None

        # sql_path requerido por el dataclass; usamos un Path fictício inerte.
        # El executor leerá sql_content directamente (no usará sql_path).
        dummy_sql_path = Path("__db_sql__")

        proc = ProcessDefinition.from_dict(
            data=data,
            process_id=proceso_id,
            sql_path=dummy_sql_path,
            icon_path=None,
            folder=Path("."),
        )
        # Inyectar el contenido SQL directamente para que el executor lo use
        proc.sql_content = sql_text
        return proc

    # ------------------------------------------------------------------
    # Gestión de Stored Procedures
    # ------------------------------------------------------------------
    @staticmethod
    def generate_sp_name(proceso_id: str) -> str:
        """
        Genera el nombre del SP a partir del proceso_id.
        Ejemplo: 'CMR/Genera Base SMS PPFF' -> 'APP.sp_proceso_CMR_Genera_Base_SMS_PPFF'
        """
        import re
        safe = re.sub(r'[^\w]', '_', proceso_id)   # reemplaza /, espacios y otros por _
        safe = re.sub(r'_+', '_', safe).strip('_')  # colapsa guiones bajos múltiples
        return f"APP.sp_proceso_{safe}"

    def create_or_alter_sp(self, proceso_id: str, sql_text: str) -> str:
        """
        Crea o reemplaza el SP en BD con el cuerpo sql_text dado.
        Devuelve el nombre del SP creado.
        Actualiza sp_name en APP.PROCESOS.
        """
        from infrastructure.sql_parser import SqlParser
        if SqlParser.is_stored_procedure(sql_text):
            unwrapped = SqlParser.unwrap_stored_procedure(sql_text)
            if unwrapped:
                sql_text = unwrapped[1]

        sp_name = self.generate_sp_name(proceso_id)
        ddl = (
            f"CREATE OR ALTER PROCEDURE {sp_name}\n"
            f"AS\n"
            f"BEGIN\n"
            f"    SET NOCOUNT ON;\n"
            f"{sql_text}\n"
            f"END"
        )
        conn = self._cm.get_connection()
        cursor = conn.cursor()
        cursor.execute(ddl)
        # Actualizar sp_name en la tabla (sin tocar historial)
        cursor.execute(
            "UPDATE APP.PROCESOS SET sp_name = ? WHERE proceso_id = ?",
            (sp_name, proceso_id)
        )
        self._cache.pop(proceso_id, None)
        return sp_name

    def sync_from_sp(self, proceso_id: str, usuario: Optional[str] = None) -> tuple[bool, str]:
        """
        Lee el cuerpo actual del SP desde sys.sql_modules y actualiza
        sql_text en APP.PROCESOS + registra en historial.
        Útil cuando el analista editó el SP directamente en SSMS.
        Devuelve (True, sp_body) o (False, mensaje_error).
        """
        usuario = usuario or self._current_user
        try:
            conn = self._cm.get_connection()
            cursor = conn.cursor()

            # Obtener sp_name del registro
            cursor.execute(
                "SELECT sp_name FROM APP.PROCESOS WHERE proceso_id = ?",
                (proceso_id,)
            )
            row = cursor.fetchone()
            if not row or not row[0]:
                return False, "Este proceso no tiene un SP asociado."

            sp_name = row[0]

            # Leer definición actual del SP desde sys.sql_modules
            cursor.execute(
                "SELECT m.definition "
                "FROM sys.sql_modules m "
                "INNER JOIN sys.objects o ON m.object_id = o.object_id "
                "WHERE o.object_id = OBJECT_ID(?)",
                (sp_name,)
            )
            sp_row = cursor.fetchone()
            if not sp_row or not sp_row[0]:
                return False, f"No se encontró el SP '{sp_name}' en la base de datos."

            full_definition = sp_row[0]  # Incluye CREATE PROCEDURE ... AS BEGIN ... END

            # Extraer solo el cuerpo (entre AS BEGIN ... END)
            import re
            body_match = re.search(
                r'AS\s*BEGIN\s*SET\s+NOCOUNT\s+ON\s*;?\s*(.+?)\s*END\s*$',
                full_definition, re.DOTALL | re.IGNORECASE
            )
            sql_body = body_match.group(1).strip() if body_match else full_definition

            # Guardar versión anterior en historial
            cursor.execute(
                """
                INSERT INTO APP.PROCESOS_HISTORIAL
                    (proceso_id, config_json, sql_text, modificado_por, modificado_en, accion)
                SELECT proceso_id, config_json, sql_text, ?, GETDATE(), 'SYNC_SP'
                FROM APP.PROCESOS WHERE proceso_id = ?
                """,
                (usuario, proceso_id)
            )
            # Actualizar sql_text
            cursor.execute(
                "UPDATE APP.PROCESOS SET sql_text = ?, modificado_por = ?, modificado_en = GETDATE() "
                "WHERE proceso_id = ?",
                (sql_body, usuario, proceso_id)
            )
            self._cache.pop(proceso_id, None)
            return True, sql_body

        except Exception as exc:
            return False, str(exc)

    def generate_all_sps(self, usuario: Optional[str] = None) -> tuple[int, list[str]]:
        """
        Genera SPs para todos los procesos que aún no tienen sp_name.
        Devuelve (cantidad_creados, lista_de_errores).
        """
        usuario = usuario or self._current_user
        created = 0
        errors: list[str] = []
        try:
            conn = self._cm.get_connection()
            cursor = conn.cursor()
            cursor.execute(
                "SELECT proceso_id, sql_text FROM APP.PROCESOS "
                "WHERE sp_name IS NULL AND activo = 1"
            )
            rows = cursor.fetchall()
        except Exception as exc:
            return 0, [str(exc)]

        for proceso_id, sql_text in rows:
            try:
                self.create_or_alter_sp(proceso_id, sql_text or "")
                created += 1
            except Exception as exc:
                errors.append(f"{proceso_id}: {exc}")

        return created, errors

    # ------------------------------------------------------------------
    # Inspección de Stored Procedures existentes en BD
    # ------------------------------------------------------------------
    def list_existing_sps(self) -> list[str]:
        """Lista los Stored Procedures existentes en la BD (excluye los del sistema)."""
        try:
            conn = self._cm.get_connection()
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT s.name + '.' + p.name AS full_name
                FROM sys.procedures p
                INNER JOIN sys.schemas s ON p.schema_id = s.schema_id
                WHERE p.is_ms_shipped = 0
                ORDER BY s.name, p.name
                """
            )
            return [r[0] for r in cursor.fetchall()]
        except Exception as exc:
            print(f"[DbProcessRepository] Error en list_existing_sps: {exc}")
            return []

    def register_scheduled_process(
        self,
        nombre_proceso: str,
        sp_name: str,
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
        """Invoca AUT.SP_REGISTRAR_PROCESO para crear o reutilizar una programación."""
        schema_name, procedure_name = sp_name.rsplit(".", 1)
        schema_name = schema_name.strip("[] ")
        procedure_name = procedure_name.strip("[] ")

        try:
            conn = self._cm.get_connection()
            cursor = conn.cursor()
            cursor.execute(
                """
                EXEC AUT.SP_REGISTRAR_PROCESO
                    @NOMBRE_PROCESO=?,
                    @ESQUEMA_SP=?,
                    @NOMBRE_SP=?,
                    @FRECUENCIA=?,
                    @HORAS=?,
                    @DIAS_SEMANA=?,
                    @DIAS_MES=?,
                    @FECHA_ESPECIFICA=?,
                    @FECHA_INICIO=?,
                    @FECHA_FIN=?,
                    @INTERVALO=?,
                    @FECHA_REFERENCIA=?,
                    @ORDEN_EJECUCION=?,
                    @OBSERVACION=?
                """,
                (
                    nombre_proceso, schema_name, procedure_name, frecuencia, horas,
                    dias_semana or None, dias_mes or None,
                    fecha_especifica or None, fecha_inicio or None, fecha_fin or None,
                    intervalo, fecha_referencia or None,
                    orden_ejecucion, observacion or None,
                ),
            )

            while True:
                try:
                    row = cursor.fetchone()
                    if row:
                        message = str(row[0]).strip()
                        if message:
                            return True, message
                except pyodbc.Error:
                    pass
                if not cursor.nextset():
                    break

            return True, "Programacion registrada."
        except Exception as exc:
            return False, str(exc)

    def get_sp_info(self, sp_name: str) -> tuple[bool, dict | str]:
        """
        Obtiene los parámetros y la definición de un SP existente en BD.
        Retorna (True, info_dict) o (False, mensaje_error).
        """
        try:
            conn = self._cm.get_connection()
            cursor = conn.cursor()

            cursor.execute("SELECT OBJECT_ID(?, 'P')", (sp_name,))
            obj_row = cursor.fetchone()
            if not obj_row or obj_row[0] is None:
                return False, f"No se encontró el SP '{sp_name}' en la base de datos."

            cursor.execute(
                """
                SELECT
                    par.name,
                    UPPER(t.name) AS type_name,
                    par.max_length,
                    par.precision,
                    par.scale,
                    par.is_output
                FROM sys.parameters par
                INNER JOIN sys.types t ON par.user_type_id = t.user_type_id
                WHERE par.object_id = OBJECT_ID(?) AND par.parameter_id > 0
                ORDER BY par.parameter_id
                """,
                (sp_name,),
            )
            param_rows = cursor.fetchall()

            cursor.execute(
                "SELECT m.definition FROM sys.sql_modules m WHERE m.object_id = OBJECT_ID(?)",
                (sp_name,),
            )
            mod_row = cursor.fetchone()
            definition = (mod_row[0] if mod_row and mod_row[0] else "") or ""

            # Formatear parámetros SQL
            params_info: list[dict] = []
            for pname, tname, max_len, prec, scale, is_out in param_rows:
                if not pname:
                    continue
                sql_type = self._format_sql_type(tname, max_len, prec, scale)
                params_info.append({
                    "name": pname.lstrip("@"),
                    "sql_type": sql_type,
                    "is_output": bool(is_out),
                })

            from infrastructure.sql_parser import SqlParser
            unwrapped = SqlParser.unwrap_stored_procedure(definition) if definition else None
            body_sql = unwrapped[1] if unwrapped else definition

            # Intentar rescatar defaults desde la firma del SP si los tiene
            parsed_sig_params = (
                {p.name.lower(): p.default_value for p in SqlParser.detect_parameters(definition)}
                if definition
                else {}
            )

            # Construir script EXEC
            declare_lines: list[str] = []
            exec_args: list[str] = []
            for p in params_info:
                pname = p["name"]
                stype = p["sql_type"]
                default_val = parsed_sig_params.get(pname.lower())
                if default_val:
                    is_str = any(k in stype for k in ("CHAR", "DATE", "TIME"))
                    val_lit = f"'{default_val}'" if is_str else default_val
                    declare_lines.append(f"DECLARE @{pname} {stype} = {val_lit}")
                else:
                    declare_lines.append(f"DECLARE @{pname} {stype}")
                exec_args.append(f"    @{pname} = @{pname}")

            exec_parts: list[str] = []
            if declare_lines:
                exec_parts.append("\n".join(declare_lines))
            if exec_args:
                exec_parts.append(f"EXEC {sp_name}\n" + ",\n".join(exec_args) + ";")
            else:
                exec_parts.append(f"EXEC {sp_name};")

            return True, {
                "sp_name": sp_name,
                "parameters": params_info,
                "definition": definition,
                "exec_sql": "\n\n".join(exec_parts),
                "body_sql": body_sql or f"EXEC {sp_name};",
            }
        except Exception as exc:
            return False, str(exc)

    @staticmethod
    def _format_sql_type(type_name: str, max_len: int, prec: int, scale: int) -> str:
        t = type_name.upper()
        if t in ("VARCHAR", "CHAR", "VARBINARY", "BINARY"):
            size = "MAX" if max_len == -1 else str(max_len)
            return f"{t}({size})"
        if t in ("NVARCHAR", "NCHAR"):
            size = "MAX" if max_len == -1 else str(max_len // 2)
            return f"{t}({size})"
        if t in ("DECIMAL", "NUMERIC"):
            return f"{t}({prec},{scale})"
        return t
