好的，代码和构建都审查完毕。下面是我的结论。

---

## 审查结论

三项验收标准全部有对应实现，构建通过（vite build 0 error），代码逻辑合理。从可测性和验收覆盖度看，可以进入许先生的人工验收。

具体判断：

1. **复制总结** — `CopySummaryButton` 在 `SummaryPanel`（桌面）和 `SummaryDrawer`（移动）均挂载，`sections.ready` 守卫到位，`buildSummaryPlainText` 文本拼接逻辑覆盖五段，剪贴板写入有 `navigator.clipboard` + `execCommand` 双兜底，状态反馈有 idle/copied/error 三态 + 1.8s 自动复位。符合验收标准。
2. **导出 Markdown 前端入口** — `MeetingToolbar.jsx` 用隐藏 `<a download>` + `click()` 触发同源下载，按钮文案「导出 Markdown」，`!meetingId` 守卫已补。后端 `content-disposition: attachment` 确认存在（`server/index.js:761`）。`canExport` 逻辑（`Boolean(activeHistory) && !isRunning`）在 `main.jsx:612` 不变。符合验收标准。
3. **空状态轻量优化** — `HistorySidebar.jsx` 空状态由单行 `<p>` 升级为引导卡片（图标 + 标题 + 说明 + CTA），复用 `onCreate`，跟随 `isRunning` 禁用。CSS `.history-empty` 系列样式齐全。未扩成落地页、仍在侧栏内。符合验收标准。

## 问题清单

| # | 问题 | 严重级别 | 定位 |
|---|------|----------|------|
| 1 | `MeetingToolbar` 的 `handleExport` 在创建 `<a>` 后立即 `removeChild`，同步删除可能在极个别浏览器（Safari iOS 旧版）上导致下载被取消。更稳妥做法是 `setTimeout(remove, 100)`。 | 低（建议） | `MeetingToolbar.jsx:19-20` |
| 2 | `CopySummaryButton` 使用 `aria-live="polite"` 加在按钮自身上——状态文字变化时屏幕阅读器会播报，但更规范做法是用独立的 `role="status"` 容器。当前不影响功能。 | 低（建议） | `SummaryPanel.jsx:146` |
| 3 | `buildSummaryPlainText` 未处理 `sections.core` 为空串的边界——如果后端返回 `core: ""`，会输出一个空行段落（标题后紧跟空行）。不阻塞，但文本不够干净。 | 低（建议） | `SummaryPanel.jsx:63` |

无阻塞级或严重级问题。

---

<!-- VERDICT: pass -->
