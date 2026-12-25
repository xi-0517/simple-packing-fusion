# 测试所需样本登记（REQUIRED_SAMPLES）

> 目的：让“缺样本导致测试未覆盖”这件事显式可见，不以静默 skip 消失。

## 1. 约定

1. 真实客户 Excel 样本**不进入版本库**（`samples/` 已在 `.gitignore` 中排除），
   因此 clone 之后依赖真实样本的测试必然无法运行。
2. 样本缺失时，测试必须以 `pytest.xfail("NOT_COVERED(REQ_SAMPLE): …")` 显式标记
   （`conftest.py` 会把缺失样本引起的 `FileNotFoundError` 统一转为 xfail）；
   不得用合成数据冒充真实版式验收。
3. 可以入库的样本必须脱敏后放入 `backend/tests/fixtures/`，仅限合成/脱敏小型夹具。

## 2. 随仓库分发的合成夹具（可在任何机器运行）

| fixture | 使用者 |
|---|---|
| `backend/tests/fixtures/sample_box_sizes_20261105.xlsx` | `test_excel_cargo_import.py`、`test_loading_candidate_engine.py`、`test_loading_layer_based_strategy.py`、`test_loading_local_rearrange.py`、`test_loading_two_layer.py`、`test_loading_box_size_list.py`（合成箱规清单） |
| `backend/tests/fixtures/legacy_sample.xls` | `test_xls_parser.py` |
| `backend/tests/fixtures/not_really_xls.xls` | `test_xls_parser.py`（拒绝非法格式） |

## 3. 需要本地自备的样本（不入库）

以下类别样本如需跑通对应回归，请自行放置到 `samples/` 下并在本地运行；
文件名与内容不随仓库分发：

| 样本类别 | 用途 | 相关测试 |
|---|---|---|
| 多柜装柜箱单（xlsx） | N 层求解全链与 3D 工作台回归 | `test_v21_gate*.py`、`test_excel_cargo_import.py` 中标记 xfail 的用例 |
| 四列版式箱单（xlsx） | 列识别与人工映射 | `test_full_load_api.py` 中标记 xfail 的用例（可用 `SAMPLE_MECH_SAMPLE` 环境变量指向本地样本） |
| 通用解析器逐组样本 | 通用解析器分组验收 | `test_v22_universal_parser.py` |
| 箱规清单样本 | 逐箱尺寸清单识别 | `test_loading_box_size_list.py` |
