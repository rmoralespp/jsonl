# -*- coding: utf-8 -*-

import contextlib
import io
import operator
import os
import shutil
import tarfile
import zipfile

import pytest

import jsonl
import tests


def _archive_member_bytes(tmp_dir, name):
    path = tmp_dir / name
    with jsonl._xopen(path, mode="wb") as file:
        file.write(tests.string_data.encode(jsonl._utf_8))
    return path.read_bytes()


@pytest.mark.parametrize("pattern, match_members", [
    ("file3", []),
    ("file1", ["file1"]),
    ("file*", ["file1", "file2"]),
])
@pytest.mark.parametrize("with_unknown_ext", [True, False])
@pytest.mark.parametrize("archive_format", ["tar", "zip"])
def test_load_archive(pattern, match_members, tmp_dir, archive_format, file_extension, with_unknown_ext):
    pattern += file_extension

    if archive_format == "tar":
        pattern = "./" + pattern  # tar requires a leading slash for patterns
        match_members = [f"./{member}" for member in match_members]

    members = [f"file1{file_extension}", f"file2{file_extension}"]
    match_members = [member + file_extension for member in match_members]

    root_dir = tmp_dir / "archive"
    root_dir.mkdir(parents=True, exist_ok=True)
    for member in members:
        with jsonl._xopen(root_dir / member, mode="wb") as fp:  # write into a binary file
            content = tests.string_data.encode(jsonl._utf_8)
            fp.write(content)

    if with_unknown_ext:
        # Rename files to have an unknown extension after writing valid data
        for member in members:
            new_member = member + ".unknown"
            os.rename(root_dir / member, root_dir / new_member)
        # Adjust pattern to match the new extension
        pattern += ".unknown"

    archivepath = str(root_dir / "myarchive")
    archivepath = shutil.make_archive(archivepath, archive_format, root_dir=root_dir, base_dir=".")

    order_by = operator.itemgetter(0)
    expected = sorted(((name, tests.data) for name in match_members), key=order_by)
    result = jsonl.load_archive(archivepath, pattern=pattern)
    result = sorted(((name, list(data)) for name, data in result), key=order_by)
    if with_unknown_ext:
        # Adjust expected names to have the .unknown extension
        expected = [(name + ".unknown", data) for name, data in expected]
    assert result == expected


def test_unsupported_archive_format(tmp_dir):
    unsupported_file = tmp_dir / "unsupported.rar"
    unsupported_file.write_bytes(b"Not a valid archive")
    with pytest.raises(ValueError, match="Unsupported archive format"):
        next(jsonl.load_archive(unsupported_file))


def test_url_using_opener():
    with pytest.raises(ValueError):
        next(jsonl.load_archive("http://foo.com", opener=object()))


@pytest.mark.parametrize("scheme", ("file", "ftp", "gopher"))
def test_load_archive_rejects_non_http_url_schemes(scheme):
    with pytest.raises(ValueError, match="Only HTTP and HTTPS URLs are supported"):
        list(jsonl.load_archive(f"{scheme}://example.com/archive.zip"))


@pytest.mark.parametrize("filename", ("archive.zip", "archive.tar"))
def test_http_server_uri_url(http_server, filename):
    url = http_server + "/" + filename
    loaded = jsonl.load_archive(url)
    loaded = [(name, list(data)) for name, data in loaded]
    expected = [('foo.jsonl', tests.data), ('var.jsonl', tests.data)]
    assert loaded == expected


@pytest.mark.parametrize("filename", ("archive.zip", "archive.tar"))
def test_http_server_uri_url_abandoned_midway_removes_staging_dir(http_server, filename, monkeypatch):
    created = []
    original = jsonl.tempfile.TemporaryDirectory

    def tracking_temporary_directory(*args, **kwargs):
        tmp = original(*args, **kwargs)
        created.append(tmp.name)
        return tmp

    monkeypatch.setattr(jsonl.tempfile, "TemporaryDirectory", tracking_temporary_directory)
    loaded = jsonl.load_archive(http_server + "/" + filename)
    name, _data = next(loaded)
    loaded.close()
    assert name == "foo.jsonl"
    assert len(created) == 1
    assert not os.path.exists(created[0])


@pytest.mark.parametrize(
    "path_factory",
    [os.fsencode, tests.BytesPath],
    ids=["bytes", "pathlike-bytes"],
)
def test_load_archive_bytes_path_rejected(path_factory):
    archive = os.path.abspath(os.path.join(os.path.dirname(__file__), "data", "archive.zip"))

    with pytest.raises(TypeError, match="bytes paths are not supported"):
        list(jsonl.load_archive(path_factory(archive)))


def test_load_archive_from_bytesio_tar():
    content = tests.string_data.encode(jsonl._utf_8)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        info = tarfile.TarInfo(name="file1.jsonl")
        info.size = len(content)
        tar.addfile(info, io.BytesIO(content))
    buf.seek(0)

    expected = [("file1.jsonl", tests.data)]
    result = [(name, list(data)) for name, data in jsonl.load_archive(buf, pattern="*.jsonl")]
    assert result == expected


def test_load_archive_tar_skips_directory_members(tmp_dir):
    content = tests.string_data.encode(jsonl._utf_8)
    archive_path = str(tmp_dir / "test.tar")
    with tarfile.open(archive_path, "w") as tar:
        dir_info = tarfile.TarInfo(name="subdir.jsonl")
        dir_info.type = tarfile.DIRTYPE
        tar.addfile(dir_info)

        file_info = tarfile.TarInfo(name="file1.jsonl")
        file_info.size = len(content)
        tar.addfile(file_info, io.BytesIO(content))

    expected = [("file1.jsonl", tests.data)]
    result = [(name, list(data)) for name, data in jsonl.load_archive(archive_path, pattern="*.jsonl")]
    assert result == expected


