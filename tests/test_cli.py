# -*- coding: utf-8 -*-

import contextlib
import errno
import gzip
import importlib.metadata
import io
import logging
import os
import shutil
import stat
import subprocess
import sys
import types
import zipfile

import pytest

import jsonl
import tests

DATA_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "data"))


class ChunkedBytesIO(io.BytesIO):
    """Expose at most one byte per read to simulate a fragmented pipe."""

    def read(self, size=-1):
        return super().read(1 if size < 0 else min(size, 1))

    read1 = read


class FlushErrorStream(io.StringIO):
    """Capture writes but fail when the CLI performs its final flush."""

    def __init__(self, error):
        super().__init__()
        self.error = error

    def flush(self):
        raise self.error


def set_stdin(monkeypatch, data, *, peekable=False):
    """Replace `sys.stdin` with a fake exposing a binary `buffer`."""

    if isinstance(data, str):
        data = data.encode("utf-8")
    buffer = io.BufferedReader(io.BytesIO(data)) if peekable else io.BytesIO(data)
    monkeypatch.setattr("sys.stdin", types.SimpleNamespace(buffer=buffer))


def test_stdin_to_stdout_roundtrip(monkeypatch, capsys):
    set_stdin(monkeypatch, "[1]\n[2]\n[3]\n")
    assert jsonl.main([]) == 0
    assert capsys.readouterr().out == "[1]\n[2]\n[3]\n"


def test_dash_infile_reads_stdin(monkeypatch, capsys):
    set_stdin(monkeypatch, "[1]\n")
    assert jsonl.main(["-"]) == 0
    assert capsys.readouterr().out == "[1]\n"


@pytest.mark.parametrize("scheme", ("file", "ftp", "gopher"))
@pytest.mark.parametrize("with_output", (False, True))
def test_cli_rejects_non_http_url_schemes(capsys, tmp_path, scheme, with_output):
    args = [f"{scheme}://example.com/data.jsonl"]
    if with_output:
        args.append(str(tmp_path / "output.jsonl"))

    assert jsonl.main(args) == 3
    assert "Only HTTP and HTTPS URLs are supported" in capsys.readouterr().err


def test_empty_stdin(monkeypatch, capsys):
    set_stdin(monkeypatch, "")

    assert jsonl.main([]) == 0
    assert not capsys.readouterr().out


def test_compact(monkeypatch, capsys):
    set_stdin(monkeypatch, '{"b": 2, "a": 1}\n')
    assert jsonl.main(["--compact"]) == 0
    assert capsys.readouterr().out == '{"b":2,"a":1}\n'


def test_sort_keys(monkeypatch, capsys):
    set_stdin(monkeypatch, '{"b": 2, "a": 1}\n')
    assert jsonl.main(["--sort-keys"]) == 0
    assert capsys.readouterr().out == '{"a": 1, "b": 2}\n'


def test_default_emits_utf8(monkeypatch, capsys):
    set_stdin(monkeypatch, '{"x": "\\u00f1"}\n')
    assert jsonl.main([]) == 0
    assert capsys.readouterr().out == '{"x": "\u00f1"}\n'


def test_ascii_flag_escapes(monkeypatch, capsys):
    set_stdin(monkeypatch, '{"x": "\\u00f1"}\n')
    assert jsonl.main(["--ascii"]) == 0
    assert capsys.readouterr().out == '{"x": "\\u00f1"}\n'


def test_file_to_file(tmp_dir):
    src = tmp_dir / "in.jsonl"
    dst = tmp_dir / "out.jsonl"
    tests.write_text(str(src), "[1]\n[2]\n")
    assert jsonl.main([str(src), str(dst)]) == 0
    assert list(jsonl.load(str(dst))) == [[1], [2]]


@pytest.mark.parametrize("extension", sorted(jsonl.extensions))
def test_output_compression(tmp_dir, extension):
    src = tmp_dir / "in.jsonl"
    dst = tmp_dir / ("out.jsonl" + extension)
    tests.write_text(str(src), "[1]\n[2]\n")
    assert jsonl.main([str(src), str(dst)]) == 0
    assert list(jsonl.load(str(dst))) == [[1], [2]]


