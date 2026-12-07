"""
Tests for FolderDatabase (.gallery/db.sqlite3) and local media sync.
"""

from pathlib import Path
from gallery_grabber.core.database import (
    FolderDatabase,
    compute_partial_hash,
    get_media_type
)


def test_get_media_type():
    assert get_media_type(".png") == "image"
    assert get_media_type(".JPG") == "image"
    assert get_media_type(".gif") == "gif"
    assert get_media_type(".GIF") == "gif"
    assert get_media_type(".mp4") == "video"
    assert get_media_type(".webm") == "video"
    assert get_media_type(".txt") == "other"


def test_database_crud(tmp_path):
    db_file = tmp_path / ".gallery" / "db.sqlite3"
    db = FolderDatabase(db_file)

    item_id = db.add_or_update_item(
        archive_key="pixiv_12345",
        filename="art.png",
        relative_path="art.png",
        extension=".png",
        media_type="image",
        file_size=2048,
        hash_partial="abc123hash",
        source_url="https://pixiv.net/art/12345"
    )

    assert item_id > 0
    item = db.get_item_by_key("pixiv_12345")
    assert item is not None
    assert item["filename"] == "art.png"
    assert item["status"] == "PRESENT"
    assert item["file_size"] == 2048

    # Mark as ignored/deleted
    db.mark_as_ignored_or_deleted("pixiv_12345")
    item = db.get_item_by_key("pixiv_12345")
    assert item["status"] == "IGNORED_OR_DELETED"


def test_sync_disk_files(tmp_path):
    gallery_dir = tmp_path / "Wallpapers"
    gallery_dir.mkdir()
    db_file = gallery_dir / ".gallery" / "db.sqlite3"
    db = FolderDatabase(db_file)

    # Create dummy media files
    (gallery_dir / "img1.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"A" * 1024)
    (gallery_dir / "img2.jpg").write_bytes(b"\xff\xd8\xff" + b"B" * 2048)
    (gallery_dir / "clip.mp4").write_bytes(b"\x00\x00\x00\x18ftyp" + b"C" * 4096)
    (gallery_dir / "anim.gif").write_bytes(b"GIF89a" + b"D" * 512)

    # Subfolder real with media
    sub = gallery_dir / "Favs"
    sub.mkdir()
    (sub / "sub_img.webp").write_bytes(b"RIFF" + b"E" * 512)

    # Run disk synchronization
    result = db.sync_disk_files(gallery_dir)
    assert result["indexed"] == 5

    items = db.get_items(status="PRESENT")
    assert len(items) == 5

    stats = db.get_stats()
    assert stats["total_files"] == 5
    assert stats["by_type"]["image"] == 3
    assert stats["by_type"]["video"] == 1
    assert stats["by_type"]["gif"] == 1
    assert stats["by_extension"][".png"] == 1
    assert stats["by_extension"][".jpg"] == 1
    assert stats["by_extension"][".webp"] == 1
    assert stats["by_extension"][".mp4"] == 1
    assert stats["by_extension"][".gif"] == 1


def test_database_deterministic_ignore_key_source_url_and_symlink_skip(tmp_path):
    gallery_dir = tmp_path / "SecDB"
    gallery_dir.mkdir()
    outside = tmp_path / "secret_outside.png"
    outside.write_bytes(b"\x89PNG\r\n\x1a\n" + b"X" * 64)

    # Symlink pointing outside gallery_dir must be ignored by sync_disk_files
    link_file = gallery_dir / "escape.png"
    try:
        link_file.symlink_to(outside)
    except OSError:
        pass

    valid_img = gallery_dir / "valid.png"
    valid_img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"V" * 64)

    db = FolderDatabase(gallery_dir / ".gallery" / "db.sqlite3")
    res = db.sync_disk_files(gallery_dir)
    assert res["indexed"] == 1
    assert db.get_item_by_filename("escape.png") is None
    assert db.get_item_by_filename("valid.png") is not None

    # add_or_update_item preserves source_url when updated with empty source_url
    db.add_or_update_item(
        archive_key="k_src",
        filename="a.png",
        relative_path="a.png",
        extension=".png",
        media_type="image",
        file_size=100,
        hash_partial="hh1",
        source_url="https://example.com/1",
        status="PRESENT",
    )
    db.add_or_update_item(
        archive_key="k_src",
        filename="a.png",
        relative_path="sub/a.png",
        extension=".png",
        media_type="image",
        file_size=100,
        hash_partial="hh1",
        source_url="",
        status="PRESENT",
    )
    row = db.get_item_by_key("k_src")
    assert row["source_url"] == "https://example.com/1"
    assert row["relative_path"] == "sub/a.png"

    # mark_items_as_ignored uses deterministic SHA-256 derived key (not random hash())
    import hashlib
    expected_digest = hashlib.sha256(b"x.png\0https://example.com/x").hexdigest()[:16]
    db.mark_items_as_ignored([{"filename": "x.png", "url": "https://example.com/x"}])
    ign_row = db.get_item_by_filename("x.png")
    assert ign_row is not None
    assert ign_row["archive_key"] == f"ignored_{expected_digest}_x.png"


