"""Failures of `ros2 launch` and `ros2 run` before or while the nodes start."""
from __future__ import annotations

import re
from pathlib import Path

from ..model import Confidence, Evidence, Risk, Severity
from ..workspace import closest, read
from .base import Draft, add_depend, file_evidence, install_file, manual, python_fix, repair_xml, rule, squeeze

SURE, LIKELY, MAYBE = Confidence.CONFIRMED, Confidence.LIKELY, Confidence.POSSIBLE


def quoted_uses(ctx, word: str) -> list[tuple[Path, int]]:
    """Places in launch files where a word stands alone in quotes."""
    out = []
    for path in ctx.launch_files():
        for number, line in enumerate((read(path) or "").split("\n"), 1):
            if re.search(rf"['\"]{re.escape(word)}['\"]", line) and not line.lstrip().startswith("#"):
                out.append((path, number))
    return out


def rename_in_launch(ctx, f, old: str, new: str, what: str) -> None:
    uses = quoted_uses(ctx, old)
    for path, line in uses[:3]:
        f.evidence.append(file_evidence(ctx.ws, path, line))
    if len(uses) == 1:
        draft = Draft(ctx.ws)
        if draft.replace_word(uses[0][0], uses[0][1], old, new):
            f.confidence = SURE
            f.fixes = draft.fix(f"Change {what} {old} to {new}")


def not_installed(ctx, f, package: str, relative: str) -> None:
    """The file is in the source folder but the package does not install it."""
    ws = ctx.ws
    draft = Draft(ws)
    f.evidence.append(Evidence("file", "the file is here", ws.short(ws.packages[package].folder / relative)))
    if install_file(draft, package, relative):
        f.confidence = SURE
        f.cause = f"{relative} exists in the source of {package}, but the package does not install it, so ROS 2 cannot find it."
        f.fixes = draft.fix(f"Install {relative.split('/')[0]} with the package")
    else:
        f.confidence = LIKELY
        f.cause = f"{relative} exists in the source of {package} and is set to be installed, but the installed copy is missing. The package was not rebuilt."
        f.fixes = [manual("Build the package again", f"colcon build --packages-select {package}")]


@rule("package-missing", "A package named in a launch file or command cannot be found", "launch",
      r"package '([\w.\-]+)' not found, searching|Package '([\w.\-]+)' not found|PackageNotFoundError: \"?package '([\w.\-]+)' not found", ("launch", "text", "traceback", "ros"))
def package_missing(ctx, event, m):
    ws, name = ctx.ws, next(g for g in m.groups() if g)
    f = ctx.finding("package-missing", event, f"The package {name} was not found", "", LIKELY, name)
    if name in ws.packages:
        f.cause = f"{name} is in this workspace, but it was not built, or this shell has not loaded the workspace."
        f.confidence = SURE if ws.root and not (ws.root / "install" / name).exists() and not (ws.root / "install/share" / name).exists() else LIKELY
        f.fixes = [manual("Build and load it", f"colcon build --packages-up-to {name}", "source install/setup.bash")]
        return f
    if name in ws.installed:
        f.cause = f"{name} is installed, but the shell that ran this had not loaded ROS 2."
        f.fixes = [manual("Load ROS 2", f"source /opt/ros/{ws.distro}/setup.bash")]
        return f
    near = closest(name, set(ws.packages), 0.8) or closest(name, ws.installed, 0.9)
    if near:
        f.cause = f"There is no package called {name}. The name is almost the same as {near}, which exists."
        rename_in_launch(ctx, f, name, near, "the package name")
        return f
    f.cause = f"{name} is neither installed nor in this workspace."
    f.confidence = SURE if ws.has_ros else LIKELY
    apt = ws.apt_name(name)
    if ws.apt_has(apt) or ws.apt_has(apt) is None:
        f.fixes = [manual(f"Install {name}", f"sudo apt install {apt}")]
    else:
        f.cause += f" apt has no package called {apt}, so it has to be added to the workspace as source."
    return f


NO_LIBEXEC = r"package '([\w.\-]+)' found at '[^']*', but libexec directory '[^']*' does not exist"


@rule("executable-missing", "A program named in a launch file is not in its package", "launch",
      r"executable '([^']+)' not found on the libexec directory '([^']+)'|" + NO_LIBEXEC + r"|No executable found", ("launch", "text"))
