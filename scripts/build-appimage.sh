#!/usr/bin/env bash
set -euo pipefail

SCRIPT_PATH="$(readlink -f "${BASH_SOURCE[0]}")"
ROOT_DIR="$(cd "$(dirname "$SCRIPT_PATH")/.." && pwd)"
VERSION="$(tr -d '[:space:]' < "$ROOT_DIR/VERSION")"
ARCH="$(uname -m)"
BUILD_DIR="$ROOT_DIR/build"
APPDIR="$BUILD_DIR/PopupClip.AppDir"
DIST_DIR="$ROOT_DIR/dist"
CACHE_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/popupclip/build"
OUT_NAME="PopupClip-${VERSION}-${ARCH}.AppImage"
STAGED_APPIMAGE="$BUILD_DIR/$OUT_NAME"
OUT_APPIMAGE="$DIST_DIR/$OUT_NAME"
GCC_PID=""
TMP_RUNTIME=""

cleanup() {
    if [ -n "$GCC_PID" ]; then
        kill "$GCC_PID" 2>/dev/null || true
        wait "$GCC_PID" 2>/dev/null || true
    fi
    if [ -n "$TMP_RUNTIME" ]; then
        rm -f "$TMP_RUNTIME"
    fi
    rm -rf "$BUILD_DIR"
}
trap cleanup EXIT

echo "==> Construyendo PopupClip v${VERSION} (${ARCH}) AppImage..."

rm -rf "$BUILD_DIR"
mkdir -p "$APPDIR/usr/bin" \
         "$APPDIR/usr/lib/popupclip/data" \
         "$APPDIR/usr/share/icons/hicolor/scalable/apps" \
         "$APPDIR/usr/share/metainfo" \
         "$DIST_DIR"

# 1. Copiar código fuente Python limpio y precompilar bytecode (.pyc) sin rutas absolutas del host
cp -r "$ROOT_DIR/popupclip" "$APPDIR/usr/lib/popupclip/popupclip"
find "$APPDIR/usr/lib/popupclip" -depth \( -name "__pycache__" -o -name "*.pyc" -o -name "*.conflict-*" \) -exec rm -rf {} +
python3 -m compileall -q -f -s "$APPDIR" "$APPDIR/usr/lib/popupclip/popupclip"

# 2. Copiar ícono SVG, metadatos AppStream y herramienta appimage-setup embebida
cp "$ROOT_DIR/data/popupclip.svg" "$APPDIR/popupclip.svg"
cp "$ROOT_DIR/data/popupclip.svg" "$APPDIR/.DirIcon"
cp "$ROOT_DIR/data/popupclip.svg" "$APPDIR/usr/lib/popupclip/data/popupclip.svg"
cp "$ROOT_DIR/data/popupclip.svg" "$APPDIR/usr/share/icons/hicolor/scalable/apps/popupclip.svg"
cp "$ROOT_DIR/data/dev.popupclip.PopupClip.appdata.xml" "$APPDIR/usr/share/metainfo/dev.popupclip.PopupClip.appdata.xml"
cp "$ROOT_DIR/scripts/appimage-setup" "$APPDIR/usr/bin/appimage-setup"
chmod 755 "$APPDIR/usr/bin/appimage-setup"

# 3. Generar .desktop bilingüe dentro del AppDir con versionado
cat > "$APPDIR/popupclip.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=PopupClip
GenericName=Floating Text Action Bar
GenericName[es]=Barra flotante de acciones para texto
Comment=100% Native Wayland floating action bar on text selection for GNU/Linux
Comment[es]=Barra flotante 100% Wayland nativo al seleccionar texto con acciones instantáneas para GNU/Linux
Exec=popupclip
Icon=popupclip
Terminal=false
Categories=Utility;GTK;
Keywords=popupclip;clipboard;translate;select;wayland;hyprland;sway;niri;cosmic;kde;gnome;portapapeles;traducir;seleccionar;
StartupWMClass=popupclip
StartupNotify=false
X-AppImage-Version=${VERSION}
EOF

if command -v desktop-file-validate >/dev/null 2>&1; then
    desktop-file-validate "$APPDIR/popupclip.desktop"
fi

# 4. Wrapper usr/bin/popupclip y AppRun (resuelve symlinks con readlink -f)
cat > "$APPDIR/usr/bin/popupclip" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../.." && pwd)"
export APPDIR="${APPDIR:-$HERE}"
export PYTHONPATH="$HERE/usr/lib/popupclip${PYTHONPATH:+:$PYTHONPATH}"
export XDG_DATA_DIRS="$HERE/usr/share:${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"
exec python3 -m popupclip.main "$@"
EOF
chmod 755 "$APPDIR/usr/bin/popupclip"

cat > "$APPDIR/AppRun" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
export APPDIR="$HERE"
export PYTHONPATH="$HERE/usr/lib/popupclip${PYTHONPATH:+:$PYTHONPATH}"
export XDG_DATA_DIRS="$HERE/usr/share:${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"
exec python3 -m popupclip.main "$@"
EOF
chmod 755 "$APPDIR/AppRun"

