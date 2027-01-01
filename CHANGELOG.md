# Changelog — PopupClip

Todos los cambios relevantes de **PopupClip** (autor: Avalos Lucas Seraín `<avaloslucas@gmail.com>`) se versionan siguiendo Semantic Versioning (`MAJOR.MINOR.PATCH`).

## [2.0.0] — 2027-01-01
### Cambiado (Breaking — 100% Wayland nativo)
- **Migración completa a Wayland nativo (`platform.py`, `clipboard.py`, `selection_monitor.py`, `main.py`, `tray.py`, `floating_bar.py`, `translate_popover.py`, `send_to_popover.py`, `positioning.py`)**:
  - Fuerza `GDK_BACKEND=wayland` y precarga `libgtk-layer-shell.so.0` antes de inicializar GTK; valida presencia de `WAYLAND_DISPLAY` al iniciar con mensaje bilingüe claro.
  - Eliminados por completo todos los caminos y hacks legados de X11/XWayland: ventana fantasma 1×1 `_focus_helper` de `ClipboardManager`, `Gtk.StatusIcon` en `tray.py`, sondeo de botones del puntero root de GDK/X11 (`BUTTON_POLL_MS` / `_poll_button_release`), `WindowType.POPUP`, `x11_type_hint`, `is_wayland_display`, `has_x11` y `POPUPCLIP_BACKEND=x11`.
  - Overlays, toasts y popovers 100% vía `GtkLayerShell` (`Layer.OVERLAY`, `KeyboardMode.NONE` / `ON_DEMAND`), portapapeles vía `wl-copy`/`wl-paste` (`data-control`) con respaldo nativo GTK3 Wayland, bandeja vía `StatusNotifierItem` (`AyatanaAppIndicator3` / `AppIndicator3`) e IPC nativo para Hyprland, Sway, Niri y GNOME.
### Añadido
- **Sistema autoaprendible `fixit` (`scripts/fixit.sh`, `scripts/fixit_rules.json`, `.agents/skills/fixit/SKILL.md`, `AGENTS.md`)**:
  - Auditoría integral de 5 pilares (`--quick`, `--full`, `--repair`, `--auto`) que verifica SAST/invariantes 100% Wayland, dependencias Wayland/GI, pruebas unitarias + AppImage + sesión Wayland/Hyprland en vivo, hardening de permisos/socket DAST y la base persistente de reglas aprendidas (`scripts/fixit_rules.json`).
  - Comando `--learn` para que cualquier agente o desarrollador convierta cada bug corregido en una regla de regresión verificable automáticamente en futuras ejecuciones (soportando `regex_present`, `regex_absent`, `file_exists`, `file_absent` y `unittest_case`).

## [1.2.1] — 2026-12-31
### Corregido
- **Cierre inmediato al quitar selección o perder foco en Wayland / Hyprland (`platform.py`, `selection_monitor.py`, `main.py`, `translate_popover.py`, `send_to_popover.py`)**:
  - **Vaciado de `PRIMARY` en Wayland**: `wl-paste --primary --watch` solo notifica selecciones nuevas y no vaciados; ahora `_poll_active_selection()` comprueba de forma asíncrona `has_wl_primary_selection()` (`wl-paste --primary --list-types`, ~1–2 ms) únicamente mientras la barra está visible y cierra al instante al desseleccionar.
  - **Seguimiento por ID único de ventana activa (`address` en Hyprland, `id` en Sway)**: detecta cambios de foco incluso entre dos ventanas de la misma aplicación (p. ej. dos terminales `foot` lado a lado) o al enfocar el escritorio/panel.
  - **Eventos completos en `HyprlandEventWatcher`**: escucha `activewindowv2>>`, `focusedmon>>`, `closewindow>>` y `openlayer>>` (excluyendo `popupclip-*`) además de `activewindow>>` y `workspace>>`, cerrando también popovers no fijados al cambiar de ventana/escritorio.
  - **Respaldo inteligente para terminales sin AT-SPI que retienen `PRIMARY`**: si no existe un nodo AT-SPI activo y no hay popover abierto, la barra se cierra automáticamente al alejar el cursor de la selección/barra, al salir tras pasar el puntero por encima o tras inactividad sin hover (sin afectar apps con AT-SPI como Chrome/Firefox/LibreOffice).

