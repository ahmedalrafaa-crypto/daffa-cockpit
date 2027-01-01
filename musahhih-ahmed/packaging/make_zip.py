"""يضغط مجلد EXE في ملف ZIP جاهز للتنزيل، ويكتب رقم الإصدار لـ GitHub Actions."""
import os
import re
import zipfile
from pathlib import Path

root = Path(__file__).resolve().parent.parent
version = re.search(r'__version__ = "([^"]+)"', (root / "musahhih" / "__init__.py").read_text()).group(1)
src = root / "dist" / "MusahhihAhmed"
(src / "اقرأني.txt").write_text(
    "مصحّح أحمد — الإصدار " + version + "\n\n"
    "التشغيل: افتح MusahhihAhmed.exe\n"
    "إن ظهر تحذير Windows protected your PC: اضغط More info ثم Run anyway.\n\n"
    "التحديث: أغلق البرنامج، واحذف مجلد البرنامج القديم، وضع هذا المجلد مكانه.\n"
    "بياناتك (الطلاب والدرجات والأوراق) محفوظة في مجلد منفصل (C:\\Users\\<اسمك>\\MusahhihAhmed)\n"
    "ولا يمسّها التحديث.\n",
    encoding="utf-8-sig")
out = root / "dist" / f"MusahhihAhmed-{version}-windows.zip"
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for path in sorted(src.rglob("*")):
        if path.is_file():
            z.write(path, Path("MusahhihAhmed") / path.relative_to(src))
print(out, out.stat().st_size // 1_048_576, "MB")
if os.environ.get("GITHUB_OUTPUT"):
    with open(os.environ["GITHUB_OUTPUT"], "a") as f:
        f.write(f"version={version}\nzip={out.relative_to(root).as_posix()}\n")
