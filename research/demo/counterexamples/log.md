# 反例搜索记录：示例 GdContracts

## 2026-11-02

- 脚本：`check_gd_contracts.py`（hypothesis 性质测试，Fraction 精确计算，derandomize=True）
- GdContracts（0 < η·a < 2）：5000 组样例没有找到反例。证据级别 E，不是证明。
- 放宽成 η·a < 3：找到最简反例 a=1, η=2, x=1，一步之后 |x| 不变。说明 η·a < 2 这个假设是必要的。
