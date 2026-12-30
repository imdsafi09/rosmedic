"""Measure a recording: dropouts, clocks, stamps and coordinate frames.

.db3 files are read with Python alone.  .mcap files need rosbag2_py (part of
every ROS 2 installation) or the `mcap` package.
"""
from __future__ import annotations

import math
import re
import sqlite3
import statistics
import struct
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from .model import Confidence, Evidence, Finding, Fix, Risk, Severity

# message types whose first field is std_msgs/Header
STAMPED = re.compile(r"^(?:sensor_msgs/msg/(?!RegionOfInterest|JoyFeedback|ChannelFloat32|PointField|NavSat(?:Status))\w+|nav_msgs/msg/(?:Odometry|Path|OccupancyGrid|GridCells)|"
                     r"geometry_msgs/msg/\w+Stamped|geometry_msgs/msg/PoseArray|diagnostic_msgs/msg/DiagnosticArray|visualization_msgs/msg/Marker|control_msgs/msg/\w+State|"
                     r"livox_ros_driver2/msg/CustomMsg|velodyne_msgs/msg/VelodyneScan)$")
TF = "tf2_msgs/msg/TFMessage"


class BagError(Exception):
    pass


@dataclass
class Topic:
    name: str
    type: str
    qos: str = ""
    count: int = 0
    times: list[float] = field(default_factory=list)
    delays: list[float] = field(default_factory=list)  # receive time minus header stamp
    frames: set[str] = field(default_factory=set)
    zero_stamps: int = 0
    backwards: int = 0
    last_header: float = -math.inf

    @property
    def reliable(self) -> bool:
        m = re.search(r"reliability:\s*(\w+)", self.qos)
        return not m or m[1].lower() in ("1", "reliable", "system_default", "0")

    @property
    def transient(self) -> bool:
        m = re.search(r"durability:\s*(\w+)", self.qos)
        return bool(m) and m[1].lower() in ("1", "transient_local")

    @property
    def period(self) -> float:
        gaps = [b - a for a, b in zip(self.times, self.times[1:])]
        return statistics.median(gaps) if gaps else 0.0


@dataclass
class Bag:
    path: Path
    topics: dict[str, Topic]
    start: float
    end: float
    parents: dict[str, set[str]]  # child frame -> parents
    broken: str = ""

    @property
    def frames(self) -> set[str]:
        return set(self.parents) | {p for ps in self.parents.values() for p in ps}

    def trees(self) -> dict[str, set[str]]:
        """Root frame -> every frame connected to it."""
        out: dict[str, set[str]] = defaultdict(set)
        for frame in self.frames:
            seen, at = {frame}, frame
            while self.parents.get(at):
                at = sorted(self.parents[at])[0]
                if at in seen:
                    break
                seen.add(at)
            out[at].add(frame)
        return dict(out)


# ---------------------------------------------------------------- raw messages
def read_header(data: bytes, at: int = 4) -> tuple[float, str, int]:
    """Stamp, frame and end position of a std_msgs/Header in CDR data."""
    order = "<" if data[1] & 1 else ">"
    sec, nano, size = struct.unpack_from(order + "iII", data, at)
    if size > 1024 or at + 12 + size > len(data):
        raise ValueError("not a header")
    return sec + nano * 1e-9, data[at + 12:at + 12 + size].rstrip(b"\0").decode("utf-8", "replace"), at + 12 + size


def align(at: int, size: int) -> int:
    return 4 + (at - 4 + size - 1) // size * size


def read_tf(data: bytes) -> list[tuple[str, str, float]]:
    order = "<" if data[1] & 1 else ">"
    (count,), at, out = struct.unpack_from(order + "I", data, 4), 8, []
    for _ in range(min(count, 10000)):
        stamp, parent, at = read_header(data, align(at, 4))
        at = align(at, 4)
        (size,) = struct.unpack_from(order + "I", data, at)
        child = data[at + 4:at + 4 + size].rstrip(b"\0").decode("utf-8", "replace")
        at = align(at + 4 + size, 8) + 56
        out.append((parent.lstrip("/"), child.lstrip("/"), stamp))
    return out


