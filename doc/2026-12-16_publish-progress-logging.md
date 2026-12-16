# 发布进度日志时机与 `on_progress` 契约

> 日期：2026-12-16
> 状态：代码已实现并验证（前两项已提交 `e0834262`、`0a72b5f8`；其余改动在工作区）
> 范围：`alasio/deploy_dev/pack_server/publish/channel.py`、`alasio/deploy_dev/store/**`

## 0. 背景

真实运行日志（123pan WebDAV）暴露了两类进度行问题：

1. `SAME` 进度编号乱序：`SAME 100/1015` 出现在 `SAME 1/1015` 之前。
2. `PUT` 行提前打印：在拿到写槽位或协程启动时就打印，早于实际上传请求。

随后对整个发布流程做了 early logging 排查，发现并修复了其余同类问题，
并把所有进度回调参数统一命名为 `on_progress`。

## 1. SAME 编号乱序

原因：并发路径按 manifest 顺序构建候选时，一次性为每个候选领取了 `_Entry`
编号；`verify_many()` 按完成顺序返回结果，`SAME` 行却按完成顺序打印，导致编号
与日志行顺序脱节。

修复：

- 并发候选的 `VARI` 行不计入进度编号（不传 `number`）。
- `handle_result` 为每个文件新建 `_Entry`，只在写出 `SAME` / `PUT` 决定行
  （或触发真实上传）时领取编号，编号严格按日志顺序 `1..N` 连续。
- 串行路径（`concurrency == 1`）与写后证明的 `VARI` 行仍复用同一 `_Entry`。

验证：`test_same_entries_follow_the_log_order_when_proofs_finish_out_of_order`
用 fake 的 `get_gate` 阻塞最大文件，确认前两条 `SAME` 先按 1/5、2/5 打印，
放行后剩余编号连续且总顺序一致。

## 2. PUT 行 actual request 前打印

目标：进度行必须反映“请求真实发出/在途”，而不是本地准备（目录创建、
limiter 排队、打开本地文件）阶段的提前打印。

语义（统一参数名 `on_progress`）：

- `ObjectStore.put(..., on_progress=None)`：在第一个上传请求真正发出前调用一次；
  - COS：进入通道 limiter 之后、打开并校验本地文件之前；
  - 123pan：`_ensure_dirs()`（MKCOL）与上传 limiter 之后、打开本地文件之前；
    校验失败后的重传循环不重复调用。
- 重试（传输错误/可重试状态）由 `upload_started` 闭包标志去重，只触发一次。
- `ChannelUpload._put()` 在回调里领取编号并打印 `PUT` 行；`write_limit`
  仍然约束并发写入。

验证：`test_put_lines_wait_for_the_upload_request`（123pan upload limiter=1，
只打印 1 行）、`test_put_lines_follow_the_writes_in_flight`（COS，挂起的 put
不打印任何行）、API / store 层单测覆盖重试与重传只触发一次、limiter 等待与
本地文件打开之前触发。

## 3. 其余日志 early logging 排查

| 日志 | 结论 | 处理 |
| --- | --- | --- |
| 并发候选 `VARI` | 曾按 manifest 顺序一次性全部打印 | 改为 `verify_many(..., on_progress=...)` 在 `fill()` 把请求分配给空闲通道槽位并 `start_soon` worker 前，通过 `VerifyProgress(relative)` 报告 |
| `DELETE` | 曾在 `write_limit` 后打印，仍早于 123pan delete limiter（有效并发 5 < ChannelUpload 8） | 改为 `store.delete(..., on_progress=...)` 在进入 API delete limiter 后、第一个 DELETE 前触发；重试不重复触发；`WOULD DELETE` 仍为 dry-run 计划行 |
| 单对象 `VARI`（`_resolve`）与写后校验 `VARI`（`_verify`） | 曾在调用 `store.verify()` 前打印，重试/排队时可能落后或提前 | 改为 `store.verify(..., on_progress=...)` 在进入 API limiter 后、第一个 HEAD / digest GET 前触发；零请求路径（listing 带 MD5）与请求前拒绝路径不触发 |
| `LIST` | 由 `store.list(on_progress)` 在 store 列举 limiter 内、API 请求前触发；列举期间无同通道在途请求，且 store limiter 容量等于 API 有效并发，不会被 API limiter 二次排队 | 保持不变 |
| `GET manifest.json` | 发生在 `_sync` 之前，当时无其他网络请求在途 | 保持不变 |
| `SAME` / dry-run `PUT` / `WOULD DELETE` | 决策后或纯计划记录，不代表在途请求 | 保持不变 |
| 本地 `WorkspaceCleanup.run()` | 同步删除循环前由 `report_removal()` 一次性打印全部本地 `DELETE` 行，属于 early logging（详见 §3.3） | 本次未修改，记录待后续处理 |

