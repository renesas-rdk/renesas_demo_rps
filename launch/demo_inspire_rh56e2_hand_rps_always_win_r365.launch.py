# *********************************************************************************************************************
#  Copyright (C) 2026 Renesas Electronics Corporation and/or its licensors.
#  SPDX-License-Identifier: AGPL-3.0-only
# *********************************************************************************************************************

import os
import socket
from urllib.parse import urlparse

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import (
    DeclareLaunchArgument,
    IncludeLaunchDescription,
    OpaqueFunction,
    SetEnvironmentVariable,
)
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node


STREAMING_ENV_FILE = "/etc/r365-streaming/streaming.env"
STUNNEL_SERVICE_NAME = "r365-whip-stunnel.service"
LOCAL_PROXY_HOSTS = {"127.0.0.1", "localhost", "::1"}
TRUE_LAUNCH_VALUES = {"1", "true", "yes", "on"}
FALSE_LAUNCH_VALUES = {"0", "false", "no", "off"}


def _read_streaming_env():
    values = {}
    try:
        with open(STREAMING_ENV_FILE, "r", encoding="utf-8") as env_file:
            for raw_line in env_file:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip("\"'")
    except FileNotFoundError:
        pass
    return values


def _resolve_channel_id(context):
    channel_id = LaunchConfiguration("channel_id").perform(context).strip()
    if not channel_id.isdigit() or int(channel_id) < 1:
        raise RuntimeError("channel_id must be a positive integer.")
    return str(int(channel_id))


def _resolve_positive_int(context, launch_arg_name):
    value = int(LaunchConfiguration(launch_arg_name).perform(context))
    if value <= 0:
        raise RuntimeError(f"{launch_arg_name} must be a positive integer.")
    return value


def _as_bool(context, launch_arg_name):
    value = LaunchConfiguration(launch_arg_name).perform(context).strip().lower()
    if value in TRUE_LAUNCH_VALUES:
        return True
    if value in FALSE_LAUNCH_VALUES:
        return False
    raise RuntimeError(f"{launch_arg_name} must be one of true/false, yes/no, on/off, or 1/0.")


def _format_whip_endpoint(device_uuid, proxy_port, channel_id):
    return f"http://127.0.0.1:{proxy_port}/video/push/{device_uuid}_ch{channel_id}/whip"


def _resolve_whip_endpoint(context):
    whip_endpoint = LaunchConfiguration("whip_endpoint").perform(context).strip()
    if whip_endpoint:
        return whip_endpoint

    channel_id = _resolve_channel_id(context)
    values = _read_streaming_env()
    device_uuid = values.get("DEVICE_UUID", "").strip()
    proxy_port = values.get("WHIP_PROXY_PORT", "18443").strip()
    if device_uuid:
        return _format_whip_endpoint(device_uuid, proxy_port, channel_id)

    raise RuntimeError(
        "No whip_endpoint was provided and DEVICE_UUID is missing from "
        f"{STREAMING_ENV_FILE}. Start the proxy first with: "
        f"sudo systemctl start {STUNNEL_SERVICE_NAME}"
    )


def _check_local_whip_proxy(whip_endpoint):
    parsed = urlparse(whip_endpoint)
    host = parsed.hostname
    if host not in LOCAL_PROXY_HOSTS:
        return

    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme == "https" else 80

    try:
        with socket.create_connection((host, port), timeout=0.5):
            return
    except OSError as exc:
        raise RuntimeError(
            f"WHIP endpoint resolves to local proxy {host}:{port}, but that port "
            f"is not accepting connections: {exc}. Start the proxy first with: "
            f"sudo systemctl start {STUNNEL_SERVICE_NAME}"
        ) from exc


def _build_shared_whip_foxglove_pipeline(whip_endpoint, target_bitrate):
    encoder = (
        f"omxh264enc control-rate=2 target-bitrate={target_bitrate} "
        "interval-intraframes=15 periodicity-idr=1 "
        "min-force-key-unit-interval=10000000000 use-dmabuf=true !"
    )

    pipeline = [
        "queue leaky=downstream max-size-buffers=2 !",
        "vspmfilter dmabuf-use=true !",
        "video/x-raw,format=NV12,width=640,height=480 !",
        encoder,
        "video/x-h264,profile=(string)high,level=(string)4 !",
        "tee name=encoded",
    ]

    if whip_endpoint:
        pipeline.extend(
            [
                "encoded. ! queue leaky=downstream max-size-buffers=2 !",
                "h264parse config-interval=-1 !",
                "video/x-h264,stream-format=avc,alignment=au !",
                "whipclientsink congestion-control=disabled "
                f"signaller::whip-endpoint={whip_endpoint}",
            ]
        )

    pipeline.extend(
        [
            "encoded. ! queue leaky=downstream max-size-buffers=2 !",
            "h264parse config-interval=-1 !",
            "video/x-h264,stream-format=byte-stream,alignment=au !",
            "appsink name=compressed_video_sink sync=false emit-signals=false max-buffers=2 drop=true",
        ]
    )
    return " ".join(pipeline)


