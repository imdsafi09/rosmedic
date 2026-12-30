"""Failures of `colcon build`: CMake, compiler, linker, interfaces, package.xml."""
from __future__ import annotations

import re
from pathlib import Path

from ..model import Confidence, Evidence, Risk
from ..workspace import closest, read
from .base import (Draft, add_depend, add_find_package, blank_comments, calls, cmake_path, file_evidence, has_find_package, link_target,
                   manual, repair_xml, rule, squeeze, targets_with)

SURE, LIKELY, MAYBE = Confidence.CONFIRMED, Confidence.LIKELY, Confidence.POSSIBLE

# CMake commands and the package that brings them
COMMANDS = {
    "rosidl_generate_interfaces": "rosidl_default_generators", "rosidl_get_typesupport_target": "rosidl_default_generators",
    "ament_add_gtest": "ament_cmake_gtest", "ament_add_gmock": "ament_cmake_gmock", "ament_add_pytest_test": "ament_cmake_pytest",
    "ament_python_install_package": "ament_cmake_python", "ament_lint_auto_find_test_dependencies": "ament_lint_auto",
    "pluginlib_export_plugin_description_file": "pluginlib", "rclcpp_components_register_node": "rclcpp_components",
    "rclcpp_components_register_nodes": "rclcpp_components", "generate_parameter_library": "generate_parameter_library",
    "ament_auto_add_executable": "ament_cmake_auto", "ament_auto_add_library": "ament_cmake_auto", "ament_auto_package": "ament_cmake_auto",
    "ament_package": "ament_cmake", "ament_export_dependencies": "ament_cmake", "ament_export_targets": "ament_cmake",
    "ament_export_include_directories": "ament_cmake", "ament_export_libraries": "ament_cmake", "ament_target_dependencies": "ament_cmake",
    "add_launch_test": "launch_testing_ament_cmake",
}


@rule("dependency-undeclared", "A workspace package is used but not declared, so colcon builds in the wrong order", "build",
      r"package configuration file provided by\s+\"([\w.\-]+)\"", ("cmake",))
def cmake_package(ctx, event, m):
    ws, name, package = ctx.ws, m[1], event.package
    line, path = event.data.get("line", 0), ws.to_source(event.data.get("path") or "CMakeLists.txt", package)
    here = [file_evidence(ws, path, line)] if path else []
    if name in ws.packages and package in ws.packages:
        info = ws.packages[package]
        if name in info.depends:
            state = ctx.log.packages.get(name, {}).get("state", "")
            f = ctx.finding("cmake-package-missing", event, f"{package} needs {name}, which was not built",
                            f"{name} is declared correctly, but it has not been built or installed" + (f" (its state is '{state}')" if state else "") + ".",
                            LIKELY, name, phase="build")
            f.because_of = f"package:{name}" if state in ("failed", "aborted") else None
            f.fixes = [manual("Build the dependency first", f"colcon build --packages-up-to {package}")]
            return f
        draft = Draft(ws)
        add_depend(draft, package, name)
        f = ctx.finding("dependency-undeclared", event, f"{package} does not declare its dependency on {name}",
                        f"CMakeLists.txt of {package} uses {name}, but package.xml does not list it. colcon reads only package.xml to decide the "
                        f"build order, so it built {package} before {name} was ready.", SURE, f"{package}/{name}",
                        fixes=draft.fix(f"Add <depend>{name}</depend> to package.xml"))
        f.evidence += here + [Evidence("file", f"no <depend>{name}</depend>", ws.short(info.folder / "package.xml"))]
        return f
    if name in ctx.log.packages and package and name not in ws.packages:  # the log shows that it belongs to the workspace, which is not here
        return ctx.finding("dependency-undeclared", event, f"{package} probably does not declare its dependency on {name}",
                           f"{name} is part of the same workspace, but it was not built before {package}. That happens when package.xml of {package} does not list it.",
                           LIKELY, f"{package}/{name}", fixes=[manual(f"Add <depend>{name}</depend> to package.xml of {package}")])
    if ws.share(name):
        f = ctx.finding("cmake-package-missing", event, f"{name} is installed but was not visible to the build",
                        f"{name} exists in {ws.share(name).parent.parent}, but the shell that ran the build had not loaded it.", LIKELY, name, phase="build")
        f.fixes = [manual("Load ROS 2, then build again", f"source /opt/ros/{ws.distro}/setup.bash && colcon build")]
        return f
    f = ctx.finding("cmake-package-missing", event, f"The package {name} is not installed",
                    f"{package or 'The build'} asks for {name}, which is neither in this workspace nor installed.",
                    SURE if ws.has_ros else LIKELY, name, phase="build")
    f.evidence += here
    near = closest(name, set(ws.packages) | ws.installed, 0.85)
    if near and path:
        draft = Draft(ws)
        if draft.replace_word(path, line, name, near):
            f.cause += f" The name is very close to {near}, so it is probably a typing mistake."
            f.fixes += draft.fix(f"Change {name} to {near}", Risk.REVIEW)
    apt = ws.apt_name(name)
    if ws.apt_has(apt):
        f.fixes.append(manual(f"Install {name}", f"sudo apt install {apt}"))
    elif not near:
        f.fixes.append(manual("Find and install the package", "rosdep update", "rosdep install --from-paths src --ignore-src -y",
                              why=f"apt has no package called {apt}, so {name} may have to be built from source." if ws.apt_has(apt) is False else ""))
    return f