def test_split_records(tmp_dir):
    src = tmp_dir / "in.jsonl"
    output = tmp_dir / "part.jsonl"
    tests.write_text(str(src), "[1]\n[2]\n[3]\n[4]\n[5]\n")

    assert jsonl.main(["--split", "2", str(src), str(output)]) == 0

    paths = [tmp_dir / "part-00000.jsonl", tmp_dir / "part-00001.jsonl", tmp_dir / "part-00002.jsonl"]
    assert [record for path in paths for record in jsonl.load(path)] == [[1], [2], [3], [4], [5]]


def test_split_compressed_output(tmp_dir):
    src = tmp_dir / "in.jsonl"
    output = tmp_dir / "part.jsonl.gz"
    tests.write_text(str(src), "[1]\n[2]\n[3]\n")

    assert jsonl.main(["--split", "2", str(src), str(output)]) == 0
    assert list(jsonl.load(tmp_dir / "part-00000.jsonl.gz")) == [[1], [2]]
    assert list(jsonl.load(tmp_dir / "part-00001.jsonl.gz")) == [[3]]


def test_split_empty_input_does_not_create_outputs(tmp_dir):
    src = tmp_dir / "empty.jsonl"
    output = tmp_dir / "part-{index}.jsonl"
    tests.write_text(str(src))

    assert jsonl.main(["--split", "1", str(src), str(output)]) == 0
    assert not list(tmp_dir.glob("part-*.jsonl"))


def test_split_broken_records_writes_valid_records(tmp_dir):
    src = tmp_dir / "broken.jsonl"
    output = tmp_dir / "part.jsonl"
    tests.write_text(str(src), "[1]\nNOPE\n[2]\n")

    assert jsonl.main(["--split", "1", "--broken", str(src), str(output)]) == 1
    assert list(jsonl.load(tmp_dir / "part-00000.jsonl")) == [[1]]
    assert list(jsonl.load(tmp_dir / "part-00001.jsonl")) == [[2]]


@pytest.mark.parametrize("records", ["0", "-1", "invalid"])
def test_split_requires_positive_record_count(records):
    with pytest.raises(SystemExit) as exc:
        jsonl.main(["--split", records])
    assert exc.value.code == 2


def test_split_requires_output_path(tmp_dir):
    src = tmp_dir / "in.jsonl"
    tests.write_text(str(src), "[1]\n")

    with pytest.raises(SystemExit) as exc:
        jsonl.main(["--split", "1", str(src)])
    assert exc.value.code == 2


def test_split_rejects_input_as_first_output(tmp_dir):
    src = tmp_dir / "part-00000.jsonl"
    output = tmp_dir / "part.jsonl"
    tests.write_text(str(src), "[1]\n[2]\n")

    assert jsonl.main(["--split", "1", str(src), str(output)]) == 3
    assert tests.read_text(src) == "[1]\n[2]\n"


def test_split_rejects_input_as_later_output(tmp_dir):
    src = tmp_dir / "part-00001.jsonl"
    output = tmp_dir / "part.jsonl"
    tests.write_text(str(src), "[1]\n[2]\n[3]\n")

    assert jsonl.main(["--split", "1", str(src), str(output)]) == 3
    assert list(jsonl.load(tmp_dir / "part-00000.jsonl")) == [[1]]
    assert tests.read_text(src) == "[1]\n[2]\n[3]\n"


def test_zstd_output_rejected_when_unavailable(tmp_dir, capsys, monkeypatch):
    src = tmp_dir / "in.jsonl"
    dst = tmp_dir / "out.jsonl.zst"
    tests.write_text(str(src), "[1]\n")
    monkeypatch.setattr(jsonl, "zstd", None)

    assert jsonl.main([str(src), str(dst)]) == 3
    assert not dst.exists()
    assert "Zstandard compression is unavailable" in capsys.readouterr().err


def test_zstd_input_rejected_when_unavailable(monkeypatch, capsys):
    set_stdin(monkeypatch, b"\x28\xb5\x2f\xfdinvalid", peekable=True)
    monkeypatch.setattr(jsonl, "zstd", None)

    assert jsonl.main([]) == 3
    assert "Zstandard compression is unavailable" in capsys.readouterr().err


