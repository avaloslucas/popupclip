"""Isolated short-lived worker subprocess for LibreOffice UNO & AT-SPI EditableText operations.

Running UNO and AT-SPI tree traversal in a dedicated child process with a hard timeout:
1. Never freezes PopupClip's GTK main loop.
2. Eliminates cross-process deadlock when `ed.paste_text()` requests CLIPBOARD from PopupClip.
3. Isolates any libatspi `g_error` / SIGABRT or pyuno hangs from crashing PopupClip.
4. Never shares or disrupts PopupClip's live `Atspi.EventListener` D-Bus connection.
"""

from __future__ import annotations

from collections import deque
import json
import os
import sys
from typing import Any

UNO_PORT = 2002


_GENERIC_MATCH_TOKENS = frozenset({"usr", "bin", "org", "gnome", "app", "com", "net", "flatpak", "snap"})


def _match_atspi_app_name(app_name: str, target_info: dict[str, Any]) -> bool:
    norm_atspi = (app_name or "").strip().lower()
    if len(norm_atspi) < 3 or norm_atspi in ("popupclip", "main.py", "gnome-shell") or norm_atspi in _GENERIC_MATCH_TOKENS:
        return False

    exe_raw = str(target_info.get("executable", "")).strip().lower()
    exe_base = os.path.basename(exe_raw) if exe_raw else ""
    candidates = {
        str(target_info.get("name", "")).strip().lower(),
        str(target_info.get("id", "")).replace(".desktop", "").strip().lower(),
        exe_base,
        str(target_info.get("raw_name", "")).strip().lower(),
    }

    joined = " ".join(candidates)
    if "libreoffice" in joined or "writer" in joined:
        candidates.update({"soffice.bin", "soffice", "libreoffice", "libreoffice writer", "swriter"})
    if "texteditor" in joined or "gnome-text-editor" in joined:
        candidates.update({"gnome-text-editor", "text editor", "editor de texto"})
    if "firefox" in joined:
        candidates.add("firefox")
    if "chrome" in joined:
        candidates.update({"google-chrome", "chrome", "chromium"})
    if "obsidian" in joined:
        candidates.add("obsidian")
    if "bijiben" in joined or "notes" in joined or "notas" in joined:
        candidates.update({"bijiben", "gnome-notes", "notes", "notas"})

    for cand in candidates:
        if not cand or len(cand) < 3 or cand in _GENERIC_MATCH_TOKENS:
            continue
        if cand == norm_atspi or cand in norm_atspi or norm_atspi in cand:
            return True
    return False


def _try_append_libreoffice_uno(text: str, port: int = UNO_PORT) -> tuple[bool, str]:
    cleaned = (text or "").strip()
    if not cleaned:
        return False, "empty-text"
    try:
        import uno
        from com.sun.star.text.ControlCharacter import PARAGRAPH_BREAK

        local_ctx = uno.getComponentContext()
        resolver = local_ctx.ServiceManager.createInstanceWithContext(
            "com.sun.star.bridge.UnoUrlResolver", local_ctx
        )
        ctx = resolver.resolve(
            f"uno:socket,host=127.0.0.1,port={port};urp;StarOffice.ComponentContext"
        )
        smgr = ctx.ServiceManager
        desktop = smgr.createInstanceWithContext("com.sun.star.frame.Desktop", ctx)

        doc = desktop.getCurrentComponent()
        if doc is None or not hasattr(doc, "getText"):
            doc = None
            frames = desktop.getFrames()
            for i in range(frames.getCount()):
                frame = frames.getByIndex(i)
                ctrl = frame.getController() if frame is not None else None
                model = ctrl.getModel() if ctrl is not None else None
                if model is not None and hasattr(model, "getText"):
                    doc = model
                    break

        if doc is None:
            return False, "no-writer-doc"

        doc_text = doc.getText()
        start_cur = doc_text.createTextCursorByRange(doc_text.getStart())
        has_content = bool(start_cur.goRight(1, False))
        cursor = doc_text.createTextCursorByRange(doc_text.getEnd())
        if has_content:
            doc_text.insertControlCharacter(cursor, PARAGRAPH_BREAK, False)
            doc_text.insertControlCharacter(cursor, PARAGRAPH_BREAK, False)
        doc_text.insertString(cursor, cleaned, False)
        return True, "uno-ok"
    except Exception as exc:
        return False, f"uno-err:{exc}"


