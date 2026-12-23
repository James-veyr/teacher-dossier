"""「师材」启动入口。

用法：
  streamlit run app.py
  或在 PyCharm 中直接运行本文件（会自动寻找 .venv 并启动 Streamlit）。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _streamlit_runtime_exists() -> bool:
    try:
        from streamlit.runtime import exists

        return bool(exists())
    except Exception:
        return False


def _launch_streamlit() -> None:
    """直接 python app.py 时，用项目虚拟环境启动 Streamlit。"""
    venv_python = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"
    python_exe = str(venv_python) if venv_python.exists() else sys.executable
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    cmd = [python_exe, "-m", "streamlit", "run", str(PROJECT_ROOT / "app.py")]
    print("正在启动师材本地应用……")
    print("入口：", " ".join(cmd))
    raise SystemExit(subprocess.call(cmd, cwd=str(PROJECT_ROOT), env=env))


if _streamlit_runtime_exists():
    from app.ui.main import run

    run()
elif __name__ == "__main__":
    _launch_streamlit()
