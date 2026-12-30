"""Failures of running nodes: parameters, plugins, communication, transforms, crashes, hardware."""
from __future__ import annotations

import re
from pathlib import Path

from ..model import Confidence, Evidence, Risk, Severity
from ..workspace import closest, read
from .base import Draft, file_evidence, manual, python_fix, rule, squeeze

SURE, LIKELY, MAYBE = Confidence.CONFIRMED, Confidence.LIKELY, Confidence.POSSIBLE
YAML = (".yaml", ".yml")


def process_info(ctx, process: str) -> str:
    """The command line of a process, from launch's 'process has died' message."""
    for event in ctx.log.events:
        if event.process == process and "cmd '" in event.text:
            return event.text.split("cmd '", 1)[1].rsplit("'", 1)[0]
    return ""


def param_files(ctx, process: str) -> list[Path]:
    """Source parameter files given to a process; all YAML files when that is unknown."""
    given = re.findall(r"--params-file (\S+)", process_info(ctx, process))
    mapped = [p for p in (ctx.ws.to_source(g) for g in given) if p]
    return mapped or ctx.ws.files(suffixes=YAML)


def yaml_key(path: Path, key: str) -> list[tuple[int, str]]:
    return [(i, line) for i, line in enumerate((read(path) or "").split("\n"), 1) if re.match(rf"\s*{re.escape(key)}\s*:", line)]


@rule("parameter-type", "A parameter in a YAML file has the wrong type", "run",
      r"parameter '([^']+)' has invalid type: .*?is of type \{(\w+)\}, setting it to \{(\w+)\}|"
      r"Trying to set parameter '([^']+)' to '([^']*)' of type '(\w+)', expecting type '(\w+)'", ("text", "ros", "traceback"))
def parameter_type(ctx, event, m):
    ws = ctx.ws
    name, want, got = (m[1], m[2], m[3]) if m[1] else (m[4], m[7].lower(), m[6].lower())
    names = {"not_set": "not set", "bool": "true/false", "integer": "whole number", "double": "decimal number", "string": "text"}
    f = ctx.finding("parameter-type", event, f"The parameter {name} has the wrong type",
                    f"The node expects a {names.get(want, want)} for {name}, but the parameter file gives a {names.get(got, got)}.", LIKELY, f"{event.process}/{name}")
    hits = [(p, i, line) for p in param_files(ctx, event.process) for i, line in yaml_key(p, name.split(".")[-1])]
    for path, line, _ in hits[:2]:
        f.evidence.append(file_evidence(ws, path, line))
    if len(hits) == 1:
        path, number, line = hits[0]
        value = re.match(r"(\s*[^:]+:\s*)(['\"]?)(.*?)\2(\s*(?:#.*)?)$", line)
        new = None
        raw = value[3].strip() if value else ""
        if want == "double" and re.fullmatch(r"[+-]?\d+", raw):
            new = raw + ".0"
        elif want == "double" and re.fullmatch(r"[+-]?\d*\.\d+(?:[eE][+-]?\d+)?", raw):
            new = raw
        elif want == "integer" and re.fullmatch(r"[+-]?\d+(?:\.0+)?", raw):
            new = raw.split(".")[0]
        elif want == "bool" and raw.lower() in ("true", "false", "1", "0"):
            new = "true" if raw.lower() in ("true", "1") else "false"
        elif want == "string" and raw and not value[2]:
            new = f'"{raw}"'
        if new is not None:
            draft = Draft(ws)
            lines = draft.text(path).split("\n")
            lines[number - 1] = f"{value[1]}{new}{value[4]}"
            draft.set(path, "\n".join(lines))
            f.confidence = SURE
            f.fixes = draft.fix(f"Write {new} instead of {value[2]}{raw}{value[2]}")
    return f


