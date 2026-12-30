"""Write ready-to-open RViz2 and Foxglove setups for a robot, with the right frame and QoS."""
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

# message type -> (RViz display class, is the topic nested as "Topic:")
DISPLAYS = {
    "sensor_msgs/msg/PointCloud2": "PointCloud2", "sensor_msgs/msg/LaserScan": "LaserScan", "sensor_msgs/msg/Image": "Image", "sensor_msgs/msg/Range": "Range",
    "nav_msgs/msg/OccupancyGrid": "Map", "nav_msgs/msg/Path": "Path", "nav_msgs/msg/Odometry": "Odometry", "nav_msgs/msg/GridCells": "GridCells",
    "geometry_msgs/msg/PoseStamped": "Pose", "geometry_msgs/msg/PoseWithCovarianceStamped": "PoseWithCovariance", "geometry_msgs/msg/PoseArray": "PoseArray",
    "geometry_msgs/msg/PointStamped": "PointStamped", "geometry_msgs/msg/PolygonStamped": "Polygon", "geometry_msgs/msg/WrenchStamped": "Wrench",
    "geometry_msgs/msg/TwistStamped": "TwistStamped", "geometry_msgs/msg/AccelStamped": "AccelStamped",
    "visualization_msgs/msg/Marker": "Marker", "visualization_msgs/msg/MarkerArray": "MarkerArray",
}
PLOTS = {
    "sensor_msgs/msg/Imu": ["angular_velocity.x", "angular_velocity.y", "angular_velocity.z"], "nav_msgs/msg/Odometry": ["twist.twist.linear.x", "twist.twist.angular.z"],
    "geometry_msgs/msg/Twist": ["linear.x", "angular.z"], "geometry_msgs/msg/TwistStamped": ["twist.linear.x", "twist.angular.z"],
    "sensor_msgs/msg/BatteryState": ["voltage", "percentage"], "sensor_msgs/msg/JointState": ["position[0]", "velocity[0]"],
}
# where RViz puts its panels, as in its own default.rviz; without it the panels cover the 3D view
WINDOW = (
    "000000ff00000000fd00000004000000000000013c0000025ffc0200000008fb0000001200530065006c0065006300740069006f006e00000001e10000009b0000006400fffffffb000000"
    "1e0054006f006f006c002000500072006f007000650072007400690065007302000001ed000001df00000185000000a3fb000000120056006900650077007300200054006f006f02000001"
    "df000002110000018500000122fb000000200054006f006f006c002000500072006f0070006500720074006900650073003203000002880000011d000002210000017afb00000010004400"
    "6900730070006c00610079007301000000410000025f000000dd00fffffffb0000002000730065006c0065006300740069006f006e00200062007500660066006500720200000138000000"
    "aa0000023a00000294fb00000014005700690064006500530074006500720065006f02000000e6000000d2000003ee0000030bfb0000000c004b0069006e00650063007402000001860000"
    "01060000030c00000261000000010000010f0000025ffc0200000003fb0000001e0054006f006f006c002000500072006f0070006500720074006900650073010000004100000078000000"
    "0000000000fb0000000a0056006900650077007301000000410000025f000000b000fffffffb0000001200530065006c0065006300740069006f006e010000025a000000b2000000000000"
    "00000000000200000490000000a9fc0100000001fb0000000a00560069006500770073030000004e00000080000002e10000019700000003000004420000003efc0100000002fb00000008"
    "00540069006d00650100000000000004420000028900fffffffb0000000800540069006d00650100000000000004500000000000000000000001eb0000025f000000040000000400000008"
    "00000008fc0000000100000002000000010000000a0054006f006f006c00730100000000ffffffff0000000000000000"
)
PREFERRED = ("map", "odom", "world", "base_link", "base_footprint")


@dataclass
class Source:
    name: str
    type: str
    reliable: bool = True
    transient: bool = False


def from_bag(bag) -> tuple[list[Source], str]:
    sources = [Source(t.name, t.type, t.reliable, t.transient) for t in bag.topics.values() if t.count]
    trees = bag.trees()
    if trees:
        root, frames = max(trees.items(), key=lambda kv: len(kv[1]))
        return sources, next((p for p in PREFERRED if p in frames), root)
    seen = [f for t in bag.topics.values() for f in sorted(t.frames)]
    return sources, next((p for p in PREFERRED if p in seen), seen[0] if seen else "map")


