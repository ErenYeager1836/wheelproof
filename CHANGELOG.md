# Changelog

## 0.1.0 (unreleased)

- PEP 517 backend `wheelproof.backend` that wraps another backend and adds
  `wheelproof.json` and a CycloneDX 1.6 SBOM (`sboms/wheelproof.cdx.json`) to
  each wheel's `.dist-info`.
- sdists carry `wheelproof-source.json` so wheels built from them keep the
  source commit.
- Build-directory path remapping for C, C++ and Rust (`remap-paths`).
- `wheelproof inspect`, `wheelproof diff`, `wheelproof rebuild`.