@rule("parameter-file-invalid", "A parameter file does not have the shape ROS 2 needs", "run", r"Couldn't parse params file: '--params-file (\S+?)'\. Error: (.+?)(?:, at |$)", ("ros", "text", "traceback"))
def parameter_file(ctx, event, m):
    ws, message = ctx.ws, m[2]
    path = ws.to_source(m[1])
    line = int(re.search(r"line (\d+)", message)[1]) if re.search(r"line (\d+)", message) else 0
    syntax = "Error parsing a event" in message or "scanner" in message
    f = ctx.finding("yaml-syntax" if syntax else "parameter-file-invalid", event, f"ROS 2 cannot read {Path(m[1]).name}", message + ".", LIKELY, ws.short(path) if path else m[1], phase="run")
    if path is None:
        return f
    text = read(path) or ""
    lines = text.split("\n")
    draft = Draft(ws)
    tabs = [i for i, t in enumerate(lines, 1) if re.match(r" *\t", t)]
    wrong = [i for i, t in enumerate(lines, 1) if (w := re.match(r"\s*([\w]+)\s*:\s*(?:#.*)?$", t)) and w[1] != "ros__parameters"
             and re.sub(r"_+", "_", w[1]).lower() in ("ros_parameters", "ros_parameter", "ros_params", "rosparameters")]
    if tabs:
        f.rule, f.title = "yaml-syntax", f"{path.name} is indented with a tab"
        f.cause = "YAML does not allow tabs for indentation; only spaces work."
        f.evidence.append(file_evidence(ws, path, tabs[0]))
        import yaml
        for i in tabs:
            above = next((t for t in reversed(lines[:i - 1]) if t.strip() and not t.lstrip().startswith("#") and "\t" not in t), "")
            pad = re.match(r" *", above)[0] + ("  " if above.rstrip().endswith(":") else "")
            lines[i - 1] = pad + lines[i - 1].lstrip()
        try:
            yaml.safe_load("\n".join(lines))
        except yaml.YAMLError:
            return f
        draft.set(path, "\n".join(lines))
        f.confidence, f.fixes = SURE, draft.fix("Replace the tab with spaces")
    elif wrong:
        word = lines[wrong[0] - 1].split(":")[0].strip()
        f.cause = f"The key is written {word}; it must be ros__parameters, with two underscores."
        f.evidence.append(file_evidence(ws, path, wrong[0]))
        for i in wrong:
            draft.replace_word(path, i, lines[i - 1].split(":")[0].strip(), "ros__parameters")
        f.confidence, f.fixes = SURE, draft.fix("Write ros__parameters")
    elif "before ros__parameters" in message and 0 < line <= len(lines):
        at = line - 1
        pad = re.match(r" *", lines[at])[0]
        top = at
        while top > 0 and (not lines[top].strip() or len(re.match(r" *", lines[top])[0]) >= len(pad)):
            top -= 1
        end = at
        while end < len(lines) and (not lines[end].strip() or len(re.match(r" *", lines[end])[0]) >= len(pad)):
            end += 1
        f.cause = f"The parameters of {lines[top].strip().rstrip(':')} are not under a ros__parameters key, which every node section needs."
        f.evidence.append(file_evidence(ws, path, line))
        if pad:
            block = [("  " + t if t.strip() else t) for t in lines[top + 1:end]]
            draft.set(path, "\n".join([*lines[:top + 1], pad + "ros__parameters:", *block, *lines[end:]]))
            f.confidence, f.fixes = SURE, draft.fix("Put the parameters under ros__parameters")
    elif syntax:
        import yaml
        try:
            yaml.safe_load(text)
        except yaml.YAMLError as err:
            mark = getattr(err, "problem_mark", None)
            f.cause = f"The YAML is broken: {getattr(err, 'problem', None) or 'syntax error'}" + (f" at line {mark.line + 1}." if mark else ".")
            f.confidence = SURE
            if mark:
                f.evidence.append(file_evidence(ws, path, mark.line + 1))
    return f


@rule("parameter-undeclared", "A node reads a parameter it never declared", "run",
      r"ParameterNotDeclaredException'?\s*(?:.*?what\(\):\s+|\S*: )(?:parameter )?'?([\w.\-/]+)'?|"
      r"ParameterNotDeclaredException: \('Invalid access to undeclared parameter\(s\)', \['([^']+)'", ("text", "traceback", "ros"))
def undeclared(ctx, event, m):
    ws, name = ctx.ws, m[1] or m[2]
    f = ctx.finding("parameter-undeclared", event, f"The parameter {name} is read but never declared",
                    f"ROS 2 only lets a node read parameters it has declared. Add a declare_parameter call for {name} with a sensible default before it is read.", LIKELY, f"{event.process}/{name}")
    for path in ws.files(suffixes=(".cpp", ".hpp", ".py", ".cc")):
        text = read(path) or ""
        hit = re.search(rf"get_parameter(?:_or)?\s*(?:<[^>]*>)?\(\s*['\"]{re.escape(name)}['\"]", text)
        if hit and not re.search(rf"declare_parameter\s*(?:<[^>]*>)?\(\s*['\"]{re.escape(name)}['\"]", text):
            f.confidence = SURE
            f.evidence.append(file_evidence(ws, path, text[:hit.start()].count("\n") + 1, "read here"))
    return f


