"""
Exact and perceptual visual duplicate detector (hash_partial + 64-bit dHash via Qt).
"""

from __future__ import annotations

import logging
from pathlib import Path
from PySide6 import QtCore, QtGui

from gallery_grabber.core.thumbnails import get_thumb_filename

logger = logging.getLogger(__name__)


def safe_read_scaled_qimage(
    image_path: Path | str,
    target_size: QtCore.QSize,
    keep_aspect: bool = True,
) -> tuple[QtGui.QImage | None, int, int]:
    """
    Safely decodes an image scaled to `target_size` while guarding against Qt's
    QImageReader allocation limit on huge uncompressed images when ScaledSize is unsupported.
    """
    p = Path(image_path)
    try:
        if not p.is_file() or p.stat().st_size <= 0:
            return None, 0, 0
    except OSError:
        return None, 0, 0

    try:
        reader = QtGui.QImageReader(str(p))
        reader.setAutoTransform(True)
        orig_size = reader.size()
        orig_w = orig_size.width() if orig_size.isValid() and orig_size.width() > 0 else 0
        orig_h = orig_size.height() if orig_size.isValid() and orig_size.height() > 0 else 0

        alloc_mb = QtGui.QImageReader.allocationLimit()
        supports_scaled = reader.supportsOption(QtGui.QImageIOHandler.ImageOption.ScaledSize)
        if alloc_mb > 0 and orig_w > 0 and orig_h > 0 and not supports_scaled:
            est_bytes = orig_w * orig_h * 4
            if est_bytes > alloc_mb * 1024 * 1024:
                return None, orig_w, orig_h

        if target_size.isValid() and target_size.width() > 0 and target_size.height() > 0:
            if not keep_aspect:
                reader.setScaledSize(target_size)
            elif orig_w > target_size.width() or orig_h > target_size.height():
                reader.setScaledSize(orig_size.scaled(target_size, QtCore.Qt.AspectRatioMode.KeepAspectRatio))

        if not reader.canRead():
            return None, orig_w, orig_h
        img = reader.read()
        if img.isNull():
            return None, orig_w, orig_h
        w = orig_w if orig_w > 0 else img.width()
        h = orig_h if orig_h > 0 else img.height()
        return img, int(w), int(h)
    except Exception:
        return None, 0, 0


def compute_image_dhash(
    image_path: Path | str,
    orig_dims: tuple[int, int] | None = None,
) -> tuple[int, int, int] | None:
    """Computes a 64-bit difference hash (dHash) plus original dimensions (hash, w, h)."""
    p = Path(image_path)
    if not p.is_file():
        return None
    try:
        img, w, h = safe_read_scaled_qimage(p, QtCore.QSize(9, 8), keep_aspect=False)
        if img is None or img.isNull():
            return None
        if orig_dims is not None and orig_dims[0] > 0 and orig_dims[1] > 0:
            w, h = int(orig_dims[0]), int(orig_dims[1])
        gray = img.convertToFormat(QtGui.QImage.Format.Format_Grayscale8)
        if gray.width() < 9 or gray.height() < 8:
            gray = gray.scaled(
                9,
                8,
                QtCore.Qt.AspectRatioMode.IgnoreAspectRatio,
                QtCore.Qt.TransformationMode.SmoothTransformation,
            )

        bits = 0
        for y in range(8):
            for x in range(8):
                left = QtGui.qGray(gray.pixel(x, y))
                right = QtGui.qGray(gray.pixel(x + 1, y))
                bits = (bits << 1) | (1 if left > right else 0)
        return bits, int(w), int(h)
    except Exception:
        return None


def hamming_distance(h1: int, h2: int) -> int:
    """Returns the Hamming distance between two 64-bit dHash integers."""
    return (int(h1) ^ int(h2)).bit_count()


def _format_duplicate_group(reason: str, entries: list[dict]) -> dict:
    ranked = sorted(
        entries,
        key=lambda e: (e["width"] * e["height"], e["file_size"]),
        reverse=True,
    )
    formatted = []
    for idx, entry in enumerate(ranked):
        formatted.append({
            "folder": entry["folder"],
            "item": entry["item"],
            "width": entry["width"],
            "height": entry["height"],
            "file_size": entry["file_size"],
            "mtime": float(entry.get("mtime", 0.0)),
            "created_at": str(entry["item"].get("created_at") or ""),
            "keep_recommended": idx == 0,
        })
    return {"reason": reason, "items": formatted}


