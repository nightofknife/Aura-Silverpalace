"""Read a material_timing JSONL locally. No game connection or input required."""
import argparse
import csv
import json
from math import isfinite
from pathlib import Path

LABELS = {
    "run_start":"启动采集", "points_ready":"读取材料点表", "map_start":"开始加载地图",
    "map_ready":"地图就绪", "navigator_ready":"导航器就绪", "initial_read":"开始读取初始背包",
    "initial_bag":"确认初始背包", "visit_start":"选择候选点", "stand_start":"检查起步站姿",
    "stand_ready":"起步站姿就绪", "reentry_start":"开始返回步行面", "reentry_end":"已返回步行面",
    "plan_start":"开始选路", "candidates_start":"搜索站位", "candidates_end":"站位搜索完成",
    "pins_start":"开始查图钉", "pins_ready":"图钉就绪", "preview_start":"短路线预览开始",
    "preview_end":"短路线预览结束", "prediction_start":"步行预测开始", "predicting":"验证备选路线",
    "plan_ready":"选路完成", "plan_failed":"候选暂不可用", "walking":"准备出发", "travel_start":"开始前往",
    "teleport_request":"准备传送", "teleport_start":"开始选择图钉", "teleport_submitted":"已提交传送",
    "teleport_landed":"确认传送落地", "teleport_done":"传送流程返回", "landing_stable":"落地站稳",
    "device_map_start":"开始加载装置地图", "device_map_ready":"装置地图就绪",
    "device_sent":"触发装置", "device_landed":"装置落地", "device_exit_plan":"装置后续路线就绪",
    "device_range_check":"复核装置互动范围", "device_range_aim":"原地转向查找装置提示",
    "device_range_ready":"确认装置提示，等待交互复核", "device_range_fallback":"装置提示未确认",
    "device_range_takeover":"下降装置接管，仅观察落地",
    "device_range_start":"起步前检查装置范围",
    "ground_start":"进入步行流程", "ground_start_state":"读取导航起点", "ground_plan":"地面路线返回",
    "walk_leg_start":"新步行段", "drive_start":"启动移动控制器", "drive_ready":"控制准备完成",
    "drive_look_ack":"首次转向指令确认", "drive_forward_ack":"首次前进指令确认",
    "drive_error":"控制器异常", "drive_slow_update":"控制更新耗时偏高",
    "ground_local_route":"局部避障切换", "ground_local_search":"局部绕行搜索返回", "ground_walk_interrupted":"导航中断后复核",
    "ground_walk_resumed":"接回原路线", "ground_walk_replanned":"重新规划步行路线",
    "ground_expired":"移动控制已到期并释放", "ground_replan":"停稳后重新选择地面路线",
    "drive_moving":"首次观察到位移≥2厘米", "grab_range_enter":"进入吸取几何范围",
    "grab_range_exit":"离开吸取几何范围", "near_goal_enter":"距目标站位≤120厘米",
    "near_goal_exit":"离开120厘米范围", "goal_35cm_enter":"距目标站位≤35厘米",
    "goal_35cm_exit":"离开35厘米范围", "walk_brake":"开始制动", "walk_brake_still":"制动后首次观察到静止",
    "drive_released":"确认松键", "drive_settled":"最终停稳复核完成", "ground_walk_end":"行走回执",
    "walk_correction":"请求终点纠偏", "ground_walk_back":"执行回步", "ground_walk_back_setup":"准备回步",
    "ground_braking_reapproach":"重新接近", "ground_end":"完成地面导航", "stop_bag_check":"停稳查包",
    "scan_start":"读取材料状态", "scan_end":"材料状态返回", "stop_credit":"停稳已入库",
    "view_check":"检查当前位置可用性", "skip_correction":"免去停车纠偏", "already_in_reach":"原地可吸取",
    "travel_end":"结束前往", "travel_error":"移动异常", "arrival_stand_start":"开始复核到站站姿",
    "arrival_stand_confirmed":"到站站姿确认", "sight_start":"开始检查视线", "sight_validated":"确认可见",
    "arrival_stand_reused":"复用地面导航停稳回执", "arrival_bag_reused":"复用停稳后同点背包",
    "arrival_brake":"到达规则命中，开始制动", "arrival_in_place":"当前位置已满足到达规则",
    "arrival_verified":"停稳后复核到达规则",
    "site_table_hit":"读取材料预设站位", "site_table_unavailable":"无匹配站位表，使用动态选点",
    "site_area_start":"核对预设采集区域", "site_area_confirmed":"位于预设采集区域",
    "site_area_miss":"停点不在预设采集区域",
    "pass_start":"尝试连续经过材料", "pass_projection":"核对角色脚底与路线起点投影",
    "pass_direct_rejected":"直连路线未通过", "pass_profile_start":"改用单点步行路线串接",
    "pass_profile_leg":"单段步行与地面高度就绪", "pass_profile_rejected":"分段串接未通过",
    "pass_plan":"连续步行路线就绪", "pass_unavailable":"回到单点采集",
    "pass_near":"途经材料附近", "pass_released":"连续步行停稳松键", "pass_verified":"连续采集后核对背包",
    "pass_interrupted":"连续步行中断，重新核对",
    "pass_start_retry":"起步控制到期，确认原地空闲后重试",
    "sight_blocked":"视线被挡", "grabbing":"进入吸取流程", "grab_observe":"吸取前读帧",
    "grab_aim_start":"开始瞄准", "grab_turn_end":"完成转向", "grab_aim_end":"瞄准复核完成",
    "grab_press":"提交吸取按键", "grab_press_ack":"按键响应", "grab_focus":"首次进入吸取状态",
    "grab_first_adjust":"首次调整肩后镜头", "grab_credit":"首次观察到数量增加",
    "grab_instance_changed":"采集点状态变化", "grab_release":"请求释放吸取键", "grab_released":"确认释放吸取键",
    "grab_idle":"退出吸取状态", "visit_return":"本次接近结束", "bag_verified":"核对背包",
    "harvest_done":"采集完成", "cleanup_start":"开始清理输入", "input_cleanup_done":"输入清理结束",
    "run_end":"任务结束", "run_interrupted":"任务中断",
}


