# -*- coding: utf-8 -*-

import contextlib
import gzip
import io
import json
import logging
import os
import pathlib
import tempfile
import unittest.mock
import urllib.request

import pytest

import jsonl
import tests


class NonSeekableBytesIO(io.BytesIO):
    """Expose a fragmented binary stream without seeking support."""

    def seekable(self):
        return False

    def read(self, size=-1):
        return super().read(1 if size < 0 else min(size, 1))

    read1 = read

    def seek(self, *args, **kwargs):
        raise io.UnsupportedOperation("not seekable")

    def tell(self):
        raise io.UnsupportedOperation("not seekable")


class BinaryReader:
    """Minimal binary file-like object that does not inherit from an IO base class."""

    def __init__(self, data):
        self._stream = io.BytesIO(data)

    def read(self, size=-1):
        return self._stream.read(size)


def test_invalid_json_lines(broken):
    lines = (
        "prefix\n"  # bad JSON line
        "[1, 2]\n\n"  # multiple new lines
        "[3]\n"
        "affix\n"  # bad JSON line
        "[4]\n"
        "suffix\n"  # bad JSON line
    )
    with contextlib.closing(io.StringIO(lines)) as fd:
        result = jsonl.load(fd, broken=broken)
        if broken:
            assert tuple(result) == ([1, 2], [3], [4])
        else:
            with pytest.raises(jsonl.RecordError):
                tests.consume(result)


def test_invalid_utf8(broken):
    with contextlib.closing(io.BytesIO(b"\xff\xff\n[1, 2]")) as fd:
        result = jsonl.load(fd, broken=broken)
        if broken:
            assert tuple(result) == ([1, 2],)
        else:
            with pytest.raises(jsonl.RecordError):
                tests.consume(result)


@pytest.mark.parametrize(
    "iofile",
    [
        io.StringIO(tests.string_data),
        io.BytesIO(tests.string_data.encode(jsonl._utf_8)),
    ],
)
def test_memory_file(iofile):
    with contextlib.closing(iofile):
        result = tuple(jsonl.load(iofile))
    assert result == tuple(tests.data)


@pytest.mark.parametrize("extension", sorted(jsonl.extensions - {jsonl.ext_jsonl}))
def test_compressed_binary_file_like(tmp_dir, extension):
    filepath = tmp_dir / ("data" + extension)
    tests.write_text(filepath, content=tests.string_data)
    source = io.BytesIO(filepath.read_bytes())

    assert list(jsonl.load(source)) == tests.data
    assert not source.closed


def test_compressed_non_seekable_file_like():
    source = NonSeekableBytesIO(gzip.compress(tests.string_data.encode(jsonl._utf_8)))

    assert list(jsonl.load(source)) == tests.data
    assert not source.closed


def test_open_stream_decompresses_path(tmp_dir):
    filepath = tmp_dir / "data.jsonl.gz"
    filepath.write_bytes(gzip.compress(tests.string_data.encode(jsonl._utf_8)))

    with jsonl.open_stream(filepath) as source:
        assert source.read() == tests.string_data.encode(jsonl._utf_8)


def test_open_stream_uses_custom_opener(tmp_dir):
    filepath = tmp_dir / "data.jsonl"
    filepath.write_bytes(tests.string_data.encode(jsonl._utf_8))
    calls = []

    def opener(name, *, mode, encoding):
        calls.append((name, mode, encoding))
        return open(name, mode=mode, encoding=encoding)

    with jsonl.open_stream(filepath, opener=opener) as source:
        assert source.read() == tests.string_data.encode(jsonl._utf_8)

    assert calls == [(str(filepath), "rb", None)]


def test_open_stream_decompresses_non_seekable_file_like():
    source = NonSeekableBytesIO(gzip.compress(tests.string_data.encode(jsonl._utf_8)))

    with jsonl.open_stream(source) as stream:
        assert stream.read() == tests.string_data.encode(jsonl._utf_8)
    assert not source.closed


