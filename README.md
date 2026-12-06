# Shared CI/CD (`myelum/ci`)

Reusable GitHub Actions workflows and composite actions for the Myelum suite (`navo`, `vane`, `engram`, `engram-lens`, `engram-reflex`, and `myelum-ingest`).

Callers pin every workflow and action to a full 40-char commit SHA (Dependabot keeps upstream SHAs updated).

## Contents

| Path | Type | What it proves |
| --- | --- | --- |
| `.github/workflows/rust-windows-check.yml` | Reusable workflow | Parallel Windows `clippy -D warnings`, build-once `cargo nextest archive`, `N` hash-partitioned Windows test shards, allowlisted `.github/scripts/*.ps1` pre-archive hook, optional targeted `-p` mode on non-`main` branches, optional release preview artifact |
| `.github/workflows/rust-linux-gate.yml` | Reusable workflow | Linux `fmt`, `clippy`, `taplo` (if `taplo.toml`), `typos` (if `typos.toml`), `cargo deny` (if `deny.toml`), `cargo audit`, `nextest`, doc-tests — or `cargo xtask gate [--coverage]` (`linux-deps: false` by default) |
| `.github/workflows/rust-windows-release.yml` | Reusable workflow | `main`-only & semver tag/SHA guard, mandatory green-CI or `full-checks` gate, `cargo auditable` release build, `cargo audit bin`, PDB zip + `SHA256SUMS.txt`, optional `actions/attest-build-provenance` (`attest: true` default), environment-gated publish, opt-in prefix-scoped release pruning (`keep-releases: 0` default) |
| `.github/workflows/rust-cli-release.yml` | Reusable workflow | `main` or `vX.Y.Z` tag/SHA guard, mandatory green-CI gate (`require-green-workflow: ci.yml`), matrix CLI builds (`x86_64-unknown-linux-gnu`, optional `aarch64-unknown-linux-gnu`, `x86_64-pc-windows-msvc`), `cargo auditable` + `cargo audit bin`, `SHA256SUMS.txt`, optional `actions/attest-build-provenance` (`attest: true` default), environment-gated GitHub Release publish |
| `.github/workflows/hygiene-gate.yml` | Reusable workflow | Fast Linux check verifying commit author/committer identity, scanning both commit-range diffs and final tracked tree for private key blocks and personal OS/homelab paths, and optional `check-plans` internal-doc guard |
| `.github/workflows/ci.yml` | Self-check workflow | Runs pinned `actionlint`, structurally verifies 40-SHA pinning across `.yml`/`.yaml` files via `yaml.safe_load`, and dogfoods `hygiene-gate.yml` |
| `actions/setup-rust/action.yml` | Composite action | Resolves toolchain (input or `rust-toolchain.toml`, exporting `RUSTUP_TOOLCHAIN` when explicitly set), exports `CARGO_INCREMENTAL=0`, installs optional targets/components, optionally configures bundled `rust-lld` as `lld-link` on Windows or desktop libs on Linux, restores/saves shared `Swatinem/rust-cache`, installs prebuilt tools via `taiki-e/install-action` |

## Cache & Sharding Design

- **Warm caches under the 10 GB repo limit:** All workflows use `Swatinem/rust-cache` with explicit `shared-key` pools (`win-clippy`, `win-test`, `win-release`, `linux-gate`, `cli-release-<target>`) and `save-if: ${{ github.ref == 'refs/heads/main' }}`. Feature and `ci/*` branches restore `main`'s warm caches without writing duplicate entries.
- **Cheaper compiles:** `CARGO_INCREMENTAL=0`, bundled `rust-lld` invoked as `lld-link` on Windows debug/test builds (preserving `.cargo/config.toml` `rustflags`), and `[profile.dev.package."*"] debug = 0` + `[profile.test.package."*"] debug = 0` in desktop app `Cargo.toml` files.
- **Build-once, shard-many:** `build` compiles test binaries once via `cargo nextest archive` and uploads `.tar.zst` with `compression-level: 0` and `retention-days: 1`. Each `test` shard extracts with `--extract-to . --extract-overwrite --workspace-remap .` and runs `--partition hash:k/N`. Tests that invoke `rustc` or read `.rlib`s run in `build` via `build-host-tests-expr` and are excluded on shards.
- **Targeted runs:** `packages: "crate-a crate-b"` runs clippy and nextest inline on 2 runners (no archive transfer, no shard fan-out). Rejected on `refs/heads/main` so `main` always proves the full workspace.

