cmake_minimum_required(VERSION 3.8)
project(renesas_demo_rps)

if(CMAKE_COMPILER_IS_GNUCXX OR CMAKE_CXX_COMPILER_ID MATCHES "Clang")
  add_compile_options(-Wall -Wextra -Wpedantic)
endif()

# Product selection
if(NOT DEFINED PRODUCT AND DEFINED ENV{PRODUCT})
  set(PRODUCT "$ENV{PRODUCT}")
endif()

string(TOUPPER "${PRODUCT}" _product)
if(_product STREQUAL "V4H")
  set(RPS_PLATFORM "rcar")
elseif(_product STREQUAL "V2H")
  set(RPS_PLATFORM "rzv")
elseif(_product STREQUAL "")
  message(FATAL_ERROR
    "PRODUCT is not set. Set it to V2H or V4H (environment variable, or "
    "-DPRODUCT=... on the CMake command line).")
else()
  message(FATAL_ERROR "Unknown PRODUCT '${PRODUCT}'. Expected V2H or V4H.")
endif()
message(STATUS "${PROJECT_NAME}: PRODUCT=${_product} -> platform '${RPS_PLATFORM}'")

# Find dependencies
find_package(ament_cmake REQUIRED)
find_package(rclcpp REQUIRED)
find_package(rclcpp_action REQUIRED)
find_package(sensor_msgs REQUIRED)
find_package(std_msgs REQUIRED)
find_package(yaml-cpp REQUIRED)
find_package(ament_index_cpp REQUIRED)
find_package(arm_hand_control REQUIRED)
find_package(rosidl_default_generators REQUIRED)

rosidl_generate_interfaces(${PROJECT_NAME}
  "msg/GameStatus.msg"
)

# rosidl-generated C sources don't satisfy the workspace's strict warning policy
# (cross.cmake sets -Wall -Wextra -Wconversion -Werror -pedantic-errors): float64
# defaults emit as `long double` literals (lossy on aarch64), Py_ssize_t conversions,
# and function-pointer-to-object-pointer casts all trip the policy.
foreach(_rosidl_target
    ${PROJECT_NAME}__rosidl_generator_c
    ${PROJECT_NAME}__rosidl_generator_py
    ${PROJECT_NAME}_s__rosidl_typesupport_c
    ${PROJECT_NAME}_s__rosidl_typesupport_introspection_c
    ${PROJECT_NAME}_s__rosidl_typesupport_fastrtps_c)
  if(TARGET ${_rosidl_target})
    target_compile_options(${_rosidl_target} PRIVATE
      -Wno-conversion
      -Wno-float-conversion
      -Wno-sign-conversion
      -Wno-pedantic)
  endif()
endforeach()

# Include directories
include_directories(include)

# Executables
# RPS game controller
add_executable(rps_controller src/rps_controller.cpp)
ament_target_dependencies(rps_controller
  rclcpp
  rclcpp_action
  sensor_msgs
  std_msgs
  arm_hand_control
  ament_index_cpp
)
rosidl_get_typesupport_target(cpp_typesupport_target "${PROJECT_NAME}" "rosidl_typesupport_cpp")
target_link_libraries(rps_controller
  "${cpp_typesupport_target}"
)

# Installation
install(TARGETS
  rps_controller
  DESTINATION lib/${PROJECT_NAME}
)

# Every demo launch file exists once per platform: the RZ/V copy keeps the plain
# name, the R-Car copy carries the _rcar suffix. They differ only in the object
# detection node (rzv_object_detection vs rcar_object_detection, model type and
# image topic), so only the set matching PRODUCT is installed.
set(RPS_LAUNCH_V2H
  demo_inspire_rh56_hand_rps.launch.py
  demo_inspire_rh56_hand_rps_always_win.launch.py
  demo_inspire_rh56e2_hand_rps.launch.py
  demo_inspire_rh56e2_hand_rps_always_win.launch.py
  demo_inspire_rh56e2_hand_rps_always_win_r365.launch.py
  demo_ruiyan_rh2_hand_rps.launch.py
  demo_ruiyan_rh2_hand_rps_always_win.launch.py
)
set(RPS_LAUNCH_V4H
  demo_inspire_rh56_hand_rps_rcar.launch.py
  demo_inspire_rh56_hand_rps_always_win_rcar.launch.py
  demo_inspire_rh56e2_hand_rps_rcar.launch.py
  demo_inspire_rh56e2_hand_rps_always_win_rcar.launch.py
  demo_ruiyan_rh2_hand_rps_rcar.launch.py
  demo_ruiyan_rh2_hand_rps_always_win_rcar.launch.py
)

if(RPS_PLATFORM STREQUAL "rcar")
  set(_rps_launch_selected ${RPS_LAUNCH_V4H})
else()
  set(_rps_launch_selected ${RPS_LAUNCH_V2H})
endif()

foreach(_launch_file ${_rps_launch_selected})
  install(FILES launch/${_launch_file}
    DESTINATION share/${PROJECT_NAME}/launch
  )
endforeach()

# Install config files
install(DIRECTORY
  config
  DESTINATION share/${PROJECT_NAME}/
)

ament_package()