def read(path):
    rows = [json.loads(s) for s in Path(path).read_text(encoding="utf8").splitlines() if s.strip()]
    if not rows or rows[0]["event"] != "run_start" or rows[0]["version"] != 1:
        raise ValueError("不是采集计时记录")
    previous = 0
    for r in rows:
        if not isfinite(r["ms"]) or r["ms"] < previous:
            raise ValueError("计时顺序异常")
        # The outer ground request carries its goal, the nested start callback
        # follows the first validated stance. Both are recorded by the package.
        if r["event"] == "ground_start" and "goal" not in r:
            r["event"] = "ground_start_state"
        previous = r["ms"]
    return rows


def export(rows, path):
    previous = 0
    with Path(path).open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["经过毫秒","距上一事件毫秒","材料点","接近次数","步行段","事件","标记","附加观测"])
        for r in rows:
            name = r["event"]
            if name == "pose":
                continue
            more = {k:v for k,v in r.items() if k not in ("ms","point_id","attempt","leg","event")}
            writer.writerow([r["ms"], round(r["ms"]-previous,3), r["point_id"], r["attempt"], r["leg"],
                             LABELS.get(name, name), name, json.dumps(more,ensure_ascii=False) if more else ""])
            previous = r["ms"]


def intervals(rows):
    """Intervals are independent measurements. Nested intervals must not be summed."""
    pairs = (
        ("地图加载", "map_start", "map_ready"), ("候选规划", "plan_start", "plan_ready"),
        ("传送至站稳", "teleport_request", "landing_stable"),
        ("装置地图加载", "device_map_start", "device_map_ready"),
        ("地面首次算路", "ground_start_state", "ground_plan"),
        ("连续路线准备", "pass_start", "pass_plan"),
        ("连续路线回退", "pass_start", "pass_unavailable"),
        ("分段串接耗时", "pass_profile_start", "pass_plan"),
        ("分段串接回退", "pass_profile_start", "pass_unavailable"),
        ("连续段松键确认到核包", "pass_released", "pass_verified"),
        ("首次静止到确认近身入包", "walk_brake_still", "stop_credit"),
        ("首次静止到最终核包", "walk_brake_still", "bag_verified"),
        ("控制预热", "drive_start", "drive_ready"),
        ("就绪到首次转向确认", "drive_ready", "drive_look_ack"),
        ("就绪到首次前进确认", "drive_ready", "drive_forward_ack"),
        ("确认前进到首次位移", "drive_forward_ack", "drive_moving"),
        ("就绪到首次位移", "drive_ready", "drive_moving"),
        ("首次位移到制动", "drive_moving", "walk_brake"),
        ("制动到观测静止", "walk_brake", "walk_brake_still"),
        ("制动至首个零速样本", "walk_brake", "pose_zero"),
        ("首个零速样本至判定静止", "pose_zero", "walk_brake_still"),
        ("首个零速样本至提交吸取", "pose_zero", "grab_press"),
        ("松键后停稳复核", "drive_released", "drive_settled"),
        ("中断后接回路线", "ground_walk_interrupted", "ground_walk_resumed"),
        ("进入120厘米至提交吸取", "near_goal_enter", "grab_press"),
        ("进入35厘米至提交吸取", "goal_35cm_enter", "grab_press"),
        ("进入几何范围至提交吸取", "grab_range_enter", "grab_press"),
        ("首次静止到提交吸取", "walk_brake_still", "grab_press"),
        ("停稳复核到提交吸取", "drive_settled", "grab_press"),
        ("到站站姿复核", "arrival_stand_start", "arrival_stand_confirmed"),
        ("到站确认到提交吸取", "arrival_stand_confirmed", "grab_press"),
        ("视线检查", "sight_start", "sight_validated"),
        ("吸取转向", "grab_aim_start", "grab_turn_end"),
        ("转向后复核", "grab_turn_end", "grab_aim_end"),
        ("按键往返", "grab_press", "grab_press_ack"),
        ("按下到首次吸取状态", "grab_press", "grab_focus"),
        ("按下到首次观察入包", "grab_press", "grab_credit"),
        ("确认松开到退出吸取", "grab_released", "grab_idle"),
    )
    starts = {start for _, start, _ in pairs}
    seen = {}
    section = ""
    for row in rows:
        event = row["event"]
        if event == "visit_start":
            seen.clear()
            section = "选点"
        elif event == "pass_start":
            seen.clear()
            section = "连续采集"
        elif event == "ground_start":
            seen.clear()
            section = "材料终点" if row["final"] else "装置接近"
        elif event == "drive_start":
            seen.clear()
        elif event == "device_sent":
            section = "装置交互"
            seen.clear()
        elif event == "grab_observe":
            section = "吸取"
        elif event == "pose":
            # Derived from the recorded samples, not a new control event.
            if ("walk_brake" not in seen or "pose_zero" in seen
                    or row.get("speed_cm_s") != 0 or "walk_brake_still" in seen):
                continue
            event = "pose_zero"
        elif event.endswith("_exit"):
            seen.pop(event[:-5] + "_enter", None)
        if event == "drive_error":
            if "drive_ready" in seen and "drive_moving" not in seen:
                at = seen["drive_ready"]
                yield (row["point_id"], row["attempt"], row["leg"], section, "就绪后未观察到位移即中断",
                       round(row["ms"]-at, 3), at, row["ms"], "drive_ready", event)
            # A rejected leg has no confirmed release/arrival interval.
            seen.clear()
        if event in starts:
            seen[event] = row["ms"]
        for label, start, end in pairs:
            if event == end and start in seen:
                at = seen[start]
                yield (row["point_id"], row["attempt"], row["leg"], section, label,
                       round(row["ms"]-at, 3), at, row["ms"], start, end)
                if start == "ground_start_state":
                    del seen[start]
        if event == "grab_press_ack" and not row["accepted"]:
            seen.pop("grab_press", None)


def main():
    parser=argparse.ArgumentParser(description="将采集计时记录导出为分段明细")
    parser.add_argument("log",type=Path,nargs="+")
    parser.add_argument("--segments", action="store_true", help="另存按步行段划分的关键区间，重叠区间不可相加")
    args=parser.parse_args()
    for src in args.log:
        rows=read(src)
        output=src.with_suffix(".csv")
        export(rows,output)
        if args.segments:
            with src.with_suffix(".segments.csv").open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["材料点", "接近次数", "步行段", "阶段", "区间（可能重叠）",
                                 "耗时毫秒", "起始毫秒", "结束毫秒", "起始事件", "结束事件"])
                writer.writerows(intervals(rows))
        print(f"{output}　{rows[-1]['ms']/1000:.3f} 秒　{LABELS.get(rows[-1]['event'],'未结束')}")


if __name__=="__main__":
    main()
