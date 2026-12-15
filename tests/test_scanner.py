from pathlib import Path

from PIL import Image

import os

import pytest

from image_worldcup import scanner
from image_worldcup.scanner import (
    ImageEntry,
    ScanCancelledError,
    canonical_path_key,
    load_animation_for_display,
    normalize_extensions,
    scan_images,
)


def create_image(path: Path, image_format: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (24, 16), color=(30, 120, 210)).save(path, format=image_format)


def test_scan_images_recursively_filters_and_validates(tmp_path: Path) -> None:
    create_image(tmp_path / "first.JPEG", "JPEG")
    create_image(tmp_path / "nested" / "second.PNG", "PNG")
    create_image(tmp_path / "nested" / "third.webp", "WEBP")
    create_image(tmp_path / "ignored.gif", "GIF")
    (tmp_path / "broken.jpg").write_bytes(b"not an image")

    result = scan_images(tmp_path, {"jpg", "jpeg", "png", "webp"})

    assert result.valid_count == 3
    assert result.invalid_count == 1
    assert {entry.name for entry in result.images} == {
        "first.JPEG",
        "second.PNG",
        "third.webp",
    }


def test_scan_uses_selected_extensions(tmp_path: Path) -> None:
    create_image(tmp_path / "photo.jpg", "JPEG")
    create_image(tmp_path / "animation.gif", "GIF")
    (tmp_path / "movie.mp4").write_bytes(
        b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
    )
    (tmp_path / "sound.wav").write_bytes(
        b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00"
    )

    result = scan_images(tmp_path, {".gif", ".mp4", ".wav"})

    assert {entry.name for entry in result.images} == {
        "animation.gif",
        "movie.mp4",
        "sound.wav",
    }
    assert result.invalid_count == 0


def test_scan_rejects_invalid_selected_media(tmp_path: Path) -> None:
    (tmp_path / "broken.mp4").write_bytes(b"not an mp4")
    (tmp_path / "broken.wav").write_bytes(b"not a wav")

    result = scan_images(tmp_path, {"mp4", "wav"})

    assert result.valid_count == 0
    assert result.invalid_count == 2


def test_normalize_extensions_rejects_unknown_format() -> None:
    try:
        normalize_extensions({"bmp"})
    except ValueError as error:
        assert ".bmp" in str(error)
    else:
        raise AssertionError("지원하지 않는 확장자는 거부되어야 합니다.")


def test_load_animation_returns_frames_and_durations(tmp_path: Path) -> None:
    path = tmp_path / "animated.gif"
    first = Image.new("RGB", (8, 8), "red")
    second = Image.new("RGB", (8, 8), "blue")
    first.save(path, save_all=True, append_images=[second], duration=[40, 80], loop=0)

    frames, durations = load_animation_for_display(path)

    assert len(frames) == 2
    assert durations == (40, 80)


def test_canonical_path_key_normalizes_equivalent_paths(tmp_path: Path) -> None:
    image_path = tmp_path / "folder" / "photo.png"
    image_path.parent.mkdir()

    direct = ImageEntry(image_path)
    equivalent = ImageEntry(tmp_path / "folder" / ".." / "folder" / "photo.png")

    assert direct.key == equivalent.key
    assert canonical_path_key(image_path) == direct.key


def test_scan_rejects_missing_folder(tmp_path: Path) -> None:
    missing = tmp_path / "missing"

    try:
        scan_images(missing)
    except ValueError as error:
        assert str(missing) in str(error)
    else:
        raise AssertionError("존재하지 않는 폴더는 거부되어야 합니다.")


def test_scan_excludes_decompression_bomb(tmp_path: Path, monkeypatch) -> None:
    oversized = tmp_path / "oversized.png"
    create_image(oversized, "PNG")
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 10)

    result = scan_images(tmp_path)

    assert result.valid_count == 0
    assert result.invalid_count == 1