def plugin_finding(ctx, event, name: str, rule_id: str, what: str, declared: list[str]):
    ws = ctx.ws
    f = ctx.finding(rule_id, event, f"There is no {what} called {name}", f"No installed package provides {name}.", LIKELY, name)
    known = set(ws.plugins) | set(declared)
    places = []
    for path in ws.files(suffixes=(*YAML, ".xacro", ".urdf", ".xml", ".py")):
        for i, line in enumerate((read(path) or "").split("\n"), 1):
            if re.search(rf"(?<![\w/:]){re.escape(name)}(?![\w/:])", line):
                places.append((path, i))
    for path, line in places[:3]:
        f.evidence.append(file_evidence(ws, path, line))
    near = closest(name, known, 0.85)
    if near:
        f.cause = f"{name} does not exist. {near} does" + (f", in the package {ws.plugins[near]}." if near in ws.plugins else ".")
        f.confidence = SURE if near in ws.plugins or near in declared else LIKELY
        if len(places) == 1:
            draft = Draft(ws)
            path, line = places[0]
            lines = draft.text(path).split("\n")
            lines[line - 1] = lines[line - 1].replace(name, near)
            draft.set(path, "\n".join(lines))
            f.fixes = draft.fix(f"Change {name} to {near}")
        return f
    package = re.split(r"[/:]", name)[0]
    if name in ws.plugins:
        f.cause = f"{name} is installed (in {ws.plugins[name]}), but the program could not load it. The workspace may not be loaded in the shell that started it."
    elif package in ws.installed or package in ws.packages:
        have = sorted(p for p in known if re.split(r"[/:]", p)[0] == package)
        f.cause = f"The package {package} exists but has no {name}." + (f" It has: {', '.join(have[:8])}." if have else "")
    elif ws.has_ros:
        f.cause = f"The package {package}, which should provide {name}, is not installed."
        f.confidence = SURE
        apt = ws.apt_name(package)
        if ws.apt_has(apt):
            f.fixes = [manual(f"Install {package}", f"sudo apt install {apt}")]
    return f


@rule("plugin-missing", "A plugin named in a config or robot model does not exist", "run",
      r"plugin descriptions the class (\S+) with base class type (\S+) does not exist\. Declared types are\s*([^\n]*)|Loader for controller '[^']+' \(type '([^']+)'\) not found", ("ros", "text", "traceback"))
def plugin(ctx, event, m):
    return plugin_finding(ctx, event, m[1] or m[4], "plugin-missing", "plugin" if m[1] else "controller type", (m[3] or "").split())


@rule("controller-type-missing", "A controller has no type in the controller configuration", "run", r"The 'type' param was not defined for '([^']+)'", ("ros",))
def controller_type(ctx, event, m):
    ws, name = ctx.ws, m[1]
    f = ctx.finding("controller-type-missing", event, f"The controller {name} has no type",
                    f"The launch file starts {name}, but the controller_manager parameters do not say which plugin it is.", LIKELY, name)
    options = [p for p in ws.plugins if p.split("/")[0] == name]
    for path in ws.files(suffixes=YAML):
        text = read(path) or ""
        spot = re.search(r"^/?(?:\S+/)?controller_manager:[ \t]*\n(\s*)ros__parameters:[ \t]*\n", text, re.M)
        if spot:
            f.evidence.append(file_evidence(ws, path, text[:spot.start()].count("\n") + 1, "no entry for this controller"))
            if len(options) == 1 and not re.search(rf"^\s*{re.escape(name)}\s*:", text, re.M):
                pad = spot[1].replace("\n", "") + "  "
                draft = Draft(ws)
                rest = re.match(r"(?:[ \t]*(?:#.*)?\n|%s\S.*\n?)*" % pad, text[spot.end():])
                at = spot.end() + len(rest[0].rstrip("\n")) if rest and rest[0].strip() else spot.end() - 1
                draft.set(path, f"{text[:at]}\n{pad}{name}:\n{pad}  type: {options[0]}{text[at:]}")
                f.confidence, f.fixes = SURE, draft.fix(f"Add {name} with type {options[0]}")
            break
    return f


@rule("qos-incompatible", "A publisher and a subscriber cannot talk because of their QoS settings", "run",
      r"(?:New subscription discovered on topic '([^']+)', requesting|New publisher discovered on topic '([^']+)', offering) incompatible QoS\..*?Last incompatible policy: (\w+)", ("ros",))