## [1.2.0] — 2026-12-31
### Añadido
- **Soporte universal de escritorios GNU/Linux — Wayland nativo, XWayland y X11 (`popupclip/platform.py`)**:
  - Nueva capa de plataforma que detecta automáticamente el compositor y elige el backend óptimo antes de iniciar GTK (`POPUPCLIP_BACKEND=wayland|x11` opcional para forzar manualmente):
    - **Hyprland, Sway, Niri, COSMIC, KDE Plasma y compositores wlroots**: ejecuta en **Wayland nativo** con **`GtkLayerShell` (`wlr-layer-shell`, capa `OVERLAY`)** sin requerir `windowrules`, con HiDPI nativo nítido, posicionamiento exacto `(x, y)` por monitor, barra flotante y toasts sin robo de foco (`KeyboardMode.NONE`) y popovers de Traducción/Enviar enfocables (`KeyboardMode.ON_DEMAND`).
    - **GNOME Wayland (Mutter)**: conserva automáticamente el modo XWayland probado y `org.gnome.Shell.Introspect`.
    - **X11 (XFCE, Cinnamon, MATE, LXQt, i3, Openbox, etc.)**: ejecuta en X11 nativo con `win.move()` y `Gtk.Clipboard`.
  - **Vigilancia de portapapeles Wayland `data-control` (`WaylandClipboardWatcher`)**: usa `wl-paste --primary --watch` y `wl-paste --watch` para detectar selecciones y `Ctrl+C` sin foco en apps Wayland y XWayland (incluyendo terminales sin AT-SPI como `foot`, `kitty`, `alacritty`).
  - **IPC nativo de compositores**: lectura directa por socket UNIX (sin subprocesos) de `cursorpos`, `j/monitors` (incluyendo áreas `reserved` de paneles/barras), `j/activewindow` y flujo de eventos `.socket2.sock` en **Hyprland** (cierre inmediato al cambiar ventana o escritorio y exclusión de apps por clase), más IPC binario `i3-ipc` en **Sway/i3** y `niri msg` en **Niri**.
  - **Accesibilidad Freedesktop universal**: consulta y activa `org.a11y.Status.IsEnabled` vía D-Bus (`org.a11y.Bus`) antes de recurrir a `gsettings` de GNOME.
  - **Systray resiliente (`tray.py`)**: soporta `AyatanaAppIndicator3`, respaldo `AppIndicator3`, `Gtk.StatusIcon` en X11 y arranque seguro sin bandeja si el entorno no dispone de indicador.

## [1.1.7] — 2026-12-27
### Corregido
- **Lista de idiomas con scroll completo en `TranslatePopover` (`translate_popover.py`, `styles.py`)**:
  - Reemplazado el `Gtk.Popover` (que GTK3 recortaba contra los bordes superiores de la ventana en traducciones cortas) por un panel desplegable integrado con `Gtk.ScrolledWindow` (`set_overlay_scrolling(False)` + barra de desplazamiento vertical siempre visible y rueda del mouse).
  - La ventana se expande y reposiciona suavemente dentro del monitor al abrir el selector y vuelve a su tamaño compacto al elegir idioma o pulsar `Esc`.

## [1.1.6] — 2026-12-27
### Añadido
- **Selector persistente de idioma destino en el panel de Traducción (`translate_popover.py`, `translator.py`, `styles.py`)**:
  - Botón desplegable nativo (`Gtk.MenuButton` + `Gtk.Popover`) integrado en el encabezado de **Traducción** (`EN → [Español ▾]`) para elegir al vuelo a qué idioma traducir sin abrir Ajustes.
  - Al seleccionar un idioma (Español, English, Português, Français, Deutsch, Italiano, 日本語, 한국어, 中文, Русский o un código personalizado ya configurado), **retraduce al instante** y **persiste `translate_target_lang`** en `config.json` para todas las próximas traducciones hasta que vuelvas a cambiarlo (manteniendo además sincronizado el idioma alternativo para *Invertir* y *Ajustes*).
  - Lista `COMMON_LANGUAGES` unificada entre `TranslatePopover` y `PreferencesWindow`, con caché del menú desplegable y protección anti-cierre al elegir idioma en Wayland/XWayland.