def _camera_qos_overrides(topic, qos_reliability):
    return {
        f"qos_overrides.{topic}.publisher.reliability": qos_reliability,
        f"qos_overrides.{topic}.publisher.history": "keep_last",
        f"qos_overrides.{topic}.publisher.depth": 1,
    }


def launch_setup(context, *args, **kwargs):
    use_mock_hardware_value = LaunchConfiguration("use_mock_hardware").perform(context)
    hand_side_value = LaunchConfiguration("hand_side").perform(context)
    serial_port_value = LaunchConfiguration("serial_port").perform(context)
    hand_speed_value = LaunchConfiguration("hand_speed").perform(context)
    video_device = LaunchConfiguration("video_device")
    detector_value = LaunchConfiguration("detector").perform(context)
    camera_image_qos_reliability = LaunchConfiguration("camera_image_qos_reliability").perform(context)
    compressed_video_topic = LaunchConfiguration("compressed_video_topic").perform(context)
    framerate = LaunchConfiguration("framerate").perform(context)
    max_input_framerate = float(LaunchConfiguration("max_input_framerate").perform(context))
    target_bitrate = _resolve_positive_int(context, "target_bitrate")
    enable_whip = _as_bool(context, "enable_whip")
    overlay_max_annotation_age_ms = int(
        LaunchConfiguration("overlay_max_annotation_age_ms").perform(context)
    )
    overlay_anti_aliasing = _as_bool(context, "overlay_anti_aliasing")
    overlay_render_text = _as_bool(context, "overlay_render_text")

    detector_configs = {
        "yolov8": {"executable": "yolov8_object_detection", "model_type": "yolov8_rps"},
        "yolox": {"executable": "yolox_rps_detection", "model_type": "yolox_s_rps"},
    }
    if detector_value not in detector_configs:
        raise RuntimeError(
            f"Unknown detector '{detector_value}'. Valid options: {list(detector_configs.keys())}"
        )
    detector_cfg = detector_configs[detector_value]

    whip_endpoint = None
    if enable_whip:
        whip_endpoint = _resolve_whip_endpoint(context)
        _check_local_whip_proxy(whip_endpoint)
    gst_pipeline = _build_shared_whip_foxglove_pipeline(whip_endpoint, target_bitrate)

    foxglove_keypoint_pkg_dir = get_package_share_directory("foxglove_keypoint_publisher")
    renesas_demo_rps_dir = get_package_share_directory("renesas_demo_rps")
    hand_config_path = os.path.join(renesas_demo_rps_dir, "config/hand/inspire_rh56e2.yaml")

    nodes = [
        SetEnvironmentVariable("FASTDDS_BUILTIN_TRANSPORTS", "UDPv4"),
        SetEnvironmentVariable("TVM_NUM_THREADS", "2"),
    ]

    inspire_rh56e2_hand_bringup_pkg = get_package_share_directory(
        "inspire_rh56e2_hand_bringup"
    )
    nodes.append(
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(
                os.path.join(
                    inspire_rh56e2_hand_bringup_pkg,
                    "launch",
                    "inspire_rh56e2_hand_joint_position_control.launch.py",
                )
            ),
            launch_arguments={
                "hand_side": hand_side_value,
                "use_mock_hardware": use_mock_hardware_value,
                "serial_port": serial_port_value,
                "hand_speed": hand_speed_value,
            }.items(),
        )
    )

    nodes.append(
        Node(
            package="v4l2_camera",
            executable="v4l2_camera_node",
            name="v4l2_camera",
            output="screen",
            parameters=[
                {
                    "video_device": video_device,
                    "output_encoding": "yuv422_yuy2",
                    "image_size": [640, 480],
                    "exposure_dynamic_framerate": False,
                    **_camera_qos_overrides("/image_raw", camera_image_qos_reliability),
                }
            ],
        )
    )

    nodes.append(
        Node(
            package="rzv_object_detection",
            executable=detector_cfg["executable"],
            name="object_detection",
            parameters=[
                {
                    "model_type": detector_cfg["model_type"],
                    "processing_queue_size": 1,
                    "confidence_threshold": 0.8,
                    "iou_threshold": 0.3,
                    "image_qos_reliability": camera_image_qos_reliability,
                }
            ],
            remappings=[
                ("/image_raw", "/image_raw"),
                ("/bounding_box", "/object_detection/bounding_box"),
                ("/object_detect", "/object_detection/rps_hand_detect"),
                ("/inference_timing", "/object_detection/inference_timing"),
            ],
            output="screen",
            arguments=["--ros-args", "--log-level", "INFO"],
        )
    )

    bbox_config_path = os.path.join(foxglove_keypoint_pkg_dir, "config/poses/bounding_box.yaml")
    nodes.append(
        Node(
            package="foxglove_keypoint_publisher",
            executable="foxglove_keypoint_publisher_node",
            name="foxglove_hand_bbox_publisher",
            parameters=[{"config_file": bbox_config_path}],
            remappings=[
                ("/keypoint_poses", "/object_detection/bounding_box"),
                ("/keypoint_visualization", "/bbox_visualization"),
            ],
            output="screen",
        )
    )

    nodes.append(
        Node(
            package="renesas_demo_rps",
            executable="rps_controller",
            name="rps_controller",
            output="screen",
            parameters=[{"always_win_mode": True}],
            remappings=[("/hand_pose", "/object_detection/rps_hand_detect")],
        )
    )

    nodes.append(
        Node(
            package="arm_hand_control",
            executable="hand_gesture_interpreter",
            name="hand_gesture_interpreter",
            output="screen",
            parameters=[
                {
                    "config_file": hand_config_path,
                    "auto_demo_enabled": False,
                    "gesture_duration": 0.2,
                    "transition_duration": 0.15,
                }
            ],
            remappings=[
                (
                    "/position_controller_command",
                    "/inspire_rh56e2_hand_joint_position_controller/commands",
                ),
            ],
        )
    )

    nodes.append(
        Node(
            package="ros_gst_image_bridge",
            executable="image_to_gst_node",
            name="r365_whip_foxglove",
            output="screen",
            parameters=[
                {
                    "image_topic": "/image_raw",
                    "compressed_video_topic": compressed_video_topic,
                    "gst_pipeline": gst_pipeline,
                    "compressed_sink_name": "compressed_video_sink",
                    "compressed_video_format": "h264",
                    "frame_id": "hand_camera",
                    "framerate": framerate,
                    "qos_reliability": camera_image_qos_reliability,
                    "qos_depth": 1,
                    "max_buffers": 2,
                    "leaky_type": "downstream",
                    "block": False,
                    "buffer_allocator": "mmngr_dmabuf",
                    "mmngr_pool_size": 4,
                    "max_input_framerate": max_input_framerate,
                    "publish_compressed_video": True,
                    "overlay_annotation_topics": ["/bbox_visualization"],
                    "overlay_annotation_qos_reliability": "best_effort",
                    "overlay_max_annotation_age_ms": overlay_max_annotation_age_ms,
                    "overlay_anti_aliasing": overlay_anti_aliasing,
                    "overlay_render_text": overlay_render_text,
                }
            ],
        )
    )

    return nodes