def qos(ctx, event, m):
    ws, topic, policy = ctx.ws, "/" + (m[1] or m[2]).lstrip("/"), m[3].replace("_QOS_POLICY", "")
    explain = {"RELIABILITY": "The publisher sends 'best effort', but the subscriber insists on 'reliable'.",
               "DURABILITY": "The subscriber asks for stored messages ('transient local'), but the publisher does not keep any ('volatile').",
               "DEADLINE": "The publisher promises a slower rate than the subscriber demands.", "LIVELINESS": "The liveliness settings do not match."}
    f = ctx.finding("qos-incompatible", event, f"No messages get through on {topic}",
                    explain.get(policy, f"The {policy.lower()} settings do not match.") + " The connection is refused without an error, so the subscriber just waits.",
                    SURE, topic, view={"topics": [topic]})
    f.severity = Severity.ERROR
    leaf = topic.rsplit("/", 1)[-1]
    subs = []
    for path in ws.files(suffixes=(".cpp", ".hpp", ".py", ".cc")):
        text = read(path) or ""
        for kind, call in (("subscribed", r"create_subscription"), ("published", r"create_publisher")):
            for hit in re.finditer(rf"{call}\b(?:\s*<[^;(]*>)?\s*\((?:[^;]{{0,120}}?)['\"][\w/]*\b{re.escape(leaf)}['\"]([^;\n]*)", text):
                line = text[:hit.start()].count("\n") + 1
                f.evidence.append(file_evidence(ws, path, line, f"{kind} here"))
                if kind == "subscribed":
                    subs.append((path, text, hit))
    if policy == "RELIABILITY" and len(subs) == 1:
        path, text, hit = subs[0]
        draft = Draft(ws)
        if path.suffix == ".py":
            uses = list(re.finditer(r"ReliabilityPolicy\.RELIABLE\b", text))
            if len(uses) == 1:
                draft.set(path, text[:uses[0].start()] + "ReliabilityPolicy.BEST_EFFORT" + text[uses[0].end():])
            elif not uses and re.match(r"\s*,\s*[\w.]+\s*,\s*\d+\s*\)", hit[1]):
                new = re.sub(r"\d+(\s*\))$", r"qos_profile_sensor_data\1", hit[1].rstrip())
                text = text[:hit.start(1)] + new + text[hit.start(1) + len(hit[1].rstrip()):]
                spot = re.search(r"^from rclpy[^\n]*\n", text, re.M)
                if spot:
                    draft.set(path, text[:spot.end()] + "from rclpy.qos import qos_profile_sensor_data\n" + text[spot.end():])
        else:
            depth = re.match(r"(\s*,\s*)(\d+)(\s*,)", hit[1])
            if depth:
                at = hit.start(1)
                draft.set(path, f"{text[:at]}{depth[1]}rclcpp::QoS({depth[2]}).best_effort(){depth[3]}{text[at + depth.end():]}")
        f.fixes = draft.fix("Let the subscriber accept 'best effort'", Risk.REVIEW, "A best-effort subscriber can receive from both kinds of publisher, but messages may be lost on a bad network. "
                            "If every message matters, make the publisher reliable instead.")
    return f


FRAME = r"\[?['\"]?([\w/.\-]+)['\"]?\]?"


@rule("transform-missing", "Two coordinate frames are not connected", "run",
      rf"Could not find a connection between {FRAME} and {FRAME}|\"?{FRAME}\"? passed to lookupTransform argument (?:target|source)_frame does not exist|"
      rf"Timed out waiting for transform from {FRAME} to {FRAME}|Invalid frame ID {FRAME}|[Nn]o transform from {FRAME} to {FRAME}", ("ros", "text", "traceback"))
def transform(ctx, event, m):
    frames = list(dict.fromkeys(g.strip("\"'") for g in m.groups() if g))
    ws = ctx.ws
    f = ctx.finding("transform-missing", event, f"No transform for {' and '.join(frames)}", "", LIKELY, "/".join(frames), view={"frames": frames})
    f.cause = (f"Nothing publishes a transform that connects {frames[0]} to {frames[1]}." if len(frames) > 1 else f"No node publishes the frame {frames[0]}.") + \
        " Usual reasons: robot_state_publisher or the localisation node is not running, joint states are missing, or a frame name is spelled differently."
    links = set()
    for path in ws.files(suffixes=(".xacro", ".urdf")):
        links |= set(re.findall(r"<link\s+name=\"([\w/\-]+)\"", read(path) or ""))
    for frame in frames:
        near = closest(frame, links, 0.8) if links and frame not in links else ""
        if near and frame not in ("map", "odom", "world", "base_link", "base_footprint"):
            f.cause = f"The frame {frame} does not exist in the robot model, but {near} does."
            f.evidence.append(Evidence("file", f"the model has {near}, not {frame}"))
    f.fixes = [manual("See which frames exist", "ros2 run tf2_tools view_frames")]
    return f


@rule("transform-time", "A transform is asked for at a time that is not available", "run",
      r"Lookup would require extrapolation (?:\S+ )?(?:at time|into the (past|future)|in the (past|future))|extrapolation into the (past|future)|"
      r"Message Filter dropping message: frame '([^']+)' at time [\d.]+ for reason '([^']+)'", ("ros", "text", "traceback"))
