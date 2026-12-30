"""A small healthy ROS 2 workspace, and a list of ways to break it.

Each case changes the healthy workspace, runs a real command in real ROS 2 and
keeps what ROS printed.  The same cases are used to test diagnosis (does the
log name the right cause?) and repair (does the command work afterwards?).

    python3 lab.py capture OUT [--only id,id] [--jobs 3]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import contextlib
import threading
import time
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

HEALTHY: dict[str, str] = {}

HEALTHY["src/robo_msgs/package.xml"] = """<?xml version="1.0"?>
<package format="3">
  <name>robo_msgs</name>
  <version>0.1.0</version>
  <description>Messages</description>
  <maintainer email="dev@example.com">dev</maintainer>
  <license>MIT</license>
  <buildtool_depend>ament_cmake</buildtool_depend>
  <buildtool_depend>rosidl_default_generators</buildtool_depend>
  <depend>std_msgs</depend>
  <exec_depend>rosidl_default_runtime</exec_depend>
  <member_of_group>rosidl_interface_packages</member_of_group>
  <export><build_type>ament_cmake</build_type></export>
</package>
"""
HEALTHY["src/robo_msgs/CMakeLists.txt"] = """cmake_minimum_required(VERSION 3.20)
project(robo_msgs)
find_package(ament_cmake REQUIRED)
find_package(rosidl_default_generators REQUIRED)
find_package(std_msgs REQUIRED)
rosidl_generate_interfaces(${PROJECT_NAME}
  "msg/Status.msg"
  DEPENDENCIES std_msgs)
ament_export_dependencies(rosidl_default_runtime)
ament_package()
"""
HEALTHY["src/robo_msgs/msg/Status.msg"] = """std_msgs/Header header
float64 battery_level
string mode
"""

HEALTHY["src/robo_base/package.xml"] = """<?xml version="1.0"?>
<package format="3">
  <name>robo_base</name>
  <version>0.1.0</version>
  <description>Base driver</description>
  <maintainer email="dev@example.com">dev</maintainer>
  <license>MIT</license>
  <buildtool_depend>ament_cmake</buildtool_depend>
  <depend>rclcpp</depend>
  <depend>geometry_msgs</depend>
  <depend>robo_msgs</depend>
  <export><build_type>ament_cmake</build_type></export>
</package>
"""
HEALTHY["src/robo_base/CMakeLists.txt"] = """cmake_minimum_required(VERSION 3.20)
project(robo_base)
find_package(ament_cmake REQUIRED)
find_package(rclcpp REQUIRED)
find_package(geometry_msgs REQUIRED)
find_package(robo_msgs REQUIRED)

add_executable(base_driver src/base_driver.cpp src/battery.cpp)
target_include_directories(base_driver PRIVATE include)
target_link_libraries(base_driver
  rclcpp::rclcpp
  ${geometry_msgs_TARGETS}
  ${robo_msgs_TARGETS})

install(TARGETS base_driver DESTINATION lib/${PROJECT_NAME})
ament_package()
"""
HEALTHY["src/robo_base/include/battery.hpp"] = """#pragma once
double next_level(double level);
"""
HEALTHY["src/robo_base/src/battery.cpp"] = """#include "battery.hpp"
double next_level(double level) { return level > 0.1 ? level - 0.001 : 1.0; }
"""
HEALTHY["src/robo_base/src/base_driver.cpp"] = """#include <chrono>
#include <memory>
#include <string>

#include "battery.hpp"
#include "geometry_msgs/msg/twist.hpp"
#include "rclcpp/rclcpp.hpp"
#include "robo_msgs/msg/status.hpp"

class BaseDriver : public rclcpp::Node
{
public:
  BaseDriver() : Node("base_driver")
  {
    const double rate = declare_parameter<double>("publish_rate", 10.0);
    mode_ = declare_parameter<std::string>("mode", "idle");
    status_pub_ = create_publisher<robo_msgs::msg::Status>("status", rclcpp::SystemDefaultsQoS());
    cmd_sub_ = create_subscription<geometry_msgs::msg::Twist>(
      "cmd_vel", 10, [this](const geometry_msgs::msg::Twist & msg) {speed_ = msg.linear.x;});
    timer_ = create_wall_timer(std::chrono::duration<double>(1.0 / rate), [this]() {tick();});
    RCLCPP_INFO(get_logger(), "base driver ready");
  }

private:
  void tick()
  {
    robo_msgs::msg::Status msg;
    msg.header.stamp = now();
    msg.battery_level = level_ = next_level(level_);
    msg.mode = mode_;
    status_pub_->publish(msg);
  }

