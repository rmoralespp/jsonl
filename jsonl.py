# -*- coding: utf-8 -*-

"""Useful functions for working with jsonlines data as described: https://jsonlines.org/."""

__all__ = [
    "dump",
    "dumper",
    "dumps",
    "dump_fork",
    "load",
    "open_stream",
    "loader",
    "loads",
    "load_archive",
    "RecordError",
    "RecordDecodeError",
    "dump_archive",
    "main",
]

import argparse
import base64
import bz2
import codecs
import collections
import contextlib
import errno
import fnmatch
import functools
import gzip
import io
import itertools
import json
import logging
import lzma
import os
import shutil
import stat
import string
import sys
import tarfile
import tempfile
import urllib.parse
import urllib.request
import zipfile

try:
    from compression import zstd
except ImportError:
    zstd = None  # Python < 3.14

# ---------------------------------- Internal variables ----------------------------------

_utf_8 = "utf-8"
_new_line = "\n"
_new_line_bytes = b"\n"

_bom = "\ufeff"
_bom_bytes = b"\xef\xbb\xbf"
_record_separator = "\x1e"  # RFC 7464 JSON Text Sequences record separator
_record_separator_bytes = b"\x1e"
_ascii_whitespace = string.whitespace
_ascii_whitespace_bytes = string.whitespace.encode("ascii")

_default_decode = json.JSONDecoder().decode
_json_decode_errors = (json.JSONDecodeError, RecursionError)
_default_encode = json.JSONEncoder(
    ensure_ascii=False,  # result can include non-ASCII characters
).encode

_logger = logging.getLogger(__name__)
_logger.addHandler(logging.NullHandler())

_path_types = (str, bytes, os.PathLike)
_default_max_open_files = 64

ext_jsonl = ".jsonl"
ext_ndjson = ".ndjson"
ext_gz = ".gz"
ext_bz2 = ".bz2"
ext_xz = ".xz"
ext_zst = ".zst"

_compression_signatures = (
    (ext_gz, b"\x1f\x8b"),
    (ext_bz2, b"\x42\x5a\x68"),
    (ext_xz, b"\xfd\x37\x7a\x58\x5a\x00"),
    (ext_zst, b"\x28\xb5\x2f\xfd"),
)
extensions = {ext_jsonl, ext_gz, ext_bz2, ext_xz}
_known_extensions = extensions | {ext_zst}
_openers = {
    ext_jsonl: open,
    ext_gz: gzip.open,
    ext_bz2: bz2.open,
    ext_xz: lzma.open,
}
_archive_formats = {
    "zip": "zip",
    "tar": "tar",
    "tar.gz": "gztar",
    "tar.bz2": "bztar",
    "tar.xz": "xztar",
}
_archive_member_formats = (ext_jsonl, ext_ndjson)
_archive_member_compression_suffixes = ("", ext_gz, ext_bz2, ext_xz)

if zstd is None:
    _logger.info("zstd compression is not available!")
else:
    extensions.add(ext_zst)
    _openers[ext_zst] = zstd.open
    _archive_formats["tar.zst"] = "zstdtar"
    _archive_member_compression_suffixes += (ext_zst,)

_default_archive_member_suffixes = tuple(
    format_ + compression
    for format_ in _archive_member_formats
    for compression in _archive_member_compression_suffixes
)

_zip_signatures = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")

# ---------------------------------- Internal utils ----------------------------------


def _extension_from_magic(head, /):
    """Detect a compression extension from the leading magic bytes, or None."""

    for extension, signature in _compression_signatures:
        if head.startswith(signature):
            return extension
    return None


def _get_path(value, /):
    """Return a string path, rejecting ambiguous bytes paths."""

    path = os.fspath(value)
    if isinstance(path, bytes):
        raise TypeError("bytes paths are not supported; decode the path with os.fsdecode()")
    return path


def _get_fileobj_extension(fileobj, /):
    """Get the file extension based on the initial bytes of a file-like object."""

    fd_position = fileobj.tell()  # Save current position
    fileobj.seek(0)  # Go to the start of the file
    bytes_ = fileobj.read(6)  # Read enough bytes to detect compression
    fileobj.seek(fd_position)  # Restore the original position
    return _extension_from_magic(bytes_)


def _decompressor(extension, fileobj, /):
    """Wrap a binary file object with the decompressor matching the extension (or return it as-is)."""

    if extension == ext_gz:
        return gzip.GzipFile(fileobj=fileobj)
    elif extension == ext_bz2:
        return bz2.BZ2File(fileobj)
    elif extension == ext_xz:
        return lzma.LZMAFile(fileobj)
    elif extension == ext_zst:
        if zstd is None:
            raise RuntimeError("Zstandard compression is unavailable in this Python runtime")
        return zstd.ZstdFile(fileobj)
    else:
        return fileobj


def _get_file_extension(name, mode, /, *, fileobj=None):
    """Get the file extension based on the filename or file-like object."""

    name = _get_path(name)
    extension = os.path.splitext(name)[1]
    if extension in _known_extensions:
        return extension
    elif mode == "rb" and fileobj:
        return _get_fileobj_extension(fileobj)
    elif "r" in mode:  # if not fileobj, try to open the file and detect from content
        with open(name, "rb") as fd:
            return _get_fileobj_extension(fd)
    else:
        return None


def _looks_like_url(value, /):
    if isinstance(value, urllib.request.Request):
        value = value.full_url
    if not isinstance(value, str):
        return False

    parsed = urllib.parse.urlparse(value)
    scheme = parsed.scheme.lower()
    if not scheme:
        return False
    # On Windows, a single-letter scheme like "C" in "C:/path" is a drive letter, not a URL
    if sys.platform == "win32" and len(scheme) == 1 and scheme in string.ascii_letters:
        return False
    if scheme not in {"http", "https"}:
        raise ValueError("Only HTTP and HTTPS URLs are supported.")
    if not parsed.hostname:
        raise ValueError("HTTP and HTTPS URLs must include a hostname.")
    return True


def _get_source_name(source, /):
    """Return the path or URL identifying a source, or None for anonymous streams."""

    if _looks_like_url(source):
        return source.full_url if isinstance(source, urllib.request.Request) else source
    if isinstance(source, _path_types):
        return _get_path(source)
    name = getattr(source, "name", None)
    return name if isinstance(name, str) and name else None


def _get_response_encoding(response, /):
    """Return a non-UTF-8 response charset, or None to decode lines as UTF-8 like local files."""

    headers = getattr(response, "headers", None)
    charset = _utf_8 if headers is None else headers.get_content_charset(failobj=_utf_8)
    try:
        is_utf_8 = codecs.lookup(charset).name == _utf_8
    except LookupError:
        return charset  # Unknown charsets fail later in TextIOWrapper, as before.
    return None if is_utf_8 else charset