def test_input_compression_stdin(monkeypatch, capsys):
    set_stdin(monkeypatch, gzip.compress(b"[1]\n[2]\n"))
    assert jsonl.main([]) == 0
    assert capsys.readouterr().out == "[1]\n[2]\n"


def test_input_compression_fragmented_stdin(monkeypatch, capsys):
    stream = ChunkedBytesIO(gzip.compress(b"[1]\n[2]\n"))
    monkeypatch.setattr("sys.stdin", types.SimpleNamespace(buffer=stream))

    assert jsonl.main([]) == 0
    assert capsys.readouterr().out == "[1]\n[2]\n"


def test_broken_false_aborts(monkeypatch, capsys):
    set_stdin(monkeypatch, "[1]\nNOPE\n[2]\n")
    assert jsonl.main([]) == 1
    captured = capsys.readouterr()
    assert captured.out == "[1]\n"  # streamed before the error
    assert "Broken line at 2" in captured.err


def test_broken_true_skips(monkeypatch, capsys):
    set_stdin(monkeypatch, "[1]\nNOPE\n[2]\n")
    assert jsonl.main(["--broken"]) == 1
    captured = capsys.readouterr()
    assert captured.out == "[1]\n[2]\n"
    assert "Broken line at 2" in captured.err


def test_broken_line_in_archive_names_the_member(tmp_dir, capsys):
    archive = tmp_dir / "data.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("a.jsonl", "[1]\n")
        zf.writestr("b.jsonl", "[2]\nNOPE\n")

    assert jsonl.main(["--broken", str(archive)]) == 1
    assert "jsonl: Broken line at 2 in b.jsonl: " in capsys.readouterr().err


def test_broken_true_all_valid(monkeypatch, capsys):
    set_stdin(monkeypatch, "[1]\n[2]\n")
    assert jsonl.main(["--broken"]) == 0
    assert capsys.readouterr().out == "[1]\n[2]\n"


def test_broken_exit_code_independent_of_logging(monkeypatch, capsys):
    set_stdin(monkeypatch, "[1]\nNOPE\n[2]\n")
    logging.disable(logging.CRITICAL)
    try:
        assert jsonl.main(["--broken"]) == 1
    finally:
        logging.disable(logging.NOTSET)

    captured = capsys.readouterr()
    assert captured.out == "[1]\n[2]\n"
    assert "Broken line at 2" in captured.err


def test_broken_exit_code_independent_of_logger_disabled(monkeypatch, capsys):
    set_stdin(monkeypatch, "[1]\nNOPE\n[2]\n")
    monkeypatch.setattr(jsonl._logger, "disabled", True)

    assert jsonl.main(["--broken"]) == 1
    assert "Broken line at 2" in capsys.readouterr().err


def test_rejects_writes_diagnostics_and_implies_broken(tmp_dir, capsys):
    src = tmp_dir / "in.jsonl"
    rejects = tmp_dir / "rejects.jsonl"
    with open(src, "wb") as f:
        f.write(b'[1]\nNOPE\n[2]\n"\xff"\n')

    assert jsonl.main(["--rejects", str(rejects), str(src)]) == 1
    captured = capsys.readouterr()
    assert captured.out == "[1]\n[2]\n"
    assert "Broken line at 2" in captured.err
    assert list(jsonl.load(str(rejects))) == [
        {
            "source": str(src),
            "member": None,
            "line_number": 2,
            "raw_line": "NOPE",
            "error_type": "JSONDecodeError",
            "error": "Expecting value: line 1 column 1 (char 0)",
        },
        {
            "source": str(src),
            "member": None,
            "line_number": 4,
            "raw_line_base64": "Iv8i",
            "raw_line": None,
            "error_type": "UnicodeDecodeError",
            "error": "'utf-8' codec can't decode byte 0xff in position 1: invalid start byte",
        },
    ]


def test_rejects_names_archive_member(tmp_dir):
    archive = tmp_dir / "data.zip"
    rejects = tmp_dir / "rejects.jsonl.gz"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("a.jsonl", "[1]\n")
        zf.writestr("b.jsonl", "[2]\nNOPE\n")

    assert jsonl.main(["--rejects", str(rejects), str(archive), os.devnull]) == 1
    (entry,) = jsonl.load(str(rejects))
    assert (entry["member"], entry["line_number"], entry["raw_line"]) == ("b.jsonl", 2, "NOPE")


