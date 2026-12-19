# 大世界收集坐标

从 [coordinates.json](coordinates.json) 的 `points` 数组取数据。筛选 `layer` 为 `pickups` 或 `rumors` 可得到 3,052 个收集点，其中 371 个带有 `focus: true`。其他图层提供辅助定位。位置字段 `xyz_cm` 按 X、Y、Z 排列，单位为厘米，Z 向上。按 `uid` 去重，移动前先按 `world_id` 区分场景。

此文件仅含静态点位。参见[当前角色进度读取与地图生成说明](../../reproduction/collection-atlas.md)。
