"""Comprehensive unit & UI/UX regression tests for PopupClip standalone app."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from popupclip.actions import (
    SCRATCHPAD_TARGET_ID,
    ActionExecutor,
    ScratchpadStore,
    SendTarget,
    _match_atspi_app_name,
    interpolate_argv,
    interpolate_template,
    is_libreoffice_writer_target,
    match_send_targets,
)
from popupclip.appimage_setup import (
    clean_appimage_env,
    get_integration_status,
    patch_desktop_wm_class,
    resolve_appimage_setup_bin,
    sync_autostart_entry,
)
from popupclip.config import ConfigManager, is_app_excluded
from popupclip.selection_monitor import validate_screen_point
from popupclip.send_worker import (
    _find_document_editable_in_tree,
    _insert_into_atspi_editable,
)
from popupclip.text_analyzer import (
    clean_plain_text,
    extract_targets,
    guess_language,
    resolve_target_language,
    truncate_preview,
)
from popupclip.translator import (
    build_web_translate_url,
    parse_deepl_response,
    parse_google_response,
    parse_libretranslate_response,
)
from popupclip.ui.prefs_window import _extract_lang_code
from popupclip.updater import (
    check_for_updates,
    is_newer_version,
    is_trusted_github_url,
    normalize_version_display,
    parse_expected_sha256,
    select_appimage_asset,
    select_checksum_asset,
)


class FakeClipboard:
    def __init__(self):
        self.last = ""
        self.history: list[str] = []

    def copy_plain_text(self, text: str, **_kwargs) -> str:
        self.last = clean_plain_text(text)
        return self.last

    def write_clipboard(self, text: str, **_kwargs) -> None:
        self.last = text

    def record_history(self, text: str) -> None:
        self.history.append(text)


class FakeDesktopAppInfo:
    def __init__(
        self,
        *,
        supported_types: list[str],
        supports_files: bool = False,
        supports_uris: bool = True,
        executable: str = "app",
        name: str = "App",
    ):
        self._types = supported_types
        self._supports_files = supports_files
        self._supports_uris = supports_uris
        self._exe = executable
        self._name = name
        self.launched_uris: list[str] = []
        self.launched_files: list[str] = []
        self.launched_empty_count: int = 0
        self.last_ctx = None

    def get_supported_types(self):
        return self._types

    def get_executable(self):
        return self._exe

    def get_name(self):
        return self._name

    def supports_files(self):
        return self._supports_files

    def supports_uris(self):
        return self._supports_uris

    def launch_uris(self, uris, ctx):
        self.launched_uris.extend(uris)
        self.last_ctx = ctx
        return True

    def launch(self, files, ctx):
        self.last_ctx = ctx
        if not files:
            self.launched_empty_count += 1
        else:
            self.launched_files.extend([f.get_path() for f in files])
        return True


class TestTextAnalyzer(unittest.TestCase):
    def test_clean_plain_text_including_ufffc(self):
        dirty = "\uFEFF  Hola\u200B\u00A0mundo\uFFFC\r\nsegunda\u200D línea  \r\n"
        self.assertEqual(clean_plain_text(dirty, trim=True, strip_newlines=False), "Hola mundo\nsegunda línea")
        self.assertEqual(clean_plain_text(dirty, trim=True, strip_newlines=True), "Hola mundo segunda línea")

    def test_extract_targets_urls_and_balanced_parens(self):
        res = extract_targets(
            "Mira https://es.wikipedia.org/wiki/GNOME_(entorno), (https://example.org/test), y www.gtk.org."
        )
        self.assertEqual(
            res.urls,
            [
                "https://es.wikipedia.org/wiki/GNOME_(entorno)",
                "https://example.org/test",
                "https://www.gtk.org",
            ],
        )
        self.assertEqual(res.primary_target.type, "url")

    def test_extract_targets_bare_domain_email_path(self):
        self.assertEqual(extract_targets("github.com/gnome/gtk").urls, ["https://github.com/gnome/gtk"])
        self.assertEqual(extract_targets("version 2.5 is nice").urls, [])

        email_res = extract_targets("Escribir a soporte@ejemplo.org ahora")
        self.assertEqual(email_res.emails, ["soporte@ejemplo.org"])
        self.assertEqual(email_res.primary_target.uri, "mailto:soporte@ejemplo.org")

        path_res = extract_targets("/home/user/Proyectos/popupclip")
        self.assertEqual(path_res.paths, ["/home/user/Proyectos/popupclip"])
        self.assertEqual(path_res.primary_target.type, "path")

    def test_truncate_preview(self):
        self.assertEqual(truncate_preview("uno\ndos\ntres", 20), "uno dos tres")
        self.assertEqual(truncate_preview("abcdefghijklmnopqrstuvwxyz", 10), "abcdefghi…")

    def test_language_guess_and_auto_flip(self):
        self.assertEqual(guess_language("¿Cómo estás hoy? Esto es una prueba."), "es")
        self.assertEqual(guess_language("This is a quick test with the browser"), "en")
        self.assertEqual(resolve_target_language("es", "es", "en"), "en")
        self.assertEqual(resolve_target_language("en", "es", "en"), "es")
        self.assertEqual(resolve_target_language("fr", "es", "en"), "es")
        self.assertEqual(_extract_lang_code("es — Español"), "es")
        self.assertEqual(_extract_lang_code("zh-CN — 中文"), "zh-CN")


class TestConfigAndSecurity(unittest.TestCase):
    def test_config_persistence_permissions_and_recents(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg = ConfigManager(cfg_path)
            events: list[tuple[str, object]] = []
            cfg.on_change(lambda k, v: events.append((k, v)))

            cfg.set("search_engine", "duckduckgo")
            self.assertEqual(events, [("search_engine", "duckduckgo")])
            self.assertEqual(stat.S_IMODE(cfg_path.stat().st_mode), 0o600)

            cfg.record_recent_send_target("writer.desktop")
            cfg.record_recent_send_target("firefox.desktop")
            cfg.record_recent_send_target("writer.desktop")
            self.assertEqual(cfg.get("recent_send_targets"), ["writer.desktop", "firefox.desktop"])

            reloaded = ConfigManager(cfg_path)
            self.assertEqual(reloaded.get("search_engine"), "duckduckgo")
            self.assertEqual(reloaded.get("recent_send_targets"), ["writer.desktop", "firefox.desktop"])

    def test_shared_app_exclusion_matcher(self):
        excluded = ["keepassxc", "Bitwarden", "popupclip"]
        self.assertTrue(is_app_excluded("KeePassXC", excluded))
        self.assertTrue(is_app_excluded("org.keepassxc.KeePassXC", excluded))
        self.assertTrue(is_app_excluded("bitwarden", excluded))
        self.assertFalse(is_app_excluded("google-chrome", excluded))

    def test_validate_screen_point_rejects_sentinels(self):
        self.assertIsNone(validate_screen_point(-2147483648, -2147483648))
        self.assertIsNone(validate_screen_point(0, 0))
        self.assertIsNone(validate_screen_point(-50, 100))

    def test_coordinate_scale_calibration_for_fractional_and_hidpi(self):
        from popupclip.positioning import compute_coordinate_scale, extract_atspi_selection_anchor

        # 1) Standard 100% (GDK == Shell logical): scale 1.0
        self.assertEqual(
            compute_coordinate_scale(
                gdk_total_w=1920,
                gdk_total_h=1080,
                shell_logical_w=1920,
                shell_logical_h=1080,
                raw_x=800,
                raw_y=400,
                frame_w=1920,
                frame_h=1040,
            ),
            (1.0, 1.0),
        )

        # 2) Fractional scaling mismatch (e.g. 1920x1080 GDK vs 1536x864 logical at 125%):
        # GDK sees 1920x1080, Shell logical is 1536x864, Chrome AT-SPI reports logical coords
        sx, sy = compute_coordinate_scale(
            gdk_total_w=1920,
            gdk_total_h=1080,
            shell_logical_w=1536,
            shell_logical_h=864,
            raw_x=1000,
            raw_y=500,
            frame_w=1536,
            frame_h=830,
        )
        self.assertAlmostEqual(sx, 1.25, places=2)
        self.assertAlmostEqual(sy, 1.25, places=2)

        # 3) Chrome already reporting 2x physical pixels when GDK is 1x logical (1920x1080)
        sx2, sy2 = compute_coordinate_scale(
            gdk_total_w=1920,
            gdk_total_h=1080,
            shell_logical_w=1920,
            shell_logical_h=1080,
            raw_x=2400,
            raw_y=1200,
            frame_w=3840,
            frame_h=2100,
            monitor_scale_factor=2,
        )
        self.assertAlmostEqual(sx2, 0.5, places=2)
        self.assertAlmostEqual(sy2, 0.5, places=2)

        # 4) Prefer char_extents over broken (0,0,0,0) range_extents
        class FakeRect:
            def __init__(self, x, y, w, h):
                self.x, self.y, self.width, self.height = x, y, w, h

        class FakeText:
            def get_character_extents(self, idx, _coord):
                return FakeRect(400, 300, 10, 20) if idx == 0 else FakeRect(520, 300, 10, 20)

            def get_range_extents(self, _s, _e, _coord):
                return FakeRect(0, 0, 0, 0)

        class FakeSource:
            def get_parent(self):
                return None

            def get_role(self):
                return 0

            def get_component_iface(self):
                return None

        from unittest.mock import patch

        with patch("popupclip.positioning.get_gdk_screen_metrics", return_value=(1920, 1080, 1)):
            anchor = extract_atspi_selection_anchor(FakeSource(), FakeText(), 0, 10, shell_screen_size=(1920, 1080))
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor.method, "char_extents")
        self.assertEqual(anchor.x, 465)
        self.assertEqual(anchor.top_y, 300)
        self.assertEqual(anchor.bottom_y, 320)

        # 5) Top-left quadrant HiDPI physical pixels still detected via frame_w > gdk_total_w
        sx3, sy3 = compute_coordinate_scale(
            gdk_total_w=1920,
            gdk_total_h=1080,
            shell_logical_w=1920,
            shell_logical_h=1080,
            raw_x=600,
            raw_y=400,
            frame_w=3840,
            frame_h=2100,
            monitor_scale_factor=2,
        )
        self.assertAlmostEqual(sx3, 0.5, places=2)
        self.assertAlmostEqual(sy3, 0.5, places=2)

        # 6) Anti-climbing: pointer inside PopupClip's own last FloatingBar rect is rejected
        from popupclip.positioning import is_point_inside_rects

        own_bar_rect = [(400, 520, 420, 42)]
        self.assertTrue(is_point_inside_rects(550, 535, own_bar_rect, padding=40))
        self.assertTrue(is_point_inside_rects(410, 490, own_bar_rect, padding=40))
        self.assertFalse(is_point_inside_rects(1100, 820, own_bar_rect, padding=40))

        # 7) Chrome U+FFFC scan inward finds valid char extents even when start/end chars return (0,0,0,0)
        class FakeUfffcText:
            def get_character_extents(self, idx, _coord):
                if idx in (0, 9):
                    return FakeRect(0, 0, 0, 0)
                return FakeRect(300 + idx * 10, 450, 10, 20)

            def get_range_extents(self, _s, _e, _coord):
                return FakeRect(0, 0, 0, 0)

        with patch("popupclip.positioning.get_gdk_screen_metrics", return_value=(1920, 1080, 1)):
            anchor_ufffc = extract_atspi_selection_anchor(
                FakeSource(), FakeUfffcText(), 0, 10, shell_screen_size=(1920, 1080)
            )
        self.assertIsNotNone(anchor_ufffc)
        self.assertEqual(anchor_ufffc.method, "char_extents")
        self.assertEqual(anchor_ufffc.top_y, 450)

    def test_selection_monitor_dismiss_on_deselect_and_click_elsewhere(self):
        import time
        import gi

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
        from popupclip.selection_monitor import SelectionMonitor

        with tempfile.TemporaryDirectory() as tmp:
            cfg = ConfigManager(Path(tmp) / "config.json")
            cleared_count: list[int] = []
            mon = SelectionMonitor(cfg, FakeClipboard(), lambda *_a: None, lambda: cleared_count.append(1))

            # 1) _should_accept_clear accepts deselect from same app after grace window
            mon._active_selection_app = "google-chrome"
            mon._last_valid_atspi_at = time.monotonic() - 1.0
            self.assertTrue(mon._should_accept_clear("google-chrome"))

            mon._last_valid_atspi_at = time.monotonic()
            self.assertFalse(mon._should_accept_clear("google-chrome"))

            # 2) Dismiss events with libatspi colon subtypes trigger immediate clear
            class FakeApp:
                def __init__(self, pid, name="Google Chrome"):
                    self._pid = pid
                    self._name = name

                def get_process_id(self):
                    return self._pid

                def get_name(self):
                    return self._name

            class FakeSel:
                def __init__(self, s, e):
                    self.start_offset = s
                    self.end_offset = e

            class FakeText:
                def __init__(self, n_sel=0, text="seleccionado"):
                    self.n_sel = n_sel
                    self.text = text

                def get_n_selections(self):
                    return self.n_sel

                def get_selection(self, _i):
                    return FakeSel(0, len(self.text)) if self.n_sel > 0 else FakeSel(0, 0)

                def get_text(self, s, e):
                    return self.text[s:e]

            class FakeStateSet:
                def __init__(self, showing=True, defunct=False, active=True):
                    self.showing = showing
                    self.defunct = defunct
                    self.active = active

                def contains(self, st):
                    if st == Atspi.StateType.SHOWING:
                        return self.showing
                    if st == Atspi.StateType.DEFUNCT:
                        return self.defunct
                    if st == Atspi.StateType.ACTIVE:
                        return self.active
                    return False

            class FakeEvent:
                def __init__(self, etype, *, detail1=0, pid=999999, app_name="google-chrome"):
                    self.type = etype
                    self.detail1 = detail1
                    self.source = self
                    self._app = FakeApp(pid, app_name)
                    self._text = FakeText(0)
                    self._states = FakeStateSet()

                def get_application(self):
                    return self._app

                def get_text_iface(self):
                    return self._text

                def get_state_set(self):
                    return self._states

                def get_child_count(self):
                    return 0

            mon._last_valid_atspi_at = time.monotonic() - 1.0
            mon._last_emitted_at = time.monotonic() - 1.0

            mon._handle_atspi_dismiss_event(FakeEvent("window:activate:", app_name="firefox"))
            mon._handle_atspi_dismiss_event(FakeEvent("window:deactivate:", app_name="google-chrome"))
            mon._handle_atspi_dismiss_event(FakeEvent("object:state-changed:active", detail1=0, app_name="google-chrome"))
            mon._handle_atspi_dismiss_event(FakeEvent("object:state-changed:focused", detail1=1, app_name="google-chrome"))
            mon._handle_atspi_dismiss_event(FakeEvent("object:text-caret-moved", app_name="google-chrome"))
            self.assertEqual(len(cleared_count), 5)

            # Own PID events must NOT trigger dismiss
            mon._handle_atspi_dismiss_event(FakeEvent("window:activate:", pid=os.getpid(), app_name="popupclip"))
            self.assertEqual(len(cleared_count), 5)

            # 3) Active watcher detects Chrome click-to-deselect (n_sel drops 1 -> 0 without event)
            live_node = FakeEvent("dummy")
            live_node._text = FakeText(1)
            mon._active_selection_node = live_node
            self.assertTrue(mon._check_active_node_still_selected())

            live_node._text = FakeText(0)
            self.assertFalse(mon._check_active_node_still_selected())
            mon._poll_active_selection()
            self.assertEqual(len(cleared_count), 6)
            self.assertIsNone(mon._active_selection_node)

            # 4) Active frame watcher dismisses immediately when source window loses ACTIVE state
            live_frame = FakeEvent("dummy-frame")
            live_frame._states = FakeStateSet(showing=True, defunct=False, active=True)
            mon._bind_active_frame(live_frame)
            self.assertTrue(mon._check_active_frame_still_active())
            live_frame._states.active = False
            self.assertFalse(mon._check_active_frame_still_active())
            mon._poll_active_selection()
            self.assertEqual(len(cleared_count), 7)
            self.assertIsNone(mon._active_selection_frame)

            # 5) Popup MUST STAY VISIBLE while tracked node still has live selection despite
            # spurious focused/caret/empty-other-node/redundant-activate events (QA A2, A4, A5)
            sticky_node = FakeEvent("sticky")
            sticky_node._text = FakeText(1, "texto aun seleccionado")
            sticky_node._states = FakeStateSet(showing=False, defunct=False)  # scrolled off-viewport
            sticky_frame = FakeEvent("sticky-frame")
            sticky_frame._states = FakeStateSet(showing=True, defunct=False, active=True)
            mon._active_selection_app = "Google Chrome"
            mon._active_selection_node = sticky_node
            mon._bind_active_frame(sticky_frame)
            before = len(cleared_count)

            self.assertTrue(mon._check_active_node_still_selected())
            mon._handle_atspi_dismiss_event(FakeEvent("object:state-changed:focused", detail1=1))
            mon._handle_atspi_dismiss_event(FakeEvent("object:text-caret-moved"))
            mon._handle_atspi_dismiss_event(FakeEvent("window:activate:"))
            mon._handle_atspi_empty_selection("Google Chrome")
            self.assertEqual(len(cleared_count), before, "Must NOT hide while text is still selected!")

            # Now deselect -> must dismiss immediately
            sticky_node._text = FakeText(0)
            mon._handle_atspi_empty_selection("Google Chrome")
            self.assertEqual(len(cleared_count), before + 1)

            # 6) Action execution cancels pending selection & enforces brief cooldown (QA B2)
            mon._pending_payload = ("texto", None, "primary", "Google Chrome")
            mon.note_action_executed()
            self.assertIsNone(mon._pending_payload)
            mon._schedule_emit("texto", None, "primary", "Google Chrome")
            self.assertIsNone(mon._pending_payload)

    def test_legacy_auto_hide_migration_stays_visible_while_selected(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            # Legacy v1 config with old default 8000ms -> migrates to 0 (stay visible while selected)
            cfg_path.write_text(json.dumps({"auto_hide_ms": 8000, "enabled": True}), encoding="utf-8")
            cfg = ConfigManager(cfg_path)
            self.assertEqual(cfg.get("auto_hide_ms"), 0)
            self.assertEqual(cfg.get("config_version"), 2)

            # Custom non-default timeout is preserved
            cfg_custom_path = Path(tmp) / "custom.json"
            cfg_custom_path.write_text(json.dumps({"auto_hide_ms": 15000}), encoding="utf-8")
            cfg_custom = ConfigManager(cfg_custom_path)
            self.assertEqual(cfg_custom.get("auto_hide_ms"), 15000)

    def test_atspi_lazy_frame_wakeup_and_bfs_selection_discovery(self):
        import gi

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
        from popupclip.selection_monitor import find_selected_text_node_in_frame, wake_atspi_frame

        class FakeSel:
            def __init__(self, s, e):
                self.start_offset = s
                self.end_offset = e

        class FakeText:
            def __init__(self, text, selected=False):
                self._text = text
                self._selected = selected

            def get_n_selections(self):
                return 1 if self._selected else 0

            def get_selection(self, _i):
                return FakeSel(0, len(self._text)) if self._selected else FakeSel(0, 0)

            def get_text(self, s, e):
                return self._text[s:e]

        class FakeNode:
            def __init__(self, role, *, children=None, text=None, lazy_sleep=False):
                self._role = role
                self._children = children or []
                self._text = text
                self._lazy_sleep = lazy_sleep
                self.attrs_called = False
                self.cache_cleared = False

            def get_role(self):
                return self._role

            def get_child_count(self):
                return 1 if self._lazy_sleep else len(self._children)

            def get_child_at_index(self, i):
                if self._lazy_sleep:
                    return None
                return self._children[i]

            def get_attributes(self):
                self.attrs_called = True
                self._lazy_sleep = False
                return {"class": "BrowserRootView"}

            def clear_cache(self):
                self.cache_cleared = True

            def get_text_iface(self):
                return self._text

        # Sleeping Chromium/Electron frame wakes up on get_attributes()
        sleeping_frame = FakeNode(Atspi.Role.FRAME, children=[FakeNode(Atspi.Role.PANEL)], lazy_sleep=True)
        self.assertTrue(wake_atspi_frame(sleeping_frame))
        self.assertTrue(sleeping_frame.attrs_called)
        self.assertTrue(sleeping_frame.cache_cleared)
        # Second call sees awake child -> no-op
        self.assertFalse(wake_atspi_frame(sleeping_frame))

        # Nested sleeping DOCUMENT_WEB inside an already-awake BrowserRootView panel also wakes up (QA B1)
        sleeping_doc = FakeNode(Atspi.Role.DOCUMENT_WEB, children=[FakeNode(Atspi.Role.PARAGRAPH)], lazy_sleep=True)
        chrome_frame = FakeNode(Atspi.Role.FRAME, children=[FakeNode(Atspi.Role.PANEL, children=[sleeping_doc])])
        self.assertTrue(wake_atspi_frame(chrome_frame))
        self.assertTrue(sleeping_doc.attrs_called)

        # BFS skips huge toolbar and tabs and finds leaf selected paragraph inside DOCUMENT_WEB
        toolbar = FakeNode(Atspi.Role.TOOL_BAR, children=[FakeNode(Atspi.Role.PUSH_BUTTON) for _ in range(50)])
        tabs = FakeNode(Atspi.Role.PAGE_TAB_LIST, children=[FakeNode(Atspi.Role.PAGE_TAB) for _ in range(30)])
        para = FakeNode(Atspi.Role.PARAGRAPH, text=FakeText("Texto seleccionado en Chrome", selected=True))
        doc = FakeNode(Atspi.Role.DOCUMENT_WEB, children=[para], text=FakeText("\ufffc", selected=True))
        root = FakeNode(Atspi.Role.FRAME, children=[toolbar, tabs, FakeNode(Atspi.Role.PANEL, children=[doc])])

        node, s, e, saw_doc, scan_complete = find_selected_text_node_in_frame(root)
        self.assertIs(node, para)
        self.assertEqual((s, e), (0, len("Texto seleccionado en Chrome")))
        self.assertTrue(saw_doc)
        self.assertTrue(scan_complete)

        # Deselected awake document returns (None, 0, 0, True, True)
        para._text._selected = False
        doc._text._selected = False
        node2, _s2, _e2, saw_doc2, scan_complete2 = find_selected_text_node_in_frame(root)
        self.assertIsNone(node2)
        self.assertTrue(saw_doc2)
        self.assertTrue(scan_complete2)

        # Truncated scan reports scan_complete=False so poll never falsely dismisses (QA A3)
        big_doc = FakeNode(Atspi.Role.DOCUMENT_WEB, children=[FakeNode(Atspi.Role.PARAGRAPH) for _ in range(60)])
        big_root = FakeNode(Atspi.Role.FRAME, children=[FakeNode(Atspi.Role.PANEL, children=[big_doc])])
        node3, _s3, _e3, saw_doc3, scan_complete3 = find_selected_text_node_in_frame(big_root, max_nodes=10)
        self.assertIsNone(node3)
        self.assertTrue(saw_doc3)
        self.assertFalse(scan_complete3)

    def test_bilingual_i18n_switching_es_en_and_auto(self):
        from popupclip.actions import build_search_url, get_builtin_actions, get_search_engines
        from popupclip.i18n import get_language, resolve_language, set_language, tr

        prev_lang = get_language()
        try:
            # Auto-detection from locale env vars
            self.assertEqual(resolve_language("auto", env={"LANG": "en_US.UTF-8"}), "en")
            self.assertEqual(resolve_language("auto", env={"LANG": "es_AR.UTF-8"}), "es")
            self.assertEqual(resolve_language("auto", env={"LC_ALL": "en_GB.UTF-8", "LANG": "es_ES.UTF-8"}), "en")
            self.assertEqual(resolve_language("auto", env={}), "es")
            self.assertEqual(resolve_language("en", env={"LANG": "es_ES.UTF-8"}), "en")
            self.assertEqual(resolve_language("es", env={"LANG": "en_US.UTF-8"}), "es")

            # Live switch to English translates actions, search engines, and descriptions
            set_language("en")
            self.assertEqual(tr("Buscar", "Search"), "Search")
            self.assertEqual(get_builtin_actions()["search"]["label"], "Search")
            self.assertEqual(get_builtin_actions()["send-to"]["label"], "Send to…")
            self.assertEqual(get_search_engines()["wikipedia"]["name"], "Wikipedia (EN)")
            self.assertIn("en.wikipedia.org", build_search_url("gnome", "wikipedia"))

            # Live switch back to Spanish
            set_language("es")
            self.assertEqual(tr("Buscar", "Search"), "Buscar")
            self.assertEqual(get_builtin_actions()["search"]["label"], "Buscar")
            self.assertEqual(get_builtin_actions()["send-to"]["label"], "Enviar a…")
            self.assertEqual(get_search_engines()["wikipedia"]["name"], "Wikipedia (ES)")
            self.assertIn("es.wikipedia.org", build_search_url("gnome", "wikipedia"))

            # Dynamic update status localization (QA P2)
            from popupclip.updater import UpdateInfo, format_update_status_message

            upd = UpdateInfo(
                current_version="1.1.0",
                latest_version="1.2.0",
                update_available=True,
                repo_published=True,
                status_message="",
                release_name="v1.2.0",
                release_notes="",
                release_url="https://github.com/avaloslucas/popupclip/releases",
            )
            set_language("en")
            self.assertIn("New version available: v1.2.0", format_update_status_message(upd))
            set_language("es")
            self.assertIn("Nueva versión disponible: v1.2.0", format_update_status_message(upd))
        finally:
            set_language(prev_lang)

    def test_mouse_dismiss_respects_popover_bounds_and_visibility(self):
        import time
        from popupclip.selection_monitor import SelectionMonitor

        with tempfile.TemporaryDirectory() as tmp:
            cfg = ConfigManager(Path(tmp) / "config.json")
            cleared: list[int] = []
            visible = {"any": False}
            inside_popover = {"hit": False}

            mon = SelectionMonitor(
                cfg,
                FakeClipboard(),
                lambda *_a: None,
                lambda: cleared.append(1),
                is_point_on_any_popup=lambda _x, _y: inside_popover["hit"],
                has_any_popup_visible=lambda: visible["any"],
            )
            mon._last_emitted_at = time.monotonic() - 1.0

            class FakeMouseEvent:
                def __init__(self, x, y):
                    self.type = "mouse:button:1p"
                    self.detail1 = x
                    self.detail2 = y

            # 1) No popup visible -> must NOT fire clear
            mon._handle_atspi_mouse_event(FakeMouseEvent(300, 300))
            self.assertEqual(len(cleared), 0)

            # 2) Popup visible & click inside popover -> must NOT fire clear
            visible["any"] = True
            inside_popover["hit"] = True
            mon._handle_atspi_mouse_event(FakeMouseEvent(300, 300))
            self.assertEqual(len(cleared), 0)

            # 3) Popup visible & click outside all popups -> dismiss immediately
            inside_popover["hit"] = False
            mon._handle_atspi_mouse_event(FakeMouseEvent(900, 900))
            self.assertEqual(len(cleared), 1)

    def test_security_and_edge_case_regressions_v113(self):
        from popupclip.i18n import resolve_language
        from popupclip.send_worker import _match_atspi_app_name as worker_match
        from popupclip.translator import Translator, parse_deepl_response, parse_libretranslate_response

        # 1) Updater URL traversal, userinfo, and scheme checks
        self.assertTrue(
            is_trusted_github_url(
                "https://github.com/avaloslucas/popupclip/releases/download/v1.1.3/PopupClip-1.1.3-x86_64.AppImage"
            )
        )
        self.assertFalse(
            is_trusted_github_url(
                "https://github.com/avaloslucas/popupclip/releases/download/../../../evil/repo/releases/download/v1/x.AppImage"
            )
        )
        self.assertFalse(is_trusted_github_url("https://user@github.com/avaloslucas/popupclip/releases/download/v1/x"))
        self.assertFalse(is_trusted_github_url("http://objects.githubusercontent.com/file"))

        # 2) Text analyzer: regional subtags preserved, no .sh/.so false URLs, no email inside URL
        self.assertEqual(resolve_target_language("en", "en-GB", "zh-CN"), "zh-CN")
        self.assertEqual(resolve_target_language("es", "pt-BR", "en-US"), "pt-BR")
        self.assertEqual(extract_targets("install.sh").urls, [])
        self.assertEqual(extract_targets("libc.so").urls, [])
        auth_url = extract_targets("Visit https://user@example.com/page")
        self.assertEqual(auth_url.urls, ["https://user@example.com/page"])
        self.assertEqual(auth_url.emails, [])

        # 3) i18n full LANGUAGE colon fallback list
        self.assertEqual(resolve_language("auto", env={"LANGUAGE": "fr:en_US:es"}), "en")

        # 4) ConfigManager deepcopy isolation & corrupt JSON backup
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg = ConfigManager(cfg_path)
            ex = cfg.get("excluded_apps")
            ex.append("mutated-locally")
            self.assertNotIn("mutated-locally", cfg.get("excluded_apps"))

            corrupt_path = Path(tmp) / "corrupt.json"
            corrupt_path.write_text("{not valid json", encoding="utf-8")
            cfg_bad = ConfigManager(corrupt_path)
            self.assertTrue((Path(tmp) / "corrupt.json.bak").is_file())
            self.assertTrue(cfg_bad.get("enabled"))

            # 5) Translator rejects file:// scheme and non-dict JSON
            cfg.set("translate_provider", "libretranslate")
            cfg.set("translate_api_url", "file:///etc/passwd")
            with self.assertRaises(ValueError):
                Translator(cfg).translate_sync("hello", explicit_target_lang="es")
            with self.assertRaises(ValueError):
                parse_libretranslate_response('["not-a-dict"]', "es")
            with self.assertRaises(ValueError):
                parse_deepl_response('["not-a-dict"]', "es")

        # 6) send_worker app matcher rejects generic path/short tokens
        info = {"id": "org.gnome.TextEditor.desktop", "name": "Text Editor", "executable": "/usr/bin/gnome-text-editor", "raw_name": "Text Editor"}
        self.assertFalse(worker_match("usr", info))
        self.assertFalse(worker_match("bin", info))
        self.assertFalse(worker_match("a", info))
        self.assertTrue(worker_match("gnome-text-editor", info))


class TestSequentialSendToAndUX(unittest.TestCase):
    def test_scratchpad_sequential_append_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            sp = ScratchpadStore(Path(tmp) / "recortes.txt")
            self.assertEqual(sp.count(), 0)
            self.assertEqual(sp.append("Primer párrafo"), 1)
            self.assertEqual(sp.append("Segundo párrafo"), 2)
            content = sp.path.read_text(encoding="utf-8")
            self.assertEqual(content, "Primer párrafo\n\nSegundo párrafo\n")
            sp.clear()
            self.assertEqual(sp.count(), 0)

    def test_sequential_send_to_running_writer_never_spawns_second_instance(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = ConfigManager(Path(tmp) / "config.json")
            sp = ScratchpadStore(Path(tmp) / "recortes.txt")
            executor = ActionExecutor(cfg, FakeClipboard(), original_gdk_backend=None, scratchpad=sp)

            writer_app = FakeDesktopAppInfo(
                supported_types=["text/plain", "application/rtf"],
                supports_files=False,
                supports_uris=True,
                executable="libreoffice",
                name="LibreOffice Writer",
            )
            target = SendTarget(
                "app", "libreoffice-writer.desktop", "LibreOffice Writer", "", "writer", app_info=writer_app
            )

            # 1) First send when Writer is NOT open: launches ONCE with UNO socket enabled!
            launched_uno_paths: list[Path] = []
            executor._run_send_worker = lambda _t, _txt, _m: {"running": False, "inserted": False, "focused": False, "method": "none"}  # type: ignore[method-assign]
            executor._launch_libreoffice_writer_with_uno = lambda p: (launched_uno_paths.append(p), True)[1]  # type: ignore[method-assign]
            ok1, msg1 = executor.send_to_target(target, "Párrafo uno", send_mode="append")
            self.assertTrue(ok1)
            self.assertEqual(len(launched_uno_paths), 1)
            self.assertEqual(launched_uno_paths[0].name, "recortes.txt")
            self.assertIn("próximos envíos", msg1)

            # 2) Second send when worker inserts via UNO / AT-SPI: pastes directly, ZERO new windows!
            executor._run_send_worker = lambda _t, _txt, _m: {"running": True, "inserted": True, "focused": False, "method": "uno"}  # type: ignore[method-assign]
            ok2, msg2 = executor.send_to_target(target, "Párrafo dos", send_mode="append")
            self.assertTrue(ok2)
            self.assertIn("Pegado secuencialmente", msg2)
            self.assertEqual(len(launched_uno_paths), 1, "Must NOT launch another Writer instance!")

            # 3) Third send when Writer IS open but worker couldn't insert: appends to Recortes, ZERO new windows!
            executor._run_send_worker = lambda _t, _txt, _m: {"running": True, "inserted": False, "focused": True, "method": "atspi-focus"}  # type: ignore[method-assign]
            ok3, msg3 = executor.send_to_target(target, "Párrafo tres", send_mode="append")
            self.assertTrue(ok3)
            self.assertIn("Recortes", msg3)
            self.assertEqual(len(launched_uno_paths), 1, "Still must NOT launch another Writer instance!")
            self.assertEqual(sp.count(), 2)

    def test_send_worker_subprocess_executes_cleanly_without_hanging(self):
        import subprocess
        import sys

        payload = {
            "text": "Hola prueba worker",
            "target": {"id": "nonexistent-app-xyz.desktop", "name": "NonexistentAppXYZ", "executable": "nope", "raw_name": "Nope"},
            "mode": "append",
            "is_writer": False,
            "parent_pid": os.getpid(),
        }
        proc = subprocess.run(
            [sys.executable, "-m", "popupclip.send_worker"],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            timeout=3.0,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        res = json.loads(proc.stdout)
        self.assertIn("running", res)
        self.assertIn("inserted", res)
        self.assertFalse(res["inserted"])

    def test_atspi_tree_pruning_skips_toolbars_and_targets_last_paragraph(self):
        import gi

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi

        class FakeStateSet:
            def __init__(self, states):
                self._s = set(states)

            def contains(self, st):
                return st in self._s

        class FakeText:
            def __init__(self, content):
                self.content = content
                self.caret = len(content)

            def get_character_count(self):
                return len(self.content)

            def get_text(self, s, e):
                return self.content[s:e]

            def set_caret_offset(self, off):
                self.caret = off

        class FakeEditable:
            def __init__(self, *, allow_insert=True):
                self.allow_insert = allow_insert
                self.inserts = []
                self.pastes = []

            def insert_text(self, pos, txt, length):
                if not self.allow_insert:
                    return False
                self.inserts.append((pos, txt, length))
                return True

            def set_text_contents(self, _txt):
                return False

            def paste_text(self, pos):
                self.pastes.append(pos)
                return True

        class FakeNode:
            def __init__(self, role, *, children=None, states=None, text=None, ed=None):
                self._role = role
                self._children = children or []
                self._states = FakeStateSet(states or [Atspi.StateType.SHOWING])
                self._text = text
                self._ed = ed

            def get_role(self):
                return self._role

            def get_state_set(self):
                return self._states

            def get_child_count(self):
                return len(self._children)

            def get_child_at_index(self, i):
                return self._children[i]

            def get_text_iface(self):
                return self._text

            def get_editable_text_iface(self):
                return self._ed

        # Simulate LibreOffice Writer: massive ToolBar with 500 buttons + editable Font ComboBox BEFORE DocumentText!
        toolbar_children = [FakeNode(Atspi.Role.PUSH_BUTTON) for _ in range(500)]
        toolbar_children.append(
            FakeNode(
                Atspi.Role.COMBO_BOX,
                states=[Atspi.StateType.SHOWING, Atspi.StateType.EDITABLE],
                ed=FakeEditable(),
            )
        )
        toolbar = FakeNode(Atspi.Role.TOOL_BAR, children=toolbar_children)

        p1_ed = FakeEditable()
        p2_ed = FakeEditable()
        p1 = FakeNode(
            Atspi.Role.PARAGRAPH,
            states=[Atspi.StateType.SHOWING, Atspi.StateType.EDITABLE],
            text=FakeText("Primero"),
            ed=p1_ed,
        )
        p2 = FakeNode(
            Atspi.Role.PARAGRAPH,
            states=[Atspi.StateType.SHOWING, Atspi.StateType.EDITABLE],
            text=FakeText("Último"),
            ed=p2_ed,
        )
        doc = FakeNode(Atspi.Role.DOCUMENT_TEXT, children=[p1, p2])
        root = FakeNode(Atspi.Role.APPLICATION, children=[toolbar, FakeNode(Atspi.Role.FRAME, children=[doc])])

        found = _find_document_editable_in_tree(root)
        self.assertIsNotNone(found)
        node, ed, is_para = found
        self.assertIs(node, p2, "Must select LAST paragraph in DocumentText, not toolbar or p1!")
        self.assertTrue(is_para)

        # Verify UTF-8 byte length is passed cleanly for Spanish accents
        ok = _insert_into_atspi_editable(node, ed, "acción rápida", is_paragraph=True)
        self.assertTrue(ok)
        pos, chunk, length = p2_ed.inserts[0]
        self.assertEqual(pos, len("Último"))
        self.assertEqual(chunk, "\nacción rápida")
        self.assertEqual(length, len(chunk.encode("utf-8")))

        # Verify paste_text fallback when insert_text returns False
        fallback_ed = FakeEditable(allow_insert=False)
        fallback_node = FakeNode(Atspi.Role.PARAGRAPH, text=FakeText("abc"), ed=fallback_ed)
        self.assertTrue(_insert_into_atspi_editable(fallback_node, fallback_ed, "nuevo", is_paragraph=True))
        self.assertEqual(fallback_ed.pastes, [3])
        self.assertTrue(is_libreoffice_writer_target(SendTarget("app", "libreoffice-writer.desktop", "LibreOffice Writer", "", "")))

    def test_send_to_new_file_mode_and_focus_copy_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["XDG_CACHE_HOME"] = tmp
            try:
                cfg = ConfigManager(Path(tmp) / "config.json")
                executor = ActionExecutor(cfg, FakeClipboard(), original_gdk_backend=None)
                editor = FakeDesktopAppInfo(supported_types=["text/plain"], supports_files=False, supports_uris=True)
                target = SendTarget("app", "org.gnome.TextEditor.desktop", "Text Editor", "", "editor", app_info=editor)

                executor._run_send_worker = lambda _t, _txt, _m: {"running": True, "inserted": False, "focused": True, "method": "atspi-focus"}  # type: ignore[method-assign]

                ok_fc, msg_fc = executor.send_to_target(target, "solo pegar", send_mode="focus_copy")
                self.assertTrue(ok_fc)
                self.assertIn("Ctrl+V", msg_fc)
                self.assertEqual(len(editor.launched_uris), 0)

                ok_nf, _msg_nf = executor.send_to_target(target, "archivo aislado", send_mode="new_file")
                self.assertTrue(ok_nf)
                self.assertEqual(len(editor.launched_uris), 1)
                self.assertIn("popupclip-", editor.launched_uris[0])
            finally:
                os.environ.pop("XDG_CACHE_HOME", None)

    def test_firefox_and_chrome_open_tabs_and_never_hit_mailto(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = ConfigManager(Path(tmp) / "config.json")
            executor = ActionExecutor(cfg, FakeClipboard(), original_gdk_backend=None)

            firefox = FakeDesktopAppInfo(
                supported_types=["x-scheme-handler/http", "x-scheme-handler/https", "x-scheme-handler/mailto"],
                supports_uris=True,
            )
            ff_target = SendTarget("app", "firefox.desktop", "Firefox", "", "firefox", app_info=firefox)

            ok1, msg1 = executor.send_to_target(ff_target, "gnome wayland")
            self.assertTrue(ok1)
            self.assertIn("pestaña", msg1)
            self.assertEqual(firefox.launched_uris, ["https://www.google.com/search?q=gnome%20wayland"])

            firefox.launched_uris.clear()
            ok2, msg2 = executor.send_to_target(ff_target, "Abrir https://www.gnome.org/")
            self.assertTrue(ok2)
            self.assertIn("Enlace abierto", msg2)
            self.assertEqual(firefox.launched_uris, ["https://www.gnome.org/"])

    def test_recent_pinning_and_action_descriptions(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = ConfigManager(Path(tmp) / "config.json")
            sp = ScratchpadStore(Path(tmp) / "recortes.txt")
            executor = ActionExecutor(cfg, FakeClipboard(), scratchpad=sp)

            ff_info = FakeDesktopAppInfo(supported_types=["x-scheme-handler/http"])
            wr_info = FakeDesktopAppInfo(supported_types=["text/plain"])
            candidates = [
                SendTarget("scratchpad", SCRATCHPAD_TARGET_ID, "Nota de Recortes", "", "recortes"),
                SendTarget("app", "firefox.desktop", "Firefox", "", "firefox", app_info=ff_info),
                SendTarget("app", "libreoffice-writer.desktop", "LibreOffice Writer", "", "writer", app_info=wr_info),
            ]

            ordered = match_send_targets(candidates, "", recent_ids=["libreoffice-writer.desktop"])
            self.assertEqual(ordered[0].id, "libreoffice-writer.desktop")
            self.assertEqual(ordered[1].id, SCRATCHPAD_TARGET_ID)

            self.assertEqual(
                executor.describe_action_for_target(candidates[1], "https://gnome.org", "append"),
                "Abrir enlace en pestaña",
            )
            self.assertEqual(
                executor.describe_action_for_target(candidates[1], "hola mundo", "append"),
                "Buscar en nueva pestaña",
            )
            self.assertEqual(
                executor.describe_action_for_target(candidates[2], "hola mundo", "append"),
                "Pegar secuencialmente en el mismo documento",
            )

    def test_atspi_app_name_matching(self):
        writer_info = FakeDesktopAppInfo(supported_types=["text/plain"], executable="libreoffice", name="LibreOffice Writer")
        writer_target = SendTarget("app", "libreoffice-writer.desktop", "LibreOffice Writer", "", "", app_info=writer_info)
        self.assertTrue(_match_atspi_app_name("soffice.bin", writer_target))
        self.assertTrue(_match_atspi_app_name("LibreOffice", writer_target))
        self.assertFalse(_match_atspi_app_name("firefox", writer_target))

    def test_safe_argv_interpolation_with_quotes(self):
        argv = interpolate_argv("my-note --title {text}", text='it\'s a "quoted" {encoded} note')
        self.assertEqual(argv, ["my-note", "--title", 'it\'s a "quoted" {encoded} note'])
        self.assertEqual(interpolate_template("obsidian://new?content={encoded}", encoded="a%20b"), "obsidian://new?content=a%20b")


class TestTranslatorParsers(unittest.TestCase):
    def test_metadata_version_and_about_icon(self):
        from popupclip import __app_name__, __author__, __author_email__, __version__
        from popupclip.ui.about_dialog import find_icon_path

        version_file = (Path(__file__).resolve().parent.parent / "VERSION").read_text(encoding="utf-8").strip()
        self.assertEqual(__app_name__, "PopupClip")
        self.assertEqual(__version__, version_file)
        self.assertEqual(__author__, "Avalos Lucas Seraín")
        self.assertEqual(__author_email__, "avaloslucas@gmail.com")
        icon = find_icon_path()
        self.assertIsNotNone(icon)
        self.assertTrue(icon.is_file())

    def test_urls_and_parsers(self):
        self.assertIn("translate.google.com", build_web_translate_url("hello", "es"))

        g_res = parse_google_response(json.dumps([[["Hola mundo", "Hello world", None, None, 10]], None, "en"]), "es")
        self.assertEqual((g_res.translated_text, g_res.source_lang), ("Hola mundo", "en"))

        l_res = parse_libretranslate_response(
            json.dumps({"translatedText": "Bonjour", "detectedLanguage": {"language": "en"}}), "fr"
        )
        self.assertEqual((l_res.translated_text, l_res.source_lang), ("Bonjour", "en"))

        d_res = parse_deepl_response(
            json.dumps({"translations": [{"detected_source_language": "EN", "text": "Hola"}]}), "es"
        )
        self.assertEqual((d_res.translated_text, d_res.source_lang), ("Hola", "en"))

    def test_translator_http_429_fallback_cache_and_html_sanitization(self):
        import io
        import urllib.error
        from unittest.mock import patch
        from popupclip.translator import (
            Translator,
            format_http_error,
            parse_mymemory_response,
            sanitize_http_error_detail,
            split_text_for_mymemory,
        )

        # 1) HTML error pages (like Google's 429 "Sorry..." page) must NEVER leak raw HTML into the UI
        google_html_429 = (
            '<html><head><meta http-equiv="content-type" content="text/html; charset=utf-8"/>'
            '<title>Sorry...</title><style> body { font-family: verdana; }</style></head><body>Sorry</body></html>'
        )
        self.assertEqual(sanitize_http_error_detail(google_html_429), "")
        msg_429 = format_http_error(429, google_html_429)
        self.assertNotIn("<html", msg_429.lower())
        self.assertIn("429", msg_429)

        # 2) MyMemory parser decodes HTML entities and detects language / quota errors
        mm = parse_mymemory_response(
            json.dumps(
                {
                    "responseData": {"translatedText": "Hola &quot;mundo&quot;", "detectedLanguage": "en"},
                    "quotaFinished": False,
                    "responseStatus": 200,
                }
            ),
            "es",
        )
        self.assertEqual((mm.translated_text, mm.source_lang, mm.target_lang), ('Hola "mundo"', "en", "es"))
        with self.assertRaises(RuntimeError):
            parse_mymemory_response(json.dumps({"quotaFinished": True, "responseStatus": 429}), "es")

        # 3) Byte-bounded MyMemory chunking preserves paragraph vs sentence separators
        long_text = ("Primera oración de prueba bastante larga para superar el límite. " * 9).strip()
        chunks = split_text_for_mymemory(long_text, max_bytes=200, max_chunks=10)
        self.assertGreater(len(chunks), 1)
        for chunk, _sep in chunks:
            self.assertLessEqual(len(chunk.encode("utf-8")), 200)

        # 4) Google HTTP 429 -> seamless MyMemory fallback + cooldown + LRU cache
        calls: list[str] = []

        class FakeResp(io.BytesIO):
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                self.close()

        def fake_urlopen(req, timeout=0):
            url = req.full_url
            calls.append(url)
            if "translate.googleapis.com" in url:
                raise urllib.error.HTTPError(
                    url, 429, "Too Many Requests", {}, io.BytesIO(google_html_429.encode("utf-8"))
                )
            if "api.mymemory.translated.net" in url:
                payload = json.dumps(
                    {
                        "responseData": {"translatedText": "Hola mundo", "detectedLanguage": "en"},
                        "quotaFinished": False,
                        "responseStatus": 200,
                    }
                ).encode("utf-8")
                return FakeResp(payload)
            raise AssertionError(f"Unexpected URL: {url}")

        with tempfile.TemporaryDirectory() as tmp:
            cfg = ConfigManager(Path(tmp) / "config.json")
            tr_obj = Translator(cfg)
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                res1 = tr_obj.translate_sync("Hello world", explicit_target_lang="es")
                self.assertEqual(res1.translated_text, "Hola mundo")
                self.assertEqual(len(calls), 2)  # 1 failed Google 429 + 1 MyMemory fallback

                # Exact repeat hits LRU cache -> 0 new HTTP requests!
                res1_cached = tr_obj.translate_sync("Hello world", explicit_target_lang="es")
                self.assertEqual(res1_cached.translated_text, "Hola mundo")
                self.assertEqual(len(calls), 2)

                # Different text during Google cooldown skips Google directly -> only MyMemory called!
                res2 = tr_obj.translate_sync("Good morning", explicit_target_lang="es")
                self.assertEqual(res2.translated_text, "Hola mundo")
                self.assertEqual(len(calls), 3)
                self.assertIn("api.mymemory.translated.net", calls[-1])

                # Explicit mymemory provider works directly
                cfg.set("translate_provider", "mymemory")
                res3 = tr_obj.translate_sync("See you later", explicit_target_lang="es")
                self.assertEqual(res3.translated_text, "Hola mundo")
                self.assertIn("api.mymemory.translated.net", calls[-1])

            # If both Google & MyMemory fail with HTML 429, user sees clean message with ZERO raw HTML
            def always_429(req, timeout=0):
                raise urllib.error.HTTPError(
                    req.full_url, 429, "Too Many Requests", {}, io.BytesIO(google_html_429.encode("utf-8"))
                )

            tr_fail = Translator(cfg)
            cfg.set("translate_provider", "google")
            with patch("urllib.request.urlopen", side_effect=always_429):
                with self.assertRaises(RuntimeError) as ctx:
                    tr_fail.translate_sync("Another phrase", explicit_target_lang="es")
                self.assertNotIn("<html", str(ctx.exception).lower())
                self.assertIn("429", str(ctx.exception))

    def test_persistent_target_language_preference_and_display_names(self):
        from popupclip.translator import (
            TranslationResult,
            Translator,
            apply_target_language_preference,
            language_display_name,
        )

        self.assertEqual(language_display_name("es"), "Español")
        self.assertEqual(language_display_name("en"), "English")
        self.assertEqual(language_display_name("pt-BR"), "Português")
        self.assertEqual(language_display_name("zh-CN"), "中文")
        self.assertEqual(language_display_name("pl"), "PL")

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg = ConfigManager(cfg_path)
            self.assertEqual(cfg.get("translate_target_lang"), "es")
            self.assertEqual(cfg.get("translate_secondary_lang"), "en")

            # Picking French persists to disk and keeps secondary language distinct
            self.assertEqual(apply_target_language_preference(cfg, "fr"), "fr")
            reloaded = ConfigManager(cfg_path)
            self.assertEqual(reloaded.get("translate_target_lang"), "fr")
            self.assertEqual(reloaded.get("translate_secondary_lang"), "en")

            # Picking English (the current secondary) swaps previous primary ("fr") into secondary
            apply_target_language_preference(reloaded, "en")
            self.assertEqual(reloaded.get("translate_target_lang"), "en")
            self.assertEqual(reloaded.get("translate_secondary_lang"), "fr")

            # Next automatic translation uses the persisted target language ("pt") until changed again
            apply_target_language_preference(reloaded, "pt")
            seen_targets: list[str] = []
            tr_obj = Translator(reloaded)
            tr_obj._dispatch = lambda _p, _txt, tgt, _src: (seen_targets.append(tgt), TranslationResult("Olá", "en", tgt))[1]  # type: ignore[method-assign]
            res = tr_obj.translate_sync("Hello world")
            self.assertEqual(res.target_lang, "pt")
            self.assertEqual(seen_targets, ["pt"])


class TestAppImageSetupAndUpdater(unittest.TestCase):
    def test_clean_appimage_env_and_resolve_setup_bin(self):
        env = clean_appimage_env(
            original_gdk_backend="wayland",
            base_env={
                "APPDIR": "/tmp/.mount_PopupClip_abc",
                "APPIMAGE": "/home/user/AppImages/PopupClip.AppImage",
                "GDK_BACKEND": "x11",
                "PYTHONPATH": "/tmp/.mount_PopupClip_abc/usr/lib/popupclip:/opt/custom",
                "XDG_DATA_DIRS": "/tmp/.mount_PopupClip_abc/usr/share:/usr/share",
            },
        )
        self.assertNotIn("APPDIR", env)
        self.assertNotIn("APPIMAGE", env)
        self.assertEqual(env["GDK_BACKEND"], "wayland")
        self.assertEqual(env["PYTHONPATH"], "/opt/custom")
        self.assertEqual(env["XDG_DATA_DIRS"], "/usr/share")
        self.assertIsNotNone(resolve_appimage_setup_bin())

    def test_desktop_wmclass_patch_and_autostart_and_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            old_env = {k: os.environ.get(k) for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "APPIMAGE_DIR")}
            os.environ["XDG_CONFIG_HOME"] = str(tmp_path / "cfg")
            os.environ["XDG_DATA_HOME"] = str(tmp_path / "data")
            os.environ["APPIMAGE_DIR"] = str(tmp_path / "AppImages")
            try:
                st0 = get_integration_status()
                self.assertFalse(st0.installed)
                self.assertFalse(st0.autostart_enabled)

                sync_autostart_entry(True)
                self.assertTrue(get_integration_status().autostart_enabled)
                sync_autostart_entry(False)
                self.assertFalse(get_integration_status().autostart_enabled)

                apps_dir = tmp_path / "data" / "applications"
                apps_dir.mkdir(parents=True, exist_ok=True)
                appimages_dir = tmp_path / "AppImages"
                appimages_dir.mkdir(parents=True, exist_ok=True)
                fake_ai = appimages_dir / "PopupClip-1.0.0-x86_64.AppImage"
                fake_ai.write_bytes(b"\x7fELFfake")
                desktop = apps_dir / "appimage-setup-popupclip.desktop"
                desktop.write_text(
                    f"[Desktop Entry]\nType=Application\nName=PopupClip\nX-AppImage-Setup-File={fake_ai}\n",
                    encoding="utf-8",
                )
                self.assertTrue(patch_desktop_wm_class(desktop))
                self.assertIn("StartupWMClass=popupclip", desktop.read_text(encoding="utf-8"))
                self.assertFalse(patch_desktop_wm_class(desktop))

                st1 = get_integration_status()
                self.assertTrue(st1.installed)
                self.assertEqual(st1.installed_appimage_path, str(fake_ai))
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_updater_semver_assets_checksum_and_404_unpublished(self):
        import urllib.error
        from unittest.mock import patch

        self.assertTrue(is_newer_version("1.0.0", "1.0.1"))
        self.assertTrue(is_newer_version("1.0.0", "v1.1.0"))
        self.assertTrue(is_newer_version("1.0.1-rc.1", "1.0.1"))
        self.assertFalse(is_newer_version("1.0.0", "1.0.0"))
        self.assertFalse(is_newer_version("1.2.0", "1.1.9"))
        self.assertEqual(normalize_version_display("v1.2.3"), "1.2.3")

        assets = [
            {
                "name": "PopupClip-1.1.0-arm64.AppImage",
                "browser_download_url": "https://github.com/avaloslucas/popupclip/releases/download/v1.1.0/PopupClip-1.1.0-arm64.AppImage",
                "size": 70000,
            },
            {
                "name": "PopupClip-1.1.0-x86_64.AppImage",
                "browser_download_url": "https://github.com/avaloslucas/popupclip/releases/download/v1.1.0/PopupClip-1.1.0-x86_64.AppImage",
                "size": 75000,
            },
            {
                "name": "PopupClip-1.1.0-x86_64.AppImage.sha256",
                "browser_download_url": "https://github.com/avaloslucas/popupclip/releases/download/v1.1.0/PopupClip-1.1.0-x86_64.AppImage.sha256",
                "size": 100,
            },
        ]
        chosen = select_appimage_asset(assets)
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen["name"], "PopupClip-1.1.0-x86_64.AppImage")
        csum = select_checksum_asset(assets, chosen["name"])
        self.assertIsNotNone(csum)
        self.assertEqual(csum["name"], "PopupClip-1.1.0-x86_64.AppImage.sha256")

        h = "6e6f762c5502348419314afacffc4402f8619565b4d11e61023dcc8b7d23f1f6"
        self.assertEqual(parse_expected_sha256(f"{h}  dist/PopupClip-1.1.0-x86_64.AppImage\n", chosen["name"]), h)
        self.assertTrue(is_trusted_github_url(chosen["browser_download_url"]))
        self.assertFalse(is_trusted_github_url("https://evil.example.com/PopupClip.AppImage"))

        # Graceful HTTP 404 when repo isn't published on GitHub yet
        def fake_urlopen(_req, timeout=0):
            raise urllib.error.HTTPError("https://api.github.com/...", 404, "Not Found", {}, None)

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            info = check_for_updates(current_version="1.0.0")
            self.assertFalse(info.update_available)
            self.assertFalse(info.repo_published)
            self.assertIn("aún no tiene publicaciones", info.status_message)

    def test_sync_desktop_launchers_updates_gnome_and_autostart_and_removes_duplicates(self):
        from popupclip.appimage_setup import (
            cleanup_old_installed_appimages,
            sync_desktop_launchers,
        )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            old_env = {k: os.environ.get(k) for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "APPIMAGE_DIR")}
            os.environ["XDG_CONFIG_HOME"] = str(tmp_path / "cfg")
            os.environ["XDG_DATA_HOME"] = str(tmp_path / "data")
            os.environ["APPIMAGE_DIR"] = str(tmp_path / "AppImages")
            try:
                appimages_dir = tmp_path / "AppImages"
                apps_dir = tmp_path / "data" / "applications"
                autostart_dir = tmp_path / "cfg" / "autostart"
                appimages_dir.mkdir(parents=True)
                apps_dir.mkdir(parents=True)
                autostart_dir.mkdir(parents=True)

                old_ai = appimages_dir / "PopupClip-1.1.3-x86_64.AppImage"
                new_ai = appimages_dir / "PopupClip-1.1.4-x86_64.AppImage"
                other_ai = appimages_dir / "GNUSync-0.1.9-x86_64.AppImage"
                old_ai.write_bytes(b"\x7fELFold")
                new_ai.write_bytes(b"\x7fELFnew")
                other_ai.write_bytes(b"\x7fELFother")

                canonical = apps_dir / "appimage-setup-popupclip.desktop"
                canonical.write_text(
                    "[Desktop Entry]\n"
                    "Type=Application\n"
                    "Name=PopupClip\n"
                    f'Exec="{old_ai}"\n'
                    "X-AppImage-Version=1.1.3\n"
                    f"X-AppImage-Setup-File={old_ai}\n",
                    encoding="utf-8",
                )
                dup_desktop = apps_dir / "appimage-setup-popupclip-1-1-3.desktop"
                dup_desktop.write_text(
                    f'[Desktop Entry]\nType=Application\nName=PopupClip\nExec="{old_ai}"\n',
                    encoding="utf-8",
                )
                custom_desktop = apps_dir / "popupclip.desktop"
                custom_desktop.write_text(
                    f'[Desktop Entry]\nType=Application\nName=PopupClip\nExec="{old_ai}" %U\n',
                    encoding="utf-8",
                )
                unrelated = apps_dir / "firefox.desktop"
                unrelated.write_text("[Desktop Entry]\nType=Application\nName=Firefox\nExec=/usr/bin/firefox %u\n", encoding="utf-8")

                autostart = autostart_dir / "popupclip.desktop"
                autostart.write_text(
                    f'[Desktop Entry]\nType=Application\nName=PopupClip\nExec="{old_ai}"\n',
                    encoding="utf-8",
                )

                # Cleanup removes old PopupClip AppImage but keeps new PopupClip & unrelated AppImages
                self.assertEqual(cleanup_old_installed_appimages(new_ai), 1)
                self.assertFalse(old_ai.exists())
                self.assertTrue(new_ai.is_file())
                self.assertTrue(other_ai.is_file())

                # Full sync updates canonical, custom (%U preserved), autostart, removes stale duplicate, ignores Firefox
                changed = sync_desktop_launchers(new_ai, version="1.1.4", old_appimage=old_ai)
                self.assertGreaterEqual(changed, 4)
                self.assertFalse(dup_desktop.exists())

                canon_txt = canonical.read_text(encoding="utf-8")
                self.assertIn(f'Exec="{new_ai}"', canon_txt)
                self.assertIn(f"X-AppImage-Setup-File={new_ai}", canon_txt)
                self.assertIn("X-AppImage-Version=1.1.4", canon_txt)
                self.assertIn("StartupWMClass=popupclip", canon_txt)

                self.assertIn(f'Exec="{new_ai}" %U', custom_desktop.read_text(encoding="utf-8"))
                self.assertIn(f'Exec="{new_ai}"', autostart.read_text(encoding="utf-8"))
                self.assertEqual(
                    unrelated.read_text(encoding="utf-8"),
                    "[Desktop Entry]\nType=Application\nName=Firefox\nExec=/usr/bin/firefox %u\n",
                )

                # Self-heal (only_broken=True) is a no-op when already valid, and heals broken autostart
                self.assertEqual(sync_desktop_launchers(new_ai, version="1.1.4", only_broken=True), 0)
                autostart.write_text(
                    f'[Desktop Entry]\nType=Application\nName=PopupClip\nExec="{old_ai}"\n',
                    encoding="utf-8",
                )
                self.assertEqual(sync_desktop_launchers(new_ai, version="1.1.4", only_broken=True), 1)
                self.assertIn(f'Exec="{new_ai}"', autostart.read_text(encoding="utf-8"))
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_download_and_install_update_updates_launchers_in_both_modes(self):
        import hashlib
        import io
        from unittest.mock import MagicMock, patch
        from popupclip.updater import UpdateInfo, download_and_install_update

        fake_payload = b"\x7fELF" + b"0" * (20 * 1024)
        fake_sha = hashlib.sha256(fake_payload).hexdigest()

        class FakeResp(io.BytesIO):
            def __init__(self, data: bytes):
                super().__init__(data)
                self.headers = {"Content-Length": str(len(data))}

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                self.close()

        def make_opener(asset_name: str):
            opener = MagicMock()

            def _open(req, timeout=0):
                if req.full_url.endswith(".sha256"):
                    return FakeResp(f"{fake_sha}  {asset_name}\n".encode("utf-8"))
                return FakeResp(fake_payload)

            opener.open.side_effect = _open
            return opener

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            old_env = {k: os.environ.get(k) for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "APPIMAGE_DIR", "APPIMAGE")}
            os.environ["XDG_CONFIG_HOME"] = str(tmp_path / "cfg")
            os.environ["XDG_DATA_HOME"] = str(tmp_path / "data")
            os.environ["XDG_CACHE_HOME"] = str(tmp_path / "cache")
            os.environ["APPIMAGE_DIR"] = str(tmp_path / "AppImages")
            try:
                appimages_dir = tmp_path / "AppImages"
                apps_dir = tmp_path / "data" / "applications"
                autostart_dir = tmp_path / "cfg" / "autostart"
                appimages_dir.mkdir(parents=True)
                apps_dir.mkdir(parents=True)
                autostart_dir.mkdir(parents=True)

                old_ai = appimages_dir / "PopupClip-1.1.3-x86_64.AppImage"
                old_ai.write_bytes(b"\x7fELF" + b"x" * 100)
                os.environ["APPIMAGE"] = str(old_ai)

                canonical = apps_dir / "appimage-setup-popupclip.desktop"
                canonical.write_text(
                    "[Desktop Entry]\nType=Application\nName=PopupClip\n"
                    f'Exec="{old_ai}"\nX-AppImage-Version=1.1.3\nX-AppImage-Setup-File={old_ai}\n',
                    encoding="utf-8",
                )
                autostart = autostart_dir / "popupclip.desktop"
                autostart.write_text(
                    f'[Desktop Entry]\nType=Application\nName=PopupClip\nExec="{old_ai}"\n',
                    encoding="utf-8",
                )

                info = UpdateInfo(
                    current_version="1.1.3",
                    latest_version="1.1.4",
                    update_available=True,
                    repo_published=True,
                    status_message="",
                    release_name="v1.1.4",
                    release_notes="",
                    release_url="https://github.com/avaloslucas/popupclip/releases/tag/v1.1.4",
                    asset_name="PopupClip-1.1.4-x86_64.AppImage",
                    download_url="https://github.com/avaloslucas/popupclip/releases/download/v1.1.4/PopupClip-1.1.4-x86_64.AppImage",
                    asset_size=len(fake_payload),
                    checksum_url="https://github.com/avaloslucas/popupclip/releases/download/v1.1.4/PopupClip-1.1.4-x86_64.AppImage.sha256",
                    can_auto_update=True,
                )

                # Mode 1: appimage-setup copies the new AppImage but (simulating a bug) forgets to update .desktop
                def fake_setup_run(cmd, **_kw):
                    src_dl = Path(cmd[2])
                    dest = appimages_dir / src_dl.name
                    dest.write_bytes(src_dl.read_bytes())
                    res = MagicMock()
                    res.returncode = 0
                    res.stdout = ""
                    res.stderr = ""
                    return res

                with (
                    patch("popupclip.updater._trusted_opener", return_value=make_opener(info.asset_name)),
                    patch("popupclip.updater.subprocess.run", side_effect=fake_setup_run),
                    patch("popupclip.appimage_setup.refresh_desktop_database"),
                ):
                    target = download_and_install_update(info)

                new_ai = appimages_dir / "PopupClip-1.1.4-x86_64.AppImage"
                self.assertEqual(target, new_ai)
                self.assertTrue(new_ai.is_file())
                self.assertFalse(old_ai.exists())
                self.assertIn(f'Exec="{new_ai}"', canonical.read_text(encoding="utf-8"))
                self.assertIn(f"X-AppImage-Setup-File={new_ai}", canonical.read_text(encoding="utf-8"))
                self.assertIn("X-AppImage-Version=1.1.4", canonical.read_text(encoding="utf-8"))
                self.assertIn(f'Exec="{new_ai}"', autostart.read_text(encoding="utf-8"))

                # Mode 2: fallback without appimage-setup (resolve_appimage_setup_bin -> None) still renames & syncs launchers!
                os.environ["APPIMAGE"] = str(new_ai)
                info2 = UpdateInfo(
                    current_version="1.1.4",
                    latest_version="1.1.5",
                    update_available=True,
                    repo_published=True,
                    status_message="",
                    release_name="v1.1.5",
                    release_notes="",
                    release_url="https://github.com/avaloslucas/popupclip/releases/tag/v1.1.5",
                    asset_name="PopupClip-1.1.5-x86_64.AppImage",
                    download_url="https://github.com/avaloslucas/popupclip/releases/download/v1.1.5/PopupClip-1.1.5-x86_64.AppImage",
                    asset_size=len(fake_payload),
                    checksum_url="https://github.com/avaloslucas/popupclip/releases/download/v1.1.5/PopupClip-1.1.5-x86_64.AppImage.sha256",
                    can_auto_update=True,
                )
                with (
                    patch("popupclip.updater._trusted_opener", return_value=make_opener(info2.asset_name)),
                    patch("popupclip.updater.resolve_appimage_setup_bin", return_value=None),
                    patch("popupclip.appimage_setup.refresh_desktop_database"),
                ):
                    target2 = download_and_install_update(info2)

                ai_115 = appimages_dir / "PopupClip-1.1.5-x86_64.AppImage"
                self.assertEqual(target2, ai_115)
                self.assertTrue(ai_115.is_file())
                self.assertFalse(new_ai.exists())
                self.assertIn(f'Exec="{ai_115}"', canonical.read_text(encoding="utf-8"))
                self.assertIn("X-AppImage-Version=1.1.5", canonical.read_text(encoding="utf-8"))
                self.assertIn(f'Exec="{ai_115}"', autostart.read_text(encoding="utf-8"))
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_startup_update_check_silent_when_no_update_and_offers_when_available(self):
        from unittest.mock import MagicMock, patch
        from popupclip.main import PopupClipApp
        from popupclip.updater import UpdateInfo

        app = PopupClipApp.__new__(PopupClipApp)
        app._running = True
        app._checking_updates = False
        app._check_updates_interactive = False
        app._startup_update_retried = False
        app._retry_update_timer_id = 0
        app._latest_update_info = None
        app._update_status_text = ""
        app._notified_update_version = ""
        app._floating_bar = MagicMock()
        app._refresh_system_views = MagicMock()
        app.open_update_dialog = MagicMock()

        up_to_date = UpdateInfo(
            current_version="1.1.4",
            latest_version="1.1.4",
            update_available=False,
            repo_published=True,
            status_message="",
            release_name="v1.1.4",
            release_notes="",
            release_url="https://github.com/avaloslucas/popupclip/releases",
        )
        newer = UpdateInfo(
            current_version="1.1.4",
            latest_version="1.2.0",
            update_available=True,
            repo_published=True,
            status_message="",
            release_name="v1.2.0",
            release_notes="New features",
            release_url="https://github.com/avaloslucas/popupclip/releases/tag/v1.2.0",
            can_auto_update=True,
        )

        with (
            patch("popupclip.main.send_desktop_notification") as mock_notify,
            patch("popupclip.main.GLib.timeout_add_seconds", return_value=42) as mock_retry,
        ):
            # 1) Startup silent check + network error -> ZERO UI, schedules one-shot silent retry
            app._checking_updates = True
            app._check_updates_interactive = False
            app._on_update_check_done(None, "Network unreachable")
            app._floating_bar.show_toast.assert_not_called()
            mock_notify.assert_not_called()
            app.open_update_dialog.assert_not_called()
            self.assertEqual(mock_retry.call_count, 1)

            # 2) Startup silent check + no updates -> ZERO UI
            app._checking_updates = True
            app._check_updates_interactive = False
            app._on_update_check_done(up_to_date, None)
            app._floating_bar.show_toast.assert_not_called()
            mock_notify.assert_not_called()
            app.open_update_dialog.assert_not_called()

            # 3) Startup silent check + newer version -> offers update (notification + dialog, no redundant toast)
            app._checking_updates = True
            app._check_updates_interactive = False
            app._on_update_check_done(newer, None)
            mock_notify.assert_called_once()
            app.open_update_dialog.assert_called_once()
            app._floating_bar.show_toast.assert_not_called()

            # 4) Subsequent silent periodic check for same version -> does not spam user again
            app._checking_updates = True
            app._check_updates_interactive = False
            app._on_update_check_done(newer, None)
            self.assertEqual(mock_notify.call_count, 1)
            self.assertEqual(app.open_update_dialog.call_count, 1)

            # 5) Manual interactive check when up-to-date -> shows toast feedback
            app._checking_updates = True
            app._check_updates_interactive = True
            app._on_update_check_done(up_to_date, None)
            app._floating_bar.show_toast.assert_called_once()

            # 6) Manual click while silent check in-flight upgrades interactive flag
            app._checking_updates = True
            app._check_updates_interactive = False
            app.check_updates(interactive=True)
            self.assertTrue(app._check_updates_interactive)


class TestUniversalPlatformLayer(unittest.TestCase):
    def test_detect_session_info_across_wayland_compositors(self):
        from popupclip.platform import detect_session_info

        # 1) Hyprland with GtkLayerShell & wl-paste -> native Wayland + LayerShell + wl-clipboard
        hypr = detect_session_info(
            {
                "WAYLAND_DISPLAY": "wayland-1",
                "HYPRLAND_INSTANCE_SIGNATURE": "abc_123",
                "XDG_CURRENT_DESKTOP": "AvalOSDE",
            },
            layer_shell_available=True,
            wl_paste_available=True,
        )
        self.assertEqual(hypr.session_type, "wayland")
        self.assertEqual(hypr.compositor, "hyprland")
        self.assertEqual(hypr.gdk_backend, "wayland")
        self.assertTrue(hypr.has_wayland)
        self.assertTrue(hypr.prefer_layer_shell)
        self.assertTrue(hypr.use_wl_clipboard)

        # 2) Hyprland WITHOUT GtkLayerShell -> still 100% Wayland, keeps wl-clipboard
        hypr_no_ls = detect_session_info(
            {
                "WAYLAND_DISPLAY": "wayland-1",
                "HYPRLAND_INSTANCE_SIGNATURE": "abc_123",
            },
            layer_shell_available=False,
            wl_paste_available=True,
        )
        self.assertEqual(hypr_no_ls.gdk_backend, "wayland")
        self.assertFalse(hypr_no_ls.prefer_layer_shell)
        self.assertTrue(hypr_no_ls.use_wl_clipboard)

        # 3) GNOME Wayland (Mutter) -> 100% native Wayland (no LayerShell protocol in Mutter)
        gnome = detect_session_info(
            {
                "WAYLAND_DISPLAY": "wayland-0",
                "XDG_CURRENT_DESKTOP": "ubuntu:GNOME",
            },
            layer_shell_available=True,
            wl_paste_available=True,
        )
        self.assertEqual(gnome.compositor, "gnome")
        self.assertEqual(gnome.gdk_backend, "wayland")
        self.assertFalse(gnome.prefer_layer_shell)
        self.assertFalse(gnome.use_wl_clipboard)

        # 4) KDE Plasma Wayland -> native Wayland + LayerShell + wl-clipboard
        kde = detect_session_info(
            {
                "WAYLAND_DISPLAY": "wayland-0",
                "KDE_FULL_SESSION": "true",
                "XDG_CURRENT_DESKTOP": "KDE",
            },
            layer_shell_available=True,
            wl_paste_available=True,
        )
        self.assertEqual(kde.compositor, "kde")
        self.assertEqual(kde.gdk_backend, "wayland")
        self.assertTrue(kde.prefer_layer_shell)
        self.assertTrue(kde.use_wl_clipboard)

        # 5) Sway, Niri, COSMIC & wlroots compositors -> native Wayland + LayerShell + wl-clipboard
        for env_map, expected_comp in (
            ({"WAYLAND_DISPLAY": "wayland-1", "SWAYSOCK": "/run/user/1000/sway.sock"}, "sway"),
            ({"WAYLAND_DISPLAY": "wayland-1", "NIRI_SOCKET": "/run/user/1000/niri.sock"}, "niri"),
            ({"WAYLAND_DISPLAY": "wayland-1", "XDG_CURRENT_DESKTOP": "COSMIC"}, "cosmic"),
            ({"WAYLAND_DISPLAY": "wayland-1", "XDG_CURRENT_DESKTOP": "river"}, "wlroots"),
        ):
            info = detect_session_info(env_map, layer_shell_available=True, wl_paste_available=True)
            self.assertEqual(info.compositor, expected_comp)
            self.assertEqual(info.gdk_backend, "wayland")
            self.assertTrue(info.prefer_layer_shell)
            self.assertTrue(info.use_wl_clipboard)

        # 6) Missing WAYLAND_DISPLAY -> has_wayland=False, gdk_backend still "wayland"
        no_wl = detect_session_info(
            {"XDG_CURRENT_DESKTOP": "XFCE"},
            layer_shell_available=True,
            wl_paste_available=True,
        )
        self.assertFalse(no_wl.has_wayland)
        self.assertEqual(no_wl.gdk_backend, "wayland")
        self.assertFalse(no_wl.prefer_layer_shell)
        self.assertFalse(no_wl.use_wl_clipboard)

    def test_clipboard_manager_is_pure_wayland(self):
        from popupclip.clipboard import ClipboardManager

        self.assertFalse(hasattr(ClipboardManager, "_commit_x11_clipboard"))

    def test_hyprland_workarea_and_sway_tree_helpers(self):
        from unittest.mock import patch
        from popupclip.platform import (
            SessionInfo,
            _find_sway_focused_node,
            get_compositor_monitor_workarea,
        )

        hypr_info = SessionInfo("wayland", "hyprland", "Hyprland", "wayland-1", True, "wayland", True, True)
        fake_mons = [
            {
                "name": "eDP-1",
                "x": 0,
                "y": 0,
                "width": 2880,
                "height": 1800,
                "scale": 2.0,
                "transform": 0,
                "reserved": [0, 32, 0, 48],
                "focused": True,
            },
            {
                "name": "DP-1",
                "x": 1440,
                "y": 0,
                "width": 1920,
                "height": 1080,
                "scale": 1.0,
                "transform": 1,  # rotated 90 deg -> 1080x1920 logical
                "reserved": [0, 0, 0, 0],
                "focused": False,
            },
        ]
        with (
            patch("popupclip.platform.get_session_info", return_value=hypr_info),
            patch("popupclip.platform.query_hyprland_monitors", return_value=fake_mons),
        ):
            self.assertEqual(get_compositor_monitor_workarea(500, 400), (0, 32, 1440, 820))
            self.assertEqual(get_compositor_monitor_workarea(1600, 500), (1440, 0, 1080, 1920))

        sway_tree = {
            "type": "root",
            "nodes": [
                {
                    "type": "output",
                    "nodes": [
                        {
                            "type": "con",
                            "focused": True,
                            "app_id": "foot",
                            "rect": {"x": 100, "y": 40, "width": 800, "height": 600},
                        }
                    ],
                }
            ],
        }
        focused = _find_sway_focused_node(sway_tree)
        self.assertIsNotNone(focused)
        self.assertEqual(focused["app_id"], "foot")

    def test_selection_monitor_compositor_pointer_exclusion_and_window_dismiss(self):
        from unittest.mock import patch
        from popupclip.selection_monitor import SelectionMonitor

        with tempfile.TemporaryDirectory() as tmp:
            cfg = ConfigManager(Path(tmp) / "config.json")
            cfg.set("excluded_apps", ["keepassxc"])
            emitted: list[tuple] = []
            cleared: list[int] = []
            popup_vis = {"on": False}

            mon = SelectionMonitor(
                cfg,
                FakeClipboard(),
                on_selection=lambda t, x, y, by, kind: emitted.append((t, x, y, by, kind)),
                on_selection_cleared=lambda: cleared.append(1),
                has_any_popup_visible=lambda: popup_vis["on"],
            )

            # 1) Live compositor pointer is used as primary fallback anchor
            with patch("popupclip.selection_monitor.query_compositor_pointer", return_value=(912, 540)):
                anchor = mon._resolve_fallback_anchor()
                self.assertEqual(anchor.method, "compositor_pointer")
                self.assertEqual((anchor.x, anchor.top_y), (912, 540))

            # 2) Excluded app discovered via compositor IPC suppresses emission
            mon._pending_payload = ("secret-pass", None, "primary", "")
            with (
                patch("popupclip.selection_monitor.query_compositor_active_window", return_value=("KeePassXC", (0, 0, 800, 600))),
                patch("popupclip.selection_monitor.query_compositor_pointer", return_value=(400, 300)),
            ):
                mon._flush_pending()
            self.assertEqual(emitted, [])

            # 3) Non-excluded terminal emits at live compositor pointer & tracks last_app_name
            mon._pending_payload = ("hello hyprland", None, "primary", "")
            with (
                patch("popupclip.selection_monitor.query_compositor_active_window", return_value=("foot", (100, 40, 700, 600))),
                patch("popupclip.selection_monitor.query_compositor_pointer", return_value=(320, 260)),
            ):
                mon._flush_pending()
            self.assertEqual(len(emitted), 1)
            self.assertEqual(emitted[0][:3], ("hello hyprland", 320, 260))
            self.assertEqual(mon.last_app_name, "foot")

            # 4) Window switch event from compositor dismisses visible popup after grace window
            popup_vis["on"] = True
            mon._last_emitted_at = 0.0
            mon._on_compositor_window_changed("firefox")
            self.assertEqual(len(cleared), 1)
            self.assertEqual(mon.last_app_name, "firefox")
            mon.stop()

    def test_wayland_active_watch_dismisses_on_window_id_change_and_pointer_escape(self):
        import time
        from unittest.mock import patch
        from popupclip.selection_monitor import (
            UNTRACKED_HOVER_LEAVE_DISMISS_SEC,
            UNTRACKED_IDLE_DISMISS_SEC,
            UNTRACKED_POINTER_GRACE_SEC,
            SelectionMonitor,
        )

        with tempfile.TemporaryDirectory() as tmp:
            cfg = ConfigManager(Path(tmp) / "config.json")
            cleared_flags: list[bool] = []
            hovered = {"on": False}
            popup_vis = {"on": True}
            popover_vis = {"on": False}

            mon = SelectionMonitor(
                cfg,
                FakeClipboard(),
                on_selection=lambda *_a: None,
                on_selection_cleared=lambda focus_lost=False: cleared_flags.append(bool(focus_lost)),
                is_bar_hovered=lambda: hovered["on"],
                has_any_popup_visible=lambda: popup_vis["on"],
                has_popover_visible=lambda: popover_vis["on"],
            )

            # 1) Switching between two windows of the SAME class (e.g. 2x foot: 0x1 -> 0x2) dismisses with focus_lost=True
            mon._active_window_id = "0x1111"
            with patch("popupclip.selection_monitor.query_compositor_active_window_id", return_value="0x2222"):
                mon._poll_active_selection()
            self.assertEqual(cleared_flags, [True])

            # 2) Same window stays focused + non-AT-SPI terminal: moving cursor far away from selection & bar dismisses
            mon._active_window_id = "0x2222"
            mon._active_anchor_xy = (400, 400)
            mon._current_own_rect = (300, 340, 220, 44)
            mon._untracked_shown_at = time.monotonic() - (UNTRACKED_POINTER_GRACE_SEC + 0.2)
            mon._untracked_unhovered_since = time.monotonic()
            mon._untracked_was_hovered = False
            with (
                patch("popupclip.selection_monitor.query_compositor_active_window_id", return_value="0x2222"),
                patch("popupclip.selection_monitor.query_compositor_pointer", return_value=(420, 360)),
            ):
                mon._poll_active_selection()
            self.assertEqual(len(cleared_flags), 1, "Must NOT dismiss while cursor is near selection/bar")

            with (
                patch("popupclip.selection_monitor.query_compositor_active_window_id", return_value="0x2222"),
                patch("popupclip.selection_monitor.query_compositor_pointer", return_value=(900, 820)),
            ):
                mon._poll_active_selection()
            self.assertEqual(len(cleared_flags), 2, "Must dismiss when cursor moves far away in non-AT-SPI app")

            # 3) Hovering bar pauses untracked dismiss; leaving bar for > grace dismisses
            hovered["on"] = True
            mon._untracked_unhovered_since = time.monotonic() - 10.0
            with (
                patch("popupclip.selection_monitor.query_compositor_active_window_id", return_value="0x2222"),
                patch("popupclip.selection_monitor.query_compositor_pointer", return_value=(900, 820)),
            ):
                mon._poll_active_selection()
            self.assertEqual(len(cleared_flags), 2)
            self.assertTrue(mon._untracked_was_hovered)

            hovered["on"] = False
            mon._untracked_unhovered_since = time.monotonic() - (UNTRACKED_HOVER_LEAVE_DISMISS_SEC + 0.1)
            with patch("popupclip.selection_monitor.query_compositor_active_window_id", return_value="0x2222"):
                mon._poll_active_selection()
            self.assertEqual(len(cleared_flags), 3)

            # 4) Idle fallback in non-AT-SPI app (no pointer escape, never hovered)
            mon._untracked_was_hovered = False
            mon._untracked_shown_at = time.monotonic() - (UNTRACKED_IDLE_DISMISS_SEC + 0.2)
            mon._untracked_unhovered_since = time.monotonic() - (UNTRACKED_IDLE_DISMISS_SEC + 0.2)
            with (
                patch("popupclip.selection_monitor.query_compositor_active_window_id", return_value="0x2222"),
                patch("popupclip.selection_monitor.query_compositor_pointer", return_value=None),
            ):
                mon._poll_active_selection()
            self.assertEqual(len(cleared_flags), 4)
            mon.stop()


class TestSelfLearningFixit(unittest.TestCase):
    def test_fixit_rules_schema_and_learn_workflow(self):
        import json
        import shutil
        import subprocess

        repo_root = Path(__file__).resolve().parent.parent
        rules_file = repo_root / "scripts" / "fixit_rules.json"
        fixit_sh = repo_root / "scripts" / "fixit.sh"
        self.assertTrue(rules_file.is_file())
        self.assertTrue(fixit_sh.is_file())

        data = json.loads(rules_file.read_text(encoding="utf-8"))
        self.assertEqual(data.get("schema_version"), 1)
        rules = data.get("rules", [])
        self.assertGreaterEqual(len(rules), 10)
        ids = [r["id"] for r in rules]
        self.assertEqual(len(ids), len(set(ids)), "Rule IDs must be unique")

        # Exercise --learn inside an isolated sandbox copy without mutating the repo
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp) / "repo"
            (sandbox / "scripts").mkdir(parents=True)
            (sandbox / "popupclip").mkdir(parents=True)
            shutil.copy2(fixit_sh, sandbox / "scripts" / "fixit.sh")
            os.chmod(sandbox / "scripts" / "fixit.sh", 0o755)
            (sandbox / "scripts" / "fixit_rules.json").write_text(
                json.dumps({"schema_version": 1, "project": "PopupClip", "rules": []}, indent=2),
                encoding="utf-8",
            )
            (sandbox / "popupclip" / "sample.py").write_text(
                "WAYLAND_ONLY = True\n",
                encoding="utf-8",
            )

            # 1) Learning a valid rule succeeds, writes JSON and appends to fixit.sh
            res_ok = subprocess.run(
                [
                    str(sandbox / "scripts" / "fixit.sh"),
                    "--learn",
                    "wayland",
                    "Sample guard must remain present",
                    "--id",
                    "sample-guard",
                    "--type",
                    "regex_present",
                    "--path",
                    "popupclip/sample.py",
                    "--pattern",
                    "WAYLAND_ONLY\\s*=\\s*True",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_ok.returncode, 0, res_ok.stderr)
            learned = json.loads((sandbox / "scripts" / "fixit_rules.json").read_text(encoding="utf-8"))
            self.assertEqual(len(learned["rules"]), 1)
            self.assertEqual(learned["rules"][0]["id"], "sample-guard")
            self.assertIn("(wayland/sample-guard)", (sandbox / "scripts" / "fixit.sh").read_text(encoding="utf-8"))

            # 2) Learning a rule that fails right now is rejected without --force
            res_bad = subprocess.run(
                [
                    str(sandbox / "scripts" / "fixit.sh"),
                    "--learn",
                    "wayland",
                    "Must reject unverified rule",
                    "--id",
                    "bad-rule",
                    "--type",
                    "regex_present",
                    "--path",
                    "popupclip/sample.py",
                    "--pattern",
                    "NON_EXISTENT_TOKEN_XYZ",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(res_bad.returncode, 0)
            learned_after = json.loads((sandbox / "scripts" / "fixit_rules.json").read_text(encoding="utf-8"))
            self.assertEqual(len(learned_after["rules"]), 1)


if __name__ == "__main__":
    unittest.main()