def test_rejects_without_errors_replaces_stale_file(tmp_dir):
    src = tmp_dir / "in.jsonl"
    rejects = tmp_dir / "rejects.jsonl"
    tests.write_text(str(src), "[1]\n")
    tests.write_text(str(rejects), "OLD\n")

    assert jsonl.main(["--rejects", str(rejects), str(src), os.devnull]) == 0
    assert not tests.read_text(str(rejects))


def test_rejects_preserved_on_runtime_error(tmp_dir, capsys):
    rejects = tmp_dir / "rejects.jsonl"
    tests.write_text(str(rejects), "OLD\n")

    missing = str(tmp_dir / "missing.jsonl")
    assert jsonl.main(["--rejects", str(rejects), missing]) == 3
    assert tests.read_text(str(rejects)) == "OLD\n"
    assert not [p for p in os.listdir(tmp_dir) if p.startswith(".jsonl-tmp-")]


@pytest.mark.parametrize("target", ["input", "output"])
def test_rejects_must_differ_from_input_and_output(tmp_dir, target):
    src = tmp_dir / "in.jsonl"
    dst = tmp_dir / "out.jsonl"
    tests.write_text(str(src), "[1]\n")
    rejects = src if target == "input" else dst
    with pytest.raises(SystemExit) as exc:
        jsonl.main(["--rejects", str(rejects), str(src), str(dst)])
    assert exc.value.code == 2


def test_rejects_dash_is_usage_error():
    with pytest.raises(SystemExit) as exc:
        jsonl.main(["--rejects", "-"])
    assert exc.value.code == 2


def test_rejects_must_differ_from_split_output(tmp_dir, capsys):
    src = tmp_dir / "in.jsonl"
    rejects = tmp_dir / "part-00000.jsonl"
    tests.write_text(str(src), "[1]\nNOPE\n")

    assert jsonl.main(["--split", "1", "--rejects", str(rejects), str(src), str(tmp_dir / "part.jsonl")]) == 3
    assert "--rejects and split output" in capsys.readouterr().err
    assert not rejects.exists()


def test_rejects_and_output_may_share_a_device(tmp_dir):
    src = tmp_dir / "in.jsonl"
    tests.write_text(str(src), "[1]\nNOPE\n")

    assert jsonl.main(["--rejects", os.devnull, str(src), os.devnull]) == 1


def test_same_file_rejected(tmp_dir):
    src = tmp_dir / "in.jsonl"
    tests.write_text(str(src), "[1]\n")
    with pytest.raises(SystemExit) as exc:
        jsonl.main([str(src), str(src)])
    assert exc.value.code == 2


def test_same_file_hardlink_rejected(tmp_dir):
    src = tmp_dir / "in.jsonl"
    link = tmp_dir / "link.jsonl"
    tests.write_text(str(src), "[1]\n")
    try:
        os.link(str(src), str(link))  # hardlink: same inode, different path
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip("hardlinks are not supported on this platform/filesystem")
    with pytest.raises(SystemExit) as exc:
        jsonl.main([str(src), str(link)])
    assert exc.value.code == 2


def test_output_preserved_on_error(tmp_dir):
    src = tmp_dir / "bad.jsonl"
    dst = tmp_dir / "dest.jsonl"
    tests.write_text(str(src), "[1]\nNOPE\n[2]\n")
    tests.write_text(str(dst), "OLD\n")
    assert jsonl.main([str(src), str(dst)]) == 1
    assert tests.read_text(str(dst)) == "OLD\n"
    leftovers = [p for p in os.listdir(tmp_dir) if p.startswith(".jsonl-tmp-")]
    assert leftovers == []


def test_broken_true_atomic_replace(tmp_dir):
    src = tmp_dir / "bad.jsonl"
    dst = tmp_dir / "dest.jsonl"
    tests.write_text(str(src), "[1]\nNOPE\n[2]\n")
    tests.write_text(str(dst), "OLD\n")
    assert jsonl.main(["--broken", str(src), str(dst)]) == 1
    assert list(jsonl.load(str(dst))) == [[1], [2]]


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes are not supported on Windows")
def test_atomic_replace_preserves_existing_mode(tmp_dir):
    src = tmp_dir / "in.jsonl"
    dst = tmp_dir / "out.jsonl"
    tests.write_text(str(src), "[1]\n")
    tests.write_text(str(dst), "OLD\n")
    os.chmod(dst, 0o640)

    assert jsonl.main([str(src), str(dst)]) == 0
    assert stat.S_IMODE(os.stat(dst).st_mode) == 0o640