def test_open_stream_rejects_text_file_like():
    with pytest.raises(TypeError, match="binary file-like object"):
        with jsonl.open_stream(io.StringIO(tests.string_data)):
            pass


@unittest.mock.patch("urllib.request.urlopen")
def test_open_stream_url(urlopen):
    source = io.BytesIO(tests.string_data.encode(jsonl._utf_8))
    urlopen.return_value.__enter__.return_value = source

    with jsonl.open_stream("https://example.com/data.jsonl") as stream:
        assert stream.read() == tests.string_data.encode(jsonl._utf_8)
    urlopen.assert_called_once_with("https://example.com/data.jsonl")


@unittest.mock.patch("urllib.request.urlopen")
def test_open_stream_request(urlopen):
    source = io.BytesIO(tests.string_data.encode(jsonl._utf_8))
    urlopen.return_value.__enter__.return_value = source
    request = urllib.request.Request("https://example.com/data.jsonl")

    with jsonl.open_stream(request) as stream:
        assert stream.read() == tests.string_data.encode(jsonl._utf_8)

    urlopen.assert_called_once_with(request)


def test_open_stream_early_close_keeps_file_like_open():
    source = io.BytesIO(gzip.compress(tests.string_data.encode(jsonl._utf_8)))

    def read_then_stop():
        with jsonl.open_stream(source) as stream:
            assert stream.read(1)
            raise RuntimeError("stop")

    with pytest.raises(RuntimeError, match="stop"):
        read_then_stop()

    assert not source.closed


def test_compressed_duck_typed_binary_file_like():
    source = BinaryReader(gzip.compress(tests.string_data.encode(jsonl._utf_8)))

    assert list(jsonl.load(source)) == tests.data


def test_compressed_file_like_remains_open_after_early_close():
    source = io.BytesIO(gzip.compress(tests.string_data.encode(jsonl._utf_8)))
    records = jsonl.load(source)

    assert next(records) == tests.data[0]
    records.close()

    assert not source.closed


def test_buffer_is_closed_when_decompressor_close_fails(monkeypatch):
    source = io.BytesIO(b"compressed")
    buffered = unittest.mock.MagicMock()
    buffered.closed = False
    decompressor = unittest.mock.MagicMock()
    decompressor.close.side_effect = OSError("close failed")
    monkeypatch.setattr(jsonl, "_read_compression_prefix", lambda _stream: b"\x1f\x8b")
    monkeypatch.setattr(jsonl.io, "BufferedReader", lambda _stream: buffered)
    monkeypatch.setattr(jsonl, "_decompressor", lambda _extension, _stream: decompressor)

    with pytest.raises(OSError, match="close failed"):
        with jsonl._decompress_stream(source):
            pass

    buffered.close.assert_called_once_with()
    assert not source.closed


def test_iterable_text_source_without_read_method():
    source = iter(tests.string_data.splitlines(keepends=True))

    assert list(jsonl.load(source)) == tests.data


@pytest.mark.parametrize("mode", ("rt", "rb"))
def test_opened_file(filepath, mode, json_decoder):
    expected = tuple(tests.data)
    # Prepare a file with JSON lines
    with jsonl._xopen(filepath, mode="wb") as fp:  # write into a binary file
        content = tests.string_data.encode(jsonl._utf_8)
        fp.write(content)
    # Load the file in given mode
    with jsonl._xopen(filepath, mode=mode) as fp:
        result = tuple(jsonl.load(fp, cls=json_decoder))
    assert result == expected


@pytest.mark.parametrize("pathlike", (True, False))
def test_filepath(filepath, json_decoder, pathlike):
    filepath = pathlib.Path(filepath) if pathlike else filepath
    expected = tuple(tests.data)
    tests.write_text(filepath, content=tests.string_data)
    result = tuple(jsonl.load(filepath, cls=json_decoder))
    assert result == expected