@rule("header-not-found", "A header is included but its package is not linked to the target", "build",
      r"fatal error: ([\w./+\-]+): No such file or directory", ("compiler",))
def header(ctx, event, m):
    ws, name, package = ctx.ws, m[1], event.package
    path, line = ws.to_source(event.data["path"], package), event.data["line"]
    package = package or (ws.package_of(path) if path else "")
    f = ctx.finding("header-not-found", event, f"The header {name} was not found", "", LIKELY, f"{package}/{name}")
    if path:
        f.evidence.append(file_evidence(ws, path, line, "included here"))
    owner = name.split("/")[0]
    generated = owner in ws.packages and re.search(r"/(?:msg|srv|action)/", name)
    roots = [p / "include" for p in ws.prefixes]
    places = [r / extra / name for r in roots for extra in ("", owner)]
    there = next((p for p in places if p.is_file()), None)
    if there is None and owner in ws.packages:
        there = next((p for p in [ws.packages[owner].folder / "include" / name] if p.is_file()), None)
    if there is None and name.endswith(".h"):  # many ROS headers moved from .h to .hpp
        for place in places:
            for option in {place.with_suffix(".hpp"), place.parent / (re.sub(r"(?<!^)(?=[A-Z])", "_", place.stem).lower() + ".hpp")}:
                if option.is_file() and path:
                    new = str(Path(name).parent / option.name).replace("\\", "/")
                    draft = Draft(ws)
                    text = draft.text(path)
                    draft.set(path, re.sub(rf"([<\"]){re.escape(name)}([>\"])", rf"\g<1>{new}\2", text))
                    f.cause = f"{name} was removed in ROS 2 {ws.distro.title()}; the header is now called {new}."
                    f.confidence = SURE
                    f.evidence.append(Evidence("system", f"found {option}"))
                    f.fixes = draft.fix(f"Include {new} instead")
                    return f
    if there is None and not generated:
        own = next((p for p in ws.files(package, (Path(name).name,)) if p.as_posix().endswith("/" + name)), None) if package in ws.packages else None
        cmake, targets = cmake_path(ws, package), targets_with(ws, package, Path(event.data["path"]).name)
        if own and cmake and targets:
            folder = own.as_posix()[:-len(name) - 1]
            folder = Path(folder).relative_to(ws.packages[package].folder.as_posix()).as_posix()
            draft = Draft(ws)
            text = draft.text(cmake)
            call = next((c for c in calls(text, "add_executable", "add_library") if c[2].split()[:1] == [targets[0]]))
            draft.set(cmake, f"{text[:call.end()]}\ntarget_include_directories({targets[0]} PRIVATE {folder}){text[call.end():]}")
            f.cause = f"The file exists in {folder}/, but the target {targets[0]} does not search that folder."
            f.confidence = SURE
            f.evidence.append(Evidence("file", "the header is here", ws.short(own)))
            f.fixes = draft.fix(f"Add {folder}/ to the include folders of {targets[0]}")
            return f
        f.cause = f"No installed package and no package in this workspace has {name}."
        apt = ws.apt_name(owner)
        if "/" in name and owner not in ws.installed and ws.apt_has(apt):
            f.cause = f"The package {owner} is not installed."
            f.confidence = SURE
            f.fixes = [manual(f"Install {owner}", f"sudo apt install {apt}")]
        elif package in ws.packages:
            headers = {p.as_posix().split("/include/")[-1]: p for p in ws.files(package, (".hpp", ".h"))}
            near = closest(name, headers, 0.85)
            if near and path:
                draft = Draft(ws)
                draft.set(path, draft.text(path).replace(f'"{name}"', f'"{near}"').replace(f"<{name}>", f"<{near}>"))
                f.cause = f"There is no {name}; the package has {near}."
                f.fixes = draft.fix(f"Include {near} instead", Risk.REVIEW)
        return f
    # the header exists: the target is not linked to its package
    dep = owner if owner in ws.packages or owner in ws.installed else there.relative_to(next(r for r in roots if r in there.parents)).parts[0] if there else owner
    cmake = cmake_path(ws, package)
    targets = targets_with(ws, package, Path(event.data["path"]).name)
    f.cause = f"The header belongs to the package {dep}, which is available, but the target that compiles this file is not linked to it."
    if there:
        f.evidence.append(Evidence("system", f"the header exists: {there}"))
    if cmake and len(targets) >= 1:
        draft = Draft(ws)
        text = draft.text(cmake)
        missing = [] if has_find_package(text, dep) else [f"find_package({dep})"]
        add_find_package(draft, package, dep)
        for target in targets:
            link_target(draft, package, target, dep)
        add_depend(draft, package, dep)
        f.confidence = SURE
        f.evidence.append(Evidence("file", f"target {', '.join(targets)} is not linked to {dep}" + (f"; {missing[0]} is missing too" if missing else ""), ws.short(cmake)))
        f.fixes = draft.fix(f"Link {', '.join(targets)} to {dep}")
    return f