@pytest.mark.skipif(os.name == "nt", reason="POSIX umask is not supported on Windows")
def test_atomic_new_output_respects_umask(tmp_dir):
    src = tmp_dir / "in.jsonl"
    dst = tmp_dir / "out.jsonl"
    tests.write_text(str(src), "[1]\n")
    previous_umask = os.umask(0o027)
    try:
        assert jsonl.main([str(src), str(dst)]) == 0
    finally:
        os.umask(previous_umask)

    assert stat.S_IMODE(os.stat(dst).st_mode) == 0o640


def test_member_archive(capsys):
    archive = os.path.join(DATA_DIR, "archive.zip")
    assert jsonl.main(["--member", "foo.jsonl", archive]) == 0
    assert capsys.readouterr().out.count("\n") == 4  # foo.jsonl has 4 records


def test_archive_auto_discovered(capsys):
    # A zip/tar path without --member auto-discovers its recognized members.
    archive = os.path.join(DATA_DIR, "archive.zip")
    assert jsonl.main([archive]) == 0
    # archive.zip bundles foo.jsonl and var.jsonl (4 records each).
    assert capsys.readouterr().out.count("\n") == 8


@pytest.mark.parametrize("filename", ["archive.zip", "archive.tar"])
def test_remote_archive_auto_discovered(http_server, capsys, filename):
    assert jsonl.main([http_server + filename]) == 0
    assert capsys.readouterr().out.count("\n") == 8


@pytest.mark.parametrize("filename", ["archive-zip", "archive-tar"])
def test_remote_archive_without_extension_auto_discovered(http_server, capsys, filename):
    assert jsonl.main([http_server + filename]) == 0
    assert capsys.readouterr().out.count("\n") == 8


def test_remote_large_jsonl_remains_streamed(http_server, capsys):
    expected = tests.read_text(os.path.join(DATA_DIR, "large.jsonl"))
    assert len(expected.encode(jsonl._utf_8)) > jsonl._cli_archive_probe_size

    assert jsonl.main([http_server + "large.jsonl"]) == 0
    assert capsys.readouterr().out == expected


def test_remote_archive_member_pattern(http_server, capsys):
    assert jsonl.main(["--member", "foo.jsonl", http_server + "archive.zip"]) == 0
    assert capsys.readouterr().out.count("\n") == 4


def test_remote_compressed_tar_member_pattern_without_extension(http_server, capsys):
    assert jsonl.main(["--member", "foo.jsonl", http_server + "archive-compressed"]) == 0
    assert capsys.readouterr().out.count("\n") == 4


def test_remote_archive_with_compressed_members(http_server, capsys):
    assert jsonl.main([http_server + "archive-compressed.zip?download=1"]) == 0
    assert capsys.readouterr().out.count("\n") == 8


def test_remote_compressed_tar_auto_discovered(http_server, capsys):
    assert jsonl.main([http_server + "archive-compressed.tar.gz?download=1"]) == 0
    assert capsys.readouterr().out.count("\n") == 8


@pytest.mark.parametrize("archive_format", ["zip", "tar"])
def test_archive_auto_discovers_ndjson_and_compressed_members(tmp_dir, capsys, archive_format):
    root = tmp_dir / "members"
    root.mkdir()
    tests.write_text(root / "records.jsonl", tests.string_data)
    with jsonl._xopen(root / "records.ndjson.gz", mode="wt") as file:
        file.write(tests.string_data)

    archive = shutil.make_archive(str(tmp_dir / "data"), archive_format, root_dir=root, base_dir=".")

    assert jsonl.main([archive]) == 0
    assert capsys.readouterr().out.count("\n") == 8


