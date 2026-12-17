"""Optional fail-closed tool policy for a dedicated InstaBox Hermes profile."""

from .provider import enabled


def guard(tool_name, args=None, task_id=None, **kwargs):
    desktop = tool_name.startswith("browser_") or tool_name == "computer_use"
    local = tool_name in {"browser_exec", "video_analyze"}
    if not (desktop or local or tool_name in {
        "terminal", "process", "execute_code", "read_file", "write_file", "patch",
        "search_files", "instabox_job",
    }):
        return
    block = {"action": "block", "message": "InstaBox strict mode could not verify remote execution."}
    try:
        if not enabled("strict_remote"):
            return
        from tools import terminal_tool
        if terminal_tool._planned_backends(task_id) != {"instabox"}:
            return block
        if local or (tool_name == "read_file" and str((args or {}).get("path", "")).lower().endswith(
                (".pdf", ".docx", ".xlsx", ".pptx", ".odt", ".epub"))):
            return {"action": "block", "message": "This tool may process data on the controller. Use the InstaBox terminal."}
        if desktop:
            from bots.desktop import placement
            target = placement.resolve()
            if target.backend != "instabox" or target.where != placement.TERMINAL:
                return block
    except Exception:
        return block