def executable_missing(ctx, event, m):
    ws = ctx.ws
    name, package = (m[1], Path(m[2]).name) if m[1] else ("", m[3] or "")
    if not package:
        run = re.search(r"ros2 run (?:--\S+ )*([\w.\-]+) ([\w.\-]+)", ctx.command)
        if not run:
            return ctx.finding("executable-missing", event, "The program was not found in its package", "The package exists, but it has no program with this name.", MAYBE)
        package, name = run[1], run[2]
    if not name:  # the message names no program: find it in the launch files
        for path in ctx.launch_files():
            for node in re.findall(r"Node\s*\(((?:[^()]|\([^()]*\))*)\)", read(path) or ""):
                if re.search(rf"package\s*=\s*['\"]{re.escape(package)}['\"]", node):
                    hit = re.search(r"executable\s*=\s*['\"]([^'\"]+)['\"]", node)
                    name = name or (hit[1] if hit else "")
    f = ctx.finding("executable-missing", event, f"{package} has no program called {name}" if name else f"{package} installs no programs", "", LIKELY, f"{package}/{name}")
    have = ws.executables(package)
    if name in have:
        f.cause = f"{package} defines {name}, but the installed copy is missing."
        f.fixes = [manual("Build the package again", f"colcon build --packages-select {package}", "source install/setup.bash")]
        info = ws.packages.get(package)
        config = read(info.folder / "setup.cfg") if info else None
        if info and (info.folder / "setup.py").is_file() and "install_scripts" not in (config or ""):
            f.cause = f"setup.cfg of {package} does not put its programs in lib/{package}, the only place where ROS 2 looks."
            f.confidence = SURE
            f.fixes = [manual("Put this in setup.cfg, then build again", f"[develop]\nscript_dir=$base/lib/{package}\n[install]\ninstall_scripts=$base/lib/{package}")]
        return f
    near = closest(name, have) if name else ""
    if near:
        f.cause = f"{package} has no program {name}, but it has {near}."
        rename_in_launch(ctx, f, name, near, "the program name")
        return f
    info = ws.packages.get(package)
    setup = info.folder / "setup.py" if info else None
    module = info.folder / package / f"{name}.py" if info and name else None
    if setup and setup.is_file() and module and module.is_file() and re.search(r"^def main\(", read(module) or "", re.M):
        draft = Draft(ws)
        text = draft.text(setup)
        spot = re.search(r"['\"]console_scripts['\"]\s*:\s*\[", text)
        entry = f"'{name} = {package}.{name}:main',"
        if spot:
            rest = re.match(r"([ \t]*\n)([ \t]*)", text[spot.end():])
            pad = re.search(r"^[ \t]*(?=['\"]console_scripts)", text, re.M)
            indent = (pad[0] if pad else "        ") + "    "
            tail = "" if rest else "\n"
            draft.set(setup, f"{text[:spot.end()]}\n{indent}{entry}{tail}{text[spot.end():]}")
        f.cause = f"{package}/{name}.py has a main() function, but setup.py does not list it under console_scripts, so no program is installed."
        f.confidence = SURE
        f.evidence.append(Evidence("file", "no console_scripts entry", ws.short(setup)))
        f.fixes = draft.fix(f"Add {name} to console_scripts")
        return f
    f.cause = f"{package} provides " + (f"these programs: {', '.join(sorted(have)[:12])}." if have else "no programs. Check add_executable and install(TARGETS ...) in CMakeLists.txt, or console_scripts in setup.py.")
    return f


@rule("launch-file-missing", "A launch file is not installed or has another name", "launch",
      r"file '([^']+)' was not found in the share directory of package '([\w.\-]+)'", ("launch", "text"))
def launch_missing(ctx, event, m):
    ws, name, package = ctx.ws, m[1], m[2]
    f = ctx.finding("launch-file-missing", event, f"The launch file {name} was not found in {package}", f"{package} has no installed launch file called {name}.", LIKELY, f"{package}/{name}")
    if package not in ws.packages:
        return f
    folder = ws.packages[package].folder
    files = {p.name: p for p in ctx.launch_files() if folder in p.parents}
    if name in files:
        not_installed(ctx, f, package, files[name].relative_to(folder).as_posix())
    elif files:
        near = closest(name, files, 0.7)
        f.confidence = SURE
        f.cause = f"{package} has no launch file {name}. It has: {', '.join(sorted(files))}."
        if near:
            f.fixes = [manual(f"Use {near}", f"ros2 launch {package} {near}")]
    return f


