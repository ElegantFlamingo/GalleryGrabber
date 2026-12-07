# GalleryGrabber

Lightweight desktop media organizer, viewer, and `gallery-dl` downloader built with **Python**, **PySide6**, and **SQLite**.

> Vibe-coded personal project built with AI assistance.

## Features
- **Library & Explorer:** Manage local and linked folders, real subfolders, drag-and-drop, multi-select, and system Trash deletion (`F1` / `?` for shortcuts).
- **Built-in Viewer:** Images, GIFs, and videos with zoom/pan, prefetch, video controls, and shuffle slideshow.
- **Tags & Search:** Instant `#tag` / `-exclude` search, favorites, recent feed, and site tag import.
- **Duplicate Finder:** Exact hash + visual perceptual matching with file-type filters and side-by-side preview.
- **In-App Updates:** Automatic GitHub Release checker with progress bar, install, restart, and post-update changelog modal.

## Supported Sites
See **[SUPPORTED_SITES.md](SUPPORTED_SITES.md)** for supported links and examples (powered by `gallery-dl`).

## Download
Grab the latest release from **Releases** (`ffmpeg` and `ffprobe` are bundled — nothing extra to install):

- **Linux:** download `GalleryGrabber-x86_64.AppImage`, run `chmod +x GalleryGrabber-x86_64.AppImage && ./GalleryGrabber-x86_64.AppImage`
- **Windows:** download and extract `GalleryGrabber-windows-x86_64.zip`, then run `GalleryGrabber\GalleryGrabber.exe`

## Run from Source
```bash
pip install -r requirements.txt
python3 -m gallery_grabber
```
