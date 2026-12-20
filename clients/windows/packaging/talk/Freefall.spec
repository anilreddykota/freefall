# PyInstaller recipe for Freefall.exe, the hold-to-talk app (src/freefall/app_win.py).
# Run by build-talk.ps1, from a clean environment without Piper (GPL) or the test tools.
import importlib.metadata as metadata
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

here = Path(SPECPATH)
work = here / "out"
work.mkdir(exist_ok=True)

BUILD_ONLY = {"freefall", "pyinstaller", "pyinstaller-hooks-contrib", "altgraph", "pefile", "pywin32-ctypes", "setuptools"}
notices = [
    "Freefall is MIT licensed (LICENSE). It includes the packages below and Python (PSF license).\n"
    "The speech model is downloaded on first use: NVIDIA Parakeet TDT 0.6B v2, CC-BY-4.0, ONNX by istupakov.\n"
]
for dist in sorted(metadata.distributions(), key=lambda d: d.metadata["Name"].lower()):
    name = dist.metadata["Name"]
    if name.lower() in BUILD_ONLY:
        continue
    if name.lower() == "piper-tts":
        raise SystemExit("piper-tts is GPL: build from an environment without it")
    texts = [f for f in dist.files or [] if Path(f).name.upper().startswith(("LICEN", "COPYING", "NOTICE"))]
    notices.append(f"\n{'=' * 78}\n{name} {dist.version}\n{'=' * 78}\n")
    notices += [dist.locate_file(f).read_text(encoding="utf-8", errors="replace") + "\n" for f in texts]
(work / "THIRD_PARTY_LICENSES.txt").write_text("".join(notices), encoding="utf-8")

a = Analysis(
    [str(here / "launch.py")],
    datas=[
        *collect_data_files("freefall"),
        *collect_data_files("onnx_asr"),
        *collect_data_files("customtkinter"),
        # local_speech.runtime_available() reads these.
        *copy_metadata("onnx-asr"),
        *copy_metadata("onnxruntime"),
        *copy_metadata("numpy"),
        (str(work / "THIRD_PARTY_LICENSES.txt"), "."),
        (str(here.parents[3] / "LICENSE"), "."),
    ],
    hiddenimports=[*collect_submodules("freefall"), "win32cred", "win32gui", "win32com.client.dynamic", "pythoncom"],
    excludes=["pytest", "sympy", "mpmath", "IPython", "matplotlib"],
)
exe = EXE(
    PYZ(a.pure),
    a.scripts,
    exclude_binaries=True,
    name="Freefall",
    console=False,
    icon=str(here.parents[3] / "src" / "freefall" / "freefall.ico"),
    upx=False,
)
COLLECT(exe, a.binaries, a.datas, name="Freefall", upx=False)