def test_scan_resolves_once_per_selected_file_and_tournament_reuses_key(
    tmp_path: Path, monkeypatch
) -> None:
    from image_worldcup.tournament import Tournament

    create_image(tmp_path / "a.png", "PNG")
    create_image(tmp_path / "b.jpg", "JPEG")
    (tmp_path / "note.txt").write_text("x")
    original = Path.resolve
    calls = {"n": 0}

    def counting(self, strict=False):
        calls["n"] += 1
        return original(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", counting)
    result = scan_images(tmp_path)
    # 1 for scan root + 1 per selected file (unselected .txt excluded).
    assert calls["n"] == 3
    calls["n"] = 0
    tournament = Tournament(result.images, 2)
    assert tournament.current_match is not None
    assert calls["n"] == 0


def test_scan_symlink_alias_dedup_and_walked_validation(tmp_path: Path) -> None:
    target = tmp_path / "real.jpg"
    create_image(target, "JPEG")
    link = tmp_path / "link.png"
    try:
        os.symlink(target, link)
    except OSError:
        pytest.skip("symlinks unavailable")
    result = scan_images(tmp_path, {".png", ".jpg"})
    assert result.valid_count == 1
    assert result.invalid_count == 1
    assert result.images[0].path == target.resolve()


def test_scan_cancellation_pre_set_and_midway(tmp_path: Path, monkeypatch) -> None:
    import threading

    create_image(tmp_path / "a.png", "PNG")
    create_image(tmp_path / "b.png", "PNG")
    event = threading.Event()
    event.set()
    with pytest.raises(ScanCancelledError):
        scan_images(tmp_path, cancel_event=event)

    event.clear()
    original = scanner._validate_media

    def cancelling(path):
        ok = original(path)
        event.set()
        return ok

    monkeypatch.setattr(scanner, "_validate_media", cancelling)
    with pytest.raises(ScanCancelledError):
        scan_images(tmp_path, cancel_event=event)

    # Preflight check happens before any root I/O.
    event.set()
    with pytest.raises(ScanCancelledError):
        scan_images(tmp_path / "missing", cancel_event=event)


def test_snapshot_reuse_changed_new_deleted_invalid_to_valid(tmp_path: Path, monkeypatch) -> None:
    create_image(tmp_path / "a.png", "PNG")
    (tmp_path / "broken.jpg").write_bytes(b"bad")
    first = scan_images(tmp_path, prior_validation_snapshot={})
    assert first.valid_count == 1
    assert len(first.validation_snapshot) == 1

    calls = {"n": 0}
    original = scanner._validate_media

    def counting(path):
        calls["n"] += 1
        return original(path)

    monkeypatch.setattr(scanner, "_validate_media", counting)
    second = scan_images(tmp_path, prior_validation_snapshot=first.validation_snapshot)
    assert second.valid_count == 1
    assert calls["n"] == 1  # only broken.jpg re-validated, a.png reused

    # Fix invalid file; recreate a.png with different size (metadata change).
    create_image(tmp_path / "broken.jpg", "JPEG")
    Image.new("RGB", (48, 32), "red").save(tmp_path / "a.png", "PNG")
    calls["n"] = 0
    third = scan_images(tmp_path, prior_validation_snapshot=second.validation_snapshot)
    assert third.valid_count == 2
    assert calls["n"] == 2

    # Deleted / new files.
    (tmp_path / "a.png").unlink()
    create_image(tmp_path / "c.png", "PNG")
    fourth = scan_images(tmp_path, prior_validation_snapshot=third.validation_snapshot)
    assert {e.name for e in fourth.images} == {"broken.jpg", "c.png"}


def test_snapshot_changed_filter_excludes_unselected(tmp_path: Path) -> None:
    create_image(tmp_path / "a.png", "PNG")
    create_image(tmp_path / "b.jpg", "JPEG")
    png_only = scan_images(tmp_path, {".png"}, prior_validation_snapshot={})
    assert len(png_only.validation_snapshot) == 1
    jpg_only = scan_images(
        tmp_path, {".jpg"}, prior_validation_snapshot=png_only.validation_snapshot
    )
    assert [e.name for e in jpg_only.images] == ["b.jpg"]
    assert len(jpg_only.validation_snapshot) == 1
    assert next(iter(jpg_only.validation_snapshot.keys()))[1] == ".jpg"


def test_snapshot_separation_between_folders(tmp_path: Path) -> None:
    create_image(tmp_path / "one" / "a.png", "PNG")
    create_image(tmp_path / "two" / "a.png", "PNG")
    first = scan_images(tmp_path / "one", prior_validation_snapshot={})
    other = scan_images(tmp_path / "two", prior_validation_snapshot=first.validation_snapshot)
    assert other.valid_count == 1
    assert str(first.images[0].path) not in {key[0] for key in other.validation_snapshot}


def test_default_scan_has_no_snapshot_stat_work(tmp_path: Path, monkeypatch) -> None:
    create_image(tmp_path / "a.png", "PNG")
    calls = {"n": 0}
    original_stat_meta = scanner._stat_metadata

    def counting(path):
        calls["n"] += 1
        return original_stat_meta(path)

    monkeypatch.setattr(scanner, "_stat_metadata", counting)
    result = scan_images(tmp_path)
    assert result.valid_count == 1
    assert result.validation_snapshot == {}
    assert calls["n"] == 0