def _get_encoding(mode, /):
    """Get the encoding based on the file mode."""

    return _utf_8 if "t" in mode else None  # Text mode encoding is required.


def _get_line(value, text_mode, /):
    """Get a line from the value, ensuring it ends with a newline character."""

    if text_mode:
        line = value.decode(_utf_8) if isinstance(value, bytes) else value
        resp = line + _new_line
    else:
        line = value.encode(_utf_8) if isinstance(value, str) else value
        resp = line + _new_line_bytes
    return resp


def _xopen(name, /, *, mode="rb", encoding=None):
    """
    Open file depending on a supported file extension.

    If the file extension is not recognized, the default `open` function is used.
    """

    extension = _get_file_extension(name, mode)
    if extension == ext_zst and zstd is None:
        raise RuntimeError("Zstandard compression is unavailable in this Python runtime")
    opener = _openers.get(extension, open)
    return opener(name, mode=mode, encoding=encoding or _get_encoding(mode))


class _PrefixedReader(io.RawIOBase):
    """Read a captured prefix before continuing with the original binary stream."""

    def __init__(self, prefix, stream):
        super().__init__()
        self._prefix = io.BytesIO(prefix)
        self._stream = stream

    def readable(self):
        return True

    def readinto(self, buffer):
        view = memoryview(buffer)
        size = self._prefix.readinto(view)
        if size:
            return size

        read = getattr(self._stream, "read1", self._stream.read)
        chunk = read(len(view))
        if not chunk:
            return 0
        view[: len(chunk)] = chunk
        return len(chunk)


class _CachingReader:
    """Cache bytes read from a stream while preserving its read interface."""

    def __init__(self, stream):
        self.stream = stream
        self.cache = bytearray()

    def read(self, size=-1):
        data = self.stream.read(size)
        self.cache.extend(data)
        return data

    def read1(self, size=-1):
        return self.read(size)


def _read_compression_prefix(stream, /):
    """Read only enough bytes to identify compression, stopping early for plain data."""

    head = bytearray()
    max_size = max(len(signature) for _extension, signature in _compression_signatures)
    while len(head) < max_size:  # pragma: no branch - every full-length signature exits in the loop
        byte = stream.read(1)
        if not byte:
            break
        head.extend(byte)
        if _extension_from_magic(head) is not None:
            break
        if not any(signature.startswith(head) for _extension, signature in _compression_signatures):
            break
    return bytes(head)


def _read_prefix(stream, size, /):
    """Read up to `size` bytes without returning before a short read reaches EOF."""

    chunks = []
    remaining = size
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _copy_stream_to_file(source, destination, /, *, prefix=b"", chunk_size=64 * 1024):
    """Copy a binary stream to a file, including an already-read prefix."""

    with open(destination, mode="wb") as target:
        target.write(prefix)
        for block in iter(functools.partial(source.read, chunk_size), b""):
            target.write(block)


@contextlib.contextmanager
def _decompress_stream(stream, /, *, extension=None):
    """Yield a binary stream with transparent decompression without closing the source."""

    buffered = None
    file = stream
    try:
        if extension is None:
            head = _read_compression_prefix(stream)
            buffered = io.BufferedReader(_PrefixedReader(head, stream))
            extension = _extension_from_magic(head)
            file = buffered
        file = _decompressor(extension, file)
        yield file
    finally:
        try:
            if file is not stream:
                file.close()
        finally:
            if buffered is not None and not buffered.closed:
                buffered.close()


@contextlib.contextmanager
def _open_source(source, /, *, opener=None):
    """Open a source as a decompressed binary stream and return its optional response encoding."""

    if _looks_like_url(source):
        if opener is not None:
            raise ValueError("Custom opener is not supported for URLs or Request objects.")
        with urllib.request.urlopen(source) as fd, _decompress_stream(fd) as stream:
            yield stream, _get_response_encoding(fd)
    elif isinstance(source, _path_types):
        filename = _get_path(source)
        if opener is None:
            with _xopen(filename, mode="rb") as stream:
                yield stream, None
        else:
            with opener(filename, mode="rb", encoding=None) as fd, _decompress_stream(fd) as stream:
                yield stream, None
    else:
        if not _is_binary_stream(source):
            yield None
            return
        with _decompress_stream(source) as stream:
            yield stream, None


@contextlib.contextmanager
def open_stream(source, /, *, opener=None):
    """
    Open a local path, URL, or binary file-like object as a decompressed binary stream.

    The returned stream is suitable for incremental parsers such as ``ijson``. Paths and URLs are
    owned and closed by this context manager; a file-like object supplied by the caller remains open.

    :param str | os.PathLike[str] | urllib.request.Request | Any source: Source to open.
    :param Optional[Callable] opener: Custom function to open a local path.
    :raises TypeError: If a file-like object is not binary.
    """

    with _open_source(source, opener=opener) as opened:
        if opened is None:
            raise TypeError("open_stream() requires a binary file-like object")
        stream, _encoding = opened
        yield stream


def _is_binary_stream(stream, /):
    """Return whether a file-like object exposes binary reads."""

    if isinstance(stream, io.TextIOBase):
        return False
    if isinstance(stream, (io.RawIOBase, io.BufferedIOBase)):
        return True
    read = getattr(stream, "read", None)
    return read is not None and isinstance(read(0), (bytes, bytearray))


@contextlib.contextmanager
def _xfile(name, obj, /):
    """
    Context manager to handle file-like objects with automatic decompression.

    Does not close the file if it is the original object passed.

    :param str name: Filename or path to the file.
    :param obj: File-like an object.
    """

    extension = os.path.splitext(_get_path(name))[1]
    if extension not in _known_extensions:
        extension = None
    with _decompress_stream(obj, extension=extension) as file:
        yield file


def _get_archive_extension(path, /):
    """Return the supported archive extension at the end of a path."""

    basename = os.path.basename(_get_path(path))
    for extension in sorted(_archive_formats, key=len, reverse=True):
        if basename.endswith("." + extension):
            return extension
    raise ValueError(f"Unsupported archive extension: {path}")


def _get_archive_format(path, /):
    """Return a valid archive format for `shutil.make_archive` based on the filename."""

    return _archive_formats[_get_archive_extension(path)]


def _del_archive_extension(path, /):
    path = _get_path(path)
    extension = _get_archive_extension(path)
    return os.path.normpath(path[: -(len(extension) + 1)])


