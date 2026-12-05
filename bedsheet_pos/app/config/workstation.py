"""Persistent local workstation identity resolver (Section 08 & T04)."""
from __future__ import annotations

import json
import socket
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.config.paths import AppPaths


@dataclass(frozen=True)
class WorkstationIdentity:
    workstation_id: str
    machine_uuid: str
    hostname: str
    counter_name: str = "Counter-1"


def load_or_create_workstation_identity(
    paths: AppPaths | Path,
    *,
    default_counter_name: str = "Counter-1",
) -> WorkstationIdentity:
    """Persistently bind a machine_uuid and workstation_id inside data_dir."""
    if isinstance(paths, Path):
        ws_file = paths
        ws_file.parent.mkdir(parents=True, exist_ok=True)
    else:
        paths.ensure_directories()
        ws_file = paths.workstation_file
    hostname = socket.gethostname() or "LOCALHOST"

    if ws_file.exists():
        try:
            raw = json.loads(ws_file.read_text(encoding="utf-8"))
            ws_id = str(raw.get("workstation_id", "")).strip()
            machine_uuid = str(raw.get("machine_uuid", "")).strip()
            counter_name = str(raw.get("counter_name", default_counter_name)).strip() or "Counter-1"
            if ws_id and machine_uuid:
                return WorkstationIdentity(
                    workstation_id=ws_id,
                    machine_uuid=machine_uuid,
                    hostname=hostname,
                    counter_name=counter_name,
                )
        except (OSError, json.JSONDecodeError):
            pass

    machine_uuid = str(uuid.uuid4())
    ws_id = f"WS-{machine_uuid[:8].upper()}"
    identity = WorkstationIdentity(
        workstation_id=ws_id,
        machine_uuid=machine_uuid,
        hostname=hostname,
        counter_name=default_counter_name,
    )
    ws_file.write_text(
        json.dumps(
            {
                "workstation_id": identity.workstation_id,
                "machine_uuid": identity.machine_uuid,
                "hostname": identity.hostname,
                "counter_name": identity.counter_name,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return identity


def update_workstation_counter_name(
    paths: AppPaths,
    counter_name: str,
) -> Optional[WorkstationIdentity]:
    """Update persisted counter label in workstation.json."""
    identity = load_or_create_workstation_identity(paths)
    clean_name = counter_name.strip() or "Counter-1"
    updated = WorkstationIdentity(
        workstation_id=identity.workstation_id,
        machine_uuid=identity.machine_uuid,
        hostname=identity.hostname,
        counter_name=clean_name,
    )
    paths.workstation_file.write_text(
        json.dumps(
            {
                "workstation_id": updated.workstation_id,
                "machine_uuid": updated.machine_uuid,
                "hostname": updated.hostname,
                "counter_name": updated.counter_name,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return updated