def _build_dhash_bands(dhash: int, num_bands: int) -> list[tuple[int, int]]:
    """Partitions 64-bit dHash into `num_bands` disjoint slices for exact pigeonhole bucketing."""
    bands: list[tuple[int, int]] = []
    shift = 0
    base_width = 64 // num_bands
    for idx in range(num_bands):
        width = (64 - shift) if idx == num_bands - 1 else base_width
        mask = (1 << width) - 1
        bands.append((idx, (dhash >> shift) & mask))
        shift += width
    return bands


def _find_visual_clusters(
    hashed_items: list[tuple[int, dict]],
    max_hamming: int,
    reason: str = "visual",
    cancel_check=None,
) -> list[dict]:
    groups: list[dict] = []
    used = [False] * len(hashed_items)

    if 0 <= max_hamming <= 8:
        num_bands = max_hamming + 1
        buckets: dict[tuple[int, int], list[int]] = {}
        for idx, (h_val, _rec) in enumerate(hashed_items):
            if idx % 200 == 0 and callable(cancel_check) and cancel_check():
                return groups
            for band_key in _build_dhash_bands(h_val, num_bands):
                buckets.setdefault(band_key, []).append(idx)

        for i, (h_i, rec_i) in enumerate(hashed_items):
            if i % 100 == 0 and callable(cancel_check) and cancel_check():
                return groups
            if used[i]:
                continue
            cand_indices: set[int] = set()
            for band_key in _build_dhash_bands(h_i, num_bands):
                for cand in buckets.get(band_key, ()):
                    if cand > i and not used[cand]:
                        cand_indices.add(cand)
            cluster = [rec_i]
            for j in sorted(cand_indices):
                h_j, rec_j = hashed_items[j]
                if hamming_distance(h_i, h_j) <= max_hamming:
                    used[j] = True
                    cluster.append(rec_j)
            if len(cluster) >= 2:
                used[i] = True
                groups.append(_format_duplicate_group(reason, cluster))
        return groups

    for i, (h_i, rec_i) in enumerate(hashed_items):
        if i % 100 == 0 and callable(cancel_check) and cancel_check():
            return groups
        if used[i]:
            continue
        cluster = [rec_i]
        for j in range(i + 1, len(hashed_items)):
            if used[j]:
                continue
            h_j, rec_j = hashed_items[j]
            if hamming_distance(h_i, h_j) <= max_hamming:
                used[j] = True
                cluster.append(rec_j)
        if len(cluster) >= 2:
            used[i] = True
            groups.append(_format_duplicate_group(reason, cluster))
    return groups


def _emit_progress(progress_callback, done: int, total: int, message: str) -> None:
    if callable(progress_callback):
        try:
            progress_callback(done, total, message)
        except Exception:
            pass


