"""Compile and test the native core and CLI with the user's own Sakust checkout."""

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from win_resources import apply_cli_resources

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "sakust-src"


def build():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path, help="Directory containing the sakust Python package")
    parser.add_argument("--output", type=Path, default=ROOT / "build" / "dist", help="CLI destination")
    parser.add_argument("--demo", action="store_true", help="Recompile the read-only sample as well")
    args = parser.parse_args()
    compiler = args.compiler.resolve(strict=True)
    if sys.platform != "win32" or not (compiler / "sakust").is_dir():
        parser.error("Нужны Windows и папка исходников компилятора Sakust.")
    args.output.mkdir(parents=True, exist_ok=True)

    def run(*params):
        subprocess.run([sys.executable, "-X", "utf8", "-m", "sakust", *params], cwd=compiler, check=True)

    link = ["--link-c", SRC / "platform.c"]
    with tempfile.TemporaryDirectory(prefix="SakaBuild-") as tmp:
        stage = Path(tmp)
        for module in ("scan", "fileops", "stringindex"):
            run("test", *(link if module != "stringindex" else []), SRC / (module + ".sak"))
        run(
            "lib",
            SRC / "neoncore.sak",
            *link,
            "--name",
            "neoncore",
            "--export",
            "inspect",
            "--export",
            "locate",
            "--export",
            "compare",
            "--python",
            "-o",
            stage / "neoncore.dll",
        )
        run("build", SRC / "sakacli.sak", *link, "-o", stage / "SakaCLI.exe")
        apply_cli_resources(stage / "SakaCLI.exe")
        if args.demo:
            run("build", SRC / "demo.sak", "-o", stage / "demo.exe")
            shutil.copyfile(stage / "demo.exe", ROOT / "demo.sample")
        for suffix in (".py", ".h", ".dll", ".lib"):
            shutil.copy2(stage / ("neoncore" + suffix), ROOT)
        shutil.copy2(stage / "SakaCLI.exe", args.output)
    print(ROOT / "neoncore.dll")
    print(args.output.resolve() / "SakaCLI.exe")


if __name__ == "__main__":
    build()