@pytest.mark.parametrize(
    "path_factory",
    [os.fsencode, tests.BytesPath],
    ids=["bytes", "pathlike-bytes"],
)
def test_bytes_filepath_rejected(filepath, path_factory):
    tests.write_text(filepath, content=tests.string_data)

    with pytest.raises(TypeError, match="bytes paths are not supported"):
        list(jsonl.load(path_factory(filepath)))


def test_filepath_unknown_extension_but_detected_by_signature(filepath, json_decoder):
    expected = tuple(tests.data)
    tests.write_text(filepath, content=tests.string_data)  # Write compressed data first
    # Rename to have an unknown extension after writing valid data
    new_filepath = filepath + ".unknown"
    os.rename(filepath, new_filepath)

    result = tuple(jsonl.load(new_filepath, cls=json_decoder))
    assert result == expected


@pytest.mark.parametrize("opener", (open, None))
def test_filepath_using_opener(opener):
    expected = tuple(tests.data)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "foo")
        tests.write_text(os.path.join(tmp, "foo"), content=tests.string_data)
        result = tuple(jsonl.load(path, opener=opener))
    assert result == expected


@pytest.mark.parametrize("extension", sorted(jsonl.extensions - {jsonl.ext_jsonl}))
def test_compressed_filepath_using_plain_opener(tmp_dir, extension):
    filepath = tmp_dir / ("data" + extension)
    tests.write_text(filepath, content=tests.string_data)

    assert list(jsonl.load(filepath, opener=open)) == tests.data


def test_filepath_not_found():
    with pytest.raises(FileNotFoundError):
        tests.consume(jsonl.load("not_found.jsonl"))


def test_url_using_opener():
    with pytest.raises(ValueError):
        next(jsonl.load("http://foo.com", opener=object()))


@pytest.mark.parametrize("scheme", ("file", "ftp", "gopher"))
@pytest.mark.parametrize("request_type", (str, urllib.request.Request))
def test_load_rejects_non_http_url_schemes(scheme, request_type):
    source = request_type(f"{scheme}://example.com/data.jsonl")

    with pytest.raises(ValueError, match="Only HTTP and HTTPS URLs are supported"):
        list(jsonl.load(source))


@pytest.mark.parametrize("charset", ("utf-8", "utf-16"))
@pytest.mark.parametrize("url_class", (urllib.request.Request, str))
@unittest.mock.patch("urllib.request.urlopen")
def test_url(urlopen, url_class, charset):
    fd = io.BytesIO(tests.string_data.encode(charset))
    fd.headers = unittest.mock.MagicMock()
    fd.headers.get_content_charset.return_value = charset
    urlopen.return_value.__enter__.return_value = fd

    source = url_class("https://example.com/data.jsonl")

    assert list(jsonl.load(source)) == tests.data
    urlopen.assert_called_once_with(source)


@pytest.mark.parametrize("extension", sorted(jsonl.extensions - {jsonl.ext_jsonl}))
@unittest.mock.patch("urllib.request.urlopen")
def test_compressed_url_without_extension(urlopen, tmp_dir, extension):
    filepath = tmp_dir / ("data" + extension)
    tests.write_text(filepath, content=tests.string_data)
    fd = io.BytesIO(filepath.read_bytes())
    fd.headers = unittest.mock.MagicMock()
    fd.headers.get_content_charset.return_value = jsonl._utf_8
    urlopen.return_value.__enter__.return_value = fd

    assert list(jsonl.load("https://example.com/download?id=123")) == tests.data


def test_http_server_url(http_server):
    url = http_server + "foo.jsonl"
    data = list(jsonl.load(url))
    assert data == tests.data


