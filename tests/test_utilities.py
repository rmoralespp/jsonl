# -*- coding: utf-8 -*-
import importlib
import os.path
import sys
import unittest.mock
import urllib.request

import pytest

import jsonl


@pytest.mark.parametrize("mode, expected", [("wt", "utf-8"), ("wb", None), ("at", "utf-8")])
def test_get_encoding(mode, expected):
    assert jsonl._get_encoding(mode) == expected


@pytest.mark.parametrize(
    "value, text_mode, expected",
    [
        ("test", True, "test\n"),
        (b"test", True, "test\n"),
        ("test", False, b"test\n"),
        (b"test", False, b"test\n"),
    ],
)
def test_get_line(value, text_mode, expected):
    assert jsonl._get_line(value, text_mode) == expected


@pytest.mark.parametrize("filename, expected", [
    ("foo.zip", "zip"),
    ("foo.v1.zip", "zip"),
    ("foo.tar", "tar"),
    ("foo.v1.tar", "tar"),
    ("foo.tar.gz", "gztar"),
    ("foo.v1.tar.gz", "gztar"),
    ("foo.tar.bz2", "bztar"),
    ("foo.v1.tar.bz2", "bztar"),
    ("foo.tar.xz", "xztar"),
    ("foo.v1.tar.xz", "xztar"),
])
def test_get_archive_format(filename, expected):
    assert jsonl._get_archive_format(filename) == expected


@pytest.mark.parametrize("filename, expected", [
    ("path/to/foo.zip", os.path.join("path", "to", "foo")),
    ("path/to/foo.tar", os.path.join("path", "to", "foo")),
    ("path/to/foo.tar.gz", os.path.join("path", "to", "foo")),
    ("path/to/foo.tar.bz2", os.path.join("path", "to", "foo")),
    ("path/to/foo.tar.xz", os.path.join("path", "to", "foo")),
    ("path/to.var/foo.var.tar.xz", os.path.join("path", "to.var", "foo.var")),
    ("foo.zip", "foo"),
    ("foo.v1.zip", "foo.v1"),
    ("foo.tar", "foo"),
    ("foo.v1.tar", "foo.v1"),
    ("foo.tar.gz", "foo"),
    ("foo.v1.tar.gz", "foo.v1"),
    ("foo.tar.bz2", "foo"),
    ("foo.v1.tar.bz2", "foo.v1"),
    ("foo.tar.xz", "foo"),
    ("foo.v1.tar.xz", "foo.v1"),
])
def test_del_archive_extension(filename, expected):
    assert jsonl._del_archive_extension(filename) == expected


@pytest.mark.parametrize("ext", [
    "",  # empty
    "foo",  # no extension
    "foo.invalid",  # unsupported extension
    "foo.gz",  # non-tar gzip
    "foo.xz",  # non-tar xz
    "foo.bz2",  # non-tar bzip2
    "foo.tar.gz.backup",  # supported extension is not at the end
    "foo.TAR",  # case-insensitive check
])
def test_get_archive_format_invalid(ext):
    with pytest.raises(ValueError, match=f"Unsupported archive extension: {ext}"):
        jsonl._get_archive_format(ext)


@pytest.mark.parametrize("url, expected", [
    ("http://example.com", True),
    (urllib.request.Request("https://example.com"), True),  # Request object
    (b"http://example.com", False),  # Bytes always represent filesystem paths
])
def test_looks_like_url(url, expected):
    assert jsonl._looks_like_url(url) == expected


@pytest.mark.parametrize("url", [
    "file:///path/to/data.jsonl",
    "ftp://example.com/data.jsonl",
])
def test_looks_like_url_rejects_unsupported_schemes(url):
    with pytest.raises(ValueError, match="Only HTTP and HTTPS URLs are supported"):
        jsonl._looks_like_url(url)


def test_looks_like_url_filepath():
    assert not jsonl._looks_like_url("./data.jsonl")

    if sys.platform == "win32":
        assert not jsonl._looks_like_url("D:/path/to/data.jsonl")


def test_zstd_module_registration():
    """Test that when zstd is available, extensions and openers are registered at module load."""

    mock_zstd = unittest.mock.MagicMock()
    with unittest.mock.patch.dict(sys.modules, {"compression": mock_zstd, "compression.zstd": mock_zstd.zstd}):
        importlib.reload(jsonl)

        assert jsonl.ext_zst in jsonl.extensions
        assert jsonl.ext_zst in jsonl._openers
        assert "tar.zst" in jsonl._archive_formats

    # Reload again to restore original state
    importlib.reload(jsonl)
