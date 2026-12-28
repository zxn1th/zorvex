import io
import stat
from unittest.mock import patch

from PIL import Image
import pytest

from core.live_work_archive import LiveWorkArchive, _DAY_NS


def jpeg(rgb):
    with Image.new("RGB", (4, 4), rgb) as image, io.BytesIO() as encoded:
        image.save(encoded, format="JPEG")
        return encoded.getvalue()


def test_session_consent_and_archive_folder_permissions(tmp_path):
    archive = LiveWorkArchive(tmp_path / "private-frames")
    with pytest.raises(ValueError, match="1 or 7"):
        archive.begin(2)
    recording = archive.begin()
    assert not archive.root.exists()
    red = jpeg((255, 0, 0))
    submitted_invalid = b"not a jpeg"
    with pytest.raises(ValueError, match="JPEG"):
        recording.save(submitted_invalid)
    assert recording.save(red)
    assert not recording.save(red)
    path, = archive.folder_for_viewing().glob("*.jpg")
    assert path.read_bytes() == red
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(archive.root.stat().st_mode) == 0o700
    recording.stop()
    assert not recording.save(jpeg((0, 0, 255)))
    assert list(archive.root.iterdir()) == [path]


def test_retention_prunes_only_owned_frames_across_restarts(tmp_path):
    root = tmp_path / "private-frames"
    archive = LiveWorkArchive(root)
    day = 20_000 * _DAY_NS
    red, blue = jpeg((255, 0, 0)), jpeg((0, 0, 255))
    with patch("core.live_work_archive.time.time_ns", return_value=day):
        assert archive.begin(1).save(red)
        assert archive.begin(7).save(blue)
    retained = {path.read_bytes(): path for path in root.glob("*.jpg")}
    unrelated = root / "other-app.jpg"
    unrelated.write_bytes(b"keep")
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"unchanged")
    link = root / retained[red].name.replace(".jpg", ".jpg.part")
    link.symlink_to(outside)
    nested = root / retained[blue].name.replace(".jpg", ".jpg.part")
    nested.mkdir()

    reopened = LiveWorkArchive(root)
    with patch("core.live_work_archive.time.time_ns", return_value=day + _DAY_NS):
        assert reopened.cleanup() == 1
        assert reopened.cleanup() == 0
    assert not retained[red].exists()
    assert retained[blue].exists()
    with patch("core.live_work_archive.time.time_ns", return_value=day + 7 * _DAY_NS):
        assert reopened.cleanup() == 1
    assert unrelated.read_bytes() == b"keep"
    assert outside.read_bytes() == b"unchanged" and link.is_symlink() and nested.is_dir()


def test_storage_cap_evicts_oldest_frames_with_a_fixed_clock(tmp_path):
    frames = [jpeg(rgb) for rgb in ((255, 0, 0), (0, 255, 0), (0, 0, 255))]
    archive = LiveWorkArchive(tmp_path / "private-frames", max_bytes=2 * max(map(len, frames)))
    recording = archive.begin()
    with patch("core.live_work_archive.time.time_ns", return_value=20_000 * _DAY_NS):
        for frame in frames:
            assert recording.save(frame)
    remaining = sorted(archive.root.glob("*.jpg"))
    assert [path.read_bytes() for path in remaining] == frames[1:]
    assert sum(path.stat().st_size for path in remaining) <= 2 * max(map(len, frames))


def test_stop_during_pending_write_discards_unpublished_frame(tmp_path):
    archive = LiveWorkArchive(tmp_path / "private-frames")
    recording = archive.begin()

    def stop_after_flush(fd):
        recording.stop()

    with patch("core.live_work_archive.os.fsync", side_effect=stop_after_flush):
        assert not recording.save(jpeg((255, 0, 0)))
    assert list(archive.root.iterdir()) == []


def test_archive_does_not_follow_a_linked_root_or_parent(tmp_path):
    destination = tmp_path / "destination"
    destination.mkdir()
    root = tmp_path / "alias"
    root.symlink_to(destination, target_is_directory=True)
    for archive in (LiveWorkArchive(root), LiveWorkArchive(root / "frames")):
        with pytest.raises(OSError):
            archive.folder_for_viewing()
        with pytest.raises(OSError):
            archive.begin().save(jpeg((255, 0, 0)))
    assert list(destination.iterdir()) == []