def transform_time(ctx, event, m):
    f = ctx.finding("transform-time", event, "Sensor data and transforms do not agree on the time", "", LIKELY, m[4] or "", view={"frames": [m[4]] if m[4] else []})
    asked = re.search(r"[Rr]equested time ([\d.]+) but the (?:latest|earliest) data is at time ([\d.]+)", event.text)
    if asked:
        a, b = float(asked[1]), float(asked[2])
        f.evidence.append(Evidence("measurement", f"asked for {a:.3f} s, nearest transform {b:.3f} s, {abs(a - b):.3f} s apart"))
        if (a > 1e8) != (b > 1e8):
            f.confidence = SURE
            f.cause = "One side uses simulation or recording time and the other uses the computer's clock. Some nodes have use_sim_time set and others do not."
            f.fixes = [manual("Give every node the same clock", "ros2 param get /NODE use_sim_time", "ros2 launch PACKAGE FILE use_sim_time:=true")]
            return f
        if abs(a - b) > 5:
            f.cause = f"The clocks are {abs(a - b):.1f} s apart. The data comes from a computer or sensor whose clock is not synchronised, or from an old recording."
            f.fixes = [manual("Check the clocks of all computers", "chronyc tracking", "timedatectl")]
            return f
    f.cause = "The transform for this moment had not arrived yet or was already thrown away. Usual reasons: a slow or missing odometry source, clocks that differ, or a sensor stamp that is wrong."
    return f


@rule("address-in-use", "Another program already uses the port", "run", r"[Aa]ddress already in use|EADDRINUSE", ())
def address(ctx, event, m):
    port = re.search(r"(?:port |:)(\d{2,5})\b", event.text)
    return ctx.finding("address-in-use", event, "The network port is already taken", "Another program, often an older copy of the same node, still uses the port.", LIKELY, event.process,
                       fixes=[manual("Find the program that holds it", f"sudo ss -ltnup 'sport = :{port[1]}'" if port else "sudo ss -ltnup")])


@rule("device-permission", "The user may not open a device", "run", r"(?:[Pp]ermission denied[^\n]*?(/dev/[\w/.\-]+)|(/dev/[\w/.\-]+)[^\n]*?[Pp]ermission denied)", ())
def device_permission(ctx, event, m):
    device = m[1] or m[2]
    group = "video" if "video" in device else "input" if "input" in device else "plugdev" if "bus/usb" in device else "dialout"
    return ctx.finding("device-permission", event, f"No permission to use {device}", f"Your user is not in the group {group}, which owns this kind of device.", LIKELY, device,
                       fixes=[manual("Join the group, then log out and in again", f'sudo usermod -aG {group} "$USER"')])


@rule("device-missing", "A device is not there", "run", r"(?:No such file or directory|[Nn]o such device|could not open port|[Cc]annot open|[Ff]ailed to open)[^\n]*?(/dev/[\w/.\-]+)|(/dev/[\w/.\-]+)[^\n]*?(?:No such file or directory|[Nn]o such device)", ())
def device_missing(ctx, event, m):
    device = m[1] or m[2]
    return ctx.finding("device-missing", event, f"{device} is not there", "The device is not plugged in, has no power, or got another number after it was plugged in again.", LIKELY, device,
                       fixes=[manual("See what is connected", "ls -l /dev/serial/by-id/ /dev/video*", "sudo dmesg | tail -30", why="Names under /dev/serial/by-id/ stay the same, so use those in your config.")])


@rule("library-missing", "A shared library cannot be loaded", "run", r"(?:error while loading shared libraries: |[Cc]ould not load library (?:\S+ )?.*?)(lib[\w.+\-]+\.so[\w.]*): cannot open shared object file", ())
def library(ctx, event, m):
    ws, name = ctx.ws, m[1]
    stem = re.sub(r"^lib|\.so.*$", "", name)
    owner = next((p for p in sorted(ws.packages, key=len, reverse=True) if stem.startswith(p)), "") or next((p for p in sorted(ws.installed, key=len, reverse=True) if stem.startswith(p)), "")
    f = ctx.finding("library-missing", event, f"The library {name} was not found", f"The program needs {name}, but it is not in any folder that is searched.", LIKELY, name)
    if owner in ws.packages:
        f.cause = f"{name} is built by {owner} in this workspace, but it is not installed or the workspace is not loaded. Check that install(TARGETS ...) has LIBRARY DESTINATION lib."
        f.fixes = [manual("Build and load it", f"colcon build --packages-up-to {owner}", "source install/setup.bash")]
    else:
        f.fixes = [manual("Find the package that has it", f"apt-file search {name}", why="After an upgrade, packages built earlier must be built again.")]
    return f