def find_duplicates(
    folders: list,
    max_hamming: int = 5,
    include_visual: bool = True,
    include_video_visual: bool = True,
    cancel_check=None,
    progress_callback=None,
    media_type_filter: str = "all",
) -> list[dict]:
    """
    Finds exact-byte and visually similar duplicate media across the given folders.
    Supports visual comparison for images and cached video thumbnails, and optional
    filtering by media_type ('all', 'image', 'video', 'gif').
    Groups are sorted so the highest-resolution / largest file is recommended to keep.
    """
    norm_type = (media_type_filter or "all").strip().lower()
    allowed_type = norm_type if norm_type in ("image", "video", "gif") else None

    records: list[dict] = []
    single_folder_scan = len(folders) == 1
    for folder in folders:
        if callable(cancel_check) and cancel_check():
            return []
        folder_path = Path(folder.path)
        if single_folder_scan and folder_path.is_dir() and hasattr(folder.db, "sync_disk_files"):
            try:
                folder.db.sync_disk_files(folder_path, cancel_check=cancel_check)
            except Exception as exc:
                logger.warning("Falha ao sincronizar '%s' antes do scan de duplicatas: %s", folder_path, exc)
        try:
            rows = [dict(r) for r in folder.db.get_items(status="PRESENT")]
        except Exception as exc:
            logger.warning("Falha ao ler banco de '%s' no scan de duplicatas: %s", folder_path, exc)
            continue
        if not rows and not single_folder_scan and folder_path.is_dir() and hasattr(folder.db, "sync_disk_files"):
            try:
                folder.db.sync_disk_files(folder_path, cancel_check=cancel_check)
                rows = [dict(r) for r in folder.db.get_items(status="PRESENT")]
            except Exception as exc:
                logger.warning("Falha ao sincronizar pasta vazia '%s' no scan de duplicatas: %s", folder_path, exc)
        for row_idx, row in enumerate(rows):
            if row_idx % 50 == 0 and callable(cancel_check) and cancel_check():
                return []
            if row_idx > 0 and row_idx % 200 == 0:
                _emit_progress(progress_callback, 0, 0, f"Indexando arquivos ({len(records)})...")
            if allowed_type is not None and str(row.get("media_type") or "").lower() != allowed_type:
                continue
            rel = row.get("relative_path", row.get("filename", ""))
            fpath = Path(folder.path) / rel
            if not fpath.is_file():
                continue
            try:
                st = fpath.stat()
                size = int(row.get("file_size") or st.st_size or 0)
                mtime = float(st.st_mtime)
            except OSError:
                size = int(row.get("file_size") or 0)
                mtime = 0.0
            records.append({
                "folder": folder,
                "item": row,
                "path": fpath,
                "hash_partial": str(row.get("hash_partial") or ""),
                "file_size": size,
                "mtime": mtime,
                "width": 0,
                "height": 0,
            })

    total_records = len(records)
    _emit_progress(progress_callback, 0, total_records, "Verificando cópias exatas...")

    groups: list[dict] = []
    accounted_ids: set[int] = set()

    # Pass A: Exact duplicates via partial hash
    by_hash: dict[str, list[dict]] = {}
    for rec in records:
        hp = rec["hash_partial"]
        if hp:
            by_hash.setdefault(hp, []).append(rec)

    def _rec_uid(rec: dict) -> tuple[int, str, str]:
        it = rec["item"]
        return (
            id(rec["folder"]),
            str(it.get("archive_key") or ""),
            str(it.get("relative_path") or it.get("filename") or ""),
        )

    exact_buckets: list[list[dict]] = []
    exact_rep_to_bucket: dict[tuple[int, str, str], int] = {}

    for b_idx, (_hp, bucket) in enumerate(by_hash.items()):
        if b_idx % 50 == 0 and callable(cancel_check) and cancel_check():
            return groups
        if len(bucket) < 2:
            continue
        for rec in bucket:
            if rec["item"].get("media_type") == "image":
                reader = QtGui.QImageReader(str(rec["path"]))
                reader.setAutoTransform(True)
                sz = reader.size()
                if sz.isValid():
                    rec["width"], rec["height"] = sz.width(), sz.height()
        ranked = sorted(
            bucket,
            key=lambda r: (r["width"] * r["height"], r["file_size"]),
            reverse=True,
        )
        # Keep the best representative eligible for Pass B visual hashing so a 3rd visually
        # identical file (e.g., different format/re-encode) is merged in this same scan.
        rep = ranked[0]
        for extra in ranked[1:]:
            accounted_ids.add(id(extra))
        exact_rep_to_bucket[_rec_uid(rep)] = len(exact_buckets)
        exact_buckets.append(list(ranked))

    if not include_visual:
        for b in exact_buckets:
            groups.append(_format_duplicate_group("exact", b))
        _emit_progress(progress_callback, total_records, total_records, "Verificação concluída.")
        return groups

    # Pass B: Visual duplicates via cached/computed 64-bit dHash on remaining image & video items
    candidates: list[tuple[dict, str]] = []
    for rec in records:
        if id(rec) in accounted_ids:
            continue
        mtype = rec["item"].get("media_type")
        if mtype == "image":
            candidates.append((rec, "image"))
        elif mtype == "video" and include_video_visual:
            candidates.append((rec, "video"))

    hashed_imgs: list[tuple[int, dict]] = []
    hashed_videos: list[tuple[int, dict]] = []
    pending_db_updates: dict[int, tuple[object, list[tuple[str, int, int, str]]]] = {}
    total_cand = len(candidates)

    for idx, (rec, mtype) in enumerate(candidates, start=1):
        if callable(cancel_check) and cancel_check():
            return groups

        if idx == 1 or idx % 10 == 0 or idx == total_cand:
            _emit_progress(
                progress_callback,
                idx,
                total_cand,
                f"Analisando hashes visuais ({idx}/{total_cand})...",
            )

        cached_hex = str(rec["item"].get("dhash") or "").strip()
        cw = int(rec["item"].get("img_width") or 0)
        ch = int(rec["item"].get("img_height") or 0)
        dhash: int | None = None
        if len(cached_hex) == 16 and cw > 0 and ch > 0:
            try:
                dhash = int(cached_hex, 16)
                w, h = cw, ch
            except ValueError:
                dhash = None

        if dhash is None:
            akey = str(rec["item"].get("archive_key") or "")
            rel = rec["item"].get("relative_path", rec["item"].get("filename", ""))
            thumb_dir = getattr(rec["folder"], "thumbs_dir", None)
            cached_thumb = (
                (Path(thumb_dir) / get_thumb_filename(akey, Path(rel).name))
                if thumb_dir and akey
                else None
            )
            orig_dims: tuple[int, int] | None = None

            if mtype == "image":
                if cached_thumb is not None and cached_thumb.is_file():
                    try:
                        hdr_reader = QtGui.QImageReader(str(rec["path"]))
                        hdr_reader.setAutoTransform(True)
                        hdr_sz = hdr_reader.size()
                        if hdr_sz.isValid() and hdr_sz.width() > 0 and hdr_sz.height() > 0:
                            orig_dims = (hdr_sz.width(), hdr_sz.height())
                    except Exception:
                        orig_dims = None
                    hash_source = cached_thumb
                else:
                    hash_source = rec["path"]
            else:
                if cached_thumb is None or not cached_thumb.is_file():
                    continue
                hash_source = cached_thumb

            res = compute_image_dhash(hash_source, orig_dims=orig_dims)
            if res is None:
                continue
            dhash, w, h = res
            if akey:
                f_obj = rec["folder"]
                bucket = pending_db_updates.setdefault(id(f_obj), (f_obj, []))
                bucket[1].append((f"{dhash:016x}", w, h, akey))

        rec["width"] = w
        rec["height"] = h
        if mtype == "image":
            hashed_imgs.append((dhash, rec))
        else:
            hashed_videos.append((dhash, rec))

    if callable(cancel_check) and cancel_check():
        return groups

    for f_obj, updates in pending_db_updates.values():
        if callable(cancel_check) and cancel_check():
            return groups
        try:
            f_obj.db.update_visual_hashes(updates)
        except Exception:
            pass

    if callable(cancel_check) and cancel_check():
        return groups

    _emit_progress(progress_callback, total_cand, total_cand, "Agrupando mídias semelhantes...")
    rec_by_uid: dict[tuple[int, str, str], dict] = {_rec_uid(rec): rec for rec in records}
    visual_clusters = _find_visual_clusters(hashed_imgs, max_hamming, reason="visual", cancel_check=cancel_check)
    visual_clusters.extend(_find_visual_clusters(hashed_videos, max_hamming, reason="visual_video", cancel_check=cancel_check))

    merged_exact: list[tuple[str, list[dict]] | None] = [("exact", list(b)) for b in exact_buckets]
    extra_visual_groups: list[dict] = []

    for vgrp in visual_clusters:
        v_recs: list[dict] = []
        hit_bucket_indices: list[int] = []
        for entry in vgrp.get("items", []):
            uid = (
                id(entry["folder"]),
                str(entry["item"].get("archive_key") or ""),
                str(entry["item"].get("relative_path") or entry["item"].get("filename") or ""),
            )
            rec = rec_by_uid.get(uid)
            if rec is not None:
                v_recs.append(rec)
            b_idx = exact_rep_to_bucket.get(uid)
            if b_idx is not None and b_idx not in hit_bucket_indices:
                hit_bucket_indices.append(b_idx)

        if not hit_bucket_indices:
            extra_visual_groups.append(vgrp)
            continue

        primary_idx = min(hit_bucket_indices)
        primary_pair = merged_exact[primary_idx]
        combined: list[dict] = list(primary_pair[1]) if primary_pair is not None else []
        seen_uids = {_rec_uid(r) for r in combined}

        for sec_idx in hit_bucket_indices:
            if sec_idx == primary_idx:
                continue
            sec_pair = merged_exact[sec_idx]
            if sec_pair is not None:
                for r in sec_pair[1]:
                    u = _rec_uid(r)
                    if u not in seen_uids:
                        seen_uids.add(u)
                        combined.append(r)
                merged_exact[sec_idx] = None
                for k, v in list(exact_rep_to_bucket.items()):
                    if v == sec_idx:
                        exact_rep_to_bucket[k] = primary_idx

        for r in v_recs:
            u = _rec_uid(r)
            if u not in seen_uids:
                seen_uids.add(u)
                combined.append(r)

        merged_exact[primary_idx] = (vgrp["reason"], combined)

    for pair in merged_exact:
        if pair is not None and len(pair[1]) >= 2:
            groups.append(_format_duplicate_group(pair[0], pair[1]))
    groups.extend(extra_visual_groups)
    _emit_progress(progress_callback, total_cand, total_cand, "Concluído.")
    return groups