def test_member_without_matches_preserves_output(tmp_dir, capsys):
    archive = tmp_dir / "data.zip"
    dst = tmp_dir / "out.jsonl"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("data.jsonl", "[1]\n")
    tests.write_text(str(dst), "OLD\n")

    assert jsonl.main(["--member", "missing-*.jsonl", str(archive), str(dst)]) == 3
    assert tests.read_text(str(dst)) == "OLD\n"
    assert "no archive members matched" in capsys.readouterr().err


def test_archive_auto_discovery_without_jsonl_preserves_output(tmp_dir, capsys):
    archive = tmp_dir / "data.zip"
    dst = tmp_dir / "out.jsonl"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("readme.txt", "not JSON Lines")
    tests.write_text(str(dst), "OLD\n")

    assert jsonl.main([str(archive), str(dst)]) == 3
    assert tests.read_text(str(dst)) == "OLD\n"
    assert "no archive members matched" in capsys.readouterr().err


def test_member_requires_file(monkeypatch):
    set_stdin(monkeypatch, "[1]\n")
    with pytest.raises(SystemExit) as exc:
        jsonl.main(["--member", "*.jsonl"])
    assert exc.value.code == 2


def test_member_broken(tmp_dir, capsys):
    archive = tmp_dir / "broken.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("a.jsonl", "[1]\nNOPE\n[2]\n")
    assert jsonl.main(["--broken", "--member", "*.jsonl", str(archive)]) == 1
    captured = capsys.readouterr()
    assert captured.out == "[1]\n[2]\n"
    assert "Broken line" in captured.err


def test_url_input(http_server, capsys):
    assert jsonl.main([http_server + "foo.jsonl"]) == 0
    assert capsys.readouterr().out.count("\n") == 4


def test_compressed_url_input(monkeypatch, capsys):
    response = io.BytesIO(gzip.compress(b"[1]\n[2]\n"))
    response.headers = types.SimpleNamespace(get_content_charset=lambda failobj: failobj)
    monkeypatch.setattr(
        jsonl.urllib.request,
        "urlopen",
        lambda _url: contextlib.nullcontext(response),
    )

    assert jsonl.main(["https://example.com/download?id=123"]) == 0
    assert capsys.readouterr().out == "[1]\n[2]\n"


def test_unexpected_error_exit_code(tmp_dir, capsys):
    missing = tmp_dir / "does-not-exist.jsonl"
    assert jsonl.main([str(missing)]) == 3
    assert "error" in capsys.readouterr().err


def test_archive_probe_errors_treated_as_plain_file(tmp_dir, monkeypatch, capsys):
    src = tmp_dir / "data.jsonl"
    tests.write_text(str(src), "[1]\n")

    def raise_oserror(_path):
        raise OSError

    def raise_tar_error(_path):
        raise jsonl.tarfile.TarError

    monkeypatch.setattr(jsonl.zipfile, "is_zipfile", raise_oserror)
    monkeypatch.setattr(jsonl.tarfile, "is_tarfile", raise_tar_error)

    assert jsonl.main([str(src)]) == 0
    assert capsys.readouterr().out == "[1]\n"


def test_version():
    with pytest.raises(SystemExit) as exc:
        jsonl.main(["--version"])
    assert exc.value.code == 0


def test_version_when_package_metadata_unavailable(monkeypatch):
    def raise_not_found(_distribution):
        raise importlib.metadata.PackageNotFoundError

    monkeypatch.setattr(importlib.metadata, "version", raise_not_found)

    assert jsonl._get_version() == "unknown"


def test_help():
    with pytest.raises(SystemExit) as exc:
        jsonl.main(["--help"])
    assert exc.value.code == 0


def test_broken_pipe_during_write_returns_runtime_error(monkeypatch):
    set_stdin(monkeypatch, "[1]\n")
    redirected = []

    def raise_broken_pipe(_records, _outfile, _encoder_kwargs):
        raise BrokenPipeError

    monkeypatch.setattr(jsonl, "_cli_write", raise_broken_pipe)
    monkeypatch.setattr(jsonl, "_redirect_stdout_to_devnull", lambda: redirected.append(True))

    assert jsonl.main([]) == 3
    assert redirected == [True]


def test_broken_pipe_during_final_flush_returns_runtime_error(monkeypatch):
    set_stdin(monkeypatch, "[1]\n")
    monkeypatch.setattr(jsonl.sys, "stdout", FlushErrorStream(BrokenPipeError()))
    redirected = []
    monkeypatch.setattr(jsonl, "_redirect_stdout_to_devnull", lambda: redirected.append(True))

    assert jsonl.main([]) == 3
    assert redirected == [True]


