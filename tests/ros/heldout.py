"""33 faults that were written after the rules were frozen (commit "Rules frozen ..."), to measure rosmedic honestly.

Same workspace and same judge as lab.py.  `cause` is what a person would call the problem.
The first run with the frozen rules is the score in the README.  Its mistakes were then corrected, so by now this is a regression test like lab.py.
"""
import lab
from lab import BUILD, C, CONTROL, CPP, CY, L, MON, P, SETUP, X, Y, Case

HELDOUT = [
    # build
    Case("h_std_srvs_header", "header-not-found", [(CPP, '#include "rclcpp/rclcpp.hpp"', '#include "rclcpp/rclcpp.hpp"\n#include "std_srvs/srv/trigger.hpp"')], BUILD),
    Case("h_tf2_ros_undefined", "header-not-found", [(CPP, '#include "rclcpp/rclcpp.hpp"', '#include "rclcpp/rclcpp.hpp"\n#include "tf2_ros/transform_broadcaster.h"')], BUILD),
    Case("h_include_dir_missing", "header-not-found", [(C, "target_include_directories(base_driver PRIVATE include)\n", "")], BUILD),
    Case("h_cpp_wrong_type", "compile-error", [(CPP, "msg.mode = mode_;", "msg.mode = 5.0 * mode_;")], BUILD, False),
    Case("h_cpp_missing_brace", "compile-error", [(CPP, "    status_pub_->publish(msg);\n  }", "    status_pub_->publish(msg);\n")], BUILD, False),
    Case("h_cpp_undeclared", "compile-error", [(CPP, "speed_ = msg.linear.x;", "sped_ = msg.linear.x;")], BUILD),
    Case("h_find_package_typo", "cmake-package-missing", [(C, "find_package(geometry_msgs REQUIRED)", "find_package(geometry_msg REQUIRED)")], BUILD),
    Case("h_msg_unknown_type", "interface-type", [("src/robo_msgs/msg/Status.msg", "float64 battery_level", "float46 battery_level")], BUILD, False),
    Case("h_msg_dep_missing", "interface-type", [("src/robo_msgs/msg/Status.msg", "string mode", "string mode\ngeometry_msgs/Point position")], BUILD, False),
    Case("h_setup_py_syntax", "python-exception", [(SETUP, "    version='0.1.0',", "    version='0.1.0'")], BUILD, False),
    Case("h_cmake_paren", "cmake-syntax", [(C, "find_package(rclcpp REQUIRED)", "find_package(rclcpp REQUIRED")], BUILD, False),
    Case("h_main_missing", "undefined-reference", [(CPP, "int main(", "int mian(")], BUILD, False),
    # run
    Case("h_param_bool", "parameter-type", [(Y, 'mode: "drive"', "mode: true")]),
    Case("h_param_list", "parameter-type", [(Y, "low_battery: 0.3", "low_battery: [0.3]")], fixable=False),
    Case("h_yaml_indent", "yaml-syntax", [(Y, '    mode: "drive"', '   mode: "drive"')], fixable=False),
    Case("h_py_name_error", "python-exception", [(MON, "self.limit = self.declare", "self.limit = slef.declare")], fixable=False),
    Case("h_py_import_name", "python-exception", [(MON, "from robo_msgs.msg import Status", "from robo_msgs.msg import Statuses")], fixable=False),
    Case("h_py_syntax", "python-exception", [(MON, "    def on_status(self, msg):", "    def on_status(self, msg)")], fixable=False),
    Case("h_py_type_error", "python-exception", [(MON, "self.get_logger().info('receiving status')", "self.get_logger().info('receiving ' + msg.battery_level)")], fixable=False),
    Case("h_entry_point_wrong_module", "python-module-missing", [(SETUP, "robo_py.monitor:main", "robo_py.monitr:main")], fixable=False),
    Case("h_launch_config_typo", "file-missing", [(L, "'config', 'base.yaml'", "'config', 'bases.yaml'")]),
    Case("h_launch_urdf_typo", "file-missing", [(L, "'robo.urdf.xacro'", "'robot.urdf.xacro'")], fixable=False),
    Case("h_launch_kwarg", "launch-error", [(L, "output='screen'),\n        Node(package='robo_py'", "outputs='screen'),\n        Node(package='robo_py'")], fixable=False),
    Case("h_launch_comma", "launch-error", [(L, "parameters=[params], output='screen'),\n        Node(package='robo_py'", "parameters=[params], output='screen')\n        Node(package='robo_py'")], fixable=False),
    Case("h_xacro_unknown_macro", "xacro-error", [(X, '  <link name="base_link"/>', '  <link name="base_link"/>\n  <xacro:wheel side="left"/>')], fixable=False),
    Case("h_urdf_duplicate_link", "urdf-invalid", [(X, '  <link name="base_link"/>', '  <link name="base_link"/>\n  <link name="wheel"/>')], fixable=False),
    Case("h_urdf_two_roots", "urdf-invalid", [(X, '  <link name="base_link"/>', '  <link name="base_link"/>\n  <link name="camera"/>')], fixable=False),
    # not a fault after all: Fast DDS offers "transient local" by default, so the messages arrive.  rosmedic must stay silent.
    Case("h_qos_durability", "", [(MON, "reliability=ReliabilityPolicy.RELIABLE)", "reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.TRANSIENT_LOCAL)"),
                                                 (MON, "import QoSProfile, ReliabilityPolicy", "import DurabilityPolicy, QoSProfile, ReliabilityPolicy")], fixable=False),
    Case("h_cpp_exception", "crash", [(CPP, "    RCLCPP_INFO(get_logger(), \"base driver ready\");", "    throw std::runtime_error(\"motor board not found\");")], fixable=False),
    Case("h_cpp_param_not_in_yaml", "parameter-file-invalid", [(Y, "monitor:\n  ros__parameters:\n    low_battery: 0.3", "monitor:\n  low_battery: 0.3")]),
    Case("h_controller_wrong_package", "plugin-missing", [(CY, "joint_state_broadcaster/JointStateBroadcaster", "joint_state_controller/JointStateController")], CONTROL, False),
    Case("h_controller_manager_yaml_name", "controller-type-missing", [(CY, "controller_manager:\n", "controller_manger:\n")], CONTROL, False),
    # nothing in this launch uses the misspelled interface, so nothing fails and nothing is printed
    Case("h_hardware_no_interface", "", [(X, '<command_interface name="velocity"/>', '<command_interface name="velocty"/>')], CONTROL, False),
]
lab.CASES[:] = HELDOUT
if __name__ == "__main__":
    lab.__file__ = __file__
    lab.main()
