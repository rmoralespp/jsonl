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

## Verify release signatures

GitHub releases attach the wheel and source distribution together with their
[Sigstore](https://www.sigstore.dev/) signature bundles (`*.sigstore.json`).
The distributions are also published to PyPI using
[Trusted Publishing](https://docs.pypi.org/trusted-publishers/) and carry
[PEP 740 attestations](https://docs.pypi.org/attestations/).

To verify that a downloaded wheel was signed by this repository's release
workflow, install the Sigstore client and run:

```bash
python -m pip install sigstore
python -m sigstore verify github --repository rmoralespp/jsonl \
    py_jsonl-<version>-py3-none-any.whl
```

Replace `<version>` with the downloaded release version. The same command can
be used with the source distribution. See the
[Sigstore Python documentation](https://docs.sigstore.dev/language_clients/python/)
for verification details.

## Software Bill of Materials (SBOM)

Each GitHub release also attaches a Sigstore-signed
[CycloneDX](https://cyclonedx.org/) SBOM named
`py_jsonl-<version>.cdx.json`. It inventories the runtime contents of the
built distribution. Since **jsonl** has no third-party runtime dependencies,
the SBOM records the package itself and its dependency-free runtime footprint.
The SBOM's `*.sigstore.json` bundle can be verified with the same Sigstore
command shown above.
