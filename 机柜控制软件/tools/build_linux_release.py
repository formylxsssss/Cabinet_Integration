"""Build an auditable Kylin source installer with matched offline wheels."""

from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import tarfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
NAME = "机柜控制-麒麟V10-x86_64-py38-20261201-r11"
output = ROOT / "发布包"
output.mkdir(exist_ok=True)
files = {}
for folder in ("instrument_control", "assets", "tests", "deploy/linux", "wheels"):
    for path in (ROOT / folder).rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            files[path.relative_to(ROOT).as_posix()] = path.read_bytes()
for name in ("main.py", "requirements.txt", "requirements-kylin.txt", "README.md", "麒麟V10安装说明.md", "启动.sh", "安装.sh", "环境检查.sh", "安装修复.py", "启动器.py", "示波器通信进程.py", "彻底退出机柜控制.py", "安规测试仪使用说明.txt"):
    files[name] = (ROOT / name).read_bytes()
for name in files:
    if Path(name).suffix in {".py", ".sh", ".md", ".txt", ".rules", ".svg"}:
        files[name] = files[name].replace(b"\r\n", b"\n")
files["RELEASE.json"] = json.dumps({"name": "机柜控制", "version": "2026.12.1.4", "target": "Kylin Desktop V10 SP1",
    "architecture": "x86_64", "python": "3.8.10", "format": "Python source installer with private vendor libraries, no pip or venv", "installer_revision": "r11",
    "built_utc": datetime.now(timezone.utc).isoformat(), "target_hardware_validation": "pending"}, ensure_ascii=False, indent=2).encode("utf-8")
files["SHA256SUMS"] = "".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in sorted(files.items())).encode("utf-8")
for extension in ("tar.gz", "zip"):
    destination = output / f"{NAME}.{extension}"
    if extension == "tar.gz":
        with tarfile.open(destination, "w:gz") as archive:
            for name, data in sorted(files.items()):
                info = tarfile.TarInfo(f"{NAME}/{name}")
                info.size = len(data)
                info.mode = 0o755 if name.endswith(".sh") else 0o644
                archive.addfile(info, io.BytesIO(data))
    else:
        with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in sorted(files.items()):
                info = zipfile.ZipInfo(f"{NAME}/{name}")
                info.create_system = 3
                info.external_attr = ((0o100755 if name.endswith(".sh") else 0o100644) << 16)
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, data)
    checksum = hashlib.sha256(destination.read_bytes()).hexdigest()
    destination.with_name(destination.name + ".sha256").write_text(f"{checksum}  {destination.name}\n", encoding="utf-8")
    print(f"{destination.name}: {destination.stat().st_size} bytes, {len(files)} files")