def _find_document_editable_in_tree(app_node, max_nodes: int = 450):
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    skip_roles = {
        Atspi.Role.MENU_BAR,
        Atspi.Role.MENU,
        Atspi.Role.MENU_ITEM,
        Atspi.Role.POPUP_MENU,
        Atspi.Role.TOOL_BAR,
        Atspi.Role.STATUS_BAR,
        Atspi.Role.COMBO_BOX,
        Atspi.Role.PUSH_BUTTON,
        Atspi.Role.TOGGLE_BUTTON,
        Atspi.Role.CHECK_BOX,
        Atspi.Role.RADIO_BUTTON,
        Atspi.Role.SCROLL_BAR,
        Atspi.Role.SEPARATOR,
        Atspi.Role.TOOL_TIP,
        Atspi.Role.ICON,
        Atspi.Role.SPIN_BUTTON,
        Atspi.Role.SLIDER,
        Atspi.Role.HEADER,
    }
    doc_container_roles = {
        Atspi.Role.DOCUMENT_TEXT,
        Atspi.Role.DOCUMENT_FRAME,
        Atspi.Role.DOCUMENT_WEB,
    }

    queue = deque([app_node])
    visited = 0
    best_text_fallback = None

    while queue and visited < max_nodes:
        cur = queue.popleft()
        visited += 1
        try:
            role = cur.get_role()
            if role in skip_roles:
                continue

            states = cur.get_state_set()
            is_showing = states.contains(Atspi.StateType.SHOWING)
            is_editable = states.contains(Atspi.StateType.EDITABLE)

            if role in doc_container_roles and is_showing:
                n_children = cur.get_child_count()
                if n_children > 0:
                    for idx in range(n_children - 1, max(-1, n_children - 15), -1):
                        child = cur.get_child_at_index(idx)
                        if child is None:
                            continue
                        child_states = child.get_state_set()
                        if child_states is not None and not child_states.contains(Atspi.StateType.EDITABLE):
                            continue
                        ed = child.get_editable_text_iface()
                        if ed is not None:
                            return child, ed, True
                ed = cur.get_editable_text_iface()
                if ed is not None and is_editable:
                    return cur, ed, False

            if is_editable and is_showing and role in (Atspi.Role.TEXT, Atspi.Role.PARAGRAPH):
                ed = cur.get_editable_text_iface()
                if ed is not None:
                    is_multiline = states.contains(Atspi.StateType.MULTI_LINE)
                    if is_multiline or states.contains(Atspi.StateType.FOCUSED):
                        return cur, ed, (role == Atspi.Role.PARAGRAPH)
                    if best_text_fallback is None:
                        best_text_fallback = (cur, ed, False)

            n_children = cur.get_child_count()
            if n_children <= 80:
                indices = range(n_children)
            else:
                indices = list(range(30)) + list(range(n_children - 20, n_children))
            for i in indices:
                child = cur.get_child_at_index(i)
                if child is not None:
                    queue.append(child)
        except Exception:
            continue

    return best_text_fallback


