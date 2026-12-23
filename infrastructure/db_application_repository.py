"""
Persistencia SQL Server para historial de ejecuciones, últimos parámetros y workflows.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from core.interfaces import IHistoryRepository, IWorkflowRepository
from core.models import ExecutionRecord, Workflow


_DDL = (
    "IF NOT EXISTS (SELECT 1 FROM sys.schemas WHERE name = 'APP') "
    "EXEC('CREATE SCHEMA APP');",
    """
    IF OBJECT_ID(N'APP.EJECUCIONES_HISTORIAL', N'U') IS NULL
    CREATE TABLE APP.EJECUCIONES_HISTORIAL (
        ejecucion_id BIGINT IDENTITY(1,1) NOT NULL PRIMARY KEY,
        proceso_id NVARCHAR(200) NOT NULL,
        process_name NVARCHAR(300) NOT NULL,
        started_at DATETIME2 NOT NULL,
        finished_at DATETIME2 NULL,
        duration_seconds FLOAT NOT NULL,
        row_count INT NOT NULL,
        status NVARCHAR(20) NOT NULL,
        error_message NVARCHAR(MAX) NOT NULL,
        parameters_json NVARCHAR(MAX) NOT NULL,
        export_options_json NVARCHAR(MAX) NOT NULL,
        created_by NVARCHAR(100) NULL,
        legacy_source NVARCHAR(64) NULL,
        legacy_line INT NULL
    );
    IF NOT EXISTS (
        SELECT 1 FROM sys.indexes
        WHERE object_id = OBJECT_ID(N'APP.EJECUCIONES_HISTORIAL')
          AND name = N'UX_EJECUCIONES_HISTORIAL_LEGACY'
    )
    CREATE UNIQUE INDEX UX_EJECUCIONES_HISTORIAL_LEGACY
        ON APP.EJECUCIONES_HISTORIAL (legacy_source, legacy_line)
        WHERE legacy_source IS NOT NULL AND legacy_line IS NOT NULL;
    """,
    """
    IF OBJECT_ID(N'APP.ULTIMOS_PARAMETROS', N'U') IS NULL
    CREATE TABLE APP.ULTIMOS_PARAMETROS (
        proceso_id NVARCHAR(200) NOT NULL PRIMARY KEY,
        parameters_json NVARCHAR(MAX) NOT NULL,
        export_options_json NVARCHAR(MAX) NOT NULL,
        updated_at DATETIME2 NOT NULL DEFAULT GETDATE()
    );
    """,
    """
    IF OBJECT_ID(N'APP.WORKFLOWS', N'U') IS NULL
    CREATE TABLE APP.WORKFLOWS (
        workflow_id NVARCHAR(200) NOT NULL PRIMARY KEY,
        name NVARCHAR(300) NOT NULL,
        description NVARCHAR(MAX) NOT NULL,
        steps_json NVARCHAR(MAX) NOT NULL,
        activo BIT NOT NULL DEFAULT 1,
        modificado_en DATETIME2 NOT NULL DEFAULT GETDATE()
    );
    """,
    """
    IF OBJECT_ID(N'APP.MIGRACIONES_ARCHIVOS', N'U') IS NULL
    CREATE TABLE APP.MIGRACIONES_ARCHIVOS (
        source_key NVARCHAR(64) NOT NULL PRIMARY KEY,
        source_path NVARCHAR(1000) NOT NULL,
        imported_at DATETIME2 NOT NULL DEFAULT GETDATE()
    );
    """,
)


class DbApplicationRepository(IHistoryRepository, IWorkflowRepository):
    """Almacena en BD el estado compartido de la aplicación."""

    def __init__(self, connection_manager, current_user: str = "sistema"):
        self._cm = connection_manager
        self._current_user = current_user
        self._ensure_schema()

    def _ensure_schema(self):
        cursor = self._cm.get_connection().cursor()
        for statement in _DDL:
            cursor.execute(statement)

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, default=str)

    @staticmethod
    def _as_datetime(value: Any) -> datetime | None:
        if value is None or value == "":
            return None
        if isinstance(value, datetime):
            return value
        return datetime.fromisoformat(str(value))

    @staticmethod
    def _parse_history_line(line: str, line_number: int) -> list[dict]:
        decoder = json.JSONDecoder()
        records = []
        position = 0
        while position < len(line):
            while position < len(line) and line[position].isspace():
                position += 1
            if position == len(line):
                break
            try:
                record, position = decoder.raw_decode(line, position)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"Línea {line_number}, columna {exc.colno}: {exc.msg}"
                ) from exc
            if not isinstance(record, dict):
                raise ValueError(
                    f"Línea {line_number}: cada registro debe ser un objeto JSON."
                )
            records.append(record)
        return records

    @staticmethod
    def _migration_key(kind: str, path: Path) -> str:
        source = f"{kind}|{path.resolve()}".encode("utf-8")
        return hashlib.sha256(source).hexdigest()

    @staticmethod
    def _migration_marker_key(kind: str, path: Path) -> str:
        source = f"migration-v2|{kind}|{path.resolve()}".encode("utf-8")
        return hashlib.sha256(source).hexdigest()

    def _was_migrated(self, kind: str, path: Path) -> bool:
        cursor = self._cm.get_connection().cursor()
        cursor.execute(
            "SELECT 1 FROM APP.MIGRACIONES_ARCHIVOS WHERE source_key = ?",
            (self._migration_marker_key(kind, path),),
        )
        return cursor.fetchone() is not None

    def _migrate_source(
        self,
        kind: str,
        path: Path,
        import_rows: Callable[[Any, str], None],
    ) -> bool:
        source_key = self._migration_key(kind, path)
        marker_key = self._migration_marker_key(kind, path)
        cursor = self._cm.get_connection().cursor()
        cursor.execute(
            "SELECT 1 FROM APP.MIGRACIONES_ARCHIVOS WHERE source_key = ?",
            (marker_key,),
        )
        if cursor.fetchone():
            return False

        import_rows(cursor, source_key)
        cursor.execute(
            "IF NOT EXISTS (SELECT 1 FROM APP.MIGRACIONES_ARCHIVOS WHERE source_key = ?) "
            "INSERT INTO APP.MIGRACIONES_ARCHIVOS (source_key, source_path) VALUES (?, ?)",
            (marker_key, marker_key, str(path.resolve())[:1000]),
        )
        return True

    def record_execution(self, record: ExecutionRecord):
        record_data = record.to_dict()
        cursor = self._cm.get_connection().cursor()
        cursor.execute(
            """
            BEGIN TRY
                BEGIN TRANSACTION;
                INSERT INTO APP.EJECUCIONES_HISTORIAL
                    (proceso_id, process_name, started_at, finished_at, duration_seconds,
                     row_count, status, error_message, parameters_json, export_options_json,
                     created_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ;
                IF EXISTS (
                    SELECT 1 FROM APP.ULTIMOS_PARAMETROS WITH (UPDLOCK, HOLDLOCK)
                    WHERE proceso_id = ?
                )
                BEGIN
                    UPDATE APP.ULTIMOS_PARAMETROS
                    SET parameters_json = ?, export_options_json = ?, updated_at = GETDATE()
                    WHERE proceso_id = ?;
                END
                ELSE
                BEGIN
                    INSERT INTO APP.ULTIMOS_PARAMETROS
                        (proceso_id, parameters_json, export_options_json)
                    VALUES (?, ?, ?);
                END
                COMMIT TRANSACTION;
            END TRY
            BEGIN CATCH
                IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION;
                THROW;
            END CATCH;
            """,
            (
                record.process_id,
                record.process_name,
                self._as_datetime(record_data["started_at"]),
                self._as_datetime(record_data["finished_at"]),
                record.duration_seconds,
                record.row_count,
                record.status.value,
                record.error_message or "",
                self._json(record.parameters_used),
                self._json(record.export_options),
                self._current_user,
                record.process_id,
                self._json(record.parameters_used),
                self._json(record.export_options),
                record.process_id,
                record.process_id,
                self._json(record.parameters_used),
                self._json(record.export_options),
            ),
        )

    def get_history(self, limit: int = 200) -> list[dict]:
        cursor = self._cm.get_connection().cursor()
        cursor.execute(
            """
            SELECT TOP (?) proceso_id, process_name, started_at, finished_at,
                   duration_seconds, row_count, status, error_message,
                   parameters_json, export_options_json
            FROM APP.EJECUCIONES_HISTORIAL
            ORDER BY ejecucion_id DESC
            """,
            (limit,),
        )
        records = []
        for row in cursor.fetchall():
            records.append({
                "process_id": row[0],
                "process_name": row[1],
                "started_at": row[2].isoformat() if row[2] else "",
                "finished_at": row[3].isoformat() if row[3] else None,
                "duration_seconds": row[4],
                "row_count": row[5],
                "status": row[6],
                "error_message": row[7],
                "parameters_used": json.loads(row[8]),
                "export_options": json.loads(row[9]),
            })
        return records

    def get_last_state(self, process_id: str) -> dict[str, Any]:
        cursor = self._cm.get_connection().cursor()
        cursor.execute(
            """
            SELECT parameters_json, export_options_json
            FROM APP.ULTIMOS_PARAMETROS
            WHERE proceso_id = ?
            """,
            (process_id,),
        )
        row = cursor.fetchone()
        if row is None:
            return {"parameters": {}, "export_options": {}}
        return {
            "parameters": json.loads(row[0]),
            "export_options": json.loads(row[1]),
        }

    def get_last_params(self, process_id: str) -> dict[str, Any]:
        return self.get_last_state(process_id)["parameters"]

    def load_all_workflows(self) -> list[Workflow]:
        cursor = self._cm.get_connection().cursor()
        cursor.execute(
            """
            SELECT workflow_id, name, description, steps_json
            FROM APP.WORKFLOWS
            WHERE activo = 1
            ORDER BY name
            """
        )
        return [
            Workflow.from_dict(
                {
                    "name": row[1],
                    "description": row[2],
                    "steps": json.loads(row[3]),
                },
                workflow_id=row[0],
            )
            for row in cursor.fetchall()
        ]

    def load_all(self) -> list[Workflow]:
        return self.load_all_workflows()

    def migrate_local_files(
        self,
        history_file: Path,
        last_params_file: Path,
        workflows_root: Path,
    ) -> tuple[int, list[str]]:
        """Importa datos JSON antiguos una sola vez; la lectura normal es siempre desde BD."""
        imported = 0
        errors: list[str] = []

        if history_file.is_file() and not self._was_migrated("history", history_file):
            try:
                history_rows = []
                extra_record_number = 0
                with history_file.open("r", encoding="utf-8-sig") as file:
                    for line_number, line in enumerate(file, start=1):
                        if line.strip():
                            records = self._parse_history_line(line, line_number)
                            for record_index, record in enumerate(records):
                                legacy_line = line_number
                                if record_index > 0:
                                    extra_record_number += 1
                                    # Negative IDs preserve physical line IDs for prior imports.
                                    legacy_line = -extra_record_number
                                history_rows.append(
                                    (line_number, legacy_line, record)
                                )

                def import_history(cursor, source_key):
                    for line_number, legacy_line, record in history_rows:
                        started_at = self._as_datetime(record.get("started_at"))
                        if started_at is None:
                            raise ValueError(
                                f"Falta started_at en {history_file}, línea {line_number}"
                            )
                        cursor.execute(
                            """
                            IF NOT EXISTS (
                                SELECT 1 FROM APP.EJECUCIONES_HISTORIAL
                                WHERE legacy_source = ? AND legacy_line = ?
                            )
                            INSERT INTO APP.EJECUCIONES_HISTORIAL
                                (proceso_id, process_name, started_at, finished_at,
                                 duration_seconds, row_count, status, error_message,
                                 parameters_json, export_options_json, created_by,
                                 legacy_source, legacy_line)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                source_key,
                                legacy_line,
                                record.get("process_id", ""),
                                record.get("process_name", ""),
                                started_at,
                                self._as_datetime(record.get("finished_at")),
                                float(record.get("duration_seconds", 0) or 0),
                                int(record.get("row_count", 0) or 0),
                                record.get("status", "error"),
                                record.get("error_message", "") or "",
                                self._json(record.get("parameters_used", {})),
                                self._json(record.get("export_options", {})),
                                self._current_user,
                                source_key,
                                legacy_line,
                            ),
                        )

                if self._migrate_source("history", history_file, import_history):
                    imported += len(history_rows)
            except Exception as exc:
                errors.append(f"Historial local ({history_file}): {exc}")

        if last_params_file.is_file() and not self._was_migrated(
            "last_params", last_params_file
        ):
            try:
                with last_params_file.open("r", encoding="utf-8") as file:
                    saved_states = json.load(file)
                if not isinstance(saved_states, dict):
                    raise ValueError("el contenido debe ser un objeto JSON")

                def import_last_params(cursor, _source_key):
                    for process_id, state in saved_states.items():
                        if not isinstance(state, dict):
                            raise ValueError(
                                f"Parámetros inválidos para el proceso {process_id}"
                            )
                        if "parameters" not in state and "export_options" not in state:
                            state = {"parameters": state, "export_options": {}}
                        cursor.execute(
                            """
                            IF NOT EXISTS (
                                SELECT 1 FROM APP.ULTIMOS_PARAMETROS WHERE proceso_id = ?
                            )
                            INSERT INTO APP.ULTIMOS_PARAMETROS
                                (proceso_id, parameters_json, export_options_json)
                            VALUES (?, ?, ?)
                            """,
                            (
                                process_id,
                                process_id,
                                self._json(state.get("parameters", {})),
                                self._json(state.get("export_options", {})),
                            ),
                        )

                if self._migrate_source("last_params", last_params_file, import_last_params):
                    imported += len(saved_states)
            except Exception as exc:
                errors.append(f"Últimos parámetros locales ({last_params_file}): {exc}")

        if workflows_root.is_dir() and not self._was_migrated(
            "workflows", workflows_root
        ):
            try:
                workflows = []
                for workflow_file in sorted(workflows_root.glob("*.json")):
                    with workflow_file.open("r", encoding="utf-8") as file:
                        data = json.load(file)
                    workflow = Workflow.from_dict(data, workflow_id=workflow_file.stem)
                    steps_json = self._json([
                        {
                            "process_id": step.process_id,
                            "parameters": step.param_overrides,
                        }
                        for step in workflow.steps
                    ])
                    workflows.append((workflow, steps_json))

                def import_workflows(cursor, _source_key):
                    for workflow, steps_json in workflows:
                        cursor.execute(
                            """
                            IF NOT EXISTS (
                                SELECT 1 FROM APP.WORKFLOWS WHERE workflow_id = ?
                            )
                            INSERT INTO APP.WORKFLOWS
                                (workflow_id, name, description, steps_json)
                            VALUES (?, ?, ?, ?)
                            """,
                            (
                                workflow.id,
                                workflow.id,
                                workflow.name,
                                workflow.description,
                                steps_json,
                            ),
                        )

                if self._migrate_source("workflows", workflows_root, import_workflows):
                    imported += len(workflows)
            except Exception as exc:
                errors.append(f"Workflows locales ({workflows_root}): {exc}")

        return imported, errors
