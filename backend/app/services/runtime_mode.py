"""Shared runtime mode state stored in PostgreSQL so API and worker stay in sync."""

import json
from typing import Any, Literal

from app.config import settings

AutomationMode = Literal["observe", "draft", "hybrid"]


def default_mode_from_env() -> tuple[AutomationMode, bool, bool]:
    if settings.observe_only_mode:
        return "observe", True, False
    if settings.auto_send_enabled:
        return "hybrid", False, True
    return "draft", False, False


async def get_runtime_mode(conn: Any) -> tuple[AutomationMode, bool, bool]:
    """Returns (mode_name, observe_only_mode, auto_send_enabled) from DB, falling back to env."""
    try:
        async with conn.cursor() as cur:
            await cur.execute("SELECT value FROM app_settings WHERE key = 'automation_mode'")
            row = await cur.fetchone()
        if row and isinstance(row.get("value"), dict):
            val = row["value"]
            mode = val.get("mode", "observe")
            return (
                mode,
                bool(val.get("observe_only_mode", mode == "observe")),
                bool(val.get("auto_send_enabled", mode == "hybrid")),
            )
    except Exception:
        pass
    return default_mode_from_env()


async def set_runtime_mode(conn: Any, mode: AutomationMode) -> tuple[AutomationMode, bool, bool]:
    observe_only = mode == "observe"
    auto_send = mode == "hybrid"
    payload = json.dumps(
        {
            "mode": mode,
            "observe_only_mode": observe_only,
            "auto_send_enabled": auto_send,
        }
    )
    async with conn.cursor() as cur:
        await cur.execute(
            """
            INSERT INTO app_settings (key, value, updated_at)
            VALUES ('automation_mode', %s::jsonb, NOW())
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()
            """,
            (payload,),
        )
    settings.observe_only_mode = observe_only
    settings.auto_send_enabled = auto_send
    return mode, observe_only, auto_send