@rule("middleware-missing", "The chosen ROS 2 network layer (RMW) is not installed", "run", r"(?:failed to load shared library|Error getting RMW implementation|librmw|RMW implementation).*?(rmw_\w+?)(?:\.so|_cpp\b|'|\s)", ("ros", "text", "traceback"))
def middleware(ctx, event, m):
    name = re.search(r"rmw_(?:cyclonedds|fastrtps|connextdds|zenoh|fastrtps_dynamic)\w*?(?=\.so|'|\s|$)", event.text)
    name = name[0] if name else m[1]
    return ctx.finding("middleware-missing", event, f"{name} cannot be loaded", f"RMW_IMPLEMENTATION asks for {name}, which is not installed.", LIKELY, name,
                       fixes=[manual("Install it, or go back to the default", f"sudo apt install {ctx.ws.apt_name(name)}", "unset RMW_IMPLEMENTATION")])


@rule("urdf-invalid", "The robot model has a mistake in its links or joints", "run",
      r"(?:Failed to build tree: )?(parent|child) link \[([^\]]*)\] of joint \[([^\]]+)\] not found|joint '?([\w-]+)'? is not unique|link '?([\w-]+)'? is not unique|Two root links found: \[([^\]]+)\] and \[([^\]]+)\]", ("text", "ros"))
def urdf(ctx, event, m):
    ws = ctx.ws
    if m[1]:
        name, joint = m[2], m[3]
        f = ctx.finding("urdf-invalid", event, f"The joint {joint} uses a link that does not exist", f"The {m[1]} of joint {joint} is {name}, but the model has no link with that name.", LIKELY, f"{joint}/{name}")
        links, places = set(), []
        for path in ws.files(suffixes=(".xacro", ".urdf")):
            text = read(path) or ""
            links |= set(re.findall(r"<link\s+name=\"([\w/\-]+)\"", text))
            places += [(path, i) for i, line in enumerate(text.split("\n"), 1) if re.search(rf"<{m[1]}\s+link=\"{re.escape(name)}\"", line)]
        for path, line in places[:2]:
            f.evidence.append(file_evidence(ws, path, line))
        near = closest(name, links)
        if near and len(places) == 1:
            draft = Draft(ws)
            if draft.replace_word(places[0][0], places[0][1], name, near):
                f.cause += f" {near} exists and is almost the same name."
                f.confidence, f.fixes = SURE, draft.fix(f"Change {name} to {near}")
        return f
    if m[6]:
        return ctx.finding("urdf-invalid", event, "The robot model has two separate parts", f"Both {m[6]} and {m[7]} have no parent. A joint that connects them is missing.", SURE, f"{m[6]}/{m[7]}")
    return ctx.finding("urdf-invalid", event, f"{m[4] or m[5]} is defined twice in the robot model", "Names of links and joints must be unique. A xacro macro is probably used twice without a prefix.", SURE, m[4] or m[5])


@rule("clock-missing", "A node waits for simulated time that never comes", "run", r"No clock received|[Ww]aiting for (?:a )?(?:valid )?clock|/clock.*not (?:being )?published", ("ros", "text"))
def clock(ctx, event, m):
    return ctx.finding("clock-missing", event, "Nothing publishes /clock", "The node has use_sim_time set, so it waits for /clock from a simulator or a recording.", LIKELY, event.process, view={"topics": ["/clock"]},
                       fixes=[manual("Play the recording with a clock, or turn simulated time off", "ros2 bag play BAG --clock", "ros2 param set /NODE use_sim_time false")])


@rule("control-interface-conflict", "Two hardware components claim the same joint interface", "run", r"Tried to insert (State|Command)Interface with already existing key\. Insert\[([^\]]+)\]", ("ros",))
def interface_conflict(ctx, event, m):
    ws, name = ctx.ws, m[2]
    f = ctx.finding("control-interface-conflict", event, f"{name} is defined twice", f"Two <ros2_control> blocks in the robot model both define the {m[1].lower()} interface {name}, so only the first one works.", LIKELY, m[1].lower())
    for path in ws.files(suffixes=(".xacro", ".urdf")):
        text = read(path) or ""
        if len(re.findall(r"<ros2_control\b", text)) > 1:
            f.evidence.append(file_evidence(ws, path, text[:text.find("<ros2_control")].count("\n") + 1, "several ros2_control blocks"))
    return f


@rule("action-server-missing", "MoveIt cannot reach a controller", "run", r"Action client not connected to action server: (\S+)", ("ros",))
def action_server(ctx, event, m):
    name = m[1].split("/")[0]
    f = ctx.finding("action-server-missing", event, f"MoveIt cannot reach {m[1]}", f"The controller {name} is not running, or it offers another kind of action than moveit_controllers.yaml says.", LIKELY, m[1])
    for path in ctx.ws.files(suffixes=YAML):
        for line, _ in yaml_key(path, name)[:1]:
            f.evidence.append(file_evidence(ctx.ws, path, line))
    f.fixes = [manual("Compare the running controllers and actions with the config", "ros2 control list_controllers", "ros2 action list -t")]
    return f