@rule("undefined-reference", "Code is declared and called, but never compiled or linked", "build", r"undefined reference to", ("linker",))
def undefined(ctx, event, m):
    ws, symbol, package = ctx.ws, event.data["symbol"], event.package
    f = ctx.finding("undefined-reference", event, f"{symbol} is used but not linked", "", LIKELY, f"{package}/{symbol[:80]}")
    using = re.match(r"(?:.*[/(])?([\w.\-]+\.(?:cpp|cc|cxx|c)):", event.text) or re.match(r".*?([\w\-]+\.(?:cpp|cc|cxx|c))\.o", event.text)
    targets = targets_with(ws, package, using[1]) if using else []
    support = re.search(r"get_\w*type_support\w*<([\w]+)::(?:msg|srv|action)::", symbol) or re.search(r"rosidl_typesupport_\w+__get_\w+__(\w+?)__(?:msg|srv|action)__", symbol)
    dep = support[1] if support else ""
    outside = re.match(r"(?:vtable for |typeinfo for )?([a-z][a-z0-9_]*)::", symbol)
    if not dep and outside and (outside[1] in ws.installed or outside[1] in ws.packages and outside[1] != package):
        dep = outside[1]
    if dep and targets:
        draft = Draft(ws)
        add_find_package(draft, package, dep)
        linked = [t for t in targets if link_target(draft, package, t, dep)]
        add_depend(draft, package, dep)
        f.cause = f"The code comes from the package {dep}, but {', '.join(targets)} is not linked to it."
        if linked:
            f.confidence, f.fixes = SURE, draft.fix(f"Link {', '.join(linked)} to {dep}")
        return f
    if symbol == "main":
        f.cause = "The program has no main() function in the files given to add_executable."
        return f
    vtable = re.match(r"(?:vtable|typeinfo) for (.+)", symbol)
    name = re.sub(r"\(.*", "", symbol).split("::")[-1].strip()
    owner = "::".join(re.sub(r"\(.*", "", symbol).split("::")[-2:-1])
    if vtable:
        f.cause = f"The class {vtable[1]} has a virtual function that is declared but never defined, or its .cpp file is not in CMakeLists.txt."
        name, owner = "", vtable[1].split("::")[-1]
    word = re.escape(name) or r"\w+"
    pattern = re.compile(rf"\b{re.escape(owner)}\s*::\s*~?{word}\s*\(" if owner and not owner.islower() or vtable
                         else rf"^[\w:<>,&*\s]*\b{re.escape(name)}\s*\([^;{{}}]*\)\s*(?:const\s*)?(?:noexcept\s*)?\{{", re.M)
    if package not in ws.packages:
        f.cause = f.cause or f"{symbol} is declared, but no compiled file or linked library defines it."
        return f
    defined = [p for p in ws.files(package, (".cpp", ".cc", ".cxx", ".c")) if pattern.search(read(p) or "")]
    cmake = cmake_path(ws, package)
    text = read(cmake) if cmake else None
    lost = [p for p in defined if text is not None and p.name not in blank_comments(text)]
    if len(lost) == 1 and targets and text is not None:
        relative = lost[0].relative_to(ws.packages[package].folder).as_posix()
        draft = Draft(ws)
        now = draft.text(cmake)
        for target in targets:
            call = next(c for c in calls(now, "add_executable", "add_library") if c[2].split()[:1] == [target])
            now = f"{now[:call.end() - 1].rstrip()} {relative}{now[call.end() - 1:]}"
        draft.set(cmake, now)
        f.cause = f"It is defined in {relative}, but CMakeLists.txt does not compile that file into {', '.join(targets)}."
        f.confidence = SURE
        f.evidence.append(Evidence("file", "defined here", ws.short(lost[0]), (read(lost[0]) or "")[:pattern.search(read(lost[0]) or "").start()].count("\n") + 1))
        f.fixes = draft.fix(f"Compile {relative} into {', '.join(targets)}")
    elif defined:
        f.cause = f"It is defined in {ws.short(defined[0])}, which belongs to another target. Link that library to the target that uses it."
    else:
        f.cause = f.cause or f"{symbol} is declared, but nothing in {package} defines it and no linked library provides it."
    return f


