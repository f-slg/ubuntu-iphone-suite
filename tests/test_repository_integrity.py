from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_all_python_sources_compile():
    for py_file in REPO_ROOT.rglob("*.py"):
        if ".git" in py_file.parts or ".venv" in py_file.parts:
            continue
        source = py_file.read_text(encoding="utf-8")
        compile(source, str(py_file), "exec")


def test_all_shell_scripts_syntax():
    sh_files = [p for p in REPO_ROOT.rglob("*.sh") if ".git" not in p.parts]
    assert len(sh_files) >= 12
    shellcheck = shutil.which("shellcheck")
    for sh in sh_files:
        subprocess.check_call(["bash", "-n", str(sh)])
        if shellcheck:
            subprocess.check_call([shellcheck, "-S", "error", str(sh)])


def test_all_inline_html_scripts_syntax():
    node = shutil.which("node")
    if not node:
        return
    html_files = [p for p in REPO_ROOT.rglob("*.html") if ".git" not in p.parts]
    assert len(html_files) >= 8
    for ht in html_files:
        txt = ht.read_text(encoding="utf-8")
        for js in re.findall(r"<script>(.*?)</script>", txt, re.S):
            if not js.strip():
                continue
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
                f.write(js)
                tmp_js = Path(f.name)
            try:
                subprocess.check_call([node, "--check", str(tmp_js)])
            finally:
                tmp_js.unlink(missing_ok=True)


def test_ios_icons_are_opaque_rgb_without_alpha():
    png_icons = list((REPO_ROOT / "assets/icons").glob("*.png"))
    assert len(png_icons) >= 14
    for ic in png_icons:
        with Image.open(ic) as im:
            assert im.mode == "RGB", f"Icon {ic.name} has mode {im.mode}; iOS WebClips require opaque RGB"
            w, h = im.size
            assert w == h and w in (180, 512)


def test_readme_technical_sobriety_and_mermaid_diagrams():
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    emoji_re = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF]")
    assert emoji_re.findall(readme) == [], "README.md must remain free of decorative emojis"
    mermaids = re.findall(r"```mermaid\n(.*?)```", readme, re.S)
    assert len(mermaids) >= 5


def test_no_hardcoded_home_paths_or_oversized_binaries():
    home_pat = re.compile(r"/home/[a-zA-Z0-9_.-]+")
    udid_pat = re.compile(r"000081[0-9]{2}-[0-9A-F]{16}")

    for p in REPO_ROOT.rglob("*"):
        if not p.is_file() or ".git" in p.parts or "__pycache__" in p.parts or ".pytest_cache" in p.parts:
            continue
        assert p.stat().st_size < 500_000, f"Oversized binary tracked: {p.relative_to(REPO_ROOT)}"
        if p.suffix.lower() not in (".png",):
            txt = p.read_text(encoding="utf-8", errors="ignore")
            assert not home_pat.search(txt), f"Hardcoded /home/<user> found in {p.relative_to(REPO_ROOT)}"
            assert not udid_pat.search(txt), f"Device UDID found in {p.relative_to(REPO_ROOT)}"