@pytest.mark.parametrize("archive_format", ["tar", "zip"])
def test_load_archive_auto_discovers_supported_members(tmp_dir, archive_format):
    names = [f"records{suffix}" for suffix in jsonl._default_archive_member_suffixes]
    members = [(name, _archive_member_bytes(tmp_dir, name)) for name in names]
    members.extend([
        ("records.JSONL", tests.string_data.encode(jsonl._utf_8)),
        ("records.jsonl.bak", tests.string_data.encode(jsonl._utf_8)),
        ("README.txt", b"not JSON Lines"),
    ])

    archive_path = str(tmp_dir / "data")
    if archive_format == "zip":
        archive_path += ".zip"
        with zipfile.ZipFile(archive_path, "w") as archive:
            for name, content in members:
                archive.writestr(name, content)
    else:
        archive_path = str(tmp_dir / "data.tar")
        with tarfile.open(archive_path, "w") as archive:
            for name, content in members:
                info = tarfile.TarInfo(name=name)
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))

    result = [(name, list(data)) for name, data in jsonl.load_archive(archive_path)]
    assert result == [(name, tests.data) for name in names]


@pytest.mark.parametrize("archive_format", ["tar", "zip"])
def test_load_archive_explicit_pattern_selects_compressed_member(tmp_dir, archive_format):
    selected = "records.ndjson.gz"
    other = "records.jsonl"
    members = [
        (selected, _archive_member_bytes(tmp_dir, selected)),
        (other, _archive_member_bytes(tmp_dir, other)),
    ]
    archive_path = str(tmp_dir / "data")
    if archive_format == "zip":
        with zipfile.ZipFile(archive_path + ".zip", "w") as archive:
            for name, content in members:
                archive.writestr(name, content)
        archive_path += ".zip"
    else:
        archive_path += ".tar"
        with tarfile.open(archive_path, "w") as archive:
            for name, content in members:
                info = tarfile.TarInfo(name=name)
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))

    result = [(name, list(data)) for name, data in jsonl.load_archive(archive_path, pattern=selected)]
    assert result == [(selected, tests.data)]


def _make_zip_with_blank_lines(tmp_dir):
    root_dir = tmp_dir / "archive"
    root_dir.mkdir(parents=True, exist_ok=True)
    with open(root_dir / "file1.jsonl", "wb") as fp:
        fp.write(b'{"a": 1}\n\n{"b": 2}\n')
    return shutil.make_archive(str(tmp_dir / "myarchive"), "zip", root_dir=root_dir, base_dir=".")


def test_load_archive_skip_empty(tmp_dir):
    archivepath = _make_zip_with_blank_lines(tmp_dir)
    result = [list(data) for _name, data in jsonl.load_archive(archivepath, skip_empty=True)]
    assert result == [[{"a": 1}, {"b": 2}]]


def test_load_archive_blank_line_raises_by_default(tmp_dir):
    archivepath = _make_zip_with_blank_lines(tmp_dir)
    # Keep the generator alive while consuming, then close it so the archive is released.
    with contextlib.closing(jsonl.load_archive(archivepath)) as members:
        _name, data = next(members)
        with pytest.raises(jsonl.RecordError):
            tests.consume(data)


def _make_zip_with_broken_members(tmp_dir):
    root_dir = tmp_dir / "archive"
    root_dir.mkdir(parents=True, exist_ok=True)
    with open(root_dir / "file1.jsonl", "wb") as fp:
        fp.write(b'{"a": 1}\nbad1\n')
    with open(root_dir / "file2.jsonl", "wb") as fp:
        fp.write(b'bad2\n{"b": 2}\nbad3\n')
    return shutil.make_archive(str(tmp_dir / "myarchive"), "zip", root_dir=root_dir, base_dir=".")


def test_load_archive_on_error_reports_member(tmp_dir):
    errors = []
    archivepath = _make_zip_with_broken_members(tmp_dir)
    result = {
        name: list(data)
        for name, data in jsonl.load_archive(archivepath, broken=True, on_error=errors.append)
    }
    assert result == {"file1.jsonl": [{"a": 1}], "file2.jsonl": [{"b": 2}]}
    reported = sorted((error.member, error.line_number, error.raw_line) for error in errors)
    assert reported == [
        ("file1.jsonl", 2, b"bad1"),
        ("file2.jsonl", 1, b"bad2"),
        ("file2.jsonl", 3, b"bad3"),
    ]
    assert all(error.source == archivepath for error in errors)


def test_load_archive_record_error_carries_member_and_source(tmp_dir):
    archivepath = _make_zip_with_broken_members(tmp_dir)
    raised = {}
    for name, data in jsonl.load_archive(archivepath):
        with pytest.raises(jsonl.RecordError) as excinfo:
            tests.consume(data)
        raised[name] = excinfo.value
    assert raised["file1.jsonl"].line_number == 2
    assert raised["file2.jsonl"].line_number == 1
    assert all(error.member == name for name, error in raised.items())
    assert all(error.source == archivepath for error in raised.values())


def test_load_archive_record_error_message_names_the_member(tmp_dir, caplog):
    archivepath = _make_zip_with_broken_members(tmp_dir)
    errors = []
    with caplog.at_level("WARNING", logger="jsonl"):
        for _name, data in jsonl.load_archive(archivepath, broken=True, on_error=errors.append):
            tests.consume(data)
    by_member = {(error.member, error.line_number): str(error) for error in errors}
    assert by_member[("file1.jsonl", 2)].startswith("line 2 in file1.jsonl: ")
    assert "Broken line at 2 in file1.jsonl: " in caplog.text