@rule("removed-api", "A CMake command that this ROS 2 version no longer has", "build", r"Unknown CMake command\s+\"(\w+)\"", ("cmake",))
def unknown_command(ctx, event, m):
    ws, name, package = ctx.ws, m[1], event.package
    path, line = ws.to_source(event.data.get("path") or "CMakeLists.txt", package), event.data.get("line", 0)
    text = read(path) if path else None
    owner = COMMANDS.get(name, "")
    folder = ws.share(owner) if owner else None
    exists = bool(folder) and any(re.search(rf"\b(?:function|macro)\s*\(\s*{name}\b", read(p) or "", re.I) for p in folder.rglob("*.cmake"))
    if name == "ament_target_dependencies" and not exists and text is not None and (ws.has_ros or ws.distro):
        f = ctx.finding("removed-api", event, "ament_target_dependencies no longer exists",
                        f"ROS 2 {ws.distro.title() or 'Lyrical'} removed ament_target_dependencies. Targets are now linked with target_link_libraries.",
                        SURE if ws.has_ros else LIKELY, package)
        draft = Draft(ws)
        now = draft.text(path)
        for call in reversed(calls(now, name)):
            words = [w for w in call[2].split() if w not in ("PUBLIC", "PRIVATE", "INTERFACE", "SYSTEM")]
            others = [c for c in calls(now, "target_link_libraries") if c[2].split()[:1] == words[:1]]
            keyword = next((w for c in others for w in c[2].split() if w in ("PUBLIC", "PRIVATE", "INTERFACE")), "")
            if not others:
                keyword = next((w for w in call[2].split() if w in ("PUBLIC", "INTERFACE")), "")
            links = "".join(f"\n  ${{{w}_TARGETS}}" for w in words[1:])
            now = f"{now[:call.start()]}target_link_libraries({words[0]}{' ' + keyword if keyword else ''}{links}){now[call.end():]}"
        draft.set(path, now)
        f.evidence.append(file_evidence(ws, path, line))
        f.fixes = draft.fix("Use target_link_libraries instead")
        f.fixes.append(manual("See everything else that changed between ROS 2 versions",
                              f"pip install distrohop && distrohop scan src --to {ws.distro or 'lyrical'}"))
        return f
    if name == "ament_target_dependencies" and not exists and ws.distro in ("lyrical", "rolling"):  # the source is not here
        return ctx.finding("removed-api", event, "ament_target_dependencies no longer exists",
                           f"ROS 2 {ws.distro.title()} removed ament_target_dependencies. Targets are now linked with target_link_libraries.", LIKELY, package,
                           fixes=[manual("Use target_link_libraries(<target> ${<package>_TARGETS}) instead")])
    if exists or owner and not folder:
        f = ctx.finding("cmake-find-package-missing", event, f"{name} needs find_package({owner})",
                        f"The command {name} comes from {owner}, which CMakeLists.txt does not load.", SURE if exists else LIKELY, f"{package}/{name}", phase="build")
        if path and text is not None and exists:
            draft = Draft(ws)
            if add_find_package(draft, package, owner):
                add_depend(draft, package, owner, "buildtool_depend" if owner.startswith(("ament", "rosidl")) else "depend")
                f.fixes = draft.fix(f"Add find_package({owner} REQUIRED)")
        elif owner:
            f.fixes = [manual(f"Install {owner}", f"sudo apt install {ws.apt_name(owner)}")]
        return f
    f = ctx.finding("cmake-command-unknown", event, f"CMake does not know the command {name}",
                    f"{name} is misspelled, or the package that provides it was not loaded with find_package.", LIKELY, f"{package}/{name}", phase="build")
    near = closest(name, [*COMMANDS, "add_executable", "add_library", "target_link_libraries", "target_include_directories", "find_package",
                          "target_compile_features", "install", "include_directories", "add_compile_options"], 0.85)
    if near and path:
        draft = Draft(ws)
        if draft.replace_word(path, line, name, near):
            f.cause, f.fixes = f"{name} is a misspelling of {near}.", draft.fix(f"Change {name} to {near}")
    return f


