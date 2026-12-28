"""Use dummy files only. Packaging must never run or inspect a vendor program."""
import zipfile

import pytest

from desktop import release


@pytest.fixture
def layout(tmp_path, monkeypatch):
    build = tmp_path / "out"
    dest = build / "助手"
    (dest / "运行库").mkdir(parents=True)
    (dest / "白银之城助手.exe").write_bytes(b"app")
    (dest / "运行库/SilverWorker.exe").write_bytes(b"worker")
    (tmp_path / "desktop").mkdir()
    (tmp_path / "desktop/使用说明.txt").write_text("完整解压", encoding="utf8")
    (tmp_path / "LICENSE").write_bytes(b"license")
    monkeypatch.setattr(release, "ROOT", tmp_path)
    monkeypatch.setattr(release, "BUILD", build)
    monkeypatch.setattr(release, "DEST", dest)
    monkeypatch.setattr(release, "NAME", dest.name)
    monkeypatch.setattr(release, "verify", lambda: None)
    monkeypatch.delenv("AURA_HOST_EXE", raising=False)
    return dest


def test_single_zip_uses_explicit_host_instead_of_previous_copy(layout, monkeypatch):
    source = layout.parent / "vendor/AuraHost.exe"
    source.parent.mkdir()
    source.write_bytes(b"new host")
    (source.parent / "unrelated.exe").write_bytes(b"other")
    (layout / "AuraHost.exe").write_bytes(b"previous host")
    monkeypatch.setenv("AURA_HOST_EXE", str(layout / "AuraHost.exe"))
    result = release.pack(source)
    with zipfile.ZipFile(result) as archive:
        assert sorted(n for n in archive.namelist() if n.endswith(".exe")) == [
            "助手/AuraHost.exe", "助手/白银之城助手.exe", "助手/运行库/SilverWorker.exe",
        ]
        assert archive.read("助手/AuraHost.exe") == b"new host"
    assert (layout / "AuraHost.exe").read_bytes() == source.read_bytes()
    assert list(layout.parent.glob("*.zip")) == [result]


def test_host_input_is_required_and_never_guessed(layout, monkeypatch):
    wrong = layout.parent / "AuraSilverHost.exe"
    wrong.write_bytes(b"wrong")
    with pytest.raises(ValueError, match="AuraHost.exe"):
        release.pack(wrong)
    with pytest.raises(FileNotFoundError, match="AuraHost.exe"):
        release.pack()
    source = layout.parent / "host/AuraHost.exe"
    source.parent.mkdir()
    source.touch()
    with pytest.raises(FileNotFoundError, match="AuraHost.exe"):
        release.pack()
    assert not list(layout.parent.glob("*.zip"))
    source.write_bytes(b"default host")
    assert release.host_source() == source
    other = layout.parent / "AuraHost.exe"
    other.write_bytes(b"environment host")
    monkeypatch.setenv("AURA_HOST_EXE", str(other))
    assert release.host_source() == other


def test_invalid_staging_keeps_previous_archive(layout):
    source = layout.parent / "AuraHost.exe"
    source.write_bytes(b"host")
    previous = layout.parent / "助手.zip"
    previous.write_bytes(b"previous archive")
    (layout / "运行库/AuraHost.exe").write_bytes(b"duplicate")
    with pytest.raises(ValueError, match="Unexpected release content"):
        release.pack(source)
    assert previous.read_bytes() == b"previous archive"