def test_sync_disk_files_preserves_duplicate_files_across_subfolders(tmp_path):
    """Ensure identical media hashes in Mídia/ and Posts/ never ping-pong counts on repeated sync."""
    from gallery_grabber.core.database import compute_partial_hash
    from gallery_grabber.core.downloader import GalleryDLDownloader
    from gallery_grabber.core.folder import create_gallery_folder

    gallery_dir = tmp_path / "cc"
    gallery_dir.mkdir()
    midia_dir = gallery_dir / "Mídia"
    posts_dir = gallery_dir / "Posts"
    midia_dir.mkdir()
    posts_dir.mkdir()

    # 19 byte-identical copies present in both Mídia/ and Posts/
    for i in range(19):
        payload = f"shared_media_payload_{i:02d}".encode("utf-8") + b"\x89PNG" * 16
        (midia_dir / f"shared_{i:02d}.png").write_bytes(payload)
        (posts_dir / f"shared_{i:02d}.png").write_bytes(payload)

    # 1 unique file in Mídia/ (making 20 total) + 5 unique files in Posts/ (making 24 total)
    (midia_dir / "unique_midia.png").write_bytes(b"unique_midia" + b"A" * 64)
    for j in range(5):
        (posts_dir / f"unique_post_{j}.png").write_bytes(f"unique_post_{j}".encode("utf-8") + b"B" * 64)

    db = FolderDatabase(gallery_dir / ".gallery" / "db.sqlite3")

    # Simulate pre-fix collision state: DB only holds the 24 Posts/ items + the 1 unique Mídia/ item
    for idx, fname in enumerate([f"shared_{i:02d}.png" for i in range(19)] + [f"unique_post_{j}.png" for j in range(5)]):
        p = posts_dir / fname
        p_hash = compute_partial_hash(p)
        db.add_or_update_item(
            archive_key=f"dl_{p_hash[:16]}_{fname}",
            filename=fname,
            relative_path=f"Posts/{fname}",
            extension=".png",
            media_type="image",
            file_size=p.stat().st_size,
            hash_partial=p_hash,
            status="PRESENT",
        )
    u_midia = midia_dir / "unique_midia.png"
    u_hash = compute_partial_hash(u_midia)
    db.add_or_update_item(
        archive_key=f"dl_{u_hash[:16]}_unique_midia.png",
        filename="unique_midia.png",
        relative_path="Mídia/unique_midia.png",
        extension=".png",
        media_type="image",
        file_size=u_midia.stat().st_size,
        hash_partial=u_hash,
        status="PRESENT",
    )

    # Run sync_disk_files twice consecutively: both runs must converge stably (no 1 -> 20 -> 1 ping-pong)
    res1 = db.sync_disk_files(gallery_dir)
    assert res1["indexed"] == 19
    assert len(db.get_items_at_level("Mídia", status="PRESENT")) == 20
    assert len(db.get_items_at_level("Posts", status="PRESENT")) == 24
    assert len(db.get_items(status="PRESENT")) == 44

    res2 = db.sync_disk_files(gallery_dir)
    assert res2 == {"indexed": 0, "updated": 0}
    assert len(db.get_items_at_level("Mídia", status="PRESENT")) == 20
    assert len(db.get_items_at_level("Posts", status="PRESENT")) == 24
    assert len(db.get_items(status="PRESENT")) == 44

    # Verify GalleryDLDownloader._index_downloaded_file keeps identical files in distinct subfolders separate
    dl_root = tmp_path / "dl_galleries"
    dl_root.mkdir()
    folder = create_gallery_folder(dl_root, "dl_cc")
    dl_midia = folder.path / "Mídia"
    dl_posts = folder.path / "Posts"
    dl_midia.mkdir()
    dl_posts.mkdir()
    same_bytes = b"\x89PNG\r\n\x1a\n" + b"X" * 128
    f_m = dl_midia / "same.png"
    f_p = dl_posts / "same.png"
    f_m.write_bytes(same_bytes)
    f_p.write_bytes(same_bytes)

    downloader = GalleryDLDownloader()
    downloader.current_folder = folder
    downloader.current_url = "https://x.com/user"
    item_m = downloader._index_downloaded_file(f_m)
    item_p = downloader._index_downloaded_file(f_p)

    assert item_m is not None and item_p is not None
    assert item_m["archive_key"] != item_p["archive_key"]
    present = folder.db.get_items(status="PRESENT")
    assert len(present) == 2
    assert {r["relative_path"] for r in present} == {"Mídia/same.png", "Posts/same.png"}


