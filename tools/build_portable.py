"""Use the upstream PyAppify builder on Windows. Keep private assets outside the public archive."""
from pathlib import Path
import shutil
import subprocess
import sys

from verify_release import channel_of, check, utf8_output

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.config import VERSION


def build():
    npx = shutil.which("npx")
    if sys.platform != "win32" or not npx:
        raise SystemExit("需要 Windows、Node.js 和 PyAppify 构建工具链")
    # 测试版只出便携 ZIP，不生成会被当作正式版分发的安装包。
    channel = channel_of(VERSION)
    subprocess.run([npx, "--yes", "pyappify@1.1.12", "--app-dir", str(ROOT),
                    "--version", "v2.0.1", "--app_version", VERSION,
                    "--add_version_name", "true", "--build_setup", str(channel == "stable").lower(),
                    "--package_zip", "false", "--package_update", "true"], cwd=ROOT, check=True)
    utf8_output()
    print(check(ROOT / "pyappify_dist", VERSION, channel).text())


if __name__ == "__main__":
    build()
