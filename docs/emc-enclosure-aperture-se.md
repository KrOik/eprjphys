# EMC 机箱开槽 / 通风阵列屏蔽效能与谐振腔模态（`emc_enclosure_aperture_se.py`）

## 物理模型
- 精确计算矩形金属腔体最低 5 阶本征谐振频率 $f_{mnp}$、半波开槽截止频率、波导截止壁厚增益与多孔阵列惩罚（$10\log_{10}N$）。
- **置信等级**：`cavity_confidence="verified"`，缝隙与垫片泄漏评估为 `screen_only`。