## [1.1.5] — 2026-12-27
### Corregido y mejorado
- **Resiliencia del traductor frente a `HTTP 429` (`translator.py`, `translate_popover.py`, `prefs_window.py`)**:
  - **Respaldo automático transparente con MyMemory**: cuando Google Translate responde `HTTP 429` (límite temporal) o `5xx`/error de red, PopupClip aplica un enfriamiento automático de 5 min a Google y traduce al instante mediante la API pública gratuita de MyMemory (con fragmentación segura por límite de bytes UTF-8 preservando párrafos y frases).
  - **Caché LRU en memoria** (hasta 128 traducciones por 15 min): evita peticiones duplicadas al retraducir o invertir idiomas (*Invertir / Swap*).
  - **Mensajes de error limpios**: nunca más muestra páginas HTML crudas (`<html><head>...`) en el popover de traducción; presenta mensajes claros y bilingües para `HTTP 429`, `401/403`, `5xx` y errores de red, mostrando acceso directo al botón **Ajustes** para cambiar de proveedor.
  - Añadido **MyMemory (gratuito, sin clave)** como proveedor seleccionable directamente en **Ajustes → Acciones → Opciones avanzadas → Servicio de traducción**.

## [1.1.4] — 2026-12-27
### Corregido
- **Lanzadores `.desktop` de GNOME siempre sincronizados al actualizar (`appimage_setup.py`, `updater.py`, `scripts/appimage-setup`)**:
  - Nueva rutina atómica `sync_desktop_launchers()` ejecutada tras cada instalación y autoactualización (tanto en modo `appimage-setup` como en modo portable dentro de `~/AppImages/`): reescribe `Exec=`, `TryExec=`, `X-AppImage-Setup-File=`, `X-AppImage-Setup-Path=`, `X-AppImage-Version=` y `StartupWMClass=popupclip` en `~/.local/share/applications/` y `~/.config/autostart/`, elimina duplicados obsoletos `appimage-setup-popupclip-*.desktop`, limpia `.AppImage` viejos en `~/AppImages/` y refresca `update-desktop-database` para GNOME Shell.
  - Determinación exacta del nuevo `.AppImage` instalado (`~/AppImages/<asset_name>`) evitando que un `X-AppImage-Setup-File` obsoleto haga reiniciar la versión anterior.
  - Autorreparación silenciosa al iniciar (`only_broken=True`) si algún lanzador `.desktop` o de inicio automático apunta a una versión `.AppImage` eliminada tras una actualización externa.
  - Sincronizado `scripts/appimage-setup` embebido con la última versión de `appimage-setup` y añadido `github-releases.githubusercontent.com` a la lista de hosts confiables de GitHub Releases.
- **Chequeo de actualizaciones al iniciar (`main.py`)**:
  - 100% silencioso cuando ya está al día o ante fallo de red (no muestra toasts, notificaciones ni diálogos), con un único reintento silencioso a los 30 s si la red aún se estaba conectando al iniciar sesión.
  - Cuando existe una nueva versión, ofrece actualizar de forma limpia (notificación + ventana de actualización sin toast superpuesto duplicado) y promociona solicitudes manuales si ya hay una consulta en curso.
  - Alternar «Buscar actualizaciones al iniciar» en Ajustes activa/cancela los temporizadores en vivo.