def from_live() -> tuple[list[Source], str]:
    """Topics of the running system, through the ros2 command."""
    def ros2(*args: str) -> str:
        try:
            return subprocess.run(["ros2", *args], capture_output=True, text=True, timeout=30).stdout
        except (OSError, subprocess.TimeoutExpired) as err:
            raise RuntimeError("the ros2 command does not answer; is ROS 2 loaded in this shell?") from err
    sources = []
    for line in ros2("topic", "list", "-t").splitlines():
        name, _, kind = line.partition(" [")
        kind = kind.rstrip("]").split(",")[0]
        if kind in DISPLAYS or kind in PLOTS or name in ("/robot_description", "/tf"):
            publishers = ros2("topic", "info", "-v", name).split("Subscription count")[0]
            if "Publisher count: 0" not in publishers:
                sources.append(Source(name, kind, "BEST_EFFORT" not in publishers, "TRANSIENT_LOCAL" in publishers))
    return sources, "map" if any(s.type == "nav_msgs/msg/OccupancyGrid" for s in sources) else "odom" if any(s.type == "nav_msgs/msg/Odometry" for s in sources) else "base_link"


def rviz(sources: list[Source], frame: str, focus: set[str] = frozenset()) -> str:
    """An RViz2 config.  Topics that belong to a finding come first and are always switched on."""
    import yaml

    def topic(source: Source) -> dict:
        return {"Depth": 5, "Durability Policy": "Transient Local" if source.transient else "Volatile", "Filter size": 10, "History Policy": "Keep Last",
                "Reliability Policy": "Reliable" if source.reliable else "Best Effort", "Value": source.name}

    displays = [{"Class": "rviz_default_plugins/Grid", "Name": "Grid", "Enabled": True, "Value": True, "Cell Size": 1, "Plane Cell Count": 20, "Reference Frame": "<Fixed Frame>"},
                {"Class": "rviz_default_plugins/TF", "Name": "TF", "Enabled": True, "Value": True, "Marker Scale": 0.5, "Show Axes": True, "Show Names": True, "Show Arrows": False}]
    if any(s.name == "/robot_description" for s in sources):
        displays.append({"Class": "rviz_default_plugins/RobotModel", "Name": "RobotModel", "Enabled": True, "Value": True, "Description Source": "Topic", "Visual Enabled": True,
                         "Description Topic": topic(Source("/robot_description", "std_msgs/msg/String", True, True))})
    heavy = 0
    for source in sorted(sources, key=lambda s: (s.name not in focus, s.name)):
        kind = DISPLAYS.get(source.type)
        if not kind:
            continue
        heavy += kind in ("PointCloud2", "Image")
        on = source.name in focus or kind not in ("PointCloud2", "Image") or heavy <= 4
        item = {"Class": f"rviz_default_plugins/{kind}", "Name": ("! " if source.name in focus else "") + source.name, "Enabled": on, "Value": on, "Topic": topic(source)}
        if kind == "PointCloud2":
            item |= {"Style": "Points", "Size (Pixels)": 2, "Color Transformer": "AxisColor", "Position Transformer": "XYZ", "Axis": "Z", "Autocompute Value Bounds": {"Value": True}, "Decay Time": 0, "Selectable": True}
        elif kind == "LaserScan":
            item |= {"Style": "Flat Squares", "Size (m)": 0.04, "Color Transformer": "FlatColor", "Position Transformer": "XYZ", "Color": "236; 70; 71" if source.name in focus else "37; 125; 224"}
        elif kind == "Odometry":
            item |= {"Keep": 200, "Position Tolerance": 0.1, "Angle Tolerance": 0.1, "Covariance": {"Value": False, "Position": {"Value": False}, "Orientation": {"Value": False}}}
        displays.append(item)
    config = {
        "Panels": [{"Class": "rviz_common/Displays", "Name": "Displays"}, {"Class": "rviz_common/Views", "Name": "Views"}, {"Class": "rviz_common/Time", "Name": "Time"}],
        "Visualization Manager": {
            "Class": "", "Name": "root", "Enabled": True, "Value": True, "Displays": displays,
            "Global Options": {"Fixed Frame": frame, "Frame Rate": 30, "Background Color": "30; 30; 34"},
            "Tools": [{"Class": f"rviz_default_plugins/{t}"} for t in ("Interact", "MoveCamera", "Select", "FocusCamera", "Measure", "SetInitialPose", "SetGoal")],
            "Transformation": {"Current": {"Class": "rviz_default_plugins/TF"}},
            "Views": {"Current": {"Class": "rviz_default_plugins/Orbit", "Name": "Current View", "Distance": 12, "Pitch": 0.8, "Yaw": 0.8, "Target Frame": "<Fixed Frame>", "Focal Point": {"X": 0, "Y": 0, "Z": 0}}, "Saved": None},
        },
        "Window Geometry": {"Width": 1200, "Height": 846, "X": 60, "Y": 60, "Hide Left Dock": False, "Hide Right Dock": False, "QMainWindow State": WINDOW,
                            "Displays": {"collapsed": False}, "Views": {"collapsed": False}, "Time": {"collapsed": False}},
    }
    return yaml.safe_dump(config, sort_keys=False)