def _get_archive_member_path(root_dir, relpath, /):
    """Resolve an archive member path, ensuring it remains below the staging directory."""

    file_relpath = _get_path(relpath)
    if os.path.isabs(file_relpath):
        raise ValueError(f"Absolute path is not allowed: {file_relpath}")

    root_dir = os.path.realpath(root_dir)
    file_abspath = os.path.realpath(os.path.join(root_dir, file_relpath))
    try:
        contained = os.path.commonpath((root_dir, file_abspath)) == root_dir
    except ValueError:
        contained = False
    if not contained:
        raise ValueError(f"Archive member path escapes the staging directory: {file_relpath}")
    return file_abspath


def _filter_archive_members(names, pattern, /):
    """Filter archive member names using the default suffixes or an explicit pattern."""

    if pattern is None:
        return [name for name in names if name.endswith(_default_archive_member_suffixes)]
    return fnmatch.filter(names, pattern)


def _is_tar_header(data, /):
    """Return whether a byte prefix starts with a valid TAR header."""

    if len(data) < tarfile.BLOCKSIZE:
        return False
    try:
        tarfile.TarInfo.frombuf(data[: tarfile.BLOCKSIZE], encoding="utf-8", errors="surrogateescape")
    except tarfile.HeaderError:
        return False
    return True


def _is_archive_prefix(data, /):
    """Return whether a byte prefix identifies a supported archive format."""

    return any(data.startswith(signature) for signature in _zip_signatures) or _is_tar_header(data)


def _is_archive_path(path, /):
    """Return whether a path is a readable ZIP or TAR archive."""

    if not isinstance(path, str) or not os.path.isfile(path):
        return False
    with contextlib.suppress(OSError):
        if zipfile.is_zipfile(path):
            return True
    with contextlib.suppress(OSError, tarfile.TarError):
        return tarfile.is_tarfile(path)
    return False


def _is_tarfile(file, /):
    """Return whether a path or file object is a TAR archive (`tarfile.is_tarfile` lacks file objects on Python 3.8)."""

    if not hasattr(file, "read"):
        return tarfile.is_tarfile(file)
    pos = file.tell()
    try:
        tarfile.open(fileobj=file, mode="r:*").close()
    except (OSError, EOFError, tarfile.TarError):
        return False
    finally:
        file.seek(pos)
    return True


def _iterfind_zip_members(name_or_obj, pattern, pwd, /):
    with zipfile.ZipFile(name_or_obj) as zf:
        for name in _filter_archive_members(zf.namelist(), pattern):
            file = zf.open(name, pwd=pwd)
            with file:
                yield file


def _iterfind_tar_members(name_or_obj, pattern, /):
    args, kwargs = (), {}
    if isinstance(name_or_obj, io.BytesIO):
        name_or_obj.seek(0)  # Ensure the pointer is at the start
        kwargs = {"fileobj": name_or_obj, "mode": "r:*"}
    else:
        args = (name_or_obj,)
    with tarfile.open(*args, **kwargs) as archive:
        for name in _filter_archive_members(archive.getnames(), pattern):
            if file := archive.extractfile(name):
                with file:
                    yield name, file


def _issubclass(o, klass):
    try:
        return issubclass(o, klass)
    except TypeError:
        return False


def _get_encode(cls, kwargs):
    if not (cls or kwargs):
        encode = _default_encode
    elif not cls:
        encode = json.JSONEncoder(**kwargs).encode
    elif _issubclass(cls, json.JSONEncoder):
        encode = cls(**kwargs).encode
    else:
        encode = functools.partial(cls, **kwargs)
    return encode


def _get_decode(cls, kwargs):
    """Return the decoder and the exceptions to convert to RecordDecodeError (`()` matches nothing)."""

    # RecursionError comes from deeply nested input, so it is a malformed line, not a bug.
    if not (cls or kwargs):
        return _default_decode, _json_decode_errors
    elif not cls:
        return json.JSONDecoder(**kwargs).decode, _json_decode_errors
    elif _issubclass(cls, json.JSONDecoder):
        return cls(**kwargs).decode, _json_decode_errors
    else:
        return functools.partial(cls, **kwargs), ()


def _strip_line_terminator(line, is_bytes, /):
    """Remove a single trailing line terminator (LF, CRLF, or CR) from a line."""

    nl, cr = (b"\n", b"\r") if is_bytes else ("\n", "\r")
    if line.endswith(nl):
        line = line[:-1]
    if line.endswith(cr):
        line = line[:-1]
    return line


def _member_suffix(member, /):
    # Only the archive member is named: the caller already knows the source, which may hold credentials.
    return "" if member is None else " in {}".format(member)


def _strip_line_prefix(line, is_bytes, first, /):
    """Remove a leading UTF-8 BOM (first line only) and at most one record separator from a line."""

    if is_bytes:
        if first and line.startswith(_bom_bytes):
            line = line[len(_bom_bytes) :]
        if line.startswith(_record_separator_bytes):
            line = line[1:]
    else:
        if first and line.startswith(_bom):
            line = line[1:]
        if line.startswith(_record_separator):
            line = line[1:]
    return line


def _is_blank_line(line, is_bytes, /):
    """Return whether a line is empty or contains only ASCII whitespace."""

    if is_bytes:
        return not line.strip(_ascii_whitespace_bytes)
    else:
        return not line.strip(_ascii_whitespace)

# ---------------------------------- Public API ----------------------------------


class RecordDecodeError(ValueError):
    """
    Raised by a decoder to mark a record as malformed.

    `json.JSONDecoder` errors are converted to it automatically; other `cls`
    decoders must raise it themselves for their failures to count as broken lines.
    """


class RecordError(ValueError):
    """
    A line that could not be decoded: raised in strict mode and passed to `on_error`.

    The message names the line and, inside archives, the member,
    e.g. ``line 3 in part-02.jsonl: ...``.

    Attributes:
        original: The RecordDecodeError, also chained as `__cause__`.
        raw_line (str | bytes): The failing line, without BOM, record separator, or line terminator.
        line_number (int): Physical line number within the source or archive member.
        source (str | None): Path or URL of the source, if known.
        member (str | None): Archive member name, if any.
    """

    def __init__(self, original, /, *, raw_line, line_number, source=None, member=None):
        super().__init__("line {}{}: {}".format(line_number, _member_suffix(member), original))
        self.original = original
        self.raw_line = raw_line
        self.line_number = line_number
        self.source = source
        self.member = member
        self.__cause__ = original

    def __reduce__(self):
        # Default exception pickling calls `cls(*args)`, which lacks the keyword-only arguments.
        return (
            _rebuild_record_error,
            (type(self), self.original, self.raw_line, self.line_number, self.source, self.member),
        )


def _rebuild_record_error(cls, original, raw_line, line_number, source, member, /):
    return cls(original, raw_line=raw_line, line_number=line_number, source=source, member=member)


