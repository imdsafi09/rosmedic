"""What rosmedic knows about the ROS 2 workspace and the installed system."""
from __future__ import annotations

import ast
import difflib
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from functools import cached_property, lru_cache
from pathlib import Path

SKIP = {"build", "install", "log", ".git", ".rosmedic", "__pycache__", "node_modules", ".venv"}
TEXT = {".cpp", ".cc", ".cxx", ".c", ".hpp", ".h", ".hh", ".py", ".yaml", ".yml", ".xml", ".xacro", ".urdf", ".srdf",
        ".launch", ".txt", ".cmake", ".msg", ".srv", ".action", ".cfg", ".rviz", ".toml", ".json"}
MAX_TEXT = 2_000_000
DEPEND_TAGS = ("depend", "build_depend", "exec_depend", "build_export_depend", "buildtool_depend", "test_depend")


class Package:
    def __init__(self, folder: Path):
        self.folder = folder
        self.name, self.depends, self.error, self.build_type = folder.name, {}, "", ""
        try:
            root = ET.parse(folder / "package.xml").getroot()
        except (ET.ParseError, OSError) as err:
            self.error = str(err)
            m = re.search(r"<name>\s*([\w-]+)\s*</name>", read(folder / "package.xml") or "")
            self.name = m[1] if m else folder.name
            return
        self.name = (root.findtext("name") or folder.name).strip()
        for tag in DEPEND_TAGS:
            for item in root.findall(tag):
                self.depends.setdefault((item.text or "").strip(), set()).add(tag)
        self.build_type = (root.findtext("export/build_type") or "").strip()


def read(path: str | Path) -> str | None:
    try:
        path = Path(path)
        if path.stat().st_size > MAX_TEXT:
            return None
        return path.read_bytes().decode("utf-8", errors="strict")
    except (OSError, UnicodeDecodeError):
        return None