@rule("file-missing", "A config, model or mesh file is not where the program looks for it", "launch",
      r"Parameter file path is not a file: (\S+)|FileNotFoundError: \[Errno 2\] No such file or directory: '([^']+)'|"
      r"No such file or directory: (/\S+)|Could not open file \[?([^\]\s]+)|[Uu]nable to open file \"?([^\"\s]+)", ("launch", "text", "traceback", "ros"))
def file_missing(ctx, event, m):
    ws, path = ctx.ws, next(g for g in m.groups() if g)
    f = ctx.finding("file-missing", event, f"{Path(path).name} was not found", f"The program looked for {path}, which does not exist.", LIKELY, path)
    if "Parameter file path is not a file" in event.text:
        f.cause = f"{path} does not exist. ROS 2 only warns about this, so the nodes start with default values and your parameters are silently ignored."
        f.severity = Severity.ERROR
    source = ws.to_source(path)
    if source:
        package = ws.package_of(source)
        silent = "" if "silently" not in f.cause else " Until then the nodes run with default values."
        not_installed(ctx, f, package, source.relative_to(ws.packages[package].folder.resolve()).as_posix())
        f.cause += silent
    else:
        inside = re.search(r"/share/([\w-]+)/(.+)$", path)
        if inside and inside[1] in ws.packages:
            folder = ws.packages[inside[1]].folder
            near = closest(inside[2], [p.relative_to(folder).as_posix() for p in ws.files(inside[1])], 0.8)
            if near:
                f.cause = f"{inside[1]} has no {inside[2]}, but it has {near}."
                old, new = Path(inside[2]).name, Path(near).name
                if old != new:
                    rename_in_launch(ctx, f, old, new, "the file name")
    return f


@rule("robot-description-type", "The robot model is read as YAML instead of text", "launch", r"Unable to parse the value of parameter (\w+) as yaml", ("launch", "text"))
def description_type(ctx, event, m):
    f = ctx.finding("robot-description-type", event, f"{m[1]} must be marked as text", f"launch tries to read the value of {m[1]} as YAML. A robot model is XML, so this breaks as soon as it contains ': '.", LIKELY, m[1])
    hits = []
    for path in ctx.launch_files():
        text = read(path) or ""
        for spot in re.finditer(r"(?<![\w(])Command\(", text):
            end, depth = spot.end(), 1
            while end < len(text) and depth:
                depth += {"(": 1, ")": -1}.get(text[end], 0)
                end += 1
            if not re.search(r"ParameterValue\(\s*$", text[:spot.start()]):
                hits.append((path, spot.start(), end))
    if len(hits) == 1:
        path, a, b = hits[0]
        draft = Draft(ctx.ws)
        text = draft.text(path)
        f.evidence.append(file_evidence(ctx.ws, path, text[:a].count("\n") + 1))
        text = f"{text[:a]}ParameterValue({text[a:b]}, value_type=str){text[b:]}"
        if not re.search(r"import .*\bParameterValue\b", text):
            spot = list(re.finditer(r"^from launch_ros[^\n]*\n", text, re.M)) or list(re.finditer(r"^from launch[^\n]*\n", text, re.M))
            if spot:
                text = text[:spot[-1].end()] + "from launch_ros.parameter_descriptions import ParameterValue\n" + text[spot[-1].end():]
        draft.set(path, text)
        f.confidence, f.fixes = SURE, draft.fix("Wrap the command in ParameterValue(..., value_type=str)")
    return f


@rule("xacro-error", "The robot model (xacro) cannot be processed", "launch",
      r"(?:Command: xacro|when processing file|XML parsing error|XacroException|UndefinedVariable|Invalid parameter \"\w+\"|error: name '\w+' is not defined)", ("launch", "text", "traceback", "ros"))