def dumper(iterable, /, *, text_mode=True, cls=None, **kwargs):
    """Dump an iterable of objects into JSON Lines format."""

    encode = _get_encode(cls, kwargs)
    for obj in iterable:
        value = encode(obj)  # can be bytes, like "orjson.dumps".
        yield _get_line(value, text_mode)


def loader(stream, broken, /, *, cls=None, skip_empty=False, on_error=None, **kwargs):
    """Load a JSON Lines formatted stream into an object iterator."""

    yield from _loader(stream, broken, cls, skip_empty, on_error, None, None, kwargs)


def _loader(stream, broken, cls, skip_empty, on_error, source, member, kwargs, /):
    """Implement `loader`, recording the source and archive member on each `RecordError`."""

    decode, native_error = _get_decode(cls, kwargs)
    location = _member_suffix(member)
    is_bytes = None
    for lineno, line in enumerate(stream, start=1):
        if is_bytes is None:  # Avoid "isinstance" check on every line after the first one.
            is_bytes = isinstance(line, bytes)
        stripped = _strip_line_prefix(line, is_bytes, lineno == 1)
        if skip_empty and _is_blank_line(stripped, is_bytes):
            continue
        # Yield from the `else` clauses: outside the handlers, with no wrapper around `decode`.
        try:
            value = stripped.decode(_utf_8) if is_bytes else stripped
        except UnicodeDecodeError as e:
            decode_error = RecordDecodeError(str(e))
            decode_error.__cause__ = e
        else:
            try:
                result = decode(value)
            except native_error as e:
                decode_error = RecordDecodeError(str(e))
                decode_error.__cause__ = e
            except RecordDecodeError as e:
                decode_error = e
            else:
                yield result
                continue

        # A RecordError is only needed when someone will see it.
        if on_error is not None or not broken:
            error = RecordError(
                decode_error,
                raw_line=_strip_line_terminator(stripped, is_bytes),
                line_number=lineno,
                source=source,
                member=member,
            )
            if on_error is not None:
                on_error(error)
        _logger.warning("Broken line at %s%s: %s", lineno, location, decode_error)
        if not broken:
            raise error  # `RecordError` already chains `decode_error` as `__cause__`.


def _load_stream(
    stream, broken, /, *, extension=None, encoding=None, cls=None, skip_empty=False, on_error=None, source=None,
    **kwargs,
):
    """Load records from a text or binary stream with transparent decompression."""

    if _is_binary_stream(stream):
        with _decompress_stream(stream, extension=extension) as binary_stream:
            if encoding is None:
                yield from _loader(binary_stream, broken, cls, skip_empty, on_error, source, None, kwargs)
            else:
                with io.TextIOWrapper(binary_stream, encoding=encoding) as text_stream:
                    yield from _loader(text_stream, broken, cls, skip_empty, on_error, source, None, kwargs)
    else:
        yield from _loader(stream, broken, cls, skip_empty, on_error, source, None, kwargs)


def dumps(iterable, /, *, cls=None, **kwargs):
    """
    Serialize an iterable into a JSON Lines formatted string.

    :param Iterable[Any] iterable: Iterable of objects
    :param Optional[Callable] cls: Custom `json.JSONEncoder` subclass (defaults to `json.JSONEncoder`).
    :param Unpack[dict] kwargs: keyword arguments used to configure the `JSONEncoder`.
    :rtype: str
    """

    return "".join(dumper(iterable, text_mode=True, cls=cls, **kwargs))


def loads(text, /, *, broken=False, cls=None, skip_empty=False, on_error=None, **kwargs):
    """
    Deserialize a JSON Lines formatted string into an object iterator.

    :param str text: JSON Lines formatted string.
    :param bool broken: If true, skip broken lines (only logging a warning).
    :param Optional[type[json.JSONDecoder] | Callable[..., Any]] cls: Custom decoder (defaults to `json.JSONDecoder`)
        - JSONDecoder subclass
        - Callable accepting arbitrary arguments and returning a decoded object
    :param bool skip_empty: If true, skip empty or whitespace-only lines instead of treating them as broken lines.
    :param Optional[Callable] on_error: Called with a `RecordError` for each broken line, also in strict mode.
    :param Unpack[dict] kwargs: keyword arguments used to pass the Custom decoder (`cls`).

    :rtype: Iterator[Any]
    """

    # io.StringIO iteration is C-implemented and yields lines lazily without
    # allocating an intermediate list, unlike str.splitlines().
    yield from loader(io.StringIO(text), broken, cls=cls, skip_empty=skip_empty, on_error=on_error, **kwargs)


def dump(iterable, file, /, *, opener=None, text_mode=True, cls=None, **kwargs):
    """
    Dump an iterable to a JSON Lines file.

    :param Iterable[Any] iterable: Iterable of objects.
    :param str | os.PathLike[str] | Any file: File to dump.
        * If a file object is provided, the `writelines` or `write` methods will be used to write the string data.
    :param Optional[Callable] opener: Custom function to open the file if a filename is provided.
    :param bool text_mode: If false, write bytes to the file.

    :param Optional[type[json.JSONEncoder] | Callable[..., Any]] cls: Custom encoder (defaults to `json.JSONEncoder`)
        - JSONEncoder subclass
        - Callable accepting arbitrary arguments and returning an encoded object
    :param Unpack[dict] kwargs: keyword arguments used to pass the Custom encoder (`cls`).

    :raises ValueError: If the file object is missing the `writelines` and `write` methods.
    """

    lines = dumper(iterable, text_mode=text_mode, cls=cls, **kwargs)
    if isinstance(file, _path_types):
        file = _get_path(file)
        fd_mode = "wt" if text_mode else "wb"
        fd_open = opener or _xopen
        with fd_open(file, mode=fd_mode, encoding=_get_encoding(fd_mode)) as fd:
            fd.writelines(lines)
    elif hasattr(file, "writelines"):
        file.writelines(lines)
    elif hasattr(file, "write"):
        for line in lines:
            file.write(line)
    else:
        raise ValueError("Invalid file object, missing `writelines` and `write` methods.")


