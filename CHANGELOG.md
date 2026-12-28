## Releases

### Unreleased

- **Added:** Public `RecordError` exception and `on_error` callback for `load`, `loads`, `loader`, and `load_archive`. In strict mode, a line that fails to decode now raises `RecordError` (a `ValueError` subclass) carrying the raw line, the physical line number, the source, and the archive member, with the classified `RecordDecodeError` attached as `original` and chained as `__cause__` (the concrete parser exception remains chained from `RecordDecodeError`); in broken mode, the same object is passed to `on_error` for every broken line. Strict mode no longer raises the decoder exception (e.g. `json.JSONDecodeError`) directly: catch `RecordError` (or `ValueError`) instead, and use its `original` attribute to access the decoder exception.
- **Added:** `skip_empty` option for `load`, `loads`, `loader`, and `load_archive`, plus a `--skip-empty` CLI flag, to ignore empty or whitespace-only lines instead of treating them as broken lines. Skipped lines still count toward line numbers, so reported line numbers keep matching the input file.
- **Added:** Public `RecordDecodeError` exception to explicitly classify malformed records: it is the only decoder exception wrapped in `RecordError`; the built-in JSON decoder's parse failures are translated to it, and custom decoders can raise it to mark invalid records.
- **Changed:** Broken-line classification is now based on `RecordDecodeError` instead of any decoder `ValueError`: only the built-in JSON decoder's parse errors, and invalid UTF-8 errors from binary sources, are translated to `RecordDecodeError` and keep counting as broken lines. Decoders passed via `cls` (`orjson`, `msgspec`, `rapidjson`, …) are not translated automatically: their native errors now propagate untouched, including when `broken=True`, unless the decoder raises `RecordDecodeError` itself (wrap your decoder to raise it if you relied on the previous automatic recovery). Plain `ValueError` and other unexpected decoder exceptions likewise propagate untouched.
- **Fixed:** `load`, `loads`, `loader`, and `load_archive` now strip a leading UTF-8 byte order mark (BOM) and tolerate at most one leading JSON Text Sequences record separator (RFC 7464, `0x1E`) per line, so files produced by tools that emit them no longer fail to parse.

### v1.5.5 (2026-12-23)

- **Security:** Restrict remote input URLs to HTTP and HTTPS, rejecting other schemes (including `file://`) before calling `urllib.request.urlopen`.
- **Security:** Generate a reproducible CycloneDX SBOM for each release, sign it with Sigstore, and attach both the SBOM and its signature bundle to the GitHub Release.
- **Security:** Publish releases to PyPI using Trusted Publishing (OIDC) with PEP 740 attestations, and sign wheel/sdist artifacts with Sigstore; attach signature bundles to GitHub Releases. Split release and documentation jobs with least-privilege permissions and document signature verification.

### v1.5.4 (2026-10-19)

- **Added**: CI - Test against all supported Python versions
- **Added**: Support for Python 3.15
- **Fixed**: Tar archive loading on Python 3.8-3.11

### v1.5.3 (2026-09-25)

- **Added:** `open_stream` exposes local paths, URLs, and binary file-like objects as
  decompressed binary streams for incremental consumers; `load` reuses the same source-opening and decompression path.
- **Fixed:** Test warnings

### v1.5.2 (2026-09-9)

- **Added:** The CLI supports sequential record-count splitting with `--split N INPUT OUTPUT`.
- **Added:** `load_archive` and the CLI now auto-discover `.jsonl` and `.ndjson` archive
  members, including supported compressed variants. Explicit member patterns remain unchanged.
- **Breaking Change:** `dump_fork` and `dump_archive` now limit open destination files to 64 by default. When the limit is reached, destinations are closed and reopened in append mode (`at`/`ab`). Custom `opener` functions must support append mode for destinations that may be reopened; pass `max_open_files=None` to retain the previous unbounded behavior.
- **Fixed:** Auto-detect archives from remote URLs in the CLI without `--member`

### v1.5.1 (2026-09-08)

- **Fixed:** `dump_archive` rejects archive member paths that escape the staging directory.
- **Fixed:** `dump_archive` supports archive filenames containing multiple dots.
- **Fixed:** `load` detects compressed data consistently for paths, URLs, and binary file-like objects.
- **Fixed:** File APIs consistently reject ambiguous `bytes` paths with a clear error.

