#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
DIST_DIR="$ROOT_DIR/dist"
APPDIR="$DIST_DIR/GalleryGrabber.AppDir"
OUT_APPIMAGE="$DIST_DIR/GalleryGrabber-x86_64.AppImage"

cd "$ROOT_DIR"

if [ -n "${PYTHON:-}" ]; then
    PYTHON_BIN="$PYTHON"
elif [ -x "$ROOT_DIR/.venv/bin/python" ]; then
    PYTHON_BIN="$ROOT_DIR/.venv/bin/python"
else
    PYTHON_BIN="python3"
fi

if ! "$PYTHON_BIN" -m PyInstaller --version >/dev/null 2>&1; then
    echo "Erro: PyInstaller não encontrado. Instale com: pip install pyinstaller" >&2
    exit 1
fi

APPIMAGE_TOOL="${APPIMAGE_TOOL:-appimagetool}"
if ! command -v "$APPIMAGE_TOOL" >/dev/null 2>&1 && [ ! -x "$APPIMAGE_TOOL" ]; then
    echo "Erro: '$APPIMAGE_TOOL' não encontrado no PATH." >&2
    exit 1
fi

"$PYTHON_BIN" -m PyInstaller "$SCRIPT_DIR/gallerygrabber.spec" --noconfirm --clean

rm -rf "$APPDIR"
mkdir -p \
    "$APPDIR/usr/bin" \
    "$APPDIR/usr/share/icons/hicolor/scalable/apps" \
    "$APPDIR/usr/share/icons/hicolor/256x256/apps" \
    "$APPDIR/usr/share/metainfo"
cp -a "$DIST_DIR/GalleryGrabber/." "$APPDIR/usr/bin/"
if [ -n "${FFMPEG_BIN:-}" ] && [ -x "$FFMPEG_BIN" ]; then
    cp "$FFMPEG_BIN" "$APPDIR/usr/bin/ffmpeg"
    chmod +x "$APPDIR/usr/bin/ffmpeg"
fi
if [ -n "${FFPROBE_BIN:-}" ] && [ -x "$FFPROBE_BIN" ]; then
    cp "$FFPROBE_BIN" "$APPDIR/usr/bin/ffprobe"
    chmod +x "$APPDIR/usr/bin/ffprobe"
fi
cp "$SCRIPT_DIR/gallerygrabber.svg" "$APPDIR/gallerygrabber.svg"
cp "$SCRIPT_DIR/gallerygrabber.svg" "$APPDIR/usr/share/icons/hicolor/scalable/apps/gallerygrabber.svg"

if QT_QPA_PLATFORM=offscreen "$PYTHON_BIN" -c "
import sys
from PySide6 import QtCore, QtGui, QtSvg
app = QtGui.QGuiApplication([])
renderer = QtSvg.QSvgRenderer(sys.argv[1])
img = QtGui.QImage(256, 256, QtGui.QImage.Format.Format_ARGB32)
img.fill(QtCore.Qt.GlobalColor.transparent)
painter = QtGui.QPainter(img)
renderer.render(painter)
painter.end()
ok1 = img.save(sys.argv[2], 'PNG')
ok2 = img.save(sys.argv[3], 'PNG')
sys.exit(0 if (renderer.isValid() and ok1 and ok2) else 1)
" "$SCRIPT_DIR/gallerygrabber.svg" "$APPDIR/.DirIcon" "$APPDIR/gallerygrabber.png"; then
    cp "$APPDIR/gallerygrabber.png" "$APPDIR/usr/share/icons/hicolor/256x256/apps/gallerygrabber.png"
else
    ln -sf gallerygrabber.svg "$APPDIR/.DirIcon"
fi

cat > "$APPDIR/usr/share/metainfo/gallerygrabber.appdata.xml" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<component type="desktop-application">
  <id>gallerygrabber.desktop</id>
  <metadata_license>FSFAP</metadata_license>
  <project_license>MIT</project_license>
  <name>GalleryGrabber</name>
  <summary>Desktop media organizer, viewer, and gallery-dl downloader</summary>
  <description>
    <p>GalleryGrabber is a lightweight desktop media organizer, viewer, and gallery-dl downloader built with Python, PySide6, and SQLite.</p>
  </description>
  <launchable type="desktop-id">gallerygrabber.desktop</launchable>
</component>
EOF

cat > "$APPDIR/AppRun" <<'EOF'
#!/bin/bash
SELF_DIR="$(cd "$(dirname "$0")" && pwd)"
export PATH="$SELF_DIR/usr/bin:$PATH"
exec "$SELF_DIR/usr/bin/GalleryGrabber" "$@"
EOF
chmod +x "$APPDIR/AppRun"

cat > "$APPDIR/gallerygrabber.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=GalleryGrabber
Exec=GalleryGrabber
Icon=gallerygrabber
Categories=Utility;Network;
Terminal=false
EOF

ARCH=x86_64 "$APPIMAGE_TOOL" "$APPDIR" "$OUT_APPIMAGE"
echo "AppImage gerado em: $OUT_APPIMAGE"