@rule("cmake-target-missing", "A linked target belongs to a package that is not loaded", "build", r"links to:\s+(\S+)::(\S+)\s+but the target was not found", ("cmake",))
def target_missing(ctx, event, m):
    ws, dep, package = ctx.ws, m[1], event.package
    f = ctx.finding("cmake-target-missing", event, f"{m[1]}::{m[2]} is linked but {dep} is not loaded", "", LIKELY, f"{package}/{dep}")
    cmake = cmake_path(ws, package)
    if cmake and not has_find_package(read(cmake) or "", dep):
        f.cause = f"CMakeLists.txt links {m[1]}::{m[2]} but never calls find_package({dep})."
        f.confidence = SURE
        if dep in ws.packages or dep in ws.installed:
            draft = Draft(ws)
            add_find_package(draft, package, dep)
            add_depend(draft, package, dep)
            f.fixes = draft.fix(f"Add find_package({dep} REQUIRED)")
        elif ws.has_ros:
            f.fixes = [manual(f"Install {dep}", f"sudo apt install {ws.apt_name(dep)}")]
    else:
        f.cause = f"{dep} is loaded, but it has no target called {m[2]}. Check the spelling, or link ${{{dep}_TARGETS}}."
    return f


@rule("source-file-missing", "CMakeLists.txt names a file that does not exist", "build",
      r"Cannot find source file:\s+(\S+)|the passed file\s+'([^']+)'\s+doesn't\s+exist", ("cmake",))
def source_missing(ctx, event, m):
    ws, name, package = ctx.ws, m[1] or m[2], event.package
    f = ctx.finding("source-file-missing", event, f"{name} does not exist", f"CMakeLists.txt of {package} lists {name}, but there is no such file.", LIKELY, f"{package}/{name}")
    cmake = cmake_path(ws, package)
    if not cmake:
        return f
    folder = ws.packages[package].folder
    if (folder / name).exists():
        return None
    f.confidence = SURE
    text = read(cmake) or ""
    f.evidence.append(file_evidence(ws, cmake, text[:max(text.find(name), 0)].count("\n") + 1))
    near = closest(name, [p.relative_to(folder).as_posix() for p in ws.files(package, (Path(name).suffix,)) if p.relative_to(folder).as_posix() not in text], 0.7)
    if near and text.count(name) == 1:
        draft = Draft(ws)
        draft.set(cmake, draft.text(cmake).replace(name, near))
        f.cause += f" The package has {near}, which nothing uses yet."
        f.fixes = draft.fix(f"Change {name} to {near}")
    return f


@rule("rosidl-group-missing", "An interface package does not say that it is one", "build", r"Packages installing interfaces must include", ("cmake",))
def group(ctx, event, m):
    ws, package = ctx.ws, event.package
    line = "<member_of_group>rosidl_interface_packages</member_of_group>"
    f = ctx.finding("rosidl-group-missing", event, f"{package} is not marked as an interface package", f"package.xml must contain {line}.", SURE, package)
    if package in ws.packages:
        path = ws.packages[package].folder / "package.xml"
        draft = Draft(ws)
        text = draft.text(path)
        spot = re.search(r"^([ \t]*)<export>", text, re.M) or re.search(r"^([ \t]*)</package>", text, re.M)
        if spot:
            draft.set(path, f"{text[:spot.start()]}{spot[1] or '  '}{line}\n{text[spot.start():]}")
        f.fixes = draft.fix("Add the line to package.xml")
    return f


@rule("interface-name", "A message field name breaks the ROS 2 naming rule", "build", r"'(\w+)' is an\s+invalid\s+field\s+name", ("cmake", "traceback"))
def field_name(ctx, event, m):
    ws, name, package = ctx.ws, m[1], event.package
    good = re.sub(r"_+", "_", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()).strip("_")
    f = ctx.finding("interface-name", event, f"The message field {name} is not allowed",
                    f"ROS 2 field names may only use lower-case letters, digits and single underscores. {name} must become {good}.", SURE, f"{package}/{name}")
    spots = []
    for path in ws.files(package, (".msg", ".srv", ".action")) if package in ws.packages else []:
        text = read(path) or ""
        hit = re.search(rf"^[ \t]*[\w/\[\]<>=]+[ \t]+{name}\b", text, re.M)
        if hit:
            spots.append(path)
            f.evidence.append(file_evidence(ws, path, text[:hit.end()].count("\n") + 1))
    if len(spots) == 1 and re.fullmatch(r"[a-z][a-z0-9_]*", good) and not re.search(rf"\s{good}\b", read(spots[0]) or ""):
        draft = Draft(ws)
        draft.set(spots[0], re.sub(rf"\b{name}\b", good, draft.text(spots[0])))
        users = [p for p in ws.files(suffixes=(".cpp", ".cc", ".cxx", ".hpp", ".h", ".py")) if re.search(rf"\b{name}\b", read(p) or "")]
        for path in users:
            draft.set(path, re.sub(rf"((?:\.|->)){name}\b|\b{name}(?=\s*=[^=])", lambda h: (h[1] or "") + good, draft.text(path)))
        f.fixes = draft.fix(f"Rename {name} to {good}" + (f" in the message and {len(users)} file(s) that use it" if users else ""), Risk.REVIEW if users else Risk.SAFE)
    return f