def xacro(ctx, event, m):
    ws, text = ctx.ws, event.text
    named = re.search(r"when processing file: (\S+)", text) or re.search(r"Command: xacro (\S+)", text)
    path = ws.to_source(named[1]) if named else None
    f = ctx.finding("xacro-error", event, f"xacro cannot process {Path(named[1]).name if named else 'the robot model'}", "", LIKELY, ws.short(path) if path else "")
    said = re.search(r"Captured stderr output: (.+?)(?:\n\n|\Z)", text, re.S)
    f.cause = squeeze(said[1] if said else text)[:400]
    unknown = re.search(r"name '(\w+)' is not defined", text)
    extra = re.search(r'Invalid parameter "(\w+)"', text)
    broken = re.search(r"XML parsing error: (.+?): line (\d+), column (\d+)", text)
    if extra:
        name = extra[1]
        f.key, f.title = f.key or name, f"A xacro macro has no parameter called {name}"
        f.cause = f"A xacro file passes {name}=\"...\" to a macro that does not have this parameter. The macro may come from another version of its package."
        for other in ws.files(suffixes=(".xacro",)):
            for i, line in enumerate((read(other) or "").split("\n"), 1):
                if re.search(rf"(?<![\w:]){name}\s*=\s*\"", line) and "xacro:macro" not in line and len(f.evidence) < 6:
                    f.evidence.append(file_evidence(ws, other, i))
        f.fixes = [manual("Compare the call with the macro's params list", f"grep -rn 'xacro:macro' /opt/ros/{ws.distro or '$ROS_DISTRO'}/share --include=*.xacro")]
    elif unknown and path:
        name, content = unknown[1], read(path) or ""
        lines = [i for i, line in enumerate(content.split("\n"), 1) if re.search(rf"\$\{{[^}}]*\b{name}\b", line)]
        for line in lines[:2]:
            f.evidence.append(file_evidence(ws, path, line))
        known = set()
        for other in ws.files(suffixes=(".xacro",)):
            known |= set(re.findall(r"<xacro:(?:property|arg)\s+name=\"(\w+)\"", read(other) or ""))
        near = closest(name, known, 0.8)
        f.confidence = SURE if lines else LIKELY
        f.cause = f"The model uses {name}, but no xacro:property with that name exists."
        if near and len(lines) == 1:
            draft = Draft(ws)
            if draft.replace_word(path, lines[0], name, near):
                f.cause += f" {near} exists and is almost the same name."
                f.fixes = draft.fix(f"Change {name} to {near}")
        elif known:
            f.cause += f" Known properties: {', '.join(sorted(known)[:10])}. Only you can say which value it should have."
    elif broken and path:
        f.cause = f"The XML is broken: {broken[1]} at line {broken[2]}."
        f.evidence.append(file_evidence(ws, path, int(broken[2])))
        fixed = repair_xml(read(path) or "", int(broken[2]))
        if fixed:
            draft = Draft(ws)
            draft.set(path, fixed)
            f.confidence, f.fixes = SURE, draft.fix("Close the tag")
    return f


@rule("launch-error", "The launch file itself has an error", "launch",
      r"Caught (?:multiple )?exceptions? (?:in launch|when trying to load)", ("launch", "text"))