## [1.1.3] — 2026-12-26
### Corregido (Ronda integral QA Backend + UI + Runtime C + Empaquetado)
- **Backend y concurrencia**:
  - Saneamiento completo de las 13 variables inyectadas por AppImage (incluyendo GTK/GIO/GI) en `ActionExecutor._create_launch_context()`, `ClipboardManager._try_wl_copy()` y `Translator._translate_cli()`.
  - Protección contra callbacks asíncronos vencidos en `SelectionMonitor` (`_stopped` + secuencia monotónica `_ufffc_seq`), actualización automática de `ScreenSize` ante cambios de monitor/escala, ancla calibrada para `atspi_mouse` y `--summon`, omisión de llamadas AT-SPI ociosas cuando no hay popup visible y límite a selecciones masivas (`Ctrl+A`).
  - Bloqueo exclusivo de instancia única con `fcntl.flock`, cierre seguro de descriptores IPC, `quit()` idempotente y protección anti-reentrada en el diálogo de desinstalación.
  - `ClipboardManager` sin pérdida de callbacks `on_synced`, sin timers huérfanos, cierre garantizado de `stdin` en `wl-copy` y sin bloqueo `gtk_clipboard_store()` al salir.
  - Endurecimiento del actualizador (`urlsplit` + `posixpath.normpath` anti-traversal, sanitización de `asset_name`, `Content-Length` seguro, comparación `.resolve()` de symlinks y detección de arquitectura del host).
  - `ConfigManager` con guardado atómico `fchmod(0o600)` + `fsync`, respaldo `.json.bak` ante archivos corruptos y `deepcopy` en `get()`.
  - `text_analyzer` / `translator` / `send_worker` / `i18n`: preservación de subetiquetas regionales (`zh-CN`, `pt-BR`), eliminación de falsos enlaces `.sh`/`.so` y solapamiento URL/email, validación `http(s)://` en LibreTranslate, verificación de estado `EDITABLE` y comprobación O(1) en UNO, y soporte completo de listas `LANGUAGE` separadas por `:`.
- **Interfaz GTK3**:
  - `PreferencesWindow`: protección `_syncing` durante destrucción/reconstrucción (evita sobrescribir idiomas), diferido de botones «Quitar» fuera de su propio `clicked`, guardado de `SpinButton` al cerrar y sincronización en vivo cuando el systray cambia ajustes.
  - `TranslatePopover`: `Enter` respeta el botón enfocado y `Swap` limpia `_last_result` antes de retraducir; cálculo exacto con `get_preferred_height_for_width`.
  - `SendToPopover`: reposicionamiento real tras filtrar/redimensionar, bloqueo de carrera diferida de `Gtk.SearchEntry` y scroll seguro en filas sin asignar.
  - `ScratchpadWindow`, `UpdateDialog`, `FloatingBar`, `AboutDialog`, `TrayIndicator` y `styles`: cancelación de guardado pendiente al limpiar Recortes, sincronización de contador con el systray, guardia de descargas concurrentes y widgets destruidos, ancho máximo en toasts, ventana única *Acerca de* y aviso de accesibilidad sincronizado.
- **Runtime C y empaquetado**:
  - `appimage_runtime.c`: `volatile sig_atomic_t`, bloqueo de señales con `sigprocmask` alrededor de `fork()`, limpieza garantizada en `SIGINT`/`SIGTERM`/`SIGHUP`, soporte real de `--appimage-extract [patrón]`, respaldo `/usr/sbin/unsquashfs`, validación ELF64/buffers, `$TMPDIR` y `OWD`.
  - `build-appimage.sh` / `run.sh` / `appdata.xml`: empaquetado en staging antes de limpiar `dist/`, `compileall -s` sin rutas del host, caché atómica en mismo filesystem, resolución de symlinks con `readlink -f`, permisos explícitos `755`/`644`, runtime sin `libfuse2` por defecto y metadatos AppStream (`url` + `content_rating`) válidos.

## [1.1.2] — 2026-12-26
### Optimizado
- **Compilación y arranque acelerados en `scripts/build-appimage.sh`**:
  - Caché del binario `appimage_runtime.c` por hash SHA-256 en `~/.cache/popupclip/build/` (evita recompilar con `gcc` cuando el runtime no cambia y mantiene limpio el repositorio).
  - Compresión rápida SquashFS `zstd` nivel 3 (con detección automática y respaldo a `lz4` / `gzip`) que acelera tanto el empaquetado como la extracción al abrir el `.AppImage`.
  - Parcheo directo de la firma `AI\x02` con `printf` + `dd` (sin levantar un intérprete Python adicional).
  - Ejecución en paralelo de `gcc` y `mksquashfs` cuando el caché está frío.
  - Precompilación de bytecode (`.pyc`) dentro del `AppDir` para acelerar el arranque de la app, con `trap` de limpieza automática de `build/`.