class Workspace:
    """Looks things up in source, in `install`, and in /opt/ros.  Never changes anything."""

    def __init__(self, root: str | Path | None = None, distro: str | None = None):
        self.root = Path(root).resolve() if root else None
        self.distro = distro or os.environ.get("ROS_DISTRO") or self._installed_distro()

    @staticmethod
    def _installed_distro() -> str:
        base = Path("/opt/ros")
        found = sorted(p.name for p in base.iterdir() if (p / "setup.bash").exists()) if base.is_dir() else []
        return found[-1] if found else ""

    @classmethod
    def find(cls, start: str | Path = ".") -> "Workspace":
        """The nearest folder upwards that looks like a colcon workspace."""
        here = Path(start).resolve()
        for folder in (here, *here.parents):
            if (folder / "src").is_dir() and ((folder / "install").is_dir() or any((folder / "src").glob("*/package.xml"))
                                              or any((folder / "src").glob("*/*/package.xml"))):
                return cls(folder)
        return cls(None)

    # ------------------------------------------------------------ packages
    @cached_property
    def packages(self) -> dict[str, Package]:
        out: dict[str, Package] = {}
        if self.root is None:
            return out
        base = self.root / "src" if (self.root / "src").is_dir() else self.root
        for folder, dirs, files in os.walk(base):
            if "COLCON_IGNORE" in files:
                dirs[:] = []
                continue
            if "package.xml" in files:
                package = Package(Path(folder))
                out[package.name] = package
                dirs[:] = []
                continue
            dirs[:] = sorted(d for d in dirs if d not in SKIP)
        return out

    @cached_property
    def prefixes(self) -> list[Path]:
        found = [Path(p) for p in os.environ.get("AMENT_PREFIX_PATH", "").split(":") if p]
        if self.distro:
            found.append(Path("/opt/ros") / self.distro)
        return list(dict.fromkeys(p for p in found if p.is_dir()))

    @cached_property
    def installed(self) -> set[str]:
        """Installed ROS packages.  Empty when this machine has no ROS (then absence proves nothing)."""
        names: set[str] = set()
        for prefix in self.prefixes:
            index = prefix / "share/ament_index/resource_index/packages"
            if index.is_dir():
                names.update(p.name for p in index.iterdir())
        return names

    @property
    def has_ros(self) -> bool:
        return bool(self.installed)

    def share(self, package: str) -> Path | None:
        for prefix in self.prefixes:
            if (prefix / "share" / package).is_dir():
                return prefix / "share" / package
        return None

    def executables(self, package: str) -> list[str]:
        """Programs a package provides, from source for workspace packages and from lib/ for installed ones."""
        names: list[str] = []
        here = self.packages.get(package)
        if here:
            setup = read(here.folder / "setup.py") or ""
            names += re.findall(r"['\"]\s*([\w.\-]+)\s*=\s*[\w.]+:\w+", setup)
            cmake = strip_cmake_comments(read(here.folder / "CMakeLists.txt") or "")
            names += re.findall(r"\badd_executable\s*\(\s*([\w.\-]+)", cmake)
            names += re.findall(r"\bEXECUTABLE\s+([\w.\-]+)", cmake)
            for block in re.findall(r"\binstall\s*\(\s*PROGRAMS(.*?)DESTINATION", cmake, re.S):
                names += [Path(p).name for p in block.split()]
        for prefix in self.prefixes:
            lib = prefix / "lib" / package
            if lib.is_dir():
                names += [p.name for p in lib.iterdir() if p.is_file() and os.access(p, os.X_OK)]
        return list(dict.fromkeys(names))

    @cached_property
    def plugins(self) -> dict[str, str]:
        """Plugin class name -> package, from the pluginlib index of installed and built packages."""
        out: dict[str, str] = {}
        prefixes = list(self.prefixes)
        if self.root:
            prefixes += [p for p in (self.root / "install").glob("*") if p.is_dir()] + [self.root / "install"]
        for prefix in prefixes:
            for kind in (prefix / "share/ament_index/resource_index").glob("*__pluginlib__plugin"):
                for entry in kind.iterdir():
                    for relative in (read(entry) or "").split():
                        text = re.sub(r"<!--.*?-->", "", read(prefix / relative) or "", flags=re.S)
                        for attributes in re.findall(r"<class\b([^>]*)>", text):
                            name = re.search(r'\bname="([^"]+)"', attributes) or re.search(r'\btype="([^"]+)"', attributes)
                            if name:
                                out[name[1]] = entry.name
        return out

    # ------------------------------------------------------------ files
    def files(self, package: str | None = None, suffixes: tuple[str, ...] = ()) -> list[Path]:
        roots = [self.packages[package].folder] if package in self.packages else [p.folder for p in self.packages.values()]
        out = []
        for base in roots:
            for folder, dirs, files in os.walk(base):
                dirs[:] = sorted(d for d in dirs if d not in SKIP)
                out += [Path(folder) / f for f in sorted(files) if not suffixes or f.endswith(suffixes)]
        return out

    def to_source(self, path: str | Path, package: str = "") -> Path | None:
        """The source file behind a path from a log (relative, installed, or from another machine)."""
        text = str(path)
        if self.root is None:
            return None
        if package in self.packages and not text.startswith("/"):
            near = self.packages[package].folder / text
            if near.is_file():
                return near
        full = Path(text)
        if full.is_absolute() and full.is_file():
            real = full.resolve()
            if self.owns(real):
                return real
        m = re.search(r"/install/(?:([\w-]+)/)?share/([\w-]+)/(.+)$", text) or re.search(
            r"/install/(?:([\w-]+)/)?lib/python[\d.]+/(?:site|dist)-packages/([\w-]+)/(.+)$", text)
        if m and m[2] in self.packages:
            folder = self.packages[m[2]].folder
            for option in (folder / m[3], folder / m[2] / m[3]):
                if option.is_file():
                    return option
        m = re.search(r"/src/(.+)$", text)
        if m:
            parts = m[1].split("/")
            for i in range(len(parts)):  # the log may come from a workspace at another place
                option = self.root / "src" / Path(*parts[i:])
                if option.is_file():
                    return option
                if parts[i] in self.packages and self.packages[parts[i]].folder.joinpath(*parts[i + 1:]).is_file():
                    return self.packages[parts[i]].folder.joinpath(*parts[i + 1:])
        return None

    def owns(self, path: Path) -> bool:
        """True for a source file inside the workspace (not build, install or log output)."""
        if self.root is None:
            return False
        try:
            inside = path.resolve().relative_to(self.root)
        except (ValueError, OSError):
            return False
        return bool(inside.parts) and inside.parts[0] not in SKIP

    def package_of(self, path: Path) -> str:
        path = path.resolve()
        for name, package in self.packages.items():
            if package.folder.resolve() in path.parents:
                return name
        return ""

    def short(self, path: str | Path) -> str:
        try:
            return Path(path).resolve().relative_to(self.root).as_posix() if self.root else str(path)
        except (ValueError, OSError):
            return str(path)

    # ------------------------------------------------------------ system
    @lru_cache(maxsize=None)
    def apt_has(self, name: str) -> bool | None:
        """Whether apt knows a package; None when that cannot be checked here."""
        if not shutil.which("apt-cache"):
            return None
        try:
            done = subprocess.run(["apt-cache", "show", "--no-all-versions", name], capture_output=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return done.returncode == 0

    def apt_name(self, package: str) -> str:
        return f"ros-{self.distro or '$ROS_DISTRO'}-{package.replace('_', '-')}"

    def last_build_command(self) -> str:
        """The user's own last colcon command, so a rebuild uses the same options."""
        text = read(self.root / "log/latest_build/logger_all.log") if self.root else None
        m = re.search(r"Command line arguments: (\[.*?\])\s*$", text or "", re.M)
        if not m:
            return ""
        try:
            args = ast.literal_eval(m[1])
        except (ValueError, SyntaxError):
            return ""
        import shlex
        return shlex.join(["colcon", *args[1:]]) if len(args) > 1 and args[1] == "build" else ""


def strip_cmake_comments(text: str) -> str:
    return re.sub(r"#[^\n]*", "", text)


def closest(word: str, options, cutoff: float = 0.72) -> str:
    """The one clearly nearest name, or '' when nothing is near or two are equally near."""
    scored = sorted(((difflib.SequenceMatcher(None, word.lower(), o.lower()).ratio(), o) for o in set(options) if o != word), reverse=True)
    if not scored or scored[0][0] < cutoff or len(scored) > 1 and scored[0][0] - scored[1][0] < 0.04:
        return ""
    return scored[0][1]
