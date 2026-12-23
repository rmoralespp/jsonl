# Installation

## Requirements

- **Python 3.8** or higher
- No external dependencies — **jsonl** uses only the Python standard library

## Install

With [uv](https://docs.astral.sh/uv/) (recommended):

```bash
uv add py-jsonl
```

Or with pip:

```bash
pip install py-jsonl
```

To upgrade to the latest version:

```bash
uv add py-jsonl --upgrade
# or
pip install py-jsonl --upgrade
```

## Software Bill of Materials (SBOM)

Each GitHub release also attaches a Sigstore-signed
[CycloneDX](https://cyclonedx.org/) SBOM named
`py_jsonl-<version>.cdx.json`. It inventories the runtime contents of the
built distribution. Since **jsonl** has no third-party runtime dependencies,
the SBOM records the package itself and its dependency-free runtime footprint.
The SBOM's `*.sigstore.json` bundle can be verified with the same Sigstore
command shown above.