PRIMITIVES = ("bool", "byte", "char", "float32", "float64", "int8", "uint8", "int16", "uint16", "int32", "uint32", "int64", "uint64", "string", "wstring")


@rule("interface-type", "A message uses a type that does not exist, or whose package is not listed", "build",
      r"Error processing '[^']*' of '([\w/]+)':\s+'+(\w+)'\s+is\s+an\s+invalid\s+message|rosidl_\w+.*?KeyError: '([a-z]\w*)'", ("cmake", "traceback"))
def field_type(ctx, event, m):
    ws, package = ctx.ws, event.package
    if m[2]:
        name = m[2]
        f = ctx.finding("interface-type", event, f"There is no message type called {name}", f"{m[1]} uses {name}, which is neither a basic type nor a message name.", SURE, f"{package}/{name}")
        spots = [(p, i) for p in (ws.files(package, (".msg", ".srv", ".action")) if package in ws.packages else [])
                 for i, line in enumerate((read(p) or "").split("\n"), 1) if re.match(rf"\s*{name}\b", line)]
        f.evidence += [file_evidence(ws, p, i) for p, i in spots[:3]]
        near = closest(name, PRIMITIVES, 0.8)
        if near and len(spots) == 1:
            draft = Draft(ws)
            if draft.replace_word(*spots[0], name, near):
                f.fixes = draft.fix(f"Change {name} to {near}", Risk.REVIEW)
        return f
    name = m[3]
    f = ctx.finding("interface-type", event, f"The messages of {package} use {name}, but do not list it", f"A message in {package} has a field from {name}. rosidl_generate_interfaces must name {name} "
                    "under DEPENDENCIES, and package.xml must depend on it.", LIKELY, f"{package}/{name}")
    cmake = cmake_path(ws, package)
    if cmake and (ws.share(name) or name in ws.packages):
        draft = Draft(ws)
        add_find_package(draft, package, name)
        add_depend(draft, package, name)
        text = draft.text(cmake)
        found = calls(text, "rosidl_generate_interfaces")
        if len(found) == 1 and not re.search(rf"\b{name}\b", found[0][2]):
            call = found[0]
            inner = text[call.start(2):call.end(2)]
            new = re.sub(r"\bDEPENDENCIES\b", f"DEPENDENCIES {name}", inner, count=1) if re.search(r"\bDEPENDENCIES\b", inner) else inner.rstrip() + f"\n  DEPENDENCIES {name}\n"
            draft.set(cmake, text[:call.start(2)] + new + text[call.end(2):])
            f.confidence, f.fixes = SURE, draft.fix(f"List {name} as a dependency of the messages")
    return f


@rule("cmake-syntax", "CMakeLists.txt cannot be read", "build", r"Parse error\.\s+([^\n]+)", ("cmake",))
def cmake_syntax(ctx, event, m):
    ws, line = ctx.ws, event.data.get("line", 0)
    path = ws.to_source(event.data.get("path") or "CMakeLists.txt", event.package)
    f = ctx.finding("cmake-syntax", event, f"CMakeLists.txt of {event.package or 'the package'} has a syntax error", squeeze(m[1]) + " The mistake is on the line shown or just above it.", LIKELY, event.package)
    if path and line:
        f.confidence = SURE
        f.evidence.append(file_evidence(ws, path, line))
    f.fixes = [manual("Close every bracket and quote in the command shown")]
    return f


@rule("package-xml-invalid", "package.xml is not valid XML", "build",
      r"Error parsing '([^']+package\.xml)'|(?:package\.xml|InvalidPackage).*?(?:not well-formed|mismatched tag|no element found|is invalid)|ExpatError|"
      r"Error\(s\) in package '([^']+package\.xml)'", ("text", "traceback", "ros"))