@rule("kernel-out-of-memory", "Linux stopped a program because memory ran out", "run", r"[Oo]ut of memory: Killed process \d+ \(([^)]+)\)|oom-kill.*?task=([^,\s]+)", ("kernel",))
def kernel_oom(ctx, event, m):
    name = m[1] or m[2]
    return ctx.finding("kernel-out-of-memory", event, f"Linux stopped {name} because memory ran out", "The computer had no free memory left. Look for a node whose memory use keeps growing, or a queue or map that is too large.", SURE, name,
                       fixes=[manual("Watch memory while it runs", "top -o %MEM")])


@rule("usb-problem", "A USB device dropped out", "run", r"usb [\d\-.]+: (USB disconnect|.*?over-current.*|.*?error -?\d+)", ("kernel",))
def usb(ctx, event, m):
    return ctx.finding("usb-problem", event, "A USB device dropped out", f"The kernel reports: {m[1]}. This is a cable, power or hub problem, not a software fault.", SURE, event.text[:30])


@rule("power-problem", "The computer does not get enough power", "run", r"[Uu]nder-voltage|throttl", ("kernel",))
def power(ctx, event, m):
    return ctx.finding("power-problem", event, "The computer slows down because of power or heat", squeeze(event.text), LIKELY)


@rule("python-exception", "A Python node stopped with an error", "run", r"Traceback \(most recent call last\)", ("traceback",))
def python_exception(ctx, event, m):
    ws, kind, message = ctx.ws, event.data.get("type", "Error"), event.data.get("message", "")
    if kind in ("KeyboardInterrupt", "ExternalShutdownException", "SystemExit"):
        return None
    frames = [(ws.to_source(p, event.package), n, fn) for p, n, fn in event.data.get("frames", [])]
    mine = [(p, n, fn) for p, n, fn in frames if p]
    where = f"{ws.short(mine[-1][0])}:{mine[-1][1]}" if mine else event.process or event.package or "the program"
    if not mine and kind in ("SyntaxError", "IndentationError", "TabError") and event.data.get("frames"):  # the last entry is the broken file
        broken = event.data["frames"][-1]
        where = f"{Path(broken[0]).name}:{broken[1]}" if not broken[0].startswith("<") else where
    f = ctx.finding("python-exception", event, f"{kind} in {where}", f"{kind}: {message}".strip(": "), LIKELY, where, phase="build" if event.package else "run")
    if kind == "SyntaxError" and "run_setup" in event.text:  # colcon runs setup.py as "<string>", so look for the line it quotes
        quoted = re.findall(r'File "<string>", line (\d+)\n\s*(\S[^\n]*)', event.text)
        if quoted:
            line, code = int(quoted[-1][0]), quoted[-1][1].strip()
            hits = [p for p in (x.folder / "setup.py" for x in ws.packages.values()) if (read(p) or "").split("\n")[line - 1:line] and (read(p) or "").split("\n")[line - 1].strip() == code]
            if len(hits) == 1:
                mine = [(hits[0], line, "")]
                where = f"{ws.short(hits[0])}:{line}"
        f.phase, f.key, f.title = "build", where, f"SyntaxError in {where if mine else 'a setup.py'}"
    if kind == "SyntaxError" and mine:
        f.fixes = python_fix(ws, mine[-1][0], int(mine[-1][1]), message)
    if mine:
        f.evidence.append(file_evidence(ws, mine[-1][0], mine[-1][1], f"in {mine[-1][2] or 'the file'}"))
    wrong = re.search(r"(?:name '(\w+)' is not defined|cannot import name '(\w+)').*?Did you mean:? '(\w+)'", message)
    if wrong and mine:
        name, draft = wrong[1] or wrong[2], Draft(ws)
        if draft.replace_word(mine[-1][0], mine[-1][1], name, wrong[3]):
            f.cause = f"There is no {name}; Python suggests {wrong[3]}."
            f.fixes = draft.fix(f"Change {name} to {wrong[3]}", Risk.REVIEW)
    lost = re.search(r"'(\w+)' object has no attribute '(\w+)'", message)
    if lost and mine:
        text = read(mine[-1][0]) or ""
        first = re.search(rf"self\.{lost[2]}\s*(?::[^=\n]+)?=[^=]", text)
        hint = re.search(r"Did you mean:? '(\w+)'", message)
        if hint and first is None:
            draft = Draft(ws)
            if draft.replace_word(mine[-1][0], mine[-1][1], lost[2], hint[1]):
                f.cause = f"{lost[1]} has no {lost[2]}; Python suggests {hint[1]}."
                f.fixes = draft.fix(f"Change {lost[2]} to {hint[1]}", Risk.REVIEW)
        elif first:
            f.cause = f"{lost[1]}.{lost[2]} is read before it has a value. It is first set in line {text[:first.start()].count(chr(10)) + 1}; give it a starting value in __init__, before the subscriptions and timers."
            f.confidence = SURE
            flag = re.match(rf"self\.{lost[2]}\s*=\s*(True|False)\b", text[first.start():])
            start = list(re.finditer(r"^([ \t]+)super\(\).__init__\([^\n]*\)[ \t]*\n", text, re.M))
            if flag and len(start) == 1:
                draft = Draft(ws)
                value = "False" if flag[1] == "True" else "True"
                draft.set(mine[-1][0], f"{text[:start[0].end()]}{start[0][1]}self.{lost[2]} = {value}\n{text[start[0].end():]}")
                f.fixes = draft.fix(f"Start with self.{lost[2]} = {value}", Risk.REVIEW)
    return f