## [1.1.1] — 2026-12-26
### Corregido (QA)
- **Cambio de idioma en vivo en Ajustes (`PreferencesWindow`)**: `Gtk.HeaderBar` y `Gtk.StackSwitcher` se crean una sola vez antes de realizar la ventana (evitando el rechazo de GTK3 en `set_titlebar()`), y `stack.show_all()` evita que Ajustes quede en blanco si el idioma se cambió desde el systray con la ventana oculta.
- **`Ctrl+C` en `TranslatePopover`**: desempaquetado correcto de la tupla `(bool, start, end)` de `Gtk.Label.get_selection_bounds()`.
- **Clic en popovers sin foco**: `_handle_atspi_mouse_event()` comprueba también la geometría de `TranslatePopover`/`SendToPopover` e ignora clics cuando no hay ningún popup visible.
- **Sin procesos zombi con `wl-copy`**: `proc.wait()` agregado en `ClipboardManager._try_wl_copy()`.
- **Submenú de idioma en systray**: migrado a `Gtk.RadioMenuItem` para mantener siempre la marca activa; añadidas traducciones `tr()` faltantes en `appimage_setup.py`, `updater.py` y recálculo en vivo del estado de actualización al cambiar idioma; saneamiento completo de variables de entorno AppImage al lanzar apps hijas y guardias de cierre en callbacks asíncronos.
### Optimizado y limpiado
- Caché en memoria con validación por `mtime_ns` en `ScratchpadStore`, caché de estado instalado en `PopupClipApp`, reutilización de firma en `TrayIndicator._do_rebuild_menu()`, `Gio.Settings` cacheado, lectura acotada (64 car.) en el poll AT-SPI de `80 ms`, consulta única de `ScreenSize`, eliminación del doble recorrido padre AT-SPI, precalculado de URLs en `SendToPopover`, `deque` O(1) en `send_worker.py` y deduplicación de helpers XDG / `primary_monitor_anchor`.
- Eliminado código muerto: temporizador huérfano `_schedule_cleared`/`_fire_cleared`/`CLEAR_DEBOUNCE_MS`, parámetro `force` sin uso, diccionario duplicado `BUILTIN_ACTIONS`, `_any_popover_visible()`, y constantes huérfanas de `i18n.py`.
- Regla obligatoria de post-corrección (`1. Optimizar código`, `2. Borrar código basura`, `3. QA`) registrada en `AGENTS.md`.

## [1.1.0] — 2026-12-26
### Añadido
- **Interfaz bilingüe Español / Inglés en vivo** (`popupclip/i18n.py` + clave `ui_language`: `auto`, `es`, `en`): cambia al instante sin reiniciar desde **Ajustes → General → Idioma de la aplicación** o desde el menú del systray (**Idioma (ES / EN)**).
- Traducción completa de toda la experiencia: barra flotante, panel de Traducción, selector *Enviar a otra app*, *Nota de Recortes*, *Ajustes*, *Acerca de*, diálogo de actualizaciones, notificaciones, mensajes de estado y buscador Wikipedia (`es.wikipedia.org` / `en.wikipedia.org`).

## [1.0.5] — 2026-12-26
### Corregido
- **Permanece visible mientras el texto esté seleccionado**: `auto_hide_ms` ahora es `0` por defecto (con migración automática de configuraciones previas `8000` → `0`); se eliminaron cierres prematuros por escaneos BFS truncados (`scan_complete`), eventos `focused`/`caret`/`activate` de otros nodos o apps mientras la selección sigue activa, scroll fuera del viewport (`SHOWING`) y re-renderizado DOM (re-vinculación automática dentro del frame activo).
- **Desaparece al instante al actuar, desseleccionar o hacer clic afuera**: `FloatingBar.hide()` y `note_action_executed()` corren antes de lanzar cualquier acción (cancelando temporizadores pendientes con enfriamiento breve); `wake_atspi_frame()` ahora despierta también pestañas `DOCUMENT_WEB` anidadas dentro de Chrome/Electron, poda pestañas/botones en BFS, protege contra clics sobre la barra en escalado fraccional y cierra popovers sin foco al desseleccionar.
### Mejorado
- **Ajustes simplificados al estilo GNOME**: ventana rediseñada de 5 pestañas sobrecargadas a 3 pestañas limpias (`General`, `Acciones`, `Sistema`) en una `HeaderBar` con tarjetas agrupadas, lenguaje claro sin jerga técnica, banner contextual de accesibilidad solo cuando hace falta y secciones `Opciones avanzadas` plegadas por defecto.