@pytest.mark.parametrize("charset", (None, "utf-8", "UTF8"))
@unittest.mock.patch("urllib.request.urlopen")
def test_url_invalid_utf8_is_a_broken_line(urlopen, charset):
    fd = io.BytesIO(b'[1]\n"\xff"\n[2]\n')
    fd.headers = unittest.mock.MagicMock()
    fd.headers.get_content_charset.side_effect = lambda failobj: charset or failobj
    urlopen.return_value.__enter__.return_value = fd
    errors = []

    assert list(jsonl.load("https://example.com/data.jsonl", broken=True, on_error=errors.append)) == [[1], [2]]
    assert [(error.line_number, error.raw_line) for error in errors] == [(2, b'"\xff"')]
    assert isinstance(errors[0].original.__cause__, UnicodeDecodeError)


def test_load_custom_decoder():
    class LowerDecoder(json.JSONDecoder):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, object_hook=self.object_hook, **kwargs)

        def object_hook(self, obj):
            return {k.lower(): v for k, v in obj.items()}

    with contextlib.closing(io.StringIO('{"KEY": "val"}\n')) as fd:
        data = list(jsonl.load(fd, cls=LowerDecoder))
        assert data == [{"key": "val"}]


def test_load_with_decoder_kwargs():
    """Test load with kwargs but no cls."""

    with contextlib.closing(io.StringIO('{"price": 1.5}\n')) as fd:
        data = list(jsonl.load(fd, parse_float=lambda x: int(float(x) * 100)))

    assert data == [{"price": 150}]


def test_load_with_callable_decoder():
    """Test load with a callable cls that is not a JSONDecoder subclass."""

    def custom_decode(line):
        obj = json.loads(line)
        if isinstance(obj, dict):
            return {k.upper(): v for k, v in obj.items()}
        return obj

    with contextlib.closing(io.StringIO('{"key": "val"}\n[1, 2]\n')) as fd:
        data = list(jsonl.load(fd, cls=custom_decode))

    assert data == [{"KEY": "val"}, [1, 2]]


def test_bom_bytes_stream(broken):
    data = b"\xef\xbb\xbf[1, 2]\n[3]\n"
    with contextlib.closing(io.BytesIO(data)) as fd:
        assert tuple(jsonl.load(fd, broken=broken)) == ([1, 2], [3])


def test_bom_plain_file(tmp_dir):
    path = tmp_dir / "bom.jsonl"
    path.write_bytes(b"\xef\xbb\xbf" + tests.string_data.encode(jsonl._utf_8))
    assert list(jsonl.load(str(path))) == tests.data


def test_bom_compressed_file(tmp_dir):
    path = tmp_dir / "bom.jsonl.gz"
    with gzip.open(path, "wb") as fd:
        fd.write(b"\xef\xbb\xbf" + tests.string_data.encode(jsonl._utf_8))
    assert list(jsonl.load(str(path))) == tests.data


def test_record_separator_bytes_stream():
    data = b"\x1e[1, 2]\n\x1e[3]\n"
    with contextlib.closing(io.BytesIO(data)) as fd:
        assert tuple(jsonl.load(fd)) == ([1, 2], [3])


def test_skip_empty_bytes_stream(broken):
    data = b'{"a": 1}\n\n  \n{"b": 2}\n'
    with contextlib.closing(io.BytesIO(data)) as fd:
        assert tuple(jsonl.load(fd, broken=broken, skip_empty=True)) == ({"a": 1}, {"b": 2})


def test_skip_empty_preserves_line_numbers():
    errors = []
    data = b'{"a": 1}\n\n\ninvalid\n'
    with contextlib.closing(io.BytesIO(data)) as fd:
        result = list(
            jsonl.load(fd, broken=True, skip_empty=True, on_error=lambda error: errors.append(error.line_number)),
        )
    assert result == [{"a": 1}]
    assert errors == [4]


def test_record_error_source_is_path(tmp_dir):
    path = tmp_dir / "broken.jsonl"
    path.write_bytes(b'{"a": 1}\ninvalid\n')
    with pytest.raises(jsonl.RecordError) as excinfo:
        tests.consume(jsonl.load(str(path)))
    error = excinfo.value
    assert error.source == str(path)
    assert error.member is None
    assert error.line_number == 2
    assert error.raw_line == b"invalid"
    assert isinstance(error.original, jsonl.RecordDecodeError)
    assert isinstance(error.original.__cause__, json.JSONDecodeError)
    assert error.__cause__ is error.original


