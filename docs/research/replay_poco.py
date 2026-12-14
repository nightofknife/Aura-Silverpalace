"""Offline evidence check for the Silver Palace Poco study. No client or RPC needed."""
import json
from pathlib import Path
from statistics import median


def identify(page):
    """Classify known coarse pages, never infer an open or closed popup."""
    types = page["types"]
    titles = set()
    for title in ("图像", "声音"):
        for x, y, w, h in page["exact_allowlist_text_boxes"].get(title, []):
            if w > 0 and h > 0 and 0 <= x < 200 and 0 <= y < 100:
                titles.add(title)
    if types.get("UMG_Setting_Main_C"):
        return titles.pop() if len(titles) == 1 else "未知设置页"
    if types.get("UMG_UserLogin_Main_C") and page["points"]["gear"]["candidate_count"] == 1:
        return "登录"
    return "未知"


def gear_candidate(page):
    """Demonstrate why an active-page precondition matters even for a unique hit."""
    if identify(page) != "登录":
        return None
    hits = [
        box for box in page["candidate_button_boxes"]
        if box[0] <= 1238 < box[2] and box[1] <= 220 < box[3]
    ]
    return hits[0] if len(hits) == 1 else None


def main():
    data = json.loads(Path(__file__).with_name("poco-samples.json").read_text(encoding="utf-8"))
    pages = data["pages"]
    expected = {"login": "登录", "video": "图像", "audio": "声音", "dropdown": "图像"}
    assert set(pages) == set(expected)
    assert data["method"]["viewport"] == [1280, 720]
    assert data["method"]["min_call_interval_seconds"] >= 1
    print("采样组 | 页级判断 | 非零面积/所有节点 | 齿轮位置覆盖节点 | 允许作为登录候选 | 耗时中位数")
    total = 0
    for key, page in pages.items():
        counts = page["counts"]
        n = counts["nodes"]
        durations = page["timings_ms"]
        assert len(durations) == 3
        assert sum(page["types"].values()) == n == counts["visible_true"] == counts["same_z"]
        assert counts["geom"] + counts["zero_area"] == n
        assert page["ordered_nodes_matching_first_by_name_type_depth_geometry"] == [n] * 3
        assert identify(page) == expected[key]
        assert page["points"]["gear"]["candidate_count"] == 1
        assert (gear_candidate(page) is not None) == (key == "login")
        print(f"{key} | {identify(page)} | {counts['geom']}/{n} | "
              f"{page['points']['gear']['overlap']} | {'是' if gear_candidate(page) else '否'} | "
              f"{median(durations):.2f} ms")
        total += len(durations)
    assert total == data["method"]["samples"] == 12

    # Compare recorded, shared fields, not raw trees. Some metrics were added
    # after the first two groups and are intentionally recorded as null there.
    regular, expanded = pages["video"], pages["dropdown"]
    for field in regular:
        if field != "timings_ms" and regular[field] is not None and expanded[field] is not None:
            assert regular[field] == expanded[field], field
    diff = data["dropdown_comparison"]
    assert min(diff["roi_changes"]) > max(diff["control_changes"])
    print("相同的 Poco 摘要对应两种画面，下拉状态未知。")


if __name__ == "__main__":
    main()