# 5. Empaquetar como AppImage Type-2 (runtime propio sin libfuse2 por defecto; opt-in via USE_SYSTEM_APPIMAGETOOL=1)
if [ "${USE_SYSTEM_APPIMAGETOOL:-0}" = "1" ] && command -v appimagetool >/dev/null 2>&1; then
    echo "==> Empaquetando con appimagetool del sistema..."
    ARCH="$ARCH" APPIMAGE_EXTRACT_AND_RUN=1 appimagetool "$APPDIR" "$STAGED_APPIMAGE"
else
    for tool in gcc mksquashfs dd; do
        if ! command -v "$tool" >/dev/null 2>&1; then
            echo "Error: falta la herramienta requerida '$tool' para construir la AppImage." >&2
            exit 1
        fi
    done

    RUNTIME_SRC="$ROOT_DIR/scripts/appimage_runtime.c"
    RUNTIME_HASH="$(sha256sum "$RUNTIME_SRC" | cut -c1-16)"
    if ! mkdir -p "$CACHE_DIR" 2>/dev/null || [ ! -w "$CACHE_DIR" ]; then
        CACHE_DIR="${TMPDIR:-/tmp}/popupclip-build-cache-$(id -u)"
        mkdir -p "$CACHE_DIR"
    fi
    CACHED_RUNTIME="$CACHE_DIR/runtime-${ARCH}-${RUNTIME_HASH}"
    SQFS_IMG="$BUILD_DIR/popupclip.squashfs"

    # Seleccionar el compresor más rápido soportado (zstd nivel 3 > lz4 > gzip)
    COMP_HELP="$(mksquashfs -help-section compression 2>&1 || mksquashfs -help 2>&1 || true)"
    if grep -qE '(^|[[:space:]])zstd([[:space:]]|$)' <<<"$COMP_HELP"; then
        COMP_ARGS=(-comp zstd -Xcompression-level 3)
        COMP_LABEL="zstd"
    elif grep -qE '(^|[[:space:]])lz4([[:space:]]|$)' <<<"$COMP_HELP"; then
        COMP_ARGS=(-comp lz4)
        COMP_LABEL="lz4"
    else
        COMP_ARGS=(-comp gzip)
        COMP_LABEL="gzip"
    fi

    if [ -x "$CACHED_RUNTIME" ]; then
        RUNTIME_BIN="$CACHED_RUNTIME"
        echo "==> Usando runtime Type-2 en caché (${RUNTIME_HASH}) y empaquetando SquashFS (${COMP_LABEL})..."
    else
        TMP_RUNTIME="$CACHE_DIR/.runtime-${ARCH}-${RUNTIME_HASH}.$$.tmp"
        RUNTIME_BIN="$CACHED_RUNTIME"
        echo "==> Compilando runtime Type-2 nativo en paralelo con SquashFS (${COMP_LABEL})..."
        (
            gcc -O2 -s -Wall -Wextra -o "$TMP_RUNTIME" "$RUNTIME_SRC"
            # Escribir firma AppImage Type 2 ('AI\x02') en e_ident[8..10] del encabezado ELF64 sin Python
            printf 'AI\002' | dd of="$TMP_RUNTIME" bs=1 seek=8 conv=notrunc status=none
            chmod 755 "$TMP_RUNTIME"
            mv -f "$TMP_RUNTIME" "$CACHED_RUNTIME"
            find "$CACHE_DIR" -maxdepth 1 -type f -name "runtime-${ARCH}-*" ! -name "runtime-${ARCH}-${RUNTIME_HASH}" -delete
        ) &
        GCC_PID=$!
    fi

    rm -f "$SQFS_IMG" "$STAGED_APPIMAGE"
    mksquashfs "$APPDIR" "$SQFS_IMG" -root-owned -noappend "${COMP_ARGS[@]}" -no-progress -quiet

    if [ -n "$GCC_PID" ]; then
        wait "$GCC_PID"
        GCC_PID=""
        TMP_RUNTIME=""
    fi

    cat "$RUNTIME_BIN" "$SQFS_IMG" > "$STAGED_APPIMAGE"
    chmod 755 "$STAGED_APPIMAGE"
fi

# 6. Publicar en dist/ solo tras éxito (sin borrar el AppImage anterior si algo falla) y generar SHA-256
rm -f "$DIST_DIR"/PopupClip-*.AppImage "$DIST_DIR"/PopupClip-*.AppImage.sha256 "$DIST_DIR"/*.conflict-*
mv -f "$STAGED_APPIMAGE" "$OUT_APPIMAGE"
chmod 755 "$OUT_APPIMAGE"
(cd "$DIST_DIR" && sha256sum "$OUT_NAME" > "${OUT_NAME}.sha256")
chmod 644 "${OUT_APPIMAGE}.sha256"

echo ""
echo "AppImage generado correctamente:"
ls -lh "$OUT_APPIMAGE" "${OUT_APPIMAGE}.sha256"
echo ""
echo "Prueba rápida:"
echo "  $OUT_APPIMAGE --version"
echo "  $OUT_APPIMAGE"