def test_record_error_source_is_none_for_streams():
    with contextlib.closing(io.BytesIO(b"invalid\n")) as fd:
        with pytest.raises(jsonl.RecordError) as excinfo:
            tests.consume(jsonl.load(fd))
    assert excinfo.value.source is None
    assert excinfo.value.raw_line == b"invalid"


def test_record_error_source_is_open_file_name(tmp_dir):
    path = tmp_dir / "broken.jsonl"
    path.write_bytes(b'{"a": 1}\ninvalid\n')
    errors = []
    with open(str(path), "rb") as fd:
        with pytest.raises(jsonl.RecordError) as excinfo:
            tests.consume(jsonl.load(fd, on_error=errors.append))
    assert excinfo.value.source == str(path)
    assert errors == [excinfo.value]


def test_record_error_source_is_none_for_fd_named_stream(tmp_dir):
    path = tmp_dir / "broken.jsonl"
    path.write_bytes(b"invalid\n")
    with contextlib.closing(os.fdopen(os.open(str(path), os.O_RDONLY), "rb")) as fd:
        assert isinstance(fd.name, int)  # a file descriptor, not a path
        with pytest.raises(jsonl.RecordError) as excinfo:
            tests.consume(jsonl.load(fd))
    assert excinfo.value.source is None


def test_record_error_original_chains_unicode_decode_error():
    with contextlib.closing(io.BytesIO(b"\xff\xff\n")) as fd:
        with pytest.raises(jsonl.RecordError) as excinfo:
            tests.consume(jsonl.load(fd))
    assert isinstance(excinfo.value.original, jsonl.RecordDecodeError)
    assert isinstance(excinfo.value.original.__cause__, UnicodeDecodeError)


def test_broken_invalid_utf8_reports_unicode_decode_error():
    errors = []
    with contextlib.closing(io.BytesIO(b'{"a": 1}\n\xff\xff\n{"b": 2}\n')) as fd:
        result = list(jsonl.load(fd, broken=True, on_error=errors.append))
    assert result == [{"a": 1}, {"b": 2}]
    assert len(errors) == 1
    assert isinstance(errors[0], jsonl.RecordError)
    assert isinstance(errors[0].original, jsonl.RecordDecodeError)
    assert isinstance(errors[0].original.__cause__, UnicodeDecodeError)
    assert errors[0].line_number == 2


def test_on_error_collects_errors_with_source(tmp_dir):
    errors = []
    path = tmp_dir / "broken.jsonl"
    path.write_bytes(b'bad1\n{"a": 1}\nbad2\n')
    result = list(jsonl.load(str(path), broken=True, on_error=errors.append))
    assert result == [{"a": 1}]
    assert [(error.line_number, error.raw_line, error.source) for error in errors] == [
        (1, b"bad1", str(path)),
        (3, b"bad2", str(path)),
    ]


def test_broken_lines_still_log_a_warning_without_on_error(caplog):
    with contextlib.closing(io.StringIO("invalid\n")) as fd:
        with caplog.at_level(logging.WARNING, logger="jsonl"):
            assert list(jsonl.load(fd, broken=True)) == []
    assert "Broken line at 1" in caplog.text


def test_record_error_message_and_log_omit_the_source(tmp_dir, caplog):
    path = tmp_dir / "broken.jsonl"
    path.write_bytes(b'{"a": 1}\r\ninvalid\r\n')
    with caplog.at_level(logging.WARNING, logger="jsonl"):
        with pytest.raises(jsonl.RecordError) as excinfo:
            tests.consume(jsonl.load(str(path)))
    assert str(excinfo.value).startswith("line 2: ")
    assert excinfo.value.source == str(path)
    assert excinfo.value.raw_line == b"invalid"
    assert "Broken line at 2: " in caplog.text