# ---------------------------------------------------------------- reading files
def _sqlite(files: list[Path], topics: dict[str, Topic]) -> Iterator[tuple[str, float, bytes]]:
    for path in files:
        try:
            db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
            names = {}
            columns = [r[1] for r in db.execute("PRAGMA table_info(topics)")]
            qos = "offered_qos_profiles" if "offered_qos_profiles" in columns else "''"
            for key, name, kind, profile in db.execute(f"SELECT id, name, type, {qos} FROM topics"):
                names[key] = name
                topics.setdefault(name, Topic(name, kind, str(profile)))
            for key, stamp, data in db.execute("SELECT topic_id, timestamp, substr(data, 1, 65536) FROM messages ORDER BY timestamp"):
                yield names[key], stamp * 1e-9, data
            db.close()
        except (sqlite3.DatabaseError, KeyError) as err:
            raise BagError(f"{path.name} is damaged: {err}") from err


def _mcap(files: list[Path], topics: dict[str, Topic]) -> Iterator[tuple[str, float, bytes]]:
    try:
        import rosbag2_py
    except ImportError:
        rosbag2_py = None
    if rosbag2_py is not None:
        for path in files:
            reader = rosbag2_py.SequentialReader()
            try:
                reader.open(rosbag2_py.StorageOptions(uri=str(path), storage_id="mcap"), rosbag2_py.ConverterOptions("cdr", "cdr"))
                for item in reader.get_all_topics_and_types():
                    profiles = item.offered_qos_profiles
                    if not isinstance(profiles, str):
                        profiles = " ".join(f"reliability: {p.reliability.name if hasattr(p.reliability, 'name') else p.reliability}" for p in profiles)
                    topics.setdefault(item.name, Topic(item.name, item.type, profiles))
                while reader.has_next():
                    name, data, stamp = reader.read_next()[:3]
                    yield name, stamp * 1e-9, bytes(data[:65536])
            except RuntimeError as err:
                raise BagError(f"{path.name} cannot be read: {err}") from err
        return
    try:
        from mcap.exceptions import McapError
        from mcap.reader import NonSeekingReader, make_reader
    except ImportError as err:
        raise BagError("Reading .mcap needs a loaded ROS 2 shell (source /opt/ros/<distro>/setup.bash) or `pip install --user mcap` (on Ubuntu 24.04 and newer add --break-system-packages)") from err
    bad = (McapError, struct.error, EOFError, ValueError, OSError)
    for path in files:
        with open(path, "rb") as handle:
            reader, order = make_reader(handle), True
            try:
                reader.get_summary()
            except bad:  # cut off, for example by a power loss: read from the start as far as it goes
                handle.seek(0)
                reader, order = NonSeekingReader(handle), False
            try:
                for schema, channel, message in reader.iter_messages(log_time_order=order):
                    topics.setdefault(channel.topic, Topic(channel.topic, schema.name if schema else "", channel.metadata.get("offered_qos_profiles", "")))
                    yield channel.topic, message.log_time * 1e-9, message.data[:65536]
            except bad as err:
                raise BagError(f"{path.name} is damaged or was cut off: {err or type(err).__name__}") from err
            if not order:
                raise BagError(f"{path.name} was cut off before it was closed")


