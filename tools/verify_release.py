"""Build distributions and verify a fresh installation using locked registry hashes.

Run with Python 3.14 and uv >= 0.11.29. No workspace/editable imports are used by
installed_smoke.py. A supplied offline wheelhouse must contain original artifacts.
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path


def execute(arguments: list[str], *, cwd: Path, env: dict[str, str]) -> None:
    print("Running:", " ".join(arguments), flush=True)
    # Arguments are a fixed list built in this file; no shell is involved.
    subprocess.run(arguments, cwd=cwd, env=env, check=True, timeout=300)  # noqa: S603


def verify_no_third_party_notices(archives: list[Path]) -> None:
    """Fail if a built artifact ships a third-party notice file."""
    for archive in archives:
        if archive.suffix == ".whl":
            with zipfile.ZipFile(archive) as wheel:
                names = wheel.namelist()
        else:
            with tarfile.open(archive) as source:
                names = source.getnames()
        for name in names:
            if "NOTICE" in Path(name).name.upper():
                raise RuntimeError(f"{archive.name} contains a notice file: {name}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uv", default="uv", help="uv executable")
    parser.add_argument("--python", default=sys.executable, help="Python 3.14+ interpreter")
    parser.add_argument(
        "--wheelhouse", type=Path, help="Original dependency wheels for offline use"
    )
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--output", type=Path, help="New output directory for artifacts and report")
    options = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    output = (
        options.output.resolve()
        if options.output
        else Path(tempfile.mkdtemp(prefix="stateway-release-"))
    )
    if options.output:
        output.mkdir(parents=True, exist_ok=False)
    # Avoid retaining gateway credentials and project-specific Python paths in subprocesses.
    env = {
        key: value
        for key, value in os.environ.items()
        if key
        in {
            "PATH",
            "HOME",
            "TMPDIR",
            "LANG",
            "LC_ALL",
            "SYSTEMROOT",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
        }
    }
    env["UV_CACHE_DIR"] = str(output / "cache")
    env["UV_PYTHON_DOWNLOADS"] = "never"
    uv = shutil.which(options.uv)
    if uv is None:
        raise SystemExit("uv was not found; use --uv to select uv >= 0.11.29")
    indexes = ["--offline"] if options.offline else []
    if options.wheelhouse:
        indexes.extend(["--find-links", str(options.wheelhouse.resolve())])
        if options.offline:
            indexes.append("--no-index")
    report: dict[str, object] = {"status": "running", "python": options.python}
    manifests = sorted((root / "packages").glob("*/pyproject.toml"))
    if not manifests:
        output.mkdir(parents=True, exist_ok=True)
        report["status"] = "passed"
        report["artifacts"] = []
        (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
        print("No workspace packages to build; nothing to verify.", flush=True)
        return
    print("Release artifacts and report:", output, flush=True)
    try:
        execute([uv, "--version"], cwd=root, env=env)
        execute(
            [
                uv,
                "build",
                "--all-packages",
                "--out-dir",
                str(output / "dist"),
                "--python",
                options.python,
                *indexes,
            ],
            cwd=root,
            env=env,
        )
        wheels = sorted((output / "dist").glob("*.whl"))
        sdists = sorted((output / "dist").glob("*.tar.gz"))
        expected = len(manifests)
        if len(wheels) != expected or len(sdists) != expected:
            raise RuntimeError(
                f"Expected one wheel and source distribution for each of {expected} packages"
            )
        verify_no_third_party_notices([*wheels, *sdists])
        requirements = output / "requirements.txt"
        execute(
            [
                uv,
                "export",
                "--locked",
                "--no-dev",
                "--no-emit-workspace",
                "--no-editable",
                "--format",
                "requirements.txt",
                "--output-file",
                str(requirements),
                *(["--offline"] if options.offline else []),
            ],
            cwd=root,
            env=env,
        )
        with requirements.open("a", encoding="utf-8") as stream:
            for wheel in wheels:
                with wheel.open("rb") as artifact:
                    digest = hashlib.file_digest(artifact, "sha256").hexdigest()
                stream.write(f"\n{wheel.as_uri()} --hash=sha256:{digest}\n")
        environment = output / "venv"
        execute([uv, "venv", str(environment), "--python", options.python], cwd=output, env=env)
        python = environment / "bin/python"
        execute(
            [
                uv,
                "pip",
                "install",
                "--python",
                str(python),
                "--require-hashes",
                "--only-binary",
                ":all:",
                "--requirements",
                str(requirements),
                *indexes,
            ],
            cwd=output,
            env=env,
        )
        execute([uv, "pip", "check", "--python", str(python)], cwd=output, env=env)
        env["PATH"] = str(environment / "bin") + os.pathsep + env.get("PATH", "")
        packages = [
            tomllib.loads(path.read_text(encoding="utf-8"))["project"]["name"].replace("-", "_")
            for path in manifests
        ]
        execute(
            [str(python), "-I", str(root / "tools/installed_smoke.py"), *packages],
            cwd=output,
            env=env,
        )
        report["status"] = "passed"
        report["artifacts"] = [item.name for item in (*wheels, *sdists)]
    except (subprocess.SubprocessError, OSError, RuntimeError) as error:
        report["status"] = "failed"
        report["error_type"] = type(error).__name__
        raise
    finally:
        (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