SIGNALS = {-11: ("used memory it may not touch (segmentation fault)", "A null pointer, an index past the end of an array, or an object that was already destroyed."),
           -6: ("stopped itself (abort)", "Usually a C++ exception that nobody caught."),
           -9: ("was killed", "Linux does this when memory runs out. A person or script can do it too."),
           -4: ("used a processor instruction that this computer does not have", "It was probably compiled for another processor, for example with -march=native."),
           -8: ("divided by zero", "A whole-number division by zero."), -7: ("had a bus error", "Damaged memory mapping, often a full /dev/shm or disk."),
           127: ("could not start", "A shared library or program is missing.")}


@rule("crash", "A process stopped unexpectedly", "run", r"process has died \[pid (\d+), exit code (-?\d+), cmd '(.*)'\]|Segmentation fault|segfault at", ("launch", "text", "kernel"))
def crash(ctx, event, m):
    code = int(m[2]) if m[2] else -11
    name = Path((m[3] or "").split(" ")[0]).name or event.process or "A program"
    did, why = SIGNALS.get(code, (f"stopped with exit code {code}", "The program reported a failure. The lines just before it stopped usually say why."))
    said = [e for e in ctx.log.events if e.process == event.process and e.kind == "text" and "terminate called" in e.text]
    f = ctx.finding("crash", event, f"{name} {did}", why, LIKELY if code in SIGNALS else MAYBE, event.process or name)
    if said:
        what = re.search(r"instance of '([^']+)'(?:.*?what\(\):\s*(.+))?", said[-1].text, re.S)
        if what:
            f.cause = f"The program threw {what[1]}" + (f": {squeeze(what[2]).strip()}" if what[2] else "") + ", and nothing caught it."
            f.evidence.append(Evidence("log", said[-1].text, said[-1].source, said[-1].line))
            f.events.append(said[-1].index)
    if code in (-11, -6, -7, -8):
        package = Path((m[3] or "").split(" ")[0]).parent.name
        steps = []
        if package in ctx.ws.packages:
            steps.append(f"colcon build --packages-select {package} --cmake-args -DCMAKE_BUILD_TYPE=RelWithDebInfo")
        steps.append(f"gdb -batch -ex run -ex bt --args {m[3]}" if m[3] else "coredumpctl gdb")
        f.fixes = [manual("Get the exact line where it stops", *steps, why="Give the output to rosmedic to continue from there.")]
    return f


@rule("crash-backtrace", "A debugger backtrace shows where a program crashed", "run", r"^#0\s+", ("text",), re.M)
def backtrace(ctx, event, m):
    ws = ctx.ws
    for hit in re.finditer(r"^#(\d+)\s+(?:0x[0-9a-f]+ in )?(.+?) \(.*?\) at (\S+?):(\d+)", event.text, re.M):
        path = ws.to_source(hit[3])
        if path:
            f = ctx.finding("crash-backtrace", event, f"The crash is in {ws.short(path)}:{hit[4]}", f"The program stopped in {hit[2]}.", SURE, f"{ws.short(path)}:{hit[4]}")
            f.evidence.append(file_evidence(ws, path, int(hit[4])))
            return f
    return None


@rule("controller-start-failed", "A controller did not start", "run", r"Failed loading controller (\S+)|Could not contact service (\S+)|[Ff]ailed to (?:configure|activate) controller[: ]*'?(\S+?)'?(?:\s|$)", ("ros",))
def controller_failed(ctx, event, m):
    name = m[1] or m[3] or ""
    if m[2]:
        return ctx.finding("controller-start-failed", event, "The controller manager does not answer", f"{m[2]} is not available: ros2_control_node is not running or has not finished starting.", MAYBE, "manager")
    return ctx.finding("controller-start-failed", event, f"The controller {name} did not start", "The controller manager refused it. Its own message just before this one says why.", MAYBE, name)