def load(path: str | Path) -> Bag:
    path = Path(path)
    files = [path] if path.is_file() else sorted([*path.glob("*.db3"), *path.glob("*.mcap")])
    if not files:
        packed = list(path.glob("*.zstd")) if path.is_dir() else []
        raise BagError(f"{path} is compressed as whole files; run `ros2 bag convert` first" if packed else f"no .db3 or .mcap recording in {path}")
    topics: dict[str, Topic] = {}
    parents: dict[str, set[str]] = defaultdict(set)
    start, end, broken = math.inf, -math.inf, ""
    source = _sqlite(files, topics) if files[0].suffix == ".db3" else _mcap(files, topics)
    try:
        for name, when, data in source:
            topic = topics[name]
            topic.count += 1
            topic.times.append(when)
            start, end = min(start, when), max(end, when)
            try:
                if topic.type == TF:
                    for parent, child, stamp in read_tf(data):
                        parents[child].add(parent)
                        if name == "/tf" and stamp > 0:
                            topic.delays.append(when - stamp)
                elif STAMPED.match(topic.type):
                    stamp, frame, _ = read_header(data)
                    if frame:
                        topic.frames.add(frame.lstrip("/"))
                    if stamp <= 0:
                        topic.zero_stamps += 1
                    else:
                        topic.delays.append(when - stamp)
                        topic.backwards += stamp < topic.last_header
                        topic.last_header = stamp
            except (struct.error, ValueError, IndexError):
                continue
    except BagError as err:
        broken = str(err)
        if start is math.inf:
            raise
    if start is math.inf:
        start = end = 0.0
    return Bag(path, topics, start, end, dict(parents), broken)


# ---------------------------------------------------------------- findings
def finding(rule: str, key: str, title: str, cause: str, numbers: str, severity=Severity.WARN, confidence=Confidence.CONFIRMED, **more) -> Finding:
    return Finding(rule, title, cause, confidence, severity, key, "data", [Evidence("measurement", numbers)], **more)


def tell(title: str, *commands: str) -> Fix:
    return Fix(title, Risk.MANUAL, commands=list(commands), needs_build=False)


