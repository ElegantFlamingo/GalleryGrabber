"""
Tests for AppConfig and GalleryFolder lifecycle.
"""

from pathlib import Path
from gallery_grabber.core.config import AppConfig
from gallery_grabber.core.folder import (
    GalleryFolder,
    create_gallery_folder,
    discover_folders
)


def test_app_config_save_and_load(tmp_path):
    cfg_file = tmp_path / "settings.json"
    config = AppConfig(cfg_file)

    default_dir = tmp_path / "my_galleries"
    config.default_folder = default_dir

    assert config.default_folder == default_dir.resolve()
    assert cfg_file.exists()

    # Reload in another instance
    config2 = AppConfig(cfg_file)
    assert config2.default_folder == default_dir.resolve()


def test_create_gallery_folder_structure(tmp_path):
    root = tmp_path / "default_galleries"
    root.mkdir()

    urls = [
        "https://www.pixiv.net/users/12345",
        "https://danbooru.donmai.us/posts?tags=art"
    ]

    folder = create_gallery_folder(
        default_folder=root,
        title="Anime & Arts",
        urls=urls,
        auto_sync=True,
        cooldown_minutes=45
    )

    assert folder.path.exists()
    assert (folder.path / ".gallery").is_dir()
    assert (folder.path / ".gallery" / "config.json").is_file()
    assert (folder.path / ".gallery" / "thumbs").is_dir()
    assert (folder.path / ".gallery" / "db.sqlite3").is_file()

    assert folder.title == "Anime & Arts"
    assert folder.auto_sync_enabled is True
    assert folder.cooldown_minutes == 45
    assert len(folder.sources) == 2


def test_discover_folders(tmp_path):
    root = tmp_path / "root_galleries"
    root.mkdir()

    # Create 2 valid gallery folders and 1 normal random folder
    create_gallery_folder(root, "Galeria 1")
    create_gallery_folder(root, "Galeria 2")
    (root / "PastaComumSemGallery").mkdir()

    discovered = discover_folders(root)
    assert len(discovered) == 2
    titles = [f.title for f in discovered]
    assert "Galeria 1" in titles
    assert "Galeria 2" in titles


def test_folder_add_and_remove_sources(tmp_path):
    root = tmp_path / "root"
    root.mkdir()

    folder = create_gallery_folder(root, "Test Sources")
    assert len(folder.sources) == 0

    assert folder.add_source("https://x.com/artist") is True
    # Duplicate should not be added
    assert folder.add_source("https://x.com/artist") is False
    assert len(folder.sources) == 1

    assert folder.remove_source("https://x.com/artist") is True
    assert len(folder.sources) == 0


def test_link_external_folder_safety_and_auto_unlink(tmp_path):
    import pytest
    from gallery_grabber.core.folder import is_unsafe_link_target, link_external_folder

    assert is_unsafe_link_target(Path("/")) is True
    assert is_unsafe_link_target(Path.home()) is True
    with pytest.raises(ValueError):
        link_external_folder(Path.home())

    external = tmp_path / "MinhaPastaExterna"
    external.mkdir()
    img = external / "sample.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"X" * 64)

    cfg = AppConfig(tmp_path / "settings.json")
    cfg.default_folder = tmp_path / "root"

    linked = link_external_folder(external)
    assert linked.path == external.resolve()
    assert (external / ".gallery" / "config.json").is_file()
    assert len(linked.db.get_items(status="PRESENT")) == 1

    assert cfg.add_linked_folder(external) is True
    assert cfg.add_linked_folder(external) is False

    found = discover_folders(
        cfg.default_folder,
        linked_folders=cfg.linked_folders,
        prune_callback=cfg.remove_linked_folder,
    )
    assert [f.path for f in found] == [external.resolve()]

    # Removing internal .gallery/config.json automatically unlinks the folder on discovery
    (external / ".gallery" / "config.json").unlink()
    found_after = discover_folders(
        cfg.default_folder,
        linked_folders=cfg.linked_folders,
        prune_callback=cfg.remove_linked_folder,
    )
    assert found_after == []
    assert cfg.linked_folders == []
    assert img.is_file()
