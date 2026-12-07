import pytest
from pathlib import Path
from gallery_grabber.core.folder import create_gallery_folder
from gallery_grabber.core.operations import (
    create_real_subfolder,
    move_media_items,
    copy_media_items,
    delete_media_items,
    delete_real_subfolder,
    execute_paste,
    ClipboardManager
)
from gallery_grabber.core.database import get_physical_subdirectories, compute_partial_hash


def test_create_real_subfolder(tmp_path):
    root = tmp_path / "galleries"
    root.mkdir()
    folder = create_gallery_folder(root, "TesteSubpastas")

    # Create first subfolder
    sub1 = create_real_subfolder(folder, "", "Favoritos")
    assert sub1.exists()
    assert sub1.is_dir()
    assert sub1.name == "Favoritos"

    # Create collision subfolder
    sub1_dup = create_real_subfolder(folder, "", "Favoritos")
    assert sub1_dup.exists()
    assert sub1_dup.name == "Favoritos_1"

    # Create nested subfolder
    sub_nested = create_real_subfolder(folder, "Favoritos", "AltaResolucao")
    assert sub_nested.exists()
    assert sub_nested.relative_to(folder.path) == Path("Favoritos/AltaResolucao")

    # Path traversal attack must be blocked
    with pytest.raises(PermissionError):
        create_real_subfolder(folder, "../../", "Invasao")


def test_get_physical_subdirectories(tmp_path):
    root = tmp_path / "galleries"
    root.mkdir()
    folder = create_gallery_folder(root, "TesteListagem")

    create_real_subfolder(folder, "", "Pasta A")
    create_real_subfolder(folder, "", "Pasta B")
    (folder.path / ".hidden_folder").mkdir()  # should be ignored

    subs = get_physical_subdirectories(folder.path, "")
    assert "Pasta A" in subs
    assert "Pasta B" in subs
    assert ".gallery" not in subs
    assert ".hidden_folder" not in subs


def test_move_and_cut_media_items(tmp_path):
    root = tmp_path / "galleries"
    root.mkdir()
    folder = create_gallery_folder(root, "TesteMover")

    # Create sample media file
    f_path = folder.path / "sample.png"
    f_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"X" * 1024)
    p_hash = compute_partial_hash(f_path)

    folder.db.add_or_update_item(
        archive_key="art_1",
        filename="sample.png",
        relative_path="sample.png",
        extension=".png",
        media_type="image",
        file_size=len(f_path.read_bytes()),
        hash_partial=p_hash,
        source_url="https://danbooru.donmai.us/posts/123",
        status="PRESENT"
    )

    item = dict(folder.db.get_item_by_key("art_1"))

    # Cut & Paste flow via ClipboardManager
    cb = ClipboardManager.get_instance()
    cb.set_cut([item], folder)
    assert cb.has_items() is True
    assert cb.mode == "cut"

    # Create target real subfolder
    create_real_subfolder(folder, "", "Melhores")

    # Execute paste into 'Melhores'
    moved = execute_paste(folder, "Melhores")
    assert len(moved) == 1
    assert moved[0]["relative_path"] == "Melhores/sample.png"
    assert cb.has_items() is False  # cleared after cut

    # Verify physical file on disk
    assert not (folder.path / "sample.png").exists()
    assert (folder.path / "Melhores" / "sample.png").exists()

    # Verify database update
    db_item = folder.db.get_item_by_key("art_1")
    assert db_item["relative_path"] == "Melhores/sample.png"
    assert db_item["status"] == "PRESENT"


def test_copy_media_items(tmp_path):
    root = tmp_path / "galleries"
    root.mkdir()
    folder = create_gallery_folder(root, "TesteCopiar")

    # Create sample media file
    f_path = folder.path / "foto.jpg"
    f_path.write_bytes(b"\xff\xd8\xff" + b"Y" * 1024)
    p_hash = compute_partial_hash(f_path)

    folder.db.add_or_update_item(
        archive_key="foto_1",
        filename="foto.jpg",
        relative_path="foto.jpg",
        extension=".jpg",
        media_type="image",
        file_size=len(f_path.read_bytes()),
        hash_partial=p_hash,
        source_url="https://twitter.com/user/status/456",
        status="PRESENT"
    )

    item = dict(folder.db.get_item_by_key("foto_1"))

    cb = ClipboardManager.get_instance()
    cb.set_copy([item], folder)
    assert cb.mode == "copy"

    create_real_subfolder(folder, "", "Copias")
    copied = execute_paste(folder, "Copias")
    assert len(copied) == 1
    assert copied[0]["filename"] == "copy_foto.jpg"
    assert copied[0]["relative_path"] == "Copias/copy_foto.jpg"

    # Original file must still exist
    assert (folder.path / "foto.jpg").exists()
    assert (folder.path / "Copias" / "copy_foto.jpg").exists()

    # Database must have both records
    all_items = folder.db.get_items(status="PRESENT")
    assert len(all_items) == 2