def package_xml(ctx, event, m):
    ws = ctx.ws
    named = re.search(r"['\"\s]([^'\"\s]+package\.xml)", event.text)
    path = ws.to_source(named[1], event.package) if named else None
    if path is None and event.package in ws.packages:
        path = ws.packages[event.package].folder / "package.xml"
    broken = [p for p in ws.packages.values() if p.error]
    if path is None and len(broken) == 1:
        path = broken[0].folder / "package.xml"
    if path is None:
        if not (named or event.package):
            return None
        why = re.search(r"(?:ExpatError: |Error\(s\) in package[^\n]*\n)(.+)", event.text)
        return ctx.finding("package-xml-invalid", event, f"package.xml of {event.package or named[1]} is not valid", squeeze(why[1]) if why else "The XML is broken.", LIKELY,
                           f"{event.package or named[1]}/package.xml")
    text = read(path) or ""
    package = ws.package_of(path)
    where = re.search(r"line (\d+), column \d+", (ws.packages[package].error if package in ws.packages else "") or event.text)
    f = ctx.finding("package-xml-invalid", event, f"package.xml of {package or path.parent.name} is not valid", "", LIKELY, ws.short(path))
    if package in ws.packages and ws.packages[package].error:
        f.confidence = SURE
        f.cause = f"The XML is broken: {ws.packages[package].error}."
        fixed = repair_xml(text, int(where[1]) if where else 1)
        if where:
            f.evidence.append(file_evidence(ws, path, int(where[1])))
        if fixed:
            draft = Draft(ws)
            draft.set(path, fixed)
            f.fixes = draft.fix("Close the tag")
    else:
        why = re.search(r"Error\(s\) in package[^\n]*\n(.+)", event.text, re.S)
        f.cause = squeeze(why[1]) if why else "A required entry is missing or wrong."
    return f


@rule("install-path-missing", "CMakeLists.txt installs a folder or file that does not exist", "build", r"file INSTALL cannot find\s+\"([^\"]+)\"", ("cmake",))
def install_missing(ctx, event, m):
    ws, package, name = ctx.ws, event.package, Path(m[1]).name
    f = ctx.finding("install-path-missing", event, f"{package} installs {name}, which does not exist", f"CMakeLists.txt installs {name}, but the package has no such file or folder.", LIKELY, f"{package}/{name}")
    cmake = cmake_path(ws, package)
    if not cmake:
        return f
    folder, draft = ws.packages[package].folder, Draft(ws)
    text = draft.text(cmake)
    call = next((c for c in calls(text, "install") if re.search(rf"(?<![\w/.-]){re.escape(name)}/?(?=\s|$)", c[2])), None)
    if call is None or (folder / name).exists():
        return f
    f.confidence = SURE
    f.evidence.append(file_evidence(ws, cmake, text[:call.start()].count("\n") + 1))
    words = call[2].split()
    near = closest(name, [p.name for p in folder.iterdir() if p.name not in words], 0.8)
    if near:
        body, title = re.sub(rf"(?<![\w/.-]){re.escape(name)}(?=/?(?:\s|$))", near, call[2]), f"Install {near} instead of {name}"
    else:
        body, title = re.sub(rf"\s+{re.escape(name)}/?(?=\s|$)", "", call[2]), f"Stop installing {name}"
        if not re.match(r"\s*(?:DIRECTORY|FILES|PROGRAMS)\s+(?!DESTINATION)\S", body):
            draft.set(cmake, text[:call.start()] + text[call.end():].lstrip("\n"))
            f.fixes = draft.fix(title, Risk.REVIEW)
            return f
    draft.set(cmake, text[:call.start(2)] + body + text[call.end(2):])
    f.fixes = draft.fix(title, Risk.REVIEW, "If the folder should exist, create it instead.")
    return f


