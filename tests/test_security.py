"""
Security and path traversal tests for GalleryGrabber.
"""

import pytest
from pathlib import Path
from gallery_grabber.core.security import (
    sanitize_folder_name,
    validate_path_containment,
    sanitize_filename
)


def test_sanitize_folder_name_normal():
    assert sanitize_folder_name("Minha Galeria") == "Minha Galeria"
    assert sanitize_folder_name("Wallpapers 2026") == "Wallpapers 2026"


def test_sanitize_folder_name_path_traversal():
    # Should eliminate directory escapes
    clean = sanitize_folder_name("../../etc/passwd")
    assert ".." not in clean
    assert "/" not in clean
    assert "\\" not in clean


def test_sanitize_folder_name_illegal_characters():
    clean = sanitize_folder_name('Pasta <Teste>: "Perigosa" | ? *')
    for char in '<>:"/\\|?*':
        assert char not in clean


def test_sanitize_folder_name_null_bytes():
    clean = sanitize_folder_name("pasta\0maliciosa")
    assert "\0" not in clean
    assert clean == "pastamaliciosa"


def test_sanitize_folder_name_empty_raises():
    with pytest.raises(ValueError):
        sanitize_folder_name("")
    with pytest.raises(ValueError):
        sanitize_folder_name("   ")
    with pytest.raises(ValueError):
        sanitize_folder_name("...")


def test_sanitize_folder_name_reserved_windows():
    clean = sanitize_folder_name("CON")
    assert clean != "CON"
    assert "CON" in clean


def test_validate_path_containment_valid(tmp_path):
    root = tmp_path / "collection"
    root.mkdir()
    sub = root / "gallery1"
    sub.mkdir()

    validated = validate_path_containment(sub, root)
    assert validated == sub.resolve()


def test_validate_path_containment_escape_raises(tmp_path):
    root = tmp_path / "collection"
    root.mkdir()
    outside = tmp_path / "outside_secret"
    outside.mkdir()

    with pytest.raises(PermissionError):
        validate_path_containment(outside, root)

    with pytest.raises(PermissionError):
        validate_path_containment(root / ".." / "outside_secret", root)


def test_sanitize_filename():
    assert sanitize_filename("imagem.png") == "imagem.png"
    assert sanitize_filename("../../secreto.jpg") == "secreto.jpg"
    assert sanitize_filename("foto/../teste.mp4") == "teste.mp4"