def test_cross_gallery_move_and_copy(tmp_path):
    root = tmp_path / "galleries"
    root.mkdir()
    g1 = create_gallery_folder(root, "GaleriaA")
    g2 = create_gallery_folder(root, "GaleriaB")

    # Create file in g1
    f_path = g1.path / "shared.png"
    f_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"X" * 500)
    p_hash = compute_partial_hash(f_path)
    g1.db.add_or_update_item(
        archive_key="shared_1",
        filename="shared.png",
        relative_path="shared.png",
        extension=".png",
        media_type="image",
        file_size=f_path.stat().st_size,
        hash_partial=p_hash,
        source_url="https://example.com/art",
        status="PRESENT"
    )
    item = dict(g1.db.get_item_by_key("shared_1"))

    cb = ClipboardManager.get_instance()
    cb.set_cut([item], g1)

    # Paste into g2
    moved = execute_paste(g2, "")
    assert len(moved) == 1
    assert (g2.path / "shared.png").exists()
    assert not (g1.path / "shared.png").exists()
    # g2 has item PRESENT
    assert len(g2.db.get_items(status="PRESENT")) == 1
    # g1 item marked IGNORED_OR_DELETED
    assert g1.db.get_item_by_key("shared_1")["status"] == "IGNORED_OR_DELETED"


def test_delete_media_items(tmp_path):
    root = tmp_path / "galleries"
    root.mkdir()
    folder = create_gallery_folder(root, "TesteApagar")

    f_path = folder.path / "deletar.png"
    f_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"Z" * 512)

    folder.db.add_or_update_item(
        archive_key="del_1",
        filename="deletar.png",
        relative_path="deletar.png",
        extension=".png",
        media_type="image",
        file_size=f_path.stat().st_size,
        hash_partial="hash_del",
        status="PRESENT"
    )

    item = dict(folder.db.get_item_by_key("del_1"))
    delete_media_items(folder, [item])

    # Must be deleted from disk
    assert not f_path.exists()

    # Must be marked IGNORED_OR_DELETED in database
    db_item = folder.db.get_item_by_key("del_1")
    assert db_item["status"] == "IGNORED_OR_DELETED"


def test_delete_real_subfolder(tmp_path):
    root = tmp_path / "galleries"
    root.mkdir()
    folder = create_gallery_folder(root, "TesteApagarSubpasta")

    sub = create_real_subfolder(folder, "", "ParaExcluir")
    f_inside = sub / "imagem_dentro.png"
    f_inside.write_bytes(b"\x89PNG" + b"X" * 100)

    folder.db.add_or_update_item(
        archive_key="sub_art_1",
        filename="imagem_dentro.png",
        relative_path="ParaExcluir/imagem_dentro.png",
        extension=".png",
        media_type="image",
        file_size=f_inside.stat().st_size,
        status="PRESENT"
    )

    assert sub.exists()
    assert folder.db.get_item_by_key("sub_art_1")["status"] == "PRESENT"

    # Delete subfolder
    delete_real_subfolder(folder, "ParaExcluir")

    # Must not exist on disk
    assert not sub.exists()

    # Item inside must be marked IGNORED_OR_DELETED
    assert folder.db.get_item_by_key("sub_art_1")["status"] == "IGNORED_OR_DELETED"

    # Deleting root must raise ValueError
    with pytest.raises(ValueError):
        delete_real_subfolder(folder, "")


def test_sync_detects_externally_moved_files(tmp_path):
    root = tmp_path / "galleries"
    root.mkdir()
    folder = create_gallery_folder(root, "TesteSyncMovido")

    f_path = folder.path / "original.mp4"
    f_path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"V" * 2048)
    p_hash = compute_partial_hash(f_path)

    folder.db.add_or_update_item(
        archive_key="video_1",
        filename="original.mp4",
        relative_path="original.mp4",
        extension=".mp4",
        media_type="video",
        file_size=f_path.stat().st_size,
        hash_partial=p_hash,
        status="PRESENT"
    )

    # User manually moves file in terminal/file explorer to a new subfolder
    sub = folder.path / "VideosManuais"
    sub.mkdir()
    new_path = sub / "video_renomeado.mp4"
    f_path.rename(new_path)

    # Run disk sync
    res = folder.db.sync_disk_files(folder.path)
    assert res["updated"] >= 1

    # Check that database tracked the new path via partial hash
    db_item = folder.db.get_item_by_key("video_1")
    assert db_item["relative_path"] == "VideosManuais/video_renomeado.mp4"
    assert db_item["filename"] == "video_renomeado.mp4"
    assert db_item["status"] == "PRESENT"