  double level_{1.0};
  double speed_{0.0};
  std::string mode_;
  rclcpp::Publisher<robo_msgs::msg::Status>::SharedPtr status_pub_;
  rclcpp::Subscription<geometry_msgs::msg::Twist>::SharedPtr cmd_sub_;
  rclcpp::TimerBase::SharedPtr timer_;
};

int main(int argc, char ** argv)
{
  rclcpp::init(argc, argv);
  rclcpp::spin(std::make_shared<BaseDriver>());
  rclcpp::shutdown();
  return 0;
}
"""

HEALTHY["src/robo_py/package.xml"] = """<?xml version="1.0"?>
<package format="3">
  <name>robo_py</name>
  <version>0.1.0</version>
  <description>Monitor</description>
  <maintainer email="dev@example.com">dev</maintainer>
  <license>MIT</license>
  <exec_depend>rclpy</exec_depend>
  <exec_depend>robo_msgs</exec_depend>
  <export><build_type>ament_python</build_type></export>
</package>
"""
HEALTHY["src/robo_py/setup.py"] = """from setuptools import setup

package_name = 'robo_py'

setup(
    name=package_name,
    version='0.1.0',
    packages=[package_name],
    data_files=[
        ('share/ament_index/resource_index/packages', ['resource/' + package_name]),
        ('share/' + package_name, ['package.xml']),
    ],
    install_requires=['setuptools'],
    zip_safe=True,
    maintainer='dev',
    maintainer_email='dev@example.com',
    description='Monitor',
    license='MIT',
    entry_points={
        'console_scripts': [
            'monitor = robo_py.monitor:main',
        ],
    },
)
"""
HEALTHY["src/robo_py/setup.cfg"] = """[develop]
script_dir=$base/lib/robo_py
[install]
install_scripts=$base/lib/robo_py
"""
HEALTHY["src/robo_py/resource/robo_py"] = ""
HEALTHY["src/robo_py/robo_py/__init__.py"] = ""
HEALTHY["src/robo_py/robo_py/monitor.py"] = """import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy
from robo_msgs.msg import Status


class Monitor(Node):
    def __init__(self):
        super().__init__('monitor')
        self.limit = self.declare_parameter('low_battery', 0.2).value
        qos = QoSProfile(depth=10, reliability=ReliabilityPolicy.RELIABLE)
        self.create_subscription(Status, 'status', self.on_status, qos)
        self.got_one = False

    def on_status(self, msg):
        if not self.got_one:
            self.got_one = True
            self.get_logger().info('receiving status')
        if msg.battery_level < self.limit:
            self.get_logger().warning('battery low')


def main():
    rclpy.init()
    node = Monitor()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()
"""

HEALTHY["src/robo_bringup/package.xml"] = """<?xml version="1.0"?>
<package format="3">
  <name>robo_bringup</name>
  <version>0.1.0</version>
  <description>Launch files</description>
  <maintainer email="dev@example.com">dev</maintainer>
  <license>MIT</license>
  <buildtool_depend>ament_cmake</buildtool_depend>
  <exec_depend>robo_base</exec_depend>
  <exec_depend>robo_py</exec_depend>
  <exec_depend>robot_state_publisher</exec_depend>
  <exec_depend>xacro</exec_depend>
  <exec_depend>controller_manager</exec_depend>
  <exec_depend>joint_state_broadcaster</exec_depend>
  <export><build_type>ament_cmake</build_type></export>
</package>
"""
HEALTHY["src/robo_bringup/CMakeLists.txt"] = """cmake_minimum_required(VERSION 3.20)
project(robo_bringup)
find_package(ament_cmake REQUIRED)
install(DIRECTORY launch config urdf DESTINATION share/${PROJECT_NAME})
ament_package()
"""
HEALTHY["src/robo_bringup/config/base.yaml"] = """base_driver:
  ros__parameters:
    publish_rate: 20.0
    mode: "drive"