def dump_fork(
    paths,
    /,
    *,
    opener=None,
    text_mode=True,
    dump_if_empty=True,
    max_open_files=_default_max_open_files,
    cls=None,
    **kwargs,
):
    """
    Incrementally dumps multiple iterables into the specified jsonlines files, effectively reducing memory consumption.

    :param Iterable[str | os.PathLike[str], Iterable[Any]] paths: Iterable of iterables by filepath.
    :param Optional[Callable] opener: Custom function to open the given file paths.
    :param bool text_mode: If false, write bytes to the file.
    :param bool dump_if_empty: If false, don't create an empty jsonlines file.
    :param Optional[int] max_open_files: Maximum number of destination files kept open simultaneously.
        If `None`, keep every destination open until dumping finishes.

    :param Optional[type[json.JSONEncoder] | Callable[..., Any]] cls: Custom encoder (defaults to `json.JSONEncoder`)
        - JSONEncoder subclass
        - Callable accepting arbitrary arguments and returning an encoded object
    :param Unpack[dict] kwargs: keyword arguments used to pass the Custom encoder (`cls`).
    """

    if max_open_files is not None and (isinstance(max_open_files, bool) or not isinstance(max_open_files, int)):
        raise TypeError("max_open_files must be an integer")
    if max_open_files is not None and max_open_files < 1:
        raise ValueError("max_open_files must be greater than zero")

    def get_writer(dst, append):
        fd_mode = ("a" if append else "w") + ("t" if text_mode else "b")
        fd_open = opener or _xopen
        with fd_open(dst, mode=fd_mode, encoding=_get_encoding(fd_mode)) as fd:
            try:
                while True:
                    obj = yield
                    fd.write(_get_line(encode(obj), text_mode))
                    path_states[dst] = True
            except GeneratorExit:
                # Flush compressor buffers before closing the generator to
                # ensure a valid end-of-stream marker (required for .gz/.xz/.zst in Python 3.14+)
                fd.flush()

        if not path_states[dst] and not dump_if_empty:
            os.unlink(dst)

    def close_writers():
        first_error = None
        while writers:
            _path, writer = writers.popitem()
            try:
                writer.close()
            except BaseException as error:
                if first_error is None:
                    first_error = error
                else:
                    _logger.error(
                        "Failed to close an additional dump_fork writer",
                        exc_info=(type(error), error, error.__traceback__),
                    )
        if first_error is not None:
            raise first_error

    encode = _get_encode(cls, kwargs)
    writers = collections.OrderedDict()
    path_states = {}

    def write_paths():
        for xpath, iterable in paths:
            path = _get_path(xpath)
            if path in writers:
                writer = writers.pop(path)
            else:
                if max_open_files is not None and len(writers) == max_open_files:
                    _old_path, old_writer = writers.popitem(last=False)
                    try:
                        old_writer.close()
                    except BaseException:
                        _logger.exception("Failed to close an evicted dump_fork writer")
                        raise

                writer = get_writer(path, append=path in path_states)
                writer.send(None)
                path_states.setdefault(path, False)

            writers[path] = writer
            for item in iterable:
                writer.send(item)

    try:
        write_paths()
    except BaseException:
        try:
            close_writers()
        except BaseException:
            _logger.exception("Failed to close a dump_fork writer while handling another error")
        raise
    else:
        close_writers()


def load(source, /, *, opener=None, broken=False, cls=None, skip_empty=False, on_error=None, **kwargs):
    """
    Deserialize a UTF-8 encoded JSON Lines source—such as a filename, URL, or file-like object—into an object iterator.

    Compression is detected from local path extensions or magic bytes. URL responses and binary file-like objects
    are inspected without seeking and without consuming bytes from the resulting stream.

    :param str | os.PathLike[str] | urllib.request.Request | Any source:
        If a URL or `urllib.request.Request` object is provided, the file will be retrieved
        remotely using `urllib.request.urlopen`.
        For more details, see: https://docs.python.org/3/library/urllib.request.html#urllib.request.urlopen
    :param Optional[Callable] opener: Custom function to open the file if a filename is provided.
    :param bool broken: If true, skip broken lines (only logging a warning).
    :param Optional[type[json.JSONDecoder] | Callable[..., Any]] cls: Custom decoder (defaults to `json.JSONDecoder`)
        - JSONDecoder subclass
        - Callable accepting arbitrary arguments and returning a decoded object
    :param bool skip_empty: If true, skip empty or whitespace-only lines instead of treating them as broken lines.
    :param Optional[Callable] on_error: Called with a `RecordError` for each broken line, also in strict mode.
    :param Unpack[dict] kwargs: keyword arguments used to pass the Custom decoder (`cls`).

    :rtype: Iterator[Any]
    """

    yield from _load(source, opener, broken, cls, skip_empty, on_error, _get_source_name(source), None, kwargs)


def _load(source, opener, broken, cls, skip_empty, on_error, source_name, member, kwargs, /):
    """Implement `load`, adding the source and archive member to each `RecordError`."""

    with _open_source(source, opener=opener) as opened:
        if opened is None:
            yield from _loader(source, broken, cls, skip_empty, on_error, source_name, member, kwargs)
        else:
            stream, encoding = opened
            if encoding is None:
                yield from _loader(stream, broken, cls, skip_empty, on_error, source_name, member, kwargs)
            else:
                with io.TextIOWrapper(stream, encoding=encoding) as text_stream:
                    yield from _loader(text_stream, broken, cls, skip_empty, on_error, source_name, member, kwargs)


