#!/bin/bash
# GalleryGrabber Launch Script
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PYTHONPATH="$DIR${PYTHONPATH:+:$PYTHONPATH}"

if [ "${1:-}" = "--exec-python" ]; then
    shift
    ARGS=("$@")
else
    ARGS=(-m gallery_grabber "$@")
fi

# 1. Local virtualenv
if [ -x "$DIR/.venv/bin/python" ]; then
    exec "$DIR/.venv/bin/python" "${ARGS[@]}"
fi

# 2. System Python with PySide6 installed
if command -v python3 >/dev/null 2>&1 && python3 -c "import PySide6" >/dev/null 2>&1; then
    exec python3 "${ARGS[@]}"
fi

# 3. Fallback to uv cached wheels (if present)
UV_ARCHIVE_BASE="${UV_CACHE_DIR:-$HOME/.cache/uv}/archive-v0"
if [ -d "$UV_ARCHIVE_BASE" ] && command -v python3 >/dev/null 2>&1; then
    export UV_ARCHIVE_BASE
    EXTRA_PATHS=$(python3 -c "
import os
base = os.environ.get('UV_ARCHIVE_BASE', '')
ld_paths, plugin_paths, py_paths = [], [], []
if os.path.isdir(base):
    for d in os.listdir(base):
        full = os.path.join(base, d)
        if not os.path.isdir(full):
            continue
        py_paths.append(full)
        for sub in (('PySide6', 'Qt', 'lib'), ('PySide6',), ('shiboken6',)):
            p = os.path.join(full, *sub)
            if os.path.isdir(p):
                ld_paths.append(p)
        pl = os.path.join(full, 'PySide6', 'Qt', 'plugins')
        if os.path.isdir(pl):
            plugin_paths.append(pl)
print('\n'.join([':'.join(ld_paths), ':'.join(plugin_paths), ':'.join(py_paths)]))
")
    DYN_LD=$(printf '%s\n' "$EXTRA_PATHS" | sed -n '1p')
    DYN_PLUGINS=$(printf '%s\n' "$EXTRA_PATHS" | sed -n '2p')
    PYPATH=$(printf '%s\n' "$EXTRA_PATHS" | sed -n '3p')
    [ -n "$DYN_LD" ] && export LD_LIBRARY_PATH="$DYN_LD${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    [ -n "$DYN_PLUGINS" ] && export QT_PLUGIN_PATH="$DYN_PLUGINS${QT_PLUGIN_PATH:+:$QT_PLUGIN_PATH}"
    [ -n "$PYPATH" ] && export PYTHONPATH="$PYPATH:$PYTHONPATH"

    exec python3 -c "
import os, runpy, sys

base = os.environ.get('UV_ARCHIVE_BASE', '')
if os.path.isdir(base):
    for d in os.listdir(base):
        addons_p = os.path.join(base, d, 'PySide6')
        if os.path.isdir(addons_p):
            try:
                import PySide6
                if addons_p not in PySide6.__path__:
                    PySide6.__path__.append(addons_p)
            except Exception:
                pass
        pl = os.path.join(base, d, 'PySide6', 'Qt', 'plugins')
        if os.path.isdir(pl):
            try:
                from PySide6.QtCore import QCoreApplication
                QCoreApplication.addLibraryPath(pl)
            except Exception:
                pass

try:
    from concurrent.futures.process import ProcessPoolExecutor as _RealProcessPoolExecutor
    from concurrent.futures.thread import ThreadPoolExecutor as _RealThreadPoolExecutor
    import concurrent.futures
    concurrent.futures.ProcessPoolExecutor = _RealProcessPoolExecutor
    concurrent.futures.ThreadPoolExecutor = _RealThreadPoolExecutor
except Exception:
    pass

if len(sys.argv) > 1 and sys.argv[1] == '-c':
    code = sys.argv[2]
    sys.argv = [sys.argv[0]] + sys.argv[3:]
    exec(code)
elif len(sys.argv) > 1 and sys.argv[1] == '-m':
    mod = sys.argv[2]
    sys.argv = [mod] + sys.argv[3:]
    runpy.run_module(mod, run_name='__main__', alter_sys=True)
elif len(sys.argv) > 1:
    target = sys.argv[1]
    sys.argv = sys.argv[1:]
    runpy.run_path(target, run_name='__main__')
" "${ARGS[@]}"
fi

echo "Erro: Python com PySide6 não encontrado." >&2
echo "Crie um ambiente virtual (.venv) e instale as dependências, por exemplo:" >&2
echo "  python3 -m venv .venv && .venv/bin/pip install PySide6 gallery-dl" >&2
exit 1