monitor:
  ros__parameters:
    low_battery: 0.3
"""
HEALTHY["src/robo_bringup/config/controllers.yaml"] = """controller_manager:
  ros__parameters:
    update_rate: 50
    joint_state_broadcaster:
      type: joint_state_broadcaster/JointStateBroadcaster
"""
HEALTHY["src/robo_bringup/urdf/robo.urdf.xacro"] = """<?xml version="1.0"?>
<robot xmlns:xacro="http://www.ros.org/wiki/xacro" name="robo">
  <xacro:property name="wheel_radius" value="0.05"/>
  <link name="base_link"/>
  <link name="wheel">
    <visual><geometry><cylinder radius="${wheel_radius}" length="0.02"/></geometry></visual>
  </link>
  <joint name="wheel_joint" type="continuous">
    <parent link="base_link"/>
    <child link="wheel"/>
    <origin xyz="0 0.1 ${wheel_radius}"/>
    <axis xyz="0 1 0"/>
  </joint>
  <ros2_control name="robo" type="system">
    <hardware><plugin>mock_components/GenericSystem</plugin></hardware>
    <joint name="wheel_joint">
      <command_interface name="velocity"/>
      <state_interface name="position"/>
      <state_interface name="velocity"/>
    </joint>
  </ros2_control>
</robot>
"""
HEALTHY["src/robo_bringup/launch/bringup.launch.py"] = """import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.substitutions import Command
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description():
    share = get_package_share_directory('robo_bringup')
    params = os.path.join(share, 'config', 'base.yaml')
    urdf = os.path.join(share, 'urdf', 'robo.urdf.xacro')
    description = ParameterValue(Command(['xacro ', urdf]), value_type=str)
    return LaunchDescription([
        Node(package='robo_base', executable='base_driver', name='base_driver',
             parameters=[params], output='screen'),
        Node(package='robo_py', executable='monitor', name='monitor',
             parameters=[params], output='screen'),
        Node(package='robot_state_publisher', executable='robot_state_publisher',
             parameters=[{'robot_description': description}], output='screen'),
    ])
"""
HEALTHY["src/robo_bringup/launch/control.launch.py"] = """import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.substitutions import Command
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description():
    share = get_package_share_directory('robo_bringup')
    controllers = os.path.join(share, 'config', 'controllers.yaml')
    urdf = os.path.join(share, 'urdf', 'robo.urdf.xacro')
    description = ParameterValue(Command(['xacro ', urdf]), value_type=str)
    return LaunchDescription([
        Node(package='robot_state_publisher', executable='robot_state_publisher',
             parameters=[{'robot_description': description}], output='screen'),
        Node(package='controller_manager', executable='ros2_control_node',
             parameters=[controllers], output='screen'),
        Node(package='controller_manager', executable='spawner',
             arguments=['joint_state_broadcaster', '--controller-manager-timeout', '8'],
             output='screen'),
    ])