def load_archive(
    file,
    /,
    *,
    pattern=None,
    pwd=None,
    opener=None,
    broken=False,
    chunk_size=64 * 1024,
    cls=None,
    skip_empty=False,
    on_error=None,
    **kwargs,
):
    """
    Load JSON Lines files from an archive (zip or tar) matching a specific pattern.

    When `pattern` is `None`, only members with a recognized JSON Lines suffix are loaded:
    `.jsonl`, `.ndjson`, or one of those suffixes followed by a supported compression suffix.

    Tar archives can be compressed with gzip, bzip2, xz or zst (Python +3.14). (e.g., `.tar.gz`, `.tar.bz2`, `.tar.xz`).

    :param str | bytes | os.PathLike | urllib.request.Request | Any file: Archive file to load.
        If a URL or `urllib.request.Request` object is provided, the file will be retrieved
        remotely using `urllib.request.urlopen`.
        For more details, see: https://docs.python.org/3/library/urllib.request.html#urllib.request.urlopen

    :param Optional[str] pattern: Pattern to match filenames inside the archive,
        following Unix shell-style wildcard rules as defined by `fnmatch`. If `None`, load only
        members with recognized JSON Lines suffixes. Automatic suffix matching is case-sensitive.
        For more details, see: https://docs.python.org/3/library/fnmatch.html

    :param Optional[bytes] pwd: The password to decrypt the archive, if applicable.
    :param Optional[Callable] opener: Custom function to open the file if a filename is provided.
    :param bool broken: If true, skip broken lines (only logging a warning).
    :param int chunk_size:
        The size (in bytes) of chunks when reading from a URL to avoid loading the entire file into memory at once.
        Default is 64 KB (64 * 1024 bytes).
    :param Optional[type[json.JSONDecoder] | Callable[..., Any]] cls: Custom decoder (defaults to `json.JSONDecoder`)
        - JSONDecoder subclass
        - Callable accepting arbitrary arguments and returning a decoded object
    :param bool skip_empty: If true, skip empty or whitespace-only lines instead of treating them as broken lines.
    :param Optional[Callable] on_error: Called with a `RecordError` for each broken line, also in strict mode.
    :param Unpack[dict] kwargs: keyword arguments used to pass the Custom decoder (`cls`).

    :rtype: Iterator[tuple[str, Iterator[Any]]]
    """

    source_name = _get_source_name(file)
    is_url = _looks_like_url(file)
    if not is_url and isinstance(file, _path_types):
        file = _get_path(file)

    # Staged only for URLs. Removed in `finally` rather than `with`, so an abandoned
    # generator cleans up deterministically, without a ResourceWarning.
    tmp = tempfile.TemporaryDirectory() if is_url else None
    members = None
    try:
        if is_url:
            if opener is not None:
                raise ValueError("Custom opener is not supported for URLs or Request objects.")

            # If a URL or request obj is provided, first download the file incrementally
            # to avoid loading the entire file into memory.
            tmp_path = os.path.join(tmp.name, "archive")
            with urllib.request.urlopen(file) as src_fd:
                _copy_stream_to_file(src_fd, tmp_path, chunk_size=chunk_size)
            file = tmp_path

        if zipfile.is_zipfile(file):
            members = ((member.name, member) for member in _iterfind_zip_members(file, pattern, pwd))
        elif _is_tarfile(file):
            members = _iterfind_tar_members(file, pattern)
        else:
            raise ValueError("Unsupported archive format")

        # Tar member file objects don't expose the member name until Python 3.12.
        for filename, member in members:
            with _xfile(filename, member) as fp:
                it = _load(fp, opener, broken, cls, skip_empty, on_error, source_name, filename, kwargs)
                yield (filename, it)
    finally:
        if members is not None:
            members.close()  # Release the archive before removing its staging directory.
        if tmp is not None:
            tmp.cleanup()


def dump_archive(
    path,
    data,
    /,
    *,
    opener=None,
    text_mode=True,
    dump_if_empty=True,
    max_open_files=_default_max_open_files,
    cls=None,
    **kwargs,
):
    """
    Dump multiple JSON Lines items into an archive file (zip or tar) with the specified path.

    - If the archive already exists on the given path, it will be overwritten.
    - Supports TAR compression with gzip (`.tar.gz`), bzip2 (`.tar.bz2`), xz (`.tar.xz`),
      or zst (`.tar.zst`) (Python +3.14)

    :param str | os.PathLike[str] path: Destination path for the archive file.
    :param Iterable[tuple[str | os.PathLike[str], Iterable[Any]]] data:
        Iterable of (relative_path, items), where `relative_path` is the target file path within
        the archive, and `items` is an iterable of JSON-serializable objects.

    :param Optional[Callable] opener: Custom function to open the given file paths.
    :param bool text_mode: If false, write bytes to the file.
    :param bool dump_if_empty: If false, don't create an empty jsonlines file nor an empty archive.
    :param Optional[int] max_open_files: Maximum number of archive member files kept open simultaneously.
        If `None`, keep every member file open until dumping finishes.

    :param Optional[type[json.JSONEncoder] | Callable[..., Any]] cls: Custom encoder (defaults to `json.JSONEncoder`)
        - JSONEncoder subclass
        - Callable accepting arbitrary arguments and returning an encoded object
    :param Unpack[dict] kwargs: keyword arguments used to pass the Custom encoder (`cls`).

    :raises ValueError:
        If a filepath in `items_by_relpath` is absolute or escapes the staging directory,
        or if the archive extension is unsupported.
    :return: Path to the created archive file, or `None` if no items were dumped and `dump_if_empty` is `False`.
    """

    path = _get_path(path)

    def worker(root_dir, /):
        for relpath, iterable in data:
            file_abspath = _get_archive_member_path(root_dir, relpath)
            file_dirpath = os.path.dirname(file_abspath)
            os.makedirs(file_dirpath, exist_ok=True)
            yield (file_abspath, iterable)

    # Validate the archive format before proceeding to dump.
    arc_fmt = _get_archive_format(path)
    archive = _del_archive_extension(path)
    # Dump the items to a temporary directory.
    with tempfile.TemporaryDirectory() as tmpdir:
        dump_fork(
            worker(tmpdir),
            opener=opener,
            text_mode=text_mode,
            dump_if_empty=dump_if_empty,
            max_open_files=max_open_files,
            cls=cls,
            **kwargs,
        )
        if dump_if_empty or os.listdir(tmpdir):
            # Create the archive from the temporary directory.
            return shutil.make_archive(archive, arc_fmt, root_dir=tmpdir, logger=_logger)
        else:
            return None


# ---------------------------------- Command-line interface ----------------------------------

# Exit codes:
#   0 -> success, all records valid
#   1 -> one or more invalid JSON records were encountered
#   2 -> invalid command-line usage or input/output configuration error (argparse default)
#   3 -> unexpected I/O, filesystem, archive, compression, or runtime error
_EXIT_OK = 0
_EXIT_INVALID_RECORD = 1
_EXIT_RUNTIME_ERROR = 3

_cli_archive_probe_size = 512


def _get_version():
    """Return the installed package version, or "unknown" when not available."""

    try:
        import importlib.metadata

        return importlib.metadata.version("py-jsonl")
    except Exception:
        return "unknown"


class _BrokenRecordReporter:
    """Report and count broken records, optionally writing them to a rejects stream."""

    def __init__(self):
        self.count = 0
        self.rejects = None

    def __call__(self, error):
        self.count += 1
        location = _member_suffix(error.member)
        print("jsonl: Broken line at {}{}: {}".format(error.line_number, location, error.original), file=sys.stderr)
        if self.rejects is not None:
            self.rejects.write(_default_encode(_reject_entry(error)))
            self.rejects.write("\n")


def _reject_entry(error, /):
    """Return the JSON-serializable diagnostic entry for a rejected line."""

    entry = {"source": error.source, "member": error.member, "line_number": error.line_number}
    raw_line = error.raw_line
    if isinstance(raw_line, bytes):
        try:
            raw_line = raw_line.decode(_utf_8)
        except UnicodeDecodeError:
            entry["raw_line_base64"] = base64.b64encode(raw_line).decode("ascii")
            raw_line = None
    entry["raw_line"] = raw_line
    cause = error.original.__cause__ or error.original
    entry["error_type"] = type(cause).__name__
    entry["error"] = str(error.original)
    return entry