## Adopting in a Myelum Repo

Replace `<SHA>` with the full 40-char commit SHA of `myelum/ci`.

### Desktop apps (`navo`, `vane`)

```yaml
name: windows-quick
on:
  push: { branches: [main] }
  pull_request:
  workflow_dispatch:
    inputs:
      packages: { type: string, default: "" }
      shards: { type: number, default: 4 }
permissions: { contents: read }
concurrency: { group: "quick-${{ github.ref }}", cancel-in-progress: true }
jobs:
  check:
    uses: myelum/ci/.github/workflows/rust-windows-check.yml@<SHA>
    with:
      packages: ${{ inputs.packages || '' }}
      shards: ${{ inputs.shards || 4 }}
      pre-archive-script: ".github/scripts/fetch-pdfium.ps1"
      pre-archive-args: '["-Destination","target/debug"]'
      build-host-tests-expr: "package(xtask) | (package(navo-bench) & test(privacy::api_tests))"
      extra-env-json: '{"NAVO_EXPECT_PDFIUM":"1","PDFIUM_TAG":"chromium/8125","PDFIUM_SHA256":"9a964261760cff52570aabf038ab346d3a5034dd8b30d0d5fe8861235d356b8b"}'
```

For Linux desktop checks (`navo`, `vane`), call `myelum/ci/.github/workflows/rust-linux-gate.yml@<SHA>` with `linux-deps: true`.

### Rust CLIs (`engram`, `engram-lens`, `engram-reflex`, `myelum-ingest`)

- **Gate:** call `myelum/ci/.github/workflows/rust-linux-gate.yml@<SHA>` (defaults to `linux-deps: false`, runs `fmt`, `clippy`, `deny`, `audit`, `nextest`, doc-tests).
- **Hygiene:** call `myelum/ci/.github/workflows/hygiene-gate.yml@<SHA>` with `check-plans: true` on public repos.
- **Release:** call `myelum/ci/.github/workflows/rust-cli-release.yml@<SHA>` with `binary-name: engram`, `require-green-workflow: ci.yml`, and `targets: '["x86_64-unknown-linux-gnu","aarch64-unknown-linux-gnu"]'` (set `attest: false` on private repos without artifact attestations).

## Supply-Chain Defaults

- All third-party actions pinned to full 40-char commit SHAs (structurally enforced in `ci.yml` via `yaml.safe_load`).
- Zero dynamic shell evaluation: pre-archive hooks only execute allowlisted `.github/scripts/*.ps1` files via PowerShell splatting with validated argument tokens.
- Hardened `GITHUB_ENV` exports: `extra-env-json` permits only explicit non-execution app/test keys (`NAVO_*`, `VANE_*`, `ENGRAM_*`, `MYELUM_*`, `PDFIUM_*`, `NEXTEST_*`, `RUST_LOG`, `RUST_BACKTRACE`), rejects CR/LF/NUL values, and writes with cryptographic random heredoc delimiters.
- Mandatory green CI gate before publishing releases, peeled remote tag SHA verification, and opt-in prefix-scoped release pruning (`keep-releases: 0` default).
- Least-privilege `permissions:` per job (`contents: read` by default; `id-token: write` + `attestations: write` only on release build; `contents: write` only on `publish`).
- Automatic `cargo deny check` whenever `deny.toml` is present, plus `cargo auditable` + `cargo audit bin` on release executables.

## License

Licensed under either of [Apache License, Version 2.0](LICENSE-APACHE) or [MIT license](LICENSE-MIT) at your option.