"""

BUILD = "colcon build --event-handlers console_direct+"
RUN = "timeout -s INT 9 ros2 launch robo_bringup bringup.launch.py"
CONTROL = "timeout -s INT 16 ros2 launch robo_bringup control.launch.py"


@dataclass
class Case:
    id: str
    cause: str
    edits: list = field(default_factory=list)  # (file, old, new); old None = write file, new None = delete
    command: str = RUN
    fixable: bool = True


L, C, P = "src/robo_bringup/launch/bringup.launch.py", "src/robo_base/CMakeLists.txt", "src/robo_base/package.xml"
CPP, MON, SETUP = "src/robo_base/src/base_driver.cpp", "src/robo_py/robo_py/monitor.py", "src/robo_py/setup.py"
Y, CY, X = "src/robo_bringup/config/base.yaml", "src/robo_bringup/config/controllers.yaml", "src/robo_bringup/urdf/robo.urdf.xacro"

CASES = [
    Case("healthy_build", "", command=BUILD),
    Case("healthy_run", ""),
    Case("healthy_control", "", command=CONTROL),
    # ---- build
    Case("cmake_dep_not_found_pkg", "cmake-package-missing", [(C, "find_package(robo_msgs REQUIRED)", "find_package(robo_msgs REQUIRED)\nfind_package(serial_driver_xyz REQUIRED)")], BUILD, False),
    Case("header_dep_not_linked", "header-not-found", [(C, "  ${geometry_msgs_TARGETS}\n", ""), (C, "find_package(geometry_msgs REQUIRED)\n", ""), (C, "  ${robo_msgs_TARGETS})", "  ${robo_msgs_TARGETS})")], BUILD),
    Case("missing_source_undefined_ref", "undefined-reference", [(C, " src/battery.cpp", "")], BUILD),
    Case("dep_order_package_xml", "dependency-undeclared", [(P, "  <depend>robo_msgs</depend>\n", "")], BUILD),
    Case("ament_target_dependencies", "removed-api", [(C, "target_link_libraries(base_driver\n  rclcpp::rclcpp\n  ${geometry_msgs_TARGETS}\n  ${robo_msgs_TARGETS})", "ament_target_dependencies(base_driver rclcpp geometry_msgs robo_msgs)")], BUILD),
    Case("cpp_missing_member", "compile-error", [(CPP, "msg.battery_level =", "msg.batery_level =")], BUILD),
    Case("cpp_missing_semicolon", "compile-error", [(CPP, "    msg.mode = mode_;", "    msg.mode = mode_")], BUILD),
    Case("msg_camel_case", "interface-name", [("src/robo_msgs/msg/Status.msg", "battery_level", "batteryLevel"), (CPP, "msg.battery_level", "msg.batteryLevel"), (MON, "msg.battery_level", "msg.batteryLevel")], BUILD),
    Case("msg_file_missing", "source-file-missing", [("src/robo_msgs/CMakeLists.txt", "msg/Status.msg", "msg/Statuses.msg")], BUILD),
    Case("group_missing", "rosidl-group-missing", [("src/robo_msgs/package.xml", "  <member_of_group>rosidl_interface_packages</member_of_group>\n", "")], BUILD),
    Case("package_xml_broken", "package-xml-invalid", [(P, "  <depend>rclcpp</depend>", "  <depend>rclcpp<depend>")], BUILD),
    Case("install_dir_missing", "install-path-missing", [("src/robo_bringup/CMakeLists.txt", "config urdf", "config urdf rviz")], BUILD),
    Case("cmake_source_missing", "source-file-missing", [(C, "src/battery.cpp", "src/batery.cpp")], BUILD),
    Case("cmake_unknown_target", "cmake-target-missing", [(C, "find_package(rclcpp REQUIRED)\n", "")], BUILD),
    # ---- run
    Case("py_module_missing", "python-module-missing", [(MON, "import rclpy\n", "import rclpy\nimport transforms3dd\n")], fixable=False),
    Case("py_attribute_error", "python-exception", [(MON, "self.got_one = False\n\n", "\n")]),
    Case("py_entry_point_missing", "executable-missing", [(SETUP, "            'monitor = robo_py.monitor:main',\n", "")]),
    Case("exe_typo", "executable-missing", [(L, "executable='monitor'", "executable='monitr'")]),
    Case("pkg_typo", "package-missing", [(L, "package='robo_base'", "package='robo_bsae'")]),
    Case("launch_not_installed", "launch-file-missing", [("src/robo_bringup/CMakeLists.txt", "launch config", "config")]),
    Case("config_not_installed", "file-missing", [("src/robo_bringup/CMakeLists.txt", "launch config urdf", "launch urdf")]),
    Case("param_int_for_double", "parameter-type", [(Y, "publish_rate: 20.0", "publish_rate: 20")]),
    Case("param_string_for_double", "parameter-type", [(Y, "low_battery: 0.3", "low_battery: \"0.3\"")]),
    Case("param_no_ros_parameters", "parameter-file-invalid", [(Y, "base_driver:\n  ros__parameters:\n    publish_rate: 20.0\n    mode: \"drive\"", "base_driver:\n  publish_rate: 20.0\n  mode: \"drive\"")]),
    Case("param_one_underscore", "parameter-file-invalid", [(Y, "base_driver:\n  ros__parameters:", "base_driver:\n  ros_parameters:")]),
    Case("param_tab", "yaml-syntax", [(Y, "    mode: \"drive\"", "\tmode: \"drive\"")]),
    Case("xacro_undefined", "xacro-error", [(X, "length=\"0.02\"", "length=\"${wheel_width}\"")], fixable=False),
    Case("xacro_typo", "xacro-error", [(X, "xyz=\"0 0.1 ${wheel_radius}\"", "xyz=\"0 0.1 ${wheel_raduis}\"")]),
    Case("xacro_xml", "xacro-error", [(X, "    <child link=\"wheel\"/>\n", "    <child link=\"wheel\">\n")]),
    Case("urdf_not_string", "robot-description-type", [(L, "ParameterValue(Command(['xacro ', urdf]), value_type=str)", "Command(['xacro ', urdf])"), (X, "  <link name=\"wheel\">", "  <!-- wheel: 5 cm radius -->\n  <link name=\"wheel\">")]),
    Case("urdf_unknown_parent", "urdf-invalid", [(X, "<parent link=\"base_link\"/>", "<parent link=\"base_lnk\"/>")]),
    Case("qos_mismatch", "qos-incompatible", [(CPP, "rclcpp::SystemDefaultsQoS()", "rclcpp::SensorDataQoS()")]),
    Case("cpp_segfault", "crash", [(CPP, "    robo_msgs::msg::Status msg;\n", "    robo_msgs::msg::Status msg;\n    int * p = nullptr; *p = static_cast<int>(speed_);\n")], fixable=False),
    Case("cpp_uninit_param", "parameter-undeclared", [(CPP, "    RCLCPP_INFO(get_logger(), \"base driver ready\");", "    get_parameter(\"frame_id\").as_string();")], fixable=False),  # only the author knows the default
    Case("launch_syntax", "launch-error", [(L, "    urdf = os.path.join(share, 'urdf', 'robo.urdf.xacro')\n", "    urdf = os.path.join(share, 'urdf', 'robo.urdf.xacro'\n")]),
    Case("launch_name_error", "launch-error", [(L, "from launch.substitutions import Command\n", "")]),
    Case("controller_type_typo", "plugin-missing", [(CY, "JointStateBroadcaster", "JointStateBroadcster")], CONTROL),
    Case("controller_not_configured", "controller-type-missing", [(CY, "    joint_state_broadcaster:\n      type: joint_state_broadcaster/JointStateBroadcaster\n", "")], CONTROL),
    Case("hardware_plugin_typo", "plugin-missing", [(X, "mock_components/GenericSystem", "mock_components/GenericSytem")], CONTROL),
]


def write_workspace(ws: Path, edits=()):
    files: dict[str, str | None] = dict(HEALTHY)
    for rel, old, new in edits:
        if old is not None and new is not None:
            if old not in (files[rel] or ""):
                raise SystemExit(f"edit does not apply: {rel}: {old!r}")
            new = files[rel].replace(old, new)
        files[rel] = new
    for rel, text in files.items():
        path = ws / rel
        if text is None:
            path.unlink(missing_ok=True)
        elif not path.exists() or path.read_text() != text:  # unchanged files keep their time, so they are not built again
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)


def ros_setup() -> str:
    distro = os.environ.get("ROS_DISTRO") or sorted(os.listdir("/opt/ros"))[-1]
    return f"/opt/ros/{distro}/setup.bash"


def shell(ws: Path, command: str, domain: int, timeout=400):
    overlay = "[ -f install/setup.bash ] && . install/setup.bash;" if not command.startswith("colcon") else ""
    env = dict(os.environ, ROS_DOMAIN_ID=str(domain), ROS_LOG_DIR=str(ws / "roslog"), ROS_AUTOMATIC_DISCOVERY_RANGE="LOCALHOST")
    process = subprocess.Popen(["bash", "-c", f". {ros_setup()}; {overlay} {command}"], cwd=ws, env=env, text=True, start_new_session=True,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, errors="replace")
    lines: list[str] = []
    reader = threading.Thread(target=lambda: lines.extend(process.stdout), daemon=True)  # an abandoned node keeps the pipe open
    reader.start()
    try:
        process.wait(timeout)
    finally:
        # `timeout` makes a process group of its own, so look for the whole session: a launch that crashes abandons its nodes
        for sig in (signal.SIGINT, signal.SIGKILL):
            left = [int(p) for p in subprocess.run(["pgrep", "-s", str(process.pid)], capture_output=True, text=True).stdout.split()]
            for pid in left:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, sig)
            if left:
                time.sleep(2)
    reader.join(5)
    done = subprocess.CompletedProcess(command, process.returncode, "".join(lines))
    return done.returncode, done.stdout


def capture(case: Case, out: Path, lab: Path, domain: int):
    ws = lab / case.id
    shutil.rmtree(ws, ignore_errors=True)
    write_workspace(ws, case.edits)
    if not case.command.startswith("colcon"):
        code, text = shell(ws, "colcon build", domain)
        if code:
            return case.id, "BUILD-BROKE", text[-1500:]
    code, text = shell(ws, case.command, domain)
    (out / f"{case.id}.log").write_text(text)
    (out / f"{case.id}.json").write_text(json.dumps(
        {"id": case.id, "cause": case.cause, "command": case.command, "exit": code, "workspace": str(ws),
         "distro": ros_setup().split("/")[3]}, indent=1))
    return case.id, code, ""


def repair(case: Case, lab: Path, domain: int, fast: bool = False):
    """Break a workspace, let rosmedic repair it, then judge the result without rosmedic."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
    from rosmedic.model import Risk
    from rosmedic.session import repair as run_repair
    from rosmedic.workspace import Workspace
    ws = lab / ("ws" if fast else case.id)
    if fast:  # lab/ws is this case's own copy of the built healthy workspace
        write_workspace(ws, case.edits)
        if not case.command.startswith("colcon"):
            shell(ws, "colcon build", domain)
    elif not (ws / "install").exists() or (ws / ".rosmedic").exists():
        shutil.rmtree(ws, ignore_errors=True)
        write_workspace(ws, case.edits)
        if not case.command.startswith("colcon"):
            shell(ws, "colcon build", domain)
    command = case.command.split(" ", 4)[-1] if case.command.startswith("timeout") else case.command
    before = {p: p.read_bytes() for p in sorted((ws / "src").rglob("*")) if p.is_file()}
    os.environ["ROS_DOMAIN_ID"], os.environ["ROS_LOG_DIR"] = str(domain), str(ws / "roslog")
    os.environ["ROS_AUTOMATIC_DISCOVERY_RANGE"] = "LOCALHOST"
    result = run_repair(Workspace(ws), command, 16 if case.command == CONTROL else 8, lambda f, x, d: x.risk <= Risk.REVIEW)
    code, text = shell(ws, case.command, domain)  # the independent check
    if case.command.startswith("colcon"):
        good = code == 0
    elif case.command == CONTROL:
        good = "Configured and activated joint_state_broadcaster" in text
    else:
        good = "receiving status" in text and "Robot initialized" in text and "base driver ready" in text and "is not a file" not in text \
            and "process has died" not in text.split("user interrupted")[0]
    changed = [p for p, old in before.items() if p.is_file() and p.read_bytes() != old]
    steps = "; ".join(f"{s.fix.title} -> {s.outcome}" for s in result.steps)
    from rosmedic.engine import roots
    first = result.runs[0]
    if os.environ.get("KEEP_LOGS"):
        out = Path(os.environ["KEEP_LOGS"])
        out.mkdir(parents=True, exist_ok=True)
        shutil.copy(first.log_path, out / f"{case.id}.log")
        (out / f"{case.id}.json").write_text(json.dumps({"id": case.id, "cause": case.cause, "command": case.command, "exit": first.exit, "workspace": str(ws), "distro": ros_setup().split("/")[3]}, indent=1))
    return {"cause": case.cause, "said": [f.rule for f in roots(first.findings)], "id": case.id, "fixable": case.fixable, "claims": result.last.healthy, "works": good, "changed": len(changed), "steps": steps}