def generate_launch_description():
    return LaunchDescription(
        [
            DeclareLaunchArgument(
                "serial_port",
                default_value="/dev/ttyUSB0",
                description="Serial port for the physical DexHand",
            ),
            DeclareLaunchArgument(
                "hand_speed",
                default_value="1000",
                description="Target motor speed for all joints (0-1000, 1000 = max speed)",
            ),
            DeclareLaunchArgument(
                "hand_side",
                default_value="right",
                description="Which hand to control: left or right",
            ),
            DeclareLaunchArgument(
                "use_mock_hardware",
                default_value="true",
                description="Use mock hardware in ros2_control",
            ),
            DeclareLaunchArgument(
                "video_device",
                default_value="/dev/video0",
                description="Video device path for camera input",
            ),
            DeclareLaunchArgument(
                "detector",
                default_value="yolox",
                description=(
                    "AI detector to use: 'yolox' (yolox_s_rps model, default) "
                    "or 'yolov8' (yolov8_rps model)"
                ),
            ),
            DeclareLaunchArgument(
                "camera_image_qos_reliability",
                default_value="best_effort",
                description="QoS reliability for camera publisher and image subscribers.",
            ),
            DeclareLaunchArgument(
                "channel_id",
                default_value="1",
                description=(
                    "WHIP channel suffix used when building the endpoint from "
                    f"{STREAMING_ENV_FILE}."
                ),
            ),
            DeclareLaunchArgument(
                "whip_endpoint",
                default_value="",
                description=(
                    "Optional WHIP endpoint. When empty, build it from DEVICE_UUID "
                    f"and WHIP_PROXY_PORT in {STREAMING_ENV_FILE}."
                ),
            ),
            DeclareLaunchArgument(
                "enable_whip",
                default_value="true",
                description="Add a WHIP branch. The CompressedVideo topic is published regardless.",
            ),
            DeclareLaunchArgument(
                "compressed_video_topic",
                default_value="/hand_camera/compressed_video",
                description="Foxglove CompressedVideo topic.",
            ),
            DeclareLaunchArgument(
                "overlay_max_annotation_age_ms",
                default_value="1000",
                description="Maximum age for reusing low-rate AI annotations on encoded streams.",
            ),
            DeclareLaunchArgument(
                "overlay_anti_aliasing",
                default_value="false",
                description="Enable smoother but slower overlay drawing.",
            ),
            DeclareLaunchArgument(
                "overlay_render_text",
                default_value="true",
                description="Enable overlay text drawing on encoded streams.",
            ),
            DeclareLaunchArgument(
                "framerate",
                default_value="30/1",
                description="Nominal framerate for encoded stream.",
            ),
            DeclareLaunchArgument(
                "max_input_framerate",
                default_value="0.0",
                description="Maximum input framerate accepted by the stream node; 0 disables throttling.",
            ),
            DeclareLaunchArgument(
                "target_bitrate",
                default_value="2000000",
                description="Target bitrate in bits/s for hardware encode.",
            ),
            OpaqueFunction(function=launch_setup),
        ]
    )