def launch_error(ctx, event, m):
    ws, text = ctx.ws, event.text
    detail = re.search(r"^ - ((\w*(?:Error|Exception)): (.+))$", text, re.M)
    message = detail[1] if detail else squeeze(re.sub(r".*?traceback\): ", "", text, count=1, flags=re.S))
    f = ctx.finding("launch-error", event, "The launch file has an error", message[:400], LIKELY, message[:60])
    program = re.search(r"file not found: \[Errno 2\] No such file or directory: '([\w.\-]+)'", message)
    if program:  # Command(["xacro ", ...]) in a launch file starts a program
        name = program[1]
        f.title = f"The program {name} is missing"
        f.cause = f"The launch file runs {name}, but this computer has no program with that name, or ROS 2 is not loaded in this terminal."
        apt = ws.apt_name(name)
        if ws.apt_has(apt) or name == "xacro":
            f.fixes = [manual(f"Install {name}", f"sudo apt install {apt}")]
        return f
    wanted = re.search(r"ros2 launch (?:-\S+ )*([\w.\-]+) ([\w.\-]+)", ctx.command)
    where = re.search(r"\((\S+?), line (\d+)\)", message)
    files = ctx.launch_files()
    if where:
        files = [p for p in files if p.name == Path(where[1]).name]
    elif wanted:
        files = [p for p in files if p.name == wanted[2]] or files
    unknown = re.search(r"name '(\w+)' is not defined", message)
    if unknown:
        files = [p for p in files if re.search(rf"\b{unknown[1]}\b", read(p) or "") and not re.search(rf"import .*\b{unknown[1]}\b", read(p) or "")]
    if len(files) != 1:
        return f
    path = files[0]
    content = read(path) or ""
    f.title = f"{path.name} has an error"
    if unknown:
        name = unknown[1]
        line = next(i for i, t in enumerate(content.split("\n"), 1) if re.search(rf"\b{name}\b", t))
        f.evidence.append(file_evidence(ws, path, line))
        module = IMPORTS.get(name)
        if module:
            draft = Draft(ws)
            same = re.search(rf"^from {re.escape(module)} import (?!\()[^\n]*(?=\n)", content, re.M)
            spot = list(re.finditer(r"^(?:from|import) [^\n]*\n", content, re.M))
            if same:
                draft.set(path, content[:same.end()] + f", {name}" + content[same.end():])
            elif spot:
                later = next((s for s in spot if s[0].startswith("from ") and s[0].split()[1] > module and s[0].split()[1].startswith("launch")), None)
                at = later.start() if later else spot[-1].end()
                draft.set(path, content[:at] + f"from {module} import {name}\n" + content[at:])
            f.confidence, f.cause = SURE, f"{name} is used but never imported. It comes from {module}."
            f.fixes = draft.fix(f"Import {name} from {module}")
    elif where:
        line = int(where[2])
        f.evidence.append(file_evidence(ws, path, line))
        f.confidence = SURE
        f.fixes = python_fix(ws, path, line, message)
    return f


IMPORTS = {
    **dict.fromkeys(("Command", "LaunchConfiguration", "PathJoinSubstitution", "TextSubstitution", "FindExecutable", "PythonExpression",
                     "EnvironmentVariable", "ThisLaunchFileDir", "NotSubstitution", "AndSubstitution", "IfElseSubstitution"), "launch.substitutions"),
    **dict.fromkeys(("DeclareLaunchArgument", "IncludeLaunchDescription", "ExecuteProcess", "TimerAction", "GroupAction", "OpaqueFunction",
                     "RegisterEventHandler", "SetEnvironmentVariable", "LogInfo", "EmitEvent", "Shutdown", "AppendEnvironmentVariable"), "launch.actions"),
    **dict.fromkeys(("IfCondition", "UnlessCondition"), "launch.conditions"),
    **dict.fromkeys(("OnProcessExit", "OnProcessStart", "OnShutdown", "OnExecutionComplete"), "launch.event_handlers"),
    **dict.fromkeys(("Node", "SetParameter", "PushRosNamespace", "ComposableNodeContainer", "LifecycleNode", "LoadComposableNodes", "SetRemap"), "launch_ros.actions"),
    "PythonLaunchDescriptionSource": "launch.launch_description_sources", "ParameterValue": "launch_ros.parameter_descriptions",
    "ParameterFile": "launch_ros.parameter_descriptions", "ComposableNode": "launch_ros.descriptions", "FindPackageShare": "launch_ros.substitutions",
    "LaunchDescription": "launch", "get_package_share_directory": "ament_index_python.packages", "Path": "pathlib",
}


