import os

from scanix500.server.sane_keep import keep_backends_loaded


def _lib(folder, name):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"libsane-{name}.so.1"
    path.write_bytes(b"")
    return str(path)


def test_the_leaking_backends_are_loaded_so_they_are_never_unloaded(tmp_path):
    fujitsu = _lib(tmp_path / "arm-linux-gnueabihf" / "sane", "fujitsu")
    epjitsu = _lib(tmp_path / "arm-linux-gnueabihf" / "sane", "epjitsu")
    _lib(tmp_path / "arm-linux-gnueabihf" / "sane", "pixma")
    loaded = []

    keep_backends_loaded(lambda path, mode: loaded.append((path, mode)), lib_root=tmp_path)

    assert sorted(path for path, _ in loaded) == sorted([epjitsu, fujitsu])
    assert all(mode & os.RTLD_NODELETE for _, mode in loaded)


def test_libraries_without_an_architecture_folder_are_found(tmp_path):
    fujitsu = _lib(tmp_path / "sane", "fujitsu")
    loaded = []

    keep_backends_loaded(lambda path, mode: loaded.append(path), lib_root=tmp_path)

    assert loaded == [fujitsu]


def test_a_backend_that_cannot_be_loaded_is_only_logged(tmp_path, caplog):
    _lib(tmp_path / "sane", "fujitsu")

    def fail(path, mode):
        raise OSError("broken library")

    keep_backends_loaded(fail, lib_root=tmp_path)

    assert "broken library" in caplog.text


def test_nothing_found_is_logged(tmp_path, caplog):
    keep_backends_loaded(lambda path, mode: None, lib_root=tmp_path)

    assert "No SANE driver" in caplog.text