def _insert_into_atspi_editable(node, ed, text: str, *, is_paragraph: bool = False) -> bool:
    text_iface = node.get_text_iface()
    char_count = text_iface.get_character_count() if text_iface is not None else 0

    cleaned = text.strip()
    if not cleaned:
        return False

    chunk = cleaned
    tail = ""
    if char_count > 0 and text_iface is not None:
        try:
            # Read ONLY the last 4 chars (never pull an entire huge document over D-Bus!)
            tail = text_iface.get_text(max(0, char_count - 4), char_count) or ""
        except Exception:
            tail = ""
        if is_paragraph:
            prefix = "\n" if tail.strip() else ""
        else:
            prefix = "" if tail.endswith("\n\n") else ("\n" if tail.endswith("\n") else "\n\n")
        chunk = prefix + cleaned

    byte_len = len(chunk.encode("utf-8"))

    # 1. insert_text with exact UTF-8 byte length
    try:
        if ed.insert_text(char_count, chunk, byte_len):
            if text_iface is not None:
                try:
                    text_iface.set_caret_offset(text_iface.get_character_count())
                except Exception:
                    pass
            return True
    except Exception:
        pass

    # 2. insert_text with character length
    if byte_len != len(chunk):
        try:
            if ed.insert_text(char_count, chunk, len(chunk)):
                return True
        except Exception:
            pass

    # 3. paste_text from GNOME clipboard (safe here because PopupClip's main loop is NOT blocked!)
    try:
        if ed.paste_text(char_count):
            return True
    except Exception:
        pass

    # 4. set_text_contents fallback for small single-buffer editors only
    if not is_paragraph and text_iface is not None and char_count <= 20000:
        try:
            existing = text_iface.get_text(0, char_count) or ""
            if ed.set_text_contents(existing + chunk):
                return True
        except Exception:
            pass

    return False


def _try_focus_app(app_node) -> bool:
    try:
        n_wins = min(app_node.get_child_count(), 12)
        for i in range(n_wins):
            win = app_node.get_child_at_index(i)
            if win is None:
                continue
            comp = win.get_component_iface()
            if comp is not None and comp.grab_focus():
                return True
    except Exception:
        pass
    return False


def _handle_request(req: dict[str, Any]) -> dict[str, Any]:
    text = str(req.get("text", ""))
    target = req.get("target") or {}
    mode = str(req.get("mode", "append"))
    is_writer = bool(req.get("is_writer", False))
    parent_pid = int(req.get("parent_pid", -1))

    # 1. LibreOffice UNO fast path (without destructive pre-probe socket open/close!)
    if mode == "append" and is_writer:
        ok, reason = _try_append_libreoffice_uno(text, port=UNO_PORT)
        if ok:
            return {"running": True, "inserted": True, "focused": False, "method": "uno", "detail": reason}

    # 2. AT-SPI2 inspection & live insertion (isolated in this child process!)
    try:
        import gi

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi

        init_code = Atspi.init()
        if init_code not in (0, 1):
            return {"running": False, "inserted": False, "focused": False, "method": "none", "detail": "atspi-init-fail"}

        try:
            Atspi.set_timeout(500, 1500)
        except Exception:
            pass

        desktop = Atspi.get_desktop(0)
        if desktop is None:
            return {"running": False, "inserted": False, "focused": False, "method": "none", "detail": "no-desktop"}

        running_app = None
        seen_names: list[str] = []
        n_apps = desktop.get_child_count()
        for i in range(n_apps):
            app = desktop.get_child_at_index(i)
            if app is None:
                continue
            try:
                pid = app.get_process_id()
                if pid == parent_pid or pid == os.getpid():
                    continue
                aname = app.get_name() or ""
            except Exception:
                continue
            if aname:
                seen_names.append(aname)
            if _match_atspi_app_name(aname, target):
                running_app = app
                break

        if running_app is None:
            return {
                "running": False,
                "inserted": False,
                "focused": False,
                "method": "none",
                "detail": f"not-running (seen={seen_names[:10]})",
            }

        if mode == "append":
            found = _find_document_editable_in_tree(running_app)
            if found is not None:
                node, ed, is_para = found
                if _insert_into_atspi_editable(node, ed, text, is_paragraph=is_para):
                    return {"running": True, "inserted": True, "focused": False, "method": "atspi", "detail": "inserted"}

        focused = _try_focus_app(running_app)
        return {"running": True, "inserted": False, "focused": focused, "method": "atspi-focus", "detail": "no-editable"}
    except Exception as exc:
        return {"running": False, "inserted": False, "focused": False, "method": "error", "detail": str(exc)}


def main() -> int:
    try:
        raw = sys.stdin.read()
        req = json.loads(raw) if raw.strip() else {}
        res = _handle_request(req)
    except Exception as exc:
        res = {"running": False, "inserted": False, "focused": False, "method": "error", "detail": str(exc)}
    sys.stdout.write(json.dumps(res, ensure_ascii=False))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
