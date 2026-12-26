#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(tr -d '[:space:]' < "$ROOT_DIR/VERSION")"
ARCH="$(uname -m)"
BUILD_DIR="$ROOT_DIR/build"
APPDIR="$BUILD_DIR/PopupClip.AppDir"
DIST_DIR="$ROOT_DIR/dist"
OUT_APPIMAGE="$DIST_DIR/PopupClip-${VERSION}-${ARCH}.AppImage"

echo "==> Construyendo PopupClip v${VERSION} (${ARCH}) AppImage..."

rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/bin" \
         "$APPDIR/usr/lib/popupclip/data" \
         "$APPDIR/usr/share/icons/hicolor/scalable/apps" \
         "$APPDIR/usr/share/metainfo" \
         "$DIST_DIR"

# Limpiar versiones anteriores y residuos en dist/ para dejar siempre solo la última .AppImage
rm -f "$DIST_DIR"/PopupClip-*.AppImage "$DIST_DIR"/PopupClip-*.AppImage.sha256 "$DIST_DIR"/*.conflict-*

# 1. Copiar código fuente Python limpio (sin __pycache__ ni conflictos)
cp -r "$ROOT_DIR/popupclip" "$APPDIR/usr/lib/popupclip/popupclip"
find "$APPDIR/usr/lib/popupclip" -name "__pycache__" -type d -exec rm -rf {} +
find "$APPDIR/usr/lib/popupclip" -name "*.pyc" -delete
find "$APPDIR/usr/lib/popupclip" -name "*.conflict-*" -delete

# 2. Copiar ícono SVG, metadatos AppStream y herramienta appimage-setup embebida
cp "$ROOT_DIR/data/popupclip.svg" "$APPDIR/popupclip.svg"
cp "$ROOT_DIR/data/popupclip.svg" "$APPDIR/.DirIcon"
cp "$ROOT_DIR/data/popupclip.svg" "$APPDIR/usr/lib/popupclip/data/popupclip.svg"
cp "$ROOT_DIR/data/popupclip.svg" "$APPDIR/usr/share/icons/hicolor/scalable/apps/popupclip.svg"
cp "$ROOT_DIR/data/dev.popupclip.PopupClip.appdata.xml" "$APPDIR/usr/share/metainfo/dev.popupclip.PopupClip.appdata.xml"
cp "$ROOT_DIR/scripts/appimage-setup" "$APPDIR/usr/bin/appimage-setup"
chmod +x "$APPDIR/usr/bin/appimage-setup"

# 3. Generar .desktop dentro del AppDir con versionado
cat > "$APPDIR/popupclip.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=PopupClip
GenericName=Barra flotante de acciones para texto
Comment=Barra flotante al seleccionar texto con acciones instantáneas integrada al systray de GNOME
Exec=popupclip
Icon=popupclip
Terminal=false
Categories=Utility;GNOME;GTK;
Keywords=popupclip;clipboard;portapapeles;traducir;seleccionar;wayland;
StartupWMClass=popupclip
StartupNotify=false
X-AppImage-Version=${VERSION}
EOF

if command -v desktop-file-validate >/dev/null 2>&1; then
    desktop-file-validate "$APPDIR/popupclip.desktop"
fi

# 4. Wrapper usr/bin/popupclip y AppRun
cat > "$APPDIR/usr/bin/popupclip" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export APPDIR="${APPDIR:-$HERE}"
export PYTHONPATH="$HERE/usr/lib/popupclip${PYTHONPATH:+:$PYTHONPATH}"
export XDG_DATA_DIRS="$HERE/usr/share:${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"
exec python3 -m popupclip.main "$@"
EOF
chmod +x "$APPDIR/usr/bin/popupclip"

cat > "$APPDIR/AppRun" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export APPDIR="$HERE"
export PYTHONPATH="$HERE/usr/lib/popupclip${PYTHONPATH:+:$PYTHONPATH}"
export XDG_DATA_DIRS="$HERE/usr/share:${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"
exec python3 -m popupclip.main "$@"
EOF
chmod +x "$APPDIR/AppRun"

# 5. Empaquetar como AppImage Type-2
if command -v appimagetool >/dev/null 2>&1; then
    echo "==> Empaquetando con appimagetool del sistema..."
    ARCH="$ARCH" APPIMAGE_EXTRACT_AND_RUN=1 appimagetool "$APPDIR" "$OUT_APPIMAGE"
else
    echo "==> Compilando runtime Type-2 nativo (sin dependencia libfuse2) y empaquetando SquashFS..."
    RUNTIME_BIN="$BUILD_DIR/popupclip-appimage-runtime"
    SQFS_IMG="$BUILD_DIR/popupclip.squashfs"

    gcc -O2 -s -Wall -Wextra -o "$RUNTIME_BIN" "$ROOT_DIR/scripts/appimage_runtime.c"

    # Escribir firma AppImage Type 2 ('AI\x02') en e_ident[8..10] del encabezado ELF64
    python3 -c '
import sys
p = sys.argv[1]
data = bytearray(open(p, "rb").read())
data[8:11] = b"AI\x02"
open(p, "wb").write(data)
' "$RUNTIME_BIN"

    rm -f "$SQFS_IMG" "$OUT_APPIMAGE"
    mksquashfs "$APPDIR" "$SQFS_IMG" -root-owned -noappend -comp gzip -quiet
    cat "$RUNTIME_BIN" "$SQFS_IMG" > "$OUT_APPIMAGE"
    chmod +x "$OUT_APPIMAGE"
fi

# 6. Generar checksum SHA-256 para el actualizador y limpiar artefactos temporales de build/
OUT_NAME="$(basename "$OUT_APPIMAGE")"
(cd "$DIST_DIR" && sha256sum "$OUT_NAME" > "${OUT_NAME}.sha256")
rm -rf "$BUILD_DIR"

echo ""
echo "AppImage generado correctamente:"
ls -lh "$OUT_APPIMAGE" "${OUT_APPIMAGE}.sha256"
echo ""
echo "Prueba rápida:"
echo "  $OUT_APPIMAGE --version"
echo "  $OUT_APPIMAGE"