def _cli_archive_records(file, broken, pattern, on_error, /, *, skip_empty=False):
    """Yield records from archive members and report when no member matches."""

    found = False
    for _name, items in load_archive(
        file, pattern=pattern, broken=broken, skip_empty=skip_empty, on_error=on_error,
    ):
        found = True
        yield from items
    if not found:
        if pattern is None:
            raise ValueError("no archive members matched the recognized JSON Lines suffixes")
        raise ValueError("no archive members matched pattern {!r}".format(pattern))


def _cli_staged_archive_records(source, prefix, broken, pattern, on_error, /, *, skip_empty=False):
    """Stage a remote archive once, then yield records from its selected members."""

    # Cleaned up in `finally`, as in `load_archive`.
    tmp = tempfile.TemporaryDirectory()
    try:
        archive = os.path.join(tmp.name, "archive")
        _copy_stream_to_file(source, archive, prefix=prefix)
        yield from _cli_archive_records(archive, broken, pattern, on_error, skip_empty=skip_empty)
    finally:
        tmp.cleanup()


def _cli_remote_records(infile, broken, member, on_error, /, *, skip_empty=False):
    """Detect and stream remote JSONL, or stage a detected remote archive once."""

    with urllib.request.urlopen(infile) as response:
        encoding = _get_response_encoding(response)
        prefix = _read_prefix(response, _cli_archive_probe_size)

        if member is not None or _is_archive_prefix(prefix):
            yield from _cli_staged_archive_records(response, prefix, broken, member, on_error, skip_empty=skip_empty)
            return

        extension = _extension_from_magic(prefix)
        if extension is None:
            stream = _PrefixedReader(prefix, response)
            yield from _load_stream(
                stream,
                broken,
                encoding=encoding,
                skip_empty=skip_empty,
                on_error=on_error,
                source=infile,
            )
            return

        cached_response = _CachingReader(_PrefixedReader(prefix, response))
        with _decompress_stream(cached_response, extension=extension) as decompressed:
            decompressed_prefix = _read_prefix(decompressed, _cli_archive_probe_size)
            if _is_archive_prefix(decompressed_prefix):
                yield from _cli_staged_archive_records(
                    response,
                    bytes(cached_response.cache),
                    broken,
                    None,
                    on_error,
                    skip_empty=skip_empty,
                )
                return

            stream = io.BufferedReader(_PrefixedReader(decompressed_prefix, decompressed))
            yield from _load_stream(
                stream,
                broken,
                encoding=encoding,
                skip_empty=skip_empty,
                on_error=on_error,
                source=infile,
            )


def _cli_records(infile, broken, member, on_error, /, *, skip_empty=False):
    """Yield decoded records from the CLI input, reusing the streaming public API."""

    if _looks_like_url(infile):
        yield from _cli_remote_records(infile, broken, member, on_error, skip_empty=skip_empty)
    elif member is not None or _is_archive_path(infile):
        yield from _cli_archive_records(infile, broken, member, on_error, skip_empty=skip_empty)
    elif infile is None or infile == "-":
        yield from load(sys.stdin.buffer, broken=broken, skip_empty=skip_empty, on_error=on_error)
    else:
        yield from load(infile, broken=broken, skip_empty=skip_empty, on_error=on_error)


def _is_special_file(path, /):
    """Return True when `path` exists and is neither a regular file nor a directory (a device or FIFO)."""

    try:
        mode = os.stat(path).st_mode
    except (OSError, ValueError):
        return False
    return not (stat.S_ISREG(mode) or stat.S_ISDIR(mode))


@contextlib.contextmanager
def _atomic_output(dest, /):
    """
    Yield a temporary path that atomically replaces `dest` on success.

    The temporary file is removed if the body raises, and the existing
    destination is left untouched until the replacement succeeds.
    """

    dest = os.path.abspath(_get_path(dest))
    if _is_special_file(dest):
        # Devices and FIFOs (e.g. /dev/null, NUL) cannot be replaced; write to them directly.
        yield dest
        return
    dest_dir = os.path.dirname(dest)

    # Same filesystem keeps os.replace() atomic; the prefix makes cleanup remnants identifiable.
    with tempfile.TemporaryDirectory(dir=dest_dir, prefix=".jsonl-tmp-") as tmp_dir:
        tmp = os.path.join(tmp_dir, os.path.basename(dest))
        yield tmp

        # Keep an existing destination's permissions. For a new destination,
        # dump() creates `tmp` normally, so the process umask is applied.
        with contextlib.suppress(FileNotFoundError):
            shutil.copymode(dest, tmp)

        os.replace(tmp, dest)  # atomically publish only after successful completion


def _cli_write(records, outfile, encoder_kwargs, /):
    """Write records to stdout (streaming) or atomically to an output file."""

    if outfile is None:
        # Emit UTF-8 regardless of the platform's console/locale encoding so the
        # default non-ASCII output cannot raise UnicodeEncodeError (e.g. a Windows
        # cp1252 console). File output is already written as UTF-8 by `dump`.
        with contextlib.suppress(AttributeError, ValueError, OSError):
            sys.stdout.reconfigure(encoding="utf-8")
        dump(records, sys.stdout, **encoder_kwargs)
    else:
        with _atomic_output(outfile) as tmp:
            dump(records, tmp, **encoder_kwargs)


def _cli_run(args, infile, outfile, broken, encoder_kwargs, reporter, /):
    """Stream input to output; the rejects file is published only if the run completes."""

    with contextlib.ExitStack() as stack:
        if args.rejects is not None:
            rejects_tmp = stack.enter_context(_atomic_output(args.rejects))
            reporter.rejects = stack.enter_context(_xopen(rejects_tmp, mode="wt"))
        records = _cli_records(infile, broken, args.member, reporter, skip_empty=args.skip_empty)
        if args.split is None:
            _cli_write(records, outfile, encoder_kwargs)
        else:
            _cli_split(records, infile, outfile, args.split, encoder_kwargs, rejects=args.rejects)


def _cli_split(records, infile, output, records_per_file, encoder_kwargs, /, *, rejects=None):
    """Write streamed records to sequential files using the existing multipath writer."""

    def split_path():
        directory, name = os.path.split(output)
        for suffix in sorted(_default_archive_member_suffixes, key=len, reverse=True):
            if name.endswith(suffix):
                return directory, name[: -len(suffix)], suffix
        name, suffix = os.path.splitext(name)
        return directory, name, suffix

    def grouper():
        source_iter = iter(records)
        while True:
            batch_iter = itertools.islice(source_iter, records_per_file)
            try:
                first = next(batch_iter)
            except StopIteration:
                return
            yield itertools.chain((first,), batch_iter)

    def paths():
        directory, name, suffix = split_path()
        for index, batch in enumerate(grouper()):
            path = os.path.join(directory, "{}-{:05}{}".format(name, index, suffix))
            if _cli_same_file(infile, path):
                raise ValueError("input and split output must not refer to the same file")
            if _cli_same_file(rejects, path):
                raise ValueError("--rejects and split output must not refer to the same file")
            yield path, batch

    dump_fork(paths(), max_open_files=1, **encoder_kwargs)