@rule("compile-error", "The C++ code has an error", "build", r": error: ", ("compiler",))
def compile_error(ctx, event, m):
    ws, message = ctx.ws, event.data["message"]
    path, line = ws.to_source(event.data["path"], event.package), event.data["line"]
    where = f"{ws.short(path) if path else event.data['path']}:{line}"
    f = ctx.finding("compile-error", event, f"C++ error in {where}", message[:1].upper() + message[1:] + ".", LIKELY, where)
    if path is None:
        return f
    f.evidence.append(file_evidence(ws, path, line))
    hint = re.search(r"[‘'`](\w+)[’'](?:.*?); did you mean [‘'`](?:\w+::)*(\w+)[’']\?", message)
    draft = Draft(ws)
    if hint:
        old = re.search(r"no member named [‘'`](\w+)[’']", message)  # every other message starts with the wrong name
        old = old[1] if old else hint[1]
        lines = draft.text(path).split("\n")
        col = event.data["col"]
        if 0 < line <= len(lines) and col:
            text = lines[line - 1]
            spot = next((s.start() for s in re.finditer(rf"\b{re.escape(old)}\b", text) if abs(s.start() - (col - 1)) <= len(old)), None)
            if spot is not None:
                lines[line - 1] = text[:spot] + hint[2] + text[spot + len(old):]
                draft.set(path, "\n".join(lines))
                f.fixes = draft.fix(f"Change {old} to {hint[2]}", why="The compiler suggests this name.")
    elif re.match(r"expected [‘'`][,;]?.*;[’'].* before", message):
        lines = draft.text(path).split("\n")
        at = line - 1
        if at < len(lines) and not lines[at][:max(event.data["col"] - 1, 0)].strip():  # the statement ended on a line above
            at -= 1
            while at > 0 and (not lines[at].strip() or lines[at].strip().startswith("//")):
                at -= 1
        code = re.sub(r"\s*//.*$", "", lines[at]) if at < len(lines) else ""
        if code.strip() and code.rstrip()[-1] not in ";{},(":
            lines[at] = code.rstrip() + ";" + lines[at][len(code.rstrip()):]
            draft.set(path, "\n".join(lines))
            f.fixes = draft.fix(f"Add the missing ; on line {at + 1}")
    return f


@rule("stale-cmake-cache", "The build folder belongs to a workspace that was moved or copied", "build",
      r"CMakeCache\.txt directory\s+(\S+)\s+is\s+different|The source\s+\"[^\"]+\"\s+does\s+not\s+match\s+the\s+source", ("cmake", "text"))
def stale(ctx, event, m):
    folder = f"build/{event.package} install/{event.package}" if event.package else "build install"
    return ctx.finding("stale-cmake-cache", event, "The build folder is from another location", "The workspace was moved, copied or built in another container, so CMake's saved paths are wrong.",
                       LIKELY, event.package, fixes=[manual("Delete the old build output and build again", f"rm -r {folder}", "colcon build")])


@rule("build-out-of-memory", "The compiler was stopped because memory ran out", "build",
      r"Killed signal terminated program|virtual memory exhausted|cc1plus: out of memory|c\+\+: internal compiler error: Killed", ())
def build_memory(ctx, event, m):
    return ctx.finding("build-out-of-memory", event, "The computer ran out of memory while compiling", "Too many files were compiled at the same time, so Linux stopped the compiler. The code itself may be fine.",
                       LIKELY, event.package, fixes=[manual("Build with fewer jobs", "MAKEFLAGS=-j1 colcon build --parallel-workers 1")])


@rule("disk-full", "The disk is full", "build", r"No space left on device", ())
def disk(ctx, event, m):
    return ctx.finding("disk-full", event, "The disk is full", "A file could not be written because there is no free space.", LIKELY,
                       fixes=[manual("See what uses the space", "df -h .", "du -sh build install log ~/.ros/log")])


@rule("build-files-not-writable", "The build output belongs to another user", "build", r"Permission denied:?\s+'?([^'\s]*(?:/build/|/install/|/log/)[^'\s]*)", ())
def not_writable(ctx, event, m):
    return ctx.finding("build-files-not-writable", event, "The build folders belong to another user", "The workspace was probably built once with sudo, so your user may not change those files now.",
                       LIKELY, fixes=[manual("Take the folders back, and build without sudo", 'sudo chown -R "$USER": build install log')])


@rule("duplicate-package", "Two packages have the same name", "build", r"Duplicate package names not supported:?\s*(.*)", ())
def duplicate(ctx, event, m):
    return ctx.finding("duplicate-package", event, "Two packages in the workspace have the same name", "colcon cannot build " + squeeze(m[1]).strip(" -:") + ".", SURE,
                       fixes=[manual("Leave one copy out of the build", "touch path/to/the/copy/COLCON_IGNORE")])


@rule("python-setup-file-missing", "setup.py lists a data file that does not exist", "build", r"can't copy '([^']+)': doesn't exist or not a regular file", ())
def data_file(ctx, event, m):
    f = ctx.finding("python-setup-file-missing", event, f"setup.py installs {m[1]}, which does not exist", "data_files in setup.py names a file that is missing, or a folder (only files are allowed).", LIKELY, f"{event.package}/{m[1]}")
    path = ctx.ws.to_source("setup.py", event.package)
    if path:
        text = read(path) or ""
        f.evidence.append(file_evidence(ctx.ws, path, text[:max(text.find(m[1]), 0)].count("\n") + 1))
    return f