def test_database_favorites_tags_and_duplicates(qapp, tmp_path):
    """Verify favorites, normalized tags, dHash calculation, and visual duplicate resolution ranking."""
    from PySide6 import QtGui
    from gallery_grabber.core.database import normalize_tags
    from gallery_grabber.core.duplicates import compute_image_dhash, find_duplicates, hamming_distance
    from gallery_grabber.core.folder import create_gallery_folder

    assert normalize_tags(" #Anime, Art , anime, ") == ["anime", "art"]

    root = tmp_path / "dups_root"
    root.mkdir()
    f1 = create_gallery_folder(root, "F1")
    f2 = create_gallery_folder(root, "F2")

    # Create a patterned image (high-res 128x128 in F1 and scaled down 64x64 in F2)
    img_big = QtGui.QImage(128, 128, QtGui.QImage.Format.Format_ARGB32)
    painter = QtGui.QPainter(img_big)
    painter.fillRect(0, 0, 64, 128, QtGui.QColor("#102030"))
    painter.fillRect(64, 0, 64, 64, QtGui.QColor("#E0D0C0"))
    painter.fillRect(64, 64, 64, 64, QtGui.QColor("#4080C0"))
    painter.end()

    p_big = f1.path / "big.png"
    p_small = f2.path / "small.png"
    img_big.save(str(p_big))
    img_big.scaled(64, 64).save(str(p_small))

    f1.db.sync_disk_files(f1.path)
    f2.db.sync_disk_files(f2.path)

    k1 = f1.db.get_item_by_filename("big.png")["archive_key"]
    assert f1.db.toggle_favorite(k1) is True
    assert len(f1.db.get_favorites()) == 1
    assert f1.db.toggle_favorite(k1) is False
    assert len(f1.db.get_favorites()) == 0
    assert f1.db.set_favorite(k1, True) is True

    assert f1.db.set_tags(k1, "OC, Sketch") == ["oc", "sketch"]
    assert f1.db.add_tags(k1, "sketch, Color") == ["oc", "sketch", "color"]
    assert dict(f1.db.get_all_tags()) == {"oc": 1, "sketch": 1, "color": 1}

    h_big, w_big, hh_big = compute_image_dhash(p_big)
    h_small, w_small, hh_small = compute_image_dhash(p_small)
    assert (w_big, hh_big) == (128, 128)
    assert (w_small, hh_small) == (64, 64)
    assert hamming_distance(h_big, h_small) <= 5

    groups = find_duplicates([f1, f2], include_visual=True)
    assert len(groups) == 1
    assert groups[0]["reason"] == "visual"
    ranked = groups[0]["items"]
    assert ranked[0]["item"]["filename"] == "big.png"
    assert ranked[0]["keep_recommended"] is True
    assert ranked[1]["item"]["filename"] == "small.png"
    assert ranked[1]["keep_recommended"] is False
