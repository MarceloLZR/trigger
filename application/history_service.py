"""
Servicio de aplicación para historial de ejecuciones y últimos parámetros.
"""
from __future__ import annotations

from typing import Any

from core.interfaces import IHistoryRepository
from core.models import ExecutionRecord


class HistoryService:
    def __init__(self, repository: IHistoryRepository):
        self._repository = repository

    def record_execution(self, record: ExecutionRecord):
        self._repository.record_execution(record)

    def get_history(self, limit: int = 200) -> list[dict]:
        return self._repository.get_history(limit)

    def get_last_state(self, process_id: str) -> dict[str, Any]:
        return self._repository.get_last_state(process_id)

    def get_last_params(self, process_id: str) -> dict[str, Any]:
        return self._repository.get_last_params(process_id)
