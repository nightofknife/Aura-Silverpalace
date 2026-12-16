"""Measured, time-limited character movement in the background world."""
from contextlib import closing

from packages.aura_core.api import action_info, requires_services
from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.drive_command import DriveScript, validate_run
from ..services.movement_controller import Move


@action_info(name="background_movement", public=False, timeout=40,
             description="后台移动、切换步态或停车。支持按住左 Shift 冲刺、跳跃和转动视角，回读脚底轨迹。")
@requires_services(adapter="bridge_adapter", config="core/config")
def background_movement(adapter, config, operation="move", forward=0, right=0, duration_ms=None,
                        gait="keep", sprint=False, jump=False, jump_at_ms=None, yaw=0, pitch=0,
                        restore_gait=True, auto_release_alt=True, include_samples=False):
    if operation == "move":
        move = Move(forward=forward, right=right, duration_ms=duration_ms, gait=gait, sprint=sprint,
                    jump=jump, jump_at_ms=jump_at_ms, yaw=yaw, pitch=pitch, restore_gait=restore_gait)
    elif (operation not in ("gait", "stop") or (operation == "gait" and gait not in ("walk", "run"))
          or (operation == "stop" and gait != "keep") or duration_ms is not None or jump_at_ms is not None
          or any((forward, right, yaw, pitch, sprint, jump, include_samples)) or restore_gait is not True):
        raise TargetRuntimeError("movement_invalid", "Expected a move, a gait selection or a standalone stop.")
    resolved = resolve_runtime_config(config)
    if resolved.provider != "bridge":
        raise TargetRuntimeError("movement_target_invalid", "Movement requires the Silver City bridge.")
    with closing(adapter.open_session(resolved)) as session:
        if operation == "stop":
            return session.stop_character()
        if operation == "gait":
            return session.set_gait(gait, auto_release_alt=auto_release_alt)
        return session.move_character(move, auto_release_alt=auto_release_alt, include_samples=include_samples)


@action_info(name="continuous_movement", public=False, timeout=80,
             description="连续后台控制方向、镜头、跳跃和跑走切换，同步采集运动与输入。")
@requires_services(adapter="bridge_adapter", config="core/config")
def continuous_movement(adapter, config, steps, hz=20, restore_gait=True, record=True):
    script = DriveScript(steps)
    validate_run(script.duration_ms, hz, restore_gait, record)
    resolved = resolve_runtime_config(config)
    if resolved.provider != "bridge":
        raise TargetRuntimeError("movement_target_invalid", "Movement requires the Silver City bridge.")
    with closing(adapter.open_session(resolved)) as session:
        return session.drive_character(script, duration_ms=script.duration_ms, hz=hz,
                                       restore_gait=restore_gait, record=record)


@action_info(name="steer_ground", public=False, timeout=45,
             description="在已确认同层无遮挡的短路段内，用运动预测模型控制步态、方向和刹停，回读实际停点。")
@requires_services(adapter="bridge_adapter", config="core/config")
def steer_ground(adapter, config, x_cm, y_cm, z_cm, radius_cm=35, tolerance_z_cm=30,
                 timeout_ms=10000, allow_sprint=False, record=True):
    from ..services.ground_pilot import GroundGoal
    try:
        goal = GroundGoal((x_cm, y_cm, z_cm), radius_cm=radius_cm, tolerance_z_cm=tolerance_z_cm)
    except ValueError as exc:
        raise TargetRuntimeError("steer_invalid", str(exc)) from exc
    if (type(timeout_ms) is not int or not 500 <= timeout_ms <= 30000
            or type(allow_sprint) is not bool or type(record) is not bool):
        raise TargetRuntimeError("steer_invalid", "Expected 500–30000 ms and boolean options.")
    resolved = resolve_runtime_config(config)
    if resolved.provider != "bridge":
        raise TargetRuntimeError("movement_target_invalid", "Expected the Silver City bridge.")
    with closing(adapter.open_session(resolved)) as session:
        return session.steer_ground(goal, timeout_ms=timeout_ms, allow_sprint=allow_sprint, record=record)


@action_info(name="follow_ground_path", public=False, timeout=325,
             description="默认通过 W 和镜头沿连续路线移动，途中自动回线，分别报告进入终点、停稳和视角。")
@requires_services(adapter="bridge_adapter", config="core/config")
def follow_ground_path(adapter, config, points_cm, radius_cm=35, tolerance_z_cm=20,
                       pass_radius_cm=60, corridor_cm=120, timeout_ms=60000,
                       allow_sprint=True, steer_camera=True, record=True, allow_grade=False,
                       aim_xyz_cm=None, end_yaw=None, end_pitch=None, includes_start=False):
    from ..services.ground_path import GroundPath
    try:
        path = GroundPath(points_cm, radius_cm=radius_cm, tolerance_z_cm=tolerance_z_cm,
                          pass_radius_cm=pass_radius_cm, corridor_cm=corridor_cm,
                          allow_grade=allow_grade, aim_xyz_cm=aim_xyz_cm, end_yaw=end_yaw, end_pitch=end_pitch,
                          includes_start=includes_start)
    except ValueError as exc:
        raise TargetRuntimeError("follow_invalid", str(exc)) from exc
    if (type(timeout_ms) is not int or not 500 <= timeout_ms <= 300000
            or any(type(x) is not bool for x in (allow_sprint, steer_camera, record))
            or (path.has_aim and not steer_camera)):
        raise TargetRuntimeError("follow_invalid", "Expected 500–300000 ms and boolean options.")
    resolved = resolve_runtime_config(config)
    if resolved.provider != "bridge":
        raise TargetRuntimeError("movement_target_invalid", "Expected the Silver City bridge.")
    with closing(adapter.open_session(resolved)) as session:
        return session.follow_ground_path(path, timeout_ms=timeout_ms, allow_sprint=allow_sprint,
                                          steer_camera=steer_camera, record=record)