## [1.0.4] — 2026-12-26
### Corregido
- **Activación automática del árbol AT-SPI de Chrome y Electron en Wayland**: despierta suavemente los frames con carga perezosa (`get_attributes()` + `clear_cache()`) sin activar `screen-reader-enabled` ni Orca, haciendo que Chrome y Electron emitan eventos reales de selección/deselección y coordenadas precisas.
- **Descubrimiento BFS del nodo y ventana activa en selecciones `PRIMARY`**: cuando una selección llega solo por `PRIMARY`, identifica el frame activo y busca el nodo seleccionado con un recorrido acotado (`find_selected_text_node_in_frame`), con reintento tras la activación perezosa y verificación de pérdida de `StateType.ACTIVE` y `object:state-changed:active`.
- **Cierre incondicional al desseleccionar**: eliminada la guarda de *hover* en `_on_selection_cleared` que podía dejar la barra pegada indefinidamente cuando `auto_hide_ms=0`, e invalidación de caché de `libatspi` (`clear_cache()`) en cada chequeo activo (`80 ms`).

## [1.0.3] — 2026-12-26
### Corregido
- Cierre instantáneo del popup al hacer clic fuera o desseleccionar texto en Chrome/Electron/Wayland mediante un vigilante ligero (`90 ms`, activo únicamente mientras la barra está visible) que detecta al instante cuando `get_n_selections()` cae a `0` o el nodo deja de mostrarse.
- Cierre inmediato sin retardo en `object:text-selection-changed` vacío, `window:activate`, `window:deactivate`, `object:state-changed:focused`, `object:text-caret-moved` y `mouse:button:1p` fuera de la barra, usando `startswith()` para manejar subtipos/dos puntos de `libatspi`.

## [1.0.2] — 2026-12-26
### Corregido
- El popup flotante ahora se oculta de inmediato al desseleccionar texto (eliminada comparación rota de identidad de proxies AT-SPI y agregado disparo al vaciarse `PRIMARY`).
- Cierre instantáneo al hacer clic fuera, mover el cursor de texto sin selección, enfocar otro elemento o cambiar de ventana/pestaña (`object:text-caret-moved`, `object:state-changed:focused`, `window:activate`).
- Corregido el *hover* congelado en `FloatingBar` provocado por coordenadas XWayland estancadas al volver sobre ventanas Wayland (que impedía también el auto-ocultado por tiempo).

## [1.0.1] — 2026-12-26
### Corregido
- Calibración automática de coordenadas AT-SPI en GNOME Wayland con escalado fraccional (`scale-monitor-framebuffer`), `xwayland-native-scaling` y HiDPI (incluyendo cuadrante superior izquierdo).
- Prioridad a `get_character_extents()` con escaneo interno saltando caracteres embebidos `U+FFFC` y respaldo `hypertext` en selecciones de Chrome/Firefox.
- Herencia del ancla AT-SPI en selecciones multipárrafo cuando `PRIMARY` llega después con todos los párrafos concatenados.
- Eliminación del bucle «cada vez más arriba» causado por coordenadas XWayland congeladas dentro del rectángulo reciente de `FloatingBar`.
- Exclusión de archivos `*.conflict-*` al empaquetar y generación automática de checksum `.sha256` en `scripts/build-appimage.sh`.

## [1.0.0] — 2026-12-26
### Añadido
- Aplicación standalone para GNOME y systray (`AyatanaAppIndicator3`) sin `gnome-extensions`, compatible con Wayland, XWayland y el portapapeles de GNOME.
- Mini barra flotante con acciones instantáneas: Buscar, Copiar sin formato, Traducir inline (ES ↔ EN), Abrir enlaces contextuales y Enviar a otra app con buscador en vivo.
- Envío secuencial sin instancias duplicadas vía subproceso aislado (LibreOffice UNO + AT-SPI `EditableText`) y ventana en vivo *Nota de Recortes*.
- Preferencias GTK3, diálogo *Acerca de*, ícono SVG propio y empaquetado `.AppImage` Type-2.