def _redirect_stdout_to_devnull():
    """Redirect stdout's file descriptor so interpreter shutdown cannot flush a broken pipe."""

    with contextlib.suppress(AttributeError, OSError, ValueError):
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, sys.stdout.fileno())
        finally:
            os.close(devnull)


def _is_broken_stdout(exc, outfile, /):
    """Return whether an output error represents a closed stdout pipe."""

    return outfile is None and (
        isinstance(exc, BrokenPipeError) or (sys.platform == "win32" and exc.errno == errno.EINVAL)
    )


def _positive_int(value, /):
    """Parse an integer greater than zero for argparse."""

    try:
        value = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if value < 1:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return value


def _cli_same_file(infile, outfile, /):
    """Return True when the input and output paths refer to the same file."""

    if outfile is None or infile is None or infile == "-":
        return False
    try:
        if _looks_like_url(infile):
            return False
    except ValueError:
        # Let the normal input-processing path report unsupported URL schemes.
        return False
    infile = os.fspath(infile)
    outfile = os.fspath(outfile)
    if _is_special_file(infile) or _is_special_file(outfile):
        # Devices and FIFOs (e.g. NUL, /dev/stderr) may be shared safely.
        return False
    try:
        # Most accurate when both exist: compares device/inode, so it also
        # catches hardlinks and different paths aliasing the same file.
        return os.path.samefile(infile, outfile)
    except OSError:
        # `samefile` requires both paths to exist; fall back to a resolved-path
        # comparison for the common case where the output does not exist yet.
        src = os.path.normcase(os.path.realpath(infile))
        dst = os.path.normcase(os.path.realpath(outfile))
        return src == dst


def _build_parser():
    parser = argparse.ArgumentParser(
        prog="jsonl",
        description="Stream, convert, compress, validate, and split JSON Lines data.",
    )
    parser.add_argument(
        "infile",
        nargs="?",
        default="-",
        help="input JSON Lines file, archive (zip or tar), or URL; reads from stdin when omitted or '-'",
    )
    parser.add_argument(
        "outfile",
        nargs="?",
        default=None,
        help="output file; writes to stdout when omitted (compression is chosen from the extension)",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="write records using the most compact representation",
    )
    parser.add_argument(
        "--sort-keys",
        dest="sort_keys",
        action="store_true",
        help="sort object keys alphabetically in the output",
    )
    parser.add_argument(
        "--ascii",
        dest="ensure_ascii",
        action="store_true",
        help="escape non-ASCII characters as \\uXXXX (default: emit raw UTF-8)",
    )
    parser.add_argument(
        "--member",
        metavar="PATTERN",
        default=None,
        help="select JSON Lines members from a supported archive (zip/tar) using a shell-style pattern",
    )
    parser.add_argument(
        "--broken",
        action="store_true",
        help="skip invalid JSON records instead of aborting; exits 1 if any record was skipped",
    )
    parser.add_argument(
        "--rejects",
        metavar="PATH",
        default=None,
        help="write skipped records as JSON Lines diagnostics to PATH; implies --broken",
    )
    parser.add_argument(
        "--skip-empty",
        action="store_true",
        help="skip empty or whitespace-only lines instead of treating them as invalid records",
    )
    parser.add_argument(
        "--split",
        type=_positive_int,
        metavar="N",
        help="split output into files containing at most N records",
    )
    parser.add_argument(
        "--version",
        action="version",
        version="%(prog)s (py-jsonl {})".format(_get_version()),
    )
    return parser


def main(argv=None):
    """Command-line entry point. Returns a process exit code."""

    parser = _build_parser()
    args = parser.parse_args(argv)
    infile = args.infile
    outfile = args.outfile

    # Configuration errors -> exit code 2 (argparse convention).
    if args.member is not None and (infile is None or infile == "-"):
        parser.error("--member requires an input archive file or URL, not stdin")
    if args.split is not None:
        if outfile is None:
            parser.error("--split requires an output path")
    elif _cli_same_file(infile, outfile):
        parser.error("input and output must not refer to the same file")
    if args.rejects == "-":
        parser.error("--rejects requires a file path; stdout carries the records")
    if args.rejects is not None and (_cli_same_file(infile, args.rejects) or _cli_same_file(outfile, args.rejects)):
        parser.error("--rejects must not refer to the input or output file")
    broken = args.broken or args.rejects is not None

    encoder_kwargs = {"ensure_ascii": args.ensure_ascii}
    if args.sort_keys:
        encoder_kwargs["sort_keys"] = True
    if args.compact:
        encoder_kwargs["separators"] = (",", ":")

    reporter = _BrokenRecordReporter()
    exit_code = _EXIT_OK
    try:
        _cli_run(args, infile, outfile, broken, encoder_kwargs, reporter)
    except RecordError:
        # Strict-mode broken line; the reporter already described it.
        exit_code = _EXIT_INVALID_RECORD
    except UnicodeDecodeError as exc:
        # Input in a non-UTF-8 charset, decoded outside the loader.
        print("jsonl: error: {}".format(exc), file=sys.stderr)
        exit_code = _EXIT_INVALID_RECORD
    except OSError as exc:
        # A downstream consumer closed early (e.g. `jsonl big.jsonl | head`).
        # Windows can report a closed stdout pipe as EINVAL rather than BrokenPipeError.
        if _is_broken_stdout(exc, outfile):
            _redirect_stdout_to_devnull()
            return _EXIT_RUNTIME_ERROR
        print("jsonl: error: {}".format(exc), file=sys.stderr)
        exit_code = _EXIT_RUNTIME_ERROR
    except Exception as exc:
        print("jsonl: error: {}".format(exc), file=sys.stderr)
        exit_code = _EXIT_RUNTIME_ERROR

    if outfile is None:
        try:
            sys.stdout.flush()
        except OSError as exc:
            if _is_broken_stdout(exc, outfile):
                _redirect_stdout_to_devnull()
            else:
                print("jsonl: error: {}".format(exc), file=sys.stderr)
            return _EXIT_RUNTIME_ERROR

    if exit_code == _EXIT_OK and broken and reporter.count:
        return _EXIT_INVALID_RECORD
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