def check(bag: Bag) -> list[Finding]:
    out: list[Finding] = []
    if bag.broken:
        out.append(finding("bag-damaged", bag.path.name, "The recording is damaged", bag.broken, f"readable for {bag.end - bag.start:.1f} s, {sum(t.count for t in bag.topics.values())} messages", Severity.ERROR,
                           fixes=[tell("Recover the readable part", "mcap recover damaged.mcap -o recovered.mcap") if ".mcap" in bag.broken else tell("Rebuild the index", f"ros2 bag reindex {bag.path}")]))
    length = bag.end - bag.start
    if bag.path.is_dir() and not (bag.path / "metadata.yaml").exists():
        out.append(finding("bag-metadata-missing", bag.path.name, "metadata.yaml is missing", "The recorder was stopped hard, so the recording has no index. ros2 bag cannot play it until it is rebuilt.",
                           "no metadata.yaml in the folder", Severity.ERROR, fixes=[tell("Rebuild the index", f"ros2 bag reindex {bag.path}")]))
    silent = [t.name for t in bag.topics.values() if not t.count and t.name not in ("/rosout", "/parameter_events", "/events/write_split")]
    for name in silent:
        out.append(finding("topic-silent", name, f"{name} was recorded but has no messages", "The topic existed, but nothing arrived: the publisher sent nothing, or the recorder's QoS did not match.",
                           f"0 messages in {length:.1f} s", view={"topics": [name]}))
    for t in bag.topics.values():
        if len(t.times) >= 20 and 0 < t.period < 1.0 and t.type != TF:
            gaps = [(b - a, a) for a, b in zip(t.times, t.times[1:])]
            spread = statistics.median(abs(g - t.period) for g, _ in gaps)
            limit = max(5 * t.period, t.period + 20 * spread, 0.25)
            bad = [(g, a) for g, a in gaps if g > limit]
            if bad and spread < 0.5 * t.period:
                worst, at = max(bad)
                out.append(finding("topic-dropout", t.name, f"{t.name} stops for up to {worst:.2f} s", "Messages are missing. Usual reasons: the network or disk could not keep up, the sensor driver restarted, or a cable has a bad contact.",
                                   f"{len(bad)} gap(s); normal period {t.period * 1e3:.1f} ms; longest gap {worst:.3f} s, {at - bag.start:.2f} s into the recording",
                                   Severity.ERROR if worst > 1 else Severity.WARN, stamp=at, view={"topics": [t.name]}, count=len(bad)))
            tail = bag.end - t.times[-1]
            if tail > max(limit, 1.0) and length > 3:
                out.append(finding("topic-stopped", t.name, f"{t.name} stops {tail:.1f} s before the end", "The sensor or its driver stopped while the rest of the robot kept running.",
                                   f"last message {t.times[-1] - bag.start:.2f} s into a recording of {length:.2f} s", Severity.ERROR, stamp=t.times[-1], view={"topics": [t.name]}))
        if t.zero_stamps and t.count:
            out.append(finding("stamp-zero", t.name, f"{t.name} has messages without a time stamp", "header.stamp is zero, so transforms and sensor fusion cannot use these messages. The publisher must set it, for example to now().",
                               f"{t.zero_stamps} of {t.count} messages", Severity.ERROR, view={"topics": [t.name]}))
        if t.backwards > max(2, 0.001 * t.count) and t.type != TF:
            out.append(finding("stamp-backwards", t.name, f"Time stamps on {t.name} jump backwards", "Two publishers may use the same topic, or the sensor clock was reset.",
                               f"{t.backwards} of {t.count} messages are older than the one before", Severity.ERROR, view={"topics": [t.name]}))
    live = {t.name: statistics.median(t.delays) for t in bag.topics.values() if len(t.delays) >= 5 and t.name != "/tf_static" and not t.transient}
    common = statistics.median(live.values()) if live else 0.0
    replay = len(live) >= 3 and abs(common) > 1 and sum(abs(d - common) < 1 for d in live.values()) > len(live) / 2
    if replay:
        out.append(finding("stamps-old", "all", "All time stamps differ from the recording time", "The data was probably replayed from an older recording, or the robot ran on simulated time. Play it with --clock and use_sim_time.",
                           f"typical difference {common:.1f} s", fixes=[tell("Play it with its own clock", f"ros2 bag play {bag.path} --clock")]))
    for name, delay in live.items():
        off = delay - (common if replay else 0.0)
        if off < -0.005 or off > 0.5:
            t = bag.topics[name]
            what = f"{abs(off):.3f} s {'ahead of' if off < 0 else 'behind'}"
            out.append(finding("clock-offset", name, f"The clock behind {name} is {what} the recorder", "The sensor or its computer has another time than the recording computer. SLAM and sensor fusion then combine data from different moments."
                               if off < 0 or statistics.pstdev(t.delays) < 0.1 * abs(off) else "The messages arrive late or the sensor clock is wrong.",
                               f"receive time minus header stamp: median {delay:.4f} s, spread {statistics.pstdev(t.delays):.4f} s, {len(t.delays)} messages", Severity.ERROR,
                               Confidence.CONFIRMED if off < 0 else Confidence.LIKELY, view={"topics": [name]},
                               fixes=[tell("Synchronise the clocks", "chronyc tracking", "sudo apt install chrony  # or PTP for LiDARs that support it")]))
    trees = bag.trees()
    if len(trees) > 1:
        parts = sorted(trees.items(), key=lambda kv: -len(kv[1]))
        out.append(finding("frames-disconnected", "tree", "The coordinate frames form separate trees", "Data in one tree cannot be used in another. A static transform or the localisation or odometry node is missing.",
                           "; ".join(f"{root}: {', '.join(sorted(f)[:6])}" + (" ..." if len(f) > 6 else "") for root, f in parts[:5]), Severity.ERROR, view={"frames": [r for r, _ in parts[:5]]}))
    for child, ps in bag.parents.items():
        if len(ps) > 1:
            out.append(finding("frame-two-parents", child, f"The frame {child} has several parents", "Two nodes publish the same transform with different parents, so the robot jumps between two positions.",
                               f"parents: {', '.join(sorted(ps))}", Severity.ERROR, view={"frames": [child, *sorted(ps)]}))
    if bag.parents:
        for t in bag.topics.values():
            for frame in sorted(t.frames - bag.frames):
                out.append(finding("frame-unknown", f"{t.name}/{frame}", f"{t.name} uses the frame {frame}, which no transform connects", "RViz, Nav2 and SLAM drop this data. Add a static transform for the sensor, or correct the frame name in the driver.",
                                   f"frames in the recording: {', '.join(sorted(bag.frames)[:12])}", Severity.ERROR, view={"topics": [t.name], "frames": [frame]}))
    return out
