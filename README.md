# GalleryGrabber

A fast, lightweight desktop media organizer, viewer, and `gallery-dl` downloader built with **Python**, **PySide6**, and **SQLite**.

> **Note:** This project was built with AI assistance.

## Main Features
- **Folder Library & Explorer:** Manage local and linked folders with real subfolders, non-blocking drag-and-drop, multi-selection, and safe deletion via the system Trash.
- **Keyboard Navigation:** File-explorer shortcuts (`Escape`, `Backspace`, `Alt+Up`, Arrow keys, `Enter`, `F2` rename, `F5` refresh, `P / M / G` or `Ctrl+Scroll` card sizing, `F1` / `?` shortcuts guide).
- **Built-in Viewer:** View images, GIFs, and videos with zoom/pan/rotation, background next-image prefetch, on-demand filmstrip, VLC-style video controls (A–B loop, frame capture, speed), and shuffle slideshow.
- **Tags, Search & Recent Feed:** Instant search using `#tag`, `-exclude`, media type, favorites, and unseen filters, with batch context-menu actions.
- **Duplicate Finder:** Background cancellable scan with exact (hash) and visual (64-bit perceptual dHash for images and videos) matching, file-type filters, and side-by-side preview.
- **GitHub Update Checker:** Check for updates directly in *Settings → General → Updates*.

## Download (Linux AppImage)
Download `GalleryGrabber-x86_64.AppImage` from **Releases**, then run:

```bash
chmod +x GalleryGrabber-x86_64.AppImage
./GalleryGrabber-x86_64.AppImage
```

*(All dependencies, including `ffmpeg` and `ffprobe`, are bundled inside the AppImage — no extra installation needed.)*

## Download (Windows ZIP)
1. Download `GalleryGrabber-windows-x86_64.zip` from **Releases**.
2. Extract the archive and open `GalleryGrabber\GalleryGrabber.exe`.

*(All dependencies, including `ffmpeg.exe` and `ffprobe.exe`, are bundled inside the folder.)*

## Run from Source
Requires Python 3.11+ (and optional `ffmpeg` in `PATH`):

```bash
pip install -r requirements.txt
python3 -m gallery_grabber
```

## Tests
```bash
pytest -q
```