### 3.1 新增进度事件类型

`VerifyProgress(relative)` 定义在 `store/_base/store.py`，由 `store/__init__.py`
与 `store/_base/__init__.py` 导出。`ListProgress` 继续用于 `list()`。
两类事件的回调都只承载进度事实，不包含日志格式或发布业务。

### 3.2 `verify_many` 回调时机

`Pan123WebDavStore.verify_many()` 的 `on_progress` 在 `fill()` 中同步调用：

- WebDAV 从最大端取得请求、占满空闲槽位时报告；
- 只有 WebDAV 全满且熔断关闭时，CDN 从最小 eligible 端取得请求时报告；
- 重试、direct-link 失败回退与熔断不重复报告；
- 基类默认 `verify_many()` 在每次产出 `VerifyResult` 前报告一次 `VerifyProgress`。

### 3.3 未修改的相邻发现：本地 `WorkspaceCleanup.run()` 提前打印 `DELETE`

排查其余日志时还发现一处同类的 early logging，本次没有修改，特此记录：

- **位置**：`alasio/deploy_dev/pack_server/cleanup.py` 的 `WorkspaceCleanup.run()`
  在计算完待删条目后先调用 `report_removal(self.workspace, entries)`，
  该函数在循环里把全部 `DELETE n/total` 行一次打印完，之后才进入
  `for path, is_dir in entries: _remove_stale_entry(...)` 的真正删除循环。
- **现象**：日志行在第一个本地删除动作开始前就已全部输出，不反映真实删除进度。
  若某个条目删除失败（例如 Windows 上文件被其他进程占用，
  `_remove_stale_entry()` 记 warning 并计入 summary 的 `left to the next run`），
  日志里已经出现过它的 `DELETE` 行，与实际结果不一致；大量删除时也会一次性刷出
  全部行而不是随删除推进。
- **为什么不影响当前修复但值得跟进**：cleanup 是单线程同步执行，没有并发、
  limiter 或网络排队，因此没有“排队中提前打印”的窗口；但删除动作本身仍是
  在日志行之后才执行，语义上属于提前打印。`report_removal(..., dry_run=True)`
  （`git_over_cdn/repo.py` 使用）是明确的计划输出，不受影响。
- **建议方向**：`run()` 在调用 `_remove_stale_entry()` 之前才逐步打印
  对应条目的 `DELETE` 行（或把 `report_removal` 拆成计划打印与单条打印），
  保持编号 `1..total` 与顺序不变；`dry_run` / 计划输出仍可保留一次性打印。

## 4. 参数命名统一

所有 store / API / 流程层进度回调参数统一为 `on_progress`，避免
`on_upload` / `on_delete` / `on_request` 混用：

- `ObjectStore`：`list(on_progress=None)`、`verify(..., on_progress=None)`、
  `verify_many(requests, on_progress=None)`、`put(..., on_progress=None)`、
  `delete(relative, on_progress=None)`；
- `CosApi` / `CosStore`：`list`（原 `on_page`）、`head`、`put`、`delete`（以及 store 对应方法）；
- `Pan123WebDavApi` / `Pan123WebDavStore`：`upload`、`digest`、`delete`
  （以及 store 的 `verify`、`put`、`delete`、`_digest`）；
- `ChannelUpload` 内部局部回调函数同样命名 `on_progress`。

回调签名约定：

- 批量/列举进度：`on_progress(ListProgress)` / `on_progress(VerifyProgress)`；
- 单次请求进度：`on_progress()` 无参数，表示该次操作的首个真实请求即将发出；
- 所有 `on_progress` 在重试/重传循环中只调用一次，等待 limiter 与本地准备完成之后才触发。

## 5. 变更文件

- `alasio/deploy_dev/pack_server/publish/channel.py`
- `alasio/deploy_dev/store/_base/store.py`、`_base/__init__.py`、`store/__init__.py`
- `alasio/deploy_dev/store/cos/api.py`、`store.py`
- `alasio/deploy_dev/store/pan123webdav/api.py`、`store.py`
- `ai-doc/store-implementation-guide.md`
- 对应测试：`tests/deploy_dev/store/**`、`tests/deploy_dev/pack_server/**`

## 6. 验证

- `python -m alasio.codegen.ruff`：全部改动文件通过（格式、lint、import 排序）。
- `pytest tests/deploy_dev -q`：**2685 passed, 106 skipped**（skip 为缺少凭据/网络的真实测试）。
- 真实环境仍建议下一次运行时确认 123pan 日志中：`VARI` 随在途证明推进、`DELETE` 不早于请求、`SAME` / `PUT` 编号连续、PUT 行与上传请求同刻出现。
