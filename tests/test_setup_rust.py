"""Regression tests for actions/setup-rust/action.yml Windows unzip fallback."""

from __future__ import annotations

import os
import pathlib
import stat
import subprocess
import tempfile
import textwrap
import unittest
import zipfile

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SETUP_RUST_PATH = REPO_ROOT / "actions" / "setup-rust" / "action.yml"


def _extract_unzip_shim() -> str:
    text = SETUP_RUST_PATH.read_text(encoding="utf-8")
    marker_start = 'cat <<\'EOF\' > "$shim_dir/unzip"\n'
    start = text.index(marker_start) + len(marker_start)
    # Find the dedented EOF closing line inside the YAML block scalar.
    lines = text[start:].splitlines(keepends=True)
    body: list[str] = []
    for line in lines:
        if line.strip() == "EOF":
            break
        body.append(line)
    else:
        raise AssertionError("Closing EOF for unzip shim not found in setup-rust/action.yml")
    return textwrap.dedent("".join(body))


class SetupRustWindowsUnzipTests(unittest.TestCase):
    def test_step_order_and_condition(self) -> None:
        text = SETUP_RUST_PATH.read_text(encoding="utf-8")
        unzip_step = "    - name: Ensure unzip is available on Windows for install-action"
        install_step = "    - name: Install prebuilt cargo tools"
        unzip_idx = text.index(unzip_step)
        install_idx = text.index(install_step)
        self.assertLess(unzip_idx, install_idx)
        segment = text[unzip_idx:install_idx]
        self.assertIn("if: runner.os == 'Windows' && inputs.tools != ''", segment)
        self.assertIn("shell: bash", segment)

    def test_shim_parses_flags_and_extracts_extensionless_archive(self) -> None:
        shim_src = _extract_unzip_shim()
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            fake_bin = root / "bin"
            fake_bin.mkdir()

            shim_path = fake_bin / "unzip"
            shim_path.write_text(shim_src, encoding="utf-8")
            shim_path.chmod(shim_path.stat().st_mode | stat.S_IXUSR)

            # Verify valid bash syntax before running.
            chk = subprocess.run(["bash", "-n", str(shim_path)], capture_output=True, text=True)
            self.assertEqual(chk.returncode, 0, msg=chk.stderr)

            # Mock cygpath (returns resolved absolute path) and pwsh (extracts via Python zipfile).
            cygpath_mock = fake_bin / "cygpath"
            cygpath_mock.write_text(
                "#!/usr/bin/env python3\n"
                "import os, sys\n"
                "args = [a for a in sys.argv[1:] if a != '--']\n"
                "path = args[-1]\n"
                "print(os.path.abspath(path))\n",
                encoding="utf-8",
            )
            cygpath_mock.chmod(cygpath_mock.stat().st_mode | stat.S_IXUSR)

            pwsh_mock = fake_bin / "pwsh"
            pwsh_mock.write_text(
                "#!/usr/bin/env python3\n"
                "import os, sys, zipfile\n"
                "assert os.environ.get('MSYS2_ARG_CONV_EXCL') == '*'\n"
                "assert '-NoProfile' in sys.argv and '-NonInteractive' in sys.argv\n"
                "src = os.environ['UNZIP_SRC']\n"
                "dst = os.environ['UNZIP_DST']\n"
                "with zipfile.ZipFile(src, 'r') as zf:\n"
                "    zf.extractall(dst)\n",
                encoding="utf-8",
            )
            pwsh_mock.chmod(pwsh_mock.stat().st_mode | stat.S_IXUSR)

            work = root / "work"
            work.mkdir()
            # Mirror taiki-e/install-action: archive is named "tmp" without a .zip suffix.
            archive = work / "tmp"
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("cargo-auditable.exe", b"MZ-test-binary")

            env = os.environ.copy()
            env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"

            # 1) `unzip -q tmp` into CWD
            res = subprocess.run([str(shim_path), "-q", "tmp"], cwd=work, env=env, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertEqual((work / "cargo-auditable.exe").read_bytes(), b"MZ-test-binary")

            # 2) `unzip -qo tmp -d out` into nested destination
            out_dir = work / "out" / "nested"
            res2 = subprocess.run(
                [str(shim_path), "-qo", "tmp", "-d", str(out_dir)],
                cwd=work,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res2.returncode, 0, msg=res2.stderr)
            self.assertEqual((out_dir / "cargo-auditable.exe").read_bytes(), b"MZ-test-binary")

            # 3) Unsupported flags fail closed
            res_bad = subprocess.run([str(shim_path), "-l", "tmp"], cwd=work, env=env, capture_output=True, text=True)
            self.assertNotEqual(res_bad.returncode, 0)

            # 4) Member filters fail closed
            res_mem = subprocess.run(
                [str(shim_path), "-q", "tmp", "cargo-auditable.exe"],
                cwd=work,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(res_mem.returncode, 0)

            # 5) Missing archive fails closed
            res_miss = subprocess.run([str(shim_path), "-q", "nope"], cwd=work, env=env, capture_output=True, text=True)
            self.assertNotEqual(res_miss.returncode, 0)


if __name__ == "__main__":
    unittest.main()