# faults that an earlier healthy build hides, because its files are still in install/
NEEDS_CLEAN_BUILD = {"dep_order_package_xml", "launch_not_installed", "config_not_installed", "py_entry_point_missing"}


def prepare_base(lab: Path):
    """Build the healthy workspace once, at lab/ws."""
    base, ws = lab / "base", lab / "ws"
    if not (base / "install/robo_bringup").exists():
        for folder in (base, ws):
            shutil.rmtree(folder, ignore_errors=True)
        write_workspace(ws)
        code, text = shell(ws, "colcon build", 9)
        if code:
            raise SystemExit("the healthy workspace does not build:\n" + text[-2000:])
        shutil.copytree(ws, base, symlinks=True)
        shutil.rmtree(ws)
    ws.mkdir(exist_ok=True)


def repair_in_child(case, lab, domain, fast=False):
    command = [sys.executable, __file__, "repair-one", "-", "--only", case.id, "--lab", str(lab), "--domain", str(domain)]
    copy = lab / f"copy_{case.id}"
    if fast:
        # every case sees its own copy at the same path, so the saved CMake paths stay right and only the broken package is built
        shutil.rmtree(copy, ignore_errors=True)
        shutil.copytree(lab / "base", copy, symlinks=True)
        command = ["unshare", "-m", "--propagation", "private", "bash", "-c", 'mount --bind "$1" "$2" && shift 2 && exec "$@"', "_", str(copy), str(lab / "ws"), *command, "--fast"]
    done = subprocess.run(command, text=True, capture_output=True, timeout=500)
    if fast:
        shutil.rmtree(copy, ignore_errors=True)
    try:
        return json.loads(done.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        return {"id": case.id, "cause": case.cause, "said": None, "fixable": case.fixable, "claims": None, "works": None, "changed": 0, "steps": "CRASHED " + done.stderr[-1500:]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["capture", "repair", "repair-one"])
    ap.add_argument("out", type=Path)
    ap.add_argument("--lab", type=Path, default=Path("/root/rosmedic_lab"))
    ap.add_argument("--only")
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--domain", type=int, default=10)
    ap.add_argument("--fast", action="store_true", help="build the healthy packages only once (launch cases, needs root)")
    a = ap.parse_args()
    if a.what == "repair-one":
        print(json.dumps(repair(next(c for c in CASES if c.id == a.only), a.lab, a.domain, a.fast)))
        return
    if a.what == "repair":
        cases = [c for c in CASES if (not a.only or c.id in a.only.split(",")) and not c.id.startswith("healthy")]
        unknown = set(a.only.split(",")) - {c.id for c in cases} if a.only else set()
        if unknown:
            raise SystemExit(f"no such case: {', '.join(sorted(unknown))}")
        if a.fast:
            prepare_base(a.lab)
        failed = 0
        with ThreadPoolExecutor(a.jobs) as pool:
            for job in [pool.submit(repair_in_child, c, a.lab, 10 + i, a.fast and c.id not in NEEDS_CLEAN_BUILD) for i, c in enumerate(cases)]:
                r = job.result()
                if r["works"] is None:
                    word = "CRASH"
                elif r["works"] != r["claims"]:
                    word = "WRONG-CLAIM"
                else:
                    word = "repaired" if r["works"] else "not-repaired" if r["fixable"] else "left-alone"
                print(f"{word:12} {r['id']:30} files changed {r['changed']}  expected {r['cause']} said {r['said']}  {r['steps']}", flush=True)
                failed += word not in ("repaired", "left-alone")
        raise SystemExit(f"{failed} of {len(cases)} cases failed" if failed else 0)
    a.out.mkdir(parents=True, exist_ok=True)
    cases = [c for c in CASES if not a.only or c.id in a.only.split(",")]
    with ThreadPoolExecutor(a.jobs) as pool:
        jobs = [pool.submit(capture, c, a.out, a.lab, 10 + i) for i, c in enumerate(cases)]
        for job in jobs:
            name, code, note = job.result()
            print(f"{name:32} exit {code} {note}", flush=True)


if __name__ == "__main__":
    main()