### v1.5.0 (2026-09-07)

- **Added:** `jsonl` CLI with a `json`-style interface: stdin/stdout streaming, automatic
  compression, URLs, archive member auto-discovery and `--broken` record handling with well-defined exit codes.

### v1.4.2 (2026-08-04)

- **Added:** `loads` - Deserialize a JSON Lines formatted string into an object iterator.
- **Added:** More tests to cover 100% of the codebase.
- **Added:** CONTRIBUTING.md
- **Changed:** Documentation - rewrite README and documentation for clarity and consistency
- **Changed:** Documentation - Remove redundant sections and fix code examples
- **Fixed:** warnings in CI/CD workflows

### v1.4.1 (2026-07-23)

- **Fixed:** `json.JSONEncoder`/`json.JSONDecoder` is not callable

### v1.4.0 (2026-06-19)

- **Breaking Change:** Increase similarity with Python standard library json module behavior:
  1. Now `load` and `load_archive` accept `cls` and `**kwargs` for custom decoding instead of `json_loads` and `**json_loads_kwargs`
  2. Now `dump`, `dump_fork`, `dumps` and `dump_archive` accept `cls` and `**kwargs` for custom encoding instead of `json_dumps` and `**json_dumps_kwargs`

### v1.3.27 (2026-06-16)

- **Added:** Support for compression.zstd (Python 3.14+)

### v1.3.26 (2026-04-28)

- **Added:** More tests to cover 100% of the codebase.
- **Fixed:** `load` Use context manager to close `TextIOWrapper` stream when loading from a URL.

### v1.3.25 (2026-03-06)

- **Improved:** `load_archive` from URL no longer loads the file into RAM, reducing memory consumption. 
  Instead, the data is efficiently downloaded in chunks to a temporary file for loading.

### v1.3.24 (2026-02-26)

- **Improved:** Moved internal `_openers` variable to module level, eliminating per-call dictionary allocation.
- **Improved:** `loader` by caching `isinstance(line, bytes)` check, evaluating only once instead of per iteration.
- **Improved:** `dump_archive` worker using `os.makedirs(exist_ok=True)` to eliminate race conditions and reduce syscalls.
- **Improved:** Streamlined `dump` function by combining `isinstance(file, (str, os.PathLike))` check with `os.fspath`.
- **Improved:** Removed redundant `iter()` call and improved `_looks_like_url` code structure for better readability.

### v1.3.23 (2026-02-26)

- **Changed:** Documentation - Use `zensical` instead of `mkdocs` for documentation generation.

### v1.3.22 (2025-11-20)

- **Changed:** Documentation - Update the examples with `json.dump` and `json.load` by passing additional keyword arguments.
- **Changed:** Documentation - Add UTF-8 headers to the Python code snippets shown.
- **Changed:** Enable more `ruff` rules and pass all checks.
- **Changed:** Docstrings - Enable all `sphinx-linter` rules and pass all checks.
- **Fixed:** Tests - Delay the closing of the `http_server` fixture socket to ensure that the thread closes properly.

### v1.3.21 (2025-11-04)

- **Changed:** **CI/CD** pipelines to apply (`sphinx-linter`, `pymport`) linters.
- **Changed:** `README.md` to include badges for GitHub Tag, GitHub Alerts and others for better visibility.
- **Changed:** `pyproject.toml` to include new linters (`sphinx-linter`, `pymport`).

### v1.3.20 (2025-10-22)

- **Added:** Added: Support por Python 3.14.
- **Changed:** Update Publish to PyPI GitHub Action in the CD pipeline.

### v1.3.19 (2025-09-16)

- **Changed:** The `load_archive` and `load` functions use number detection as a fallback when the file extension is not recognized.
- **Changed**: Documentation, indicate that **No external dependencies** are required.

### v1.3.18 (2025-09-15)

- **Changed**: Replace the deprecated `urllib.request.urlretrieve` because it is legacy.

### v1.3.17 (2025-09-12)