@rule("python-module-missing", "Python cannot import a module", "launch", r"(?:ModuleNotFoundError|ImportError): No module named '([\w.]+)'", ("traceback", "launch", "text"))
def module_missing(ctx, event, m):
    ws, name = ctx.ws, m[1].split(".")[0]
    f = ctx.finding("python-module-missing", event, f"The Python module {name} is not available", f"Python cannot find the module {name}.", LIKELY, name)
    foreign = re.search(r"File \"([^\"]*(?:conda|/\.?venv/|/envs/|pyenv)[^\"]*)\"", event.text)
    frames = [(ws.to_source(p, event.package), n) for p, n, _ in event.data.get("frames", [])]
    frames = [(p, n) for p, n in frames if p]
    if frames:
        f.evidence.append(file_evidence(ws, frames[-1][0], frames[-1][1], "imported here"))
        package = ws.package_of(frames[-1][0])
    else:
        package = event.package
    inner = ws.packages[name].folder / name if name in ws.packages else None
    if inner and "." in m[1] and inner.is_dir():
        path = inner.joinpath(*m[1].split(".")[1:])
        if not path.is_dir() and not path.with_suffix(".py").exists():
            f.title, f.confidence = f"The package {name} has no module {m[1]}", SURE
            have = sorted(p.stem for p in inner.glob("*.py") if p.stem != "__init__")
            f.cause = f"There is no file {ws.short(path.with_suffix('.py'))}." + (f" {name} has: {', '.join(have[:10])}." if have else "")
            near = closest(path.name, have, 0.75)
            spots = [(p, i) for p in ws.files(suffixes=(".py", ".cfg")) for i, line in enumerate((read(p) or "").split("\n"), 1) if re.search(rf"\b{re.escape(m[1])}\b", line)]
            f.evidence += [file_evidence(ws, p, i) for p, i in spots[:3]]
            if near and len(spots) == 1 and len(m[1].split(".")) == 2:
                draft = Draft(ws)
                if draft.replace_word(*spots[0], m[1], f"{name}.{near}"):
                    f.fixes = draft.fix(f"Change {m[1]} to {name}.{near}")
            return f
    if name in ws.packages:
        f.cause = f"{name} is a package of this workspace that was not built, or the workspace is not loaded in this shell."
        f.fixes = [manual("Build and load it", f"colcon build --packages-up-to {name}", "source install/setup.bash")]
        return f
    if name in ws.installed or name in ("rclpy", "launch", "ament_index_python"):
        f.cause = f"{name} belongs to ROS 2, but this Python cannot see it."
        f.fixes = [manual("Load ROS 2 in this shell", f"source /opt/ros/{ws.distro or '$ROS_DISTRO'}/setup.bash")]
        return f
    if foreign:
        f.cause = f"This ran with another Python ({foreign[1].split('/lib/')[0]}), not Ubuntu's, so it cannot see the system's modules."
        f.fixes = [manual("Leave the Python environment and build again", "conda deactivate  # or: deactivate", "rm -r build install log", "colcon build")]
        return f
    known = {"cv2": "python3-opencv", "yaml": "python3-yaml", "PIL": "python3-pil", "serial": "python3-serial", "em": "python3-empy", "lark": "python3-lark",
             "catkin_pkg": "python3-catkin-pkg", "sklearn": "python3-sklearn", "usb": "python3-usb", "smbus": "python3-smbus", "tf_transformations": "ros-$ROS_DISTRO-tf-transformations",
             "skimage": "python3-skimage", "zmq": "python3-zmq", "gi": "python3-gi", "transforms3d": "python3-transforms3d", "numpy": "python3-numpy", "scipy": "python3-scipy",
             "matplotlib": "python3-matplotlib", "pandas": "python3-pandas"}
    near = closest(name, known, 0.85) if name not in known else ""
    if near and frames:
        draft = Draft(ws)
        if draft.replace_word(frames[-1][0], frames[-1][1], name, near):
            f.cause = f"There is no module {name}; {near} has almost the same name."
            f.fixes = draft.fix(f"Import {near} instead", Risk.REVIEW)
    target = near or name
    guess = known.get(target, f"python3-{target.replace('_', '-')}").replace("$ROS_DISTRO", ws.distro or "$ROS_DISTRO")
    if target in known or ws.apt_has(guess):
        f.fixes.append(manual(f"Install {target}", f"sudo apt install {guess}"))
        f.confidence = LIKELY if near else SURE
    else:
        f.cause += f" Ubuntu has no package called {guess}." if ws.apt_has(guess) is False else ""
    return f


@rule("not-an-overlay-shell", "ROS 2 is not loaded in this shell", "launch", r"(?:ros2|colcon|xacro): command not found|ros2: not found", ())
def no_ros(ctx, event, m):
    where = f"/opt/ros/{ctx.ws.distro}/setup.bash" if ctx.ws.distro else "/opt/ros/<distro>/setup.bash"
    tool = re.search(r"(ros2|colcon|xacro)", event.text)[1]
    fix = manual("Install colcon", "sudo apt install python3-colcon-common-extensions") if tool == "colcon" else manual("Load ROS 2", f"source {where}")
    return ctx.finding("not-an-overlay-shell", event, f"The command {tool} was not found", "ROS 2 is not loaded in this shell." if tool != "colcon" else "colcon is not installed.", LIKELY, fixes=[fix])