def foxglove(sources: list[Source], frame: str, focus: set[str] = frozenset()) -> str:
    """A Foxglove layout: 3D view, camera, log, diagnostics and plots."""
    shown = {s.name: {"visible": s.name in focus or s.type != "sensor_msgs/msg/PointCloud2" or i < 6} for i, s in enumerate(sources) if s.type in DISPLAYS and s.type != "sensor_msgs/msg/Image"}
    panels: dict[str, dict] = {"3D!main": {"followTf": frame, "followMode": "follow-none", "topics": shown, "scene": {}, "transforms": {},
                                           "layers": {"grid": {"layerId": "foxglove.Grid", "instanceId": "grid", "visible": True, "size": 20, "divisions": 20, "frameLocked": True}}},
                               "RosOut!log": {"searchTerms": [], "minLogLevel": 3}}
    side: list[str] = []
    images = sorted((s for s in sources if s.type in ("sensor_msgs/msg/Image", "sensor_msgs/msg/CompressedImage")), key=lambda s: s.name not in focus)
    if images:
        panels["Image!main"] = {"imageMode": {"imageTopic": images[0].name}}
        side.append("Image!main")
    paths = [{"value": f"{s.name}.{field}", "enabled": True, "timestampMethod": "receiveTime"} for s in sorted(sources, key=lambda s: s.name not in focus) for field in PLOTS.get(s.type, [])][:6]
    if paths:
        panels["Plot!main"] = {"paths": paths, "showLegend": True, "isSynced": True, "xAxisVal": "timestamp", "showXAxisLabels": True, "showYAxisLabels": True, "legendDisplay": "floating", "sidebarDimension": 240}
        side.append("Plot!main")
    if any(s.type == "diagnostic_msgs/msg/DiagnosticArray" for s in sources):
        panels["DiagnosticSummary!main"] = {"minLevel": 0, "pinnedIds": [], "hardwareIdFilter": "", "topicToRender": "/diagnostics"}
        side.append("DiagnosticSummary!main")
    side.append("RosOut!log")

    def stack(ids: list[str]):
        return ids[0] if len(ids) == 1 else {"direction": "column", "first": ids[0], "second": stack(ids[1:]), "splitPercentage": round(100 / len(ids), 1)}

    return json.dumps({"configById": panels, "globalVariables": {}, "userNodes": {}, "playbackConfig": {"speed": 1},
                       "layout": {"direction": "row", "first": "3D!main", "second": stack(side), "splitPercentage": 64}}, indent=2)


def write(folder: Path, sources: list[Source], frame: str, focus: set[str] = frozenset()) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    out = [folder / "rosmedic.rviz", folder / "rosmedic.foxglove.json"]
    out[0].write_text(rviz(sources, frame, focus), encoding="utf-8")
    out[1].write_text(foxglove(sources, frame, focus), encoding="utf-8")
    return out