- **Added:** The `load_archive` function now supports loading data directly from a URL.
- **Added:** Acceptance tests to check the functionality of `load_archive` and `load` with URLs from a local HTTP server.
- **Changed:** The `load` function now use internally `urllib.request.urlretrieve` to download the file from a URL to a temporary file before loading it.
- **Changed**: Documentation, show that the NDJSON specification is supported
- **Fixed**: Documentation, a note from `dump_archive.md` referencing a param with an incorrect name.

### v1.3.16 (2025-07-23)

- **Added:** The `load` function now supports loading data directly from a URL.
- **Added:** `dump_archive` and `dump_fork` now accept `pathlib.Path` objects as valid file path inputs.

### v1.3.15 (2025-07-07)

- **Improved:** Documentation for better user guidance.

### v1.3.14 (2025-07-07)

- **Added**: `dump_archive` function to dump JSON Lines files into an archive (zip or tar)
- **Changed**: Update documentation site during **CD** pipeline instead of CI pipeline
- **Changed**: Add Ruff linter integration to **CI** pipeline

### v1.3.13 (2025-06-25)

- **Added**: `load_archive` function to load JSON Lines files from an archive (zip or tar)
- **Changed**: Coverage is now 100%.
- **Changed**: Improved docstrings.
- **Changed**: Only the functions `dump`, `dumper`, `dumps`, `dump_fork`, `load`, `loader`, and `load_archive` are now
  public. Everything else is considered internal and private, intended solely for the module's internal functionality.

### v1.3.12 (2025-06-09)

- **Changed**: Manage dependencies in pyproject.toml according to **PEP735**
- **Changed**: Removed pre-commit configuration file.

### v1.3.11 (2025-05-06)

- **Changed**: Manage dependencies from `pyproject.toml` instead of `requirements.txt`.
- **Changed:** Documentation examples to improve clarity and usability of `dump_fork`.

### v1.3.10 (2025-01-09)

- **Added:** Use custom logger for better control over logging output.
- **Changed**: Update the CI trigger to avoid runs on opened pull-request.

### v1.3.9 (2024-10-17)

- **Added:** More examples added to the documentation for clarity and completeness.

### v1.3.8 (2024-10-07)

- **Improved:** Documentation enhancements to improve readability and comprehensiveness.

### v1.3.7 (2024-10-04)

- **Added:** Automatic documentation generation using `mkdocs`.
- **Added:** Enhanced error messages for log loading to aid in troubleshooting.
- **Updated:** `pyproject.toml` file to include `ruff` linting rules for code quality.

### v1.3.6 (2024-10-03)

- **Fixed:** Corrected issues with the `pyproject.toml` file configuration.

### v1.3.5 (2024-10-03)

- **Updated:** Configuration migrated to a TOML file format for better maintainability.
- **Improved:** Added support for custom serialization/deserialization. Fixed `orjson` serialization issues.

### v1.3.4 (2024-09-30)

- **Added:** New parameter to allow passing an opener when loading files.
- **Added:** Ability to read JSONLines files with broken lines for fault tolerance.
- **Changed:** Stricter argument passing enforced using `/` and `*` in function signatures.

### v1.3.3 (2024-09-20)

- **Fixed:** The `dump_fork` function now ensures that files are properly closed after writing to prevent resource
  leaks.

### v1.3.1 (2024-09-20)

- **Updated:** Revised `README.md` and code docstrings to improve consistency and clarity.
- **Improved:** Optimized `dumper` function for better performance.

### v1.3.0 (2024-09-20)

- **Improved:** Enhanced `loader` and `dumper` functions for more efficient handling of both binary and text files.
- **Added:** The `dump` function now includes a `text_mode` argument for better control over file types.

### v1.2.0 (2024-09-20)

- **Added:** Support for the `.xz` compression format.
- **Updated:** Improvements to `README.md` and code docstrings for better documentation quality.
- **Added:** Configuration for `.pre-commit-config.yaml` to enforce code standards.

### v1.1.1 (2024-08-16)

- **Improved:** Added additional examples to `README.md` for better user guidance.

### v1.1.0 (2024-08-16)

- **Added:** Support for `orjson` and `ujson` libraries as alternatives to the standard `json` library.
- **Added:** Support for gzip-compressed JSON files (`.gz` and `.gzip`), as well as bzip2-compressed files (`.bz2`).
- **Breaking Change:** API simplified by removing `dump_into` and `load_from` functions. The `dump` and `load` functions
  now handle their functionality.
