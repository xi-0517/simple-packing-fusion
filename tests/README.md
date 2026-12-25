# tests/

跨模块集成测试与固定测试数据的占位目录。

- 单元/接口测试位于 `backend/tests/` 与 `frontend/tests/`。
- 此处用于未来的跨服务集成测试（如真实浏览器 E2E 与隔离实例联动）。
- `tests/fixtures/` 仅存放脱敏/合成的固定数据，不存放客户原始文件。