def test_non_pipe_error_during_final_flush_is_reported(monkeypatch, capsys):
    set_stdin(monkeypatch, "[1]\n")
    monkeypatch.setattr(jsonl.sys, "stdout", FlushErrorStream(OSError(errno.EIO, "flush failed")))

    assert jsonl.main([]) == 3
    assert "flush failed" in capsys.readouterr().err


def test_redirect_stdout_to_devnull_closes_temporary_descriptor(monkeypatch):
    calls = []
    monkeypatch.setattr(jsonl.sys, "stdout", types.SimpleNamespace(fileno=lambda: 1))
    monkeypatch.setattr(jsonl.os, "open", lambda path, flags: 10)
    monkeypatch.setattr(jsonl.os, "dup2", lambda source, destination: calls.append(("dup2", source, destination)))
    monkeypatch.setattr(jsonl.os, "close", lambda descriptor: calls.append(("close", descriptor)))

    jsonl._redirect_stdout_to_devnull()

    assert calls == [("dup2", 10, 1), ("close", 10)]


@pytest.mark.parametrize("data", [b'{"value": 1}\n', b'{"value": 1}\nNOPE\n'])
def test_broken_pipe_is_handled_before_interpreter_shutdown(data):
    process = subprocess.Popen(
        [sys.executable, "-m", "jsonl"],
        cwd=os.path.dirname(os.path.dirname(__file__)),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    process.stdout.close()
    process.stdin.write(data)
    process.stdin.close()
    with process.stderr:
        stderr = process.stderr.read()

    assert process.wait() == 3
    assert b"Exception ignored" not in stderr


def test_skip_empty(monkeypatch, capsys):
    set_stdin(monkeypatch, "[1]\n\n[2]\n\n")
    assert jsonl.main(["--skip-empty"]) == 0
    assert capsys.readouterr().out == "[1]\n[2]\n"


def test_blank_lines_are_invalid_by_default(monkeypatch):
    set_stdin(monkeypatch, "[1]\n\n[2]\n")
    assert jsonl.main([]) == 1


def test_skip_empty_with_broken_reports_only_real_broken_lines(monkeypatch, capsys):
    set_stdin(monkeypatch, "[1]\n\nBAD\n[2]\n")
    assert jsonl.main(["--broken", "--skip-empty"]) == 1
    err = capsys.readouterr().err
    assert "Broken line at 3" in err
    assert "Broken line at 2" not in err


def test_skip_empty_file_input(tmp_dir):
    src = tmp_dir / "in.jsonl"
    dst = tmp_dir / "out.jsonl"
    tests.write_text(str(src), "[1]\n\n[2]\n")
    assert jsonl.main(["--skip-empty", str(src), str(dst)]) == 0
    assert tests.read_text(str(dst)) == "[1]\n[2]\n"


def test_skip_empty_archive_input(tmp_dir, capsys):
    archive = tmp_dir / "in.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("file1.jsonl", "[1]\n\n[2]\n")
    assert jsonl.main(["--skip-empty", str(archive)]) == 0
    assert capsys.readouterr().out == "[1]\n[2]\n"


def test_decoder_failure_returns_runtime_error(monkeypatch, capsys):
    # A non-decode decoder failure (e.g. a RuntimeError from a custom decoder)
    # is not a broken record: it propagates out of the record layer unwrapped
    # and maps to the generic runtime-error exit code.
    def raise_runtime_error(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(jsonl, "_cli_records", raise_runtime_error)
    assert jsonl.main(["input.jsonl"]) == 3
    assert "jsonl: error: boom" in capsys.readouterr().err


def test_bare_unicode_decode_error_returns_invalid_record_exit_code(monkeypatch, capsys):
    # Raised outside the record layer, e.g. by a URL served in a non-UTF-8 charset.
    def raise_decode_error(*args, **kwargs):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(jsonl, "_cli_records", raise_decode_error)
    assert jsonl.main(["input.jsonl"]) == 1
    assert "jsonl: error: 'utf-8' codec can't decode" in capsys.readouterr().err
