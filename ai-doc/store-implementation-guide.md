# 对象存储 Store 实现指南

本文面向未来要阅读、修改或新增 `alasio/deploy_dev/store/` 下对象存储驱动的 AI 与开发者。
它说明现有 COS 与 123pan WebDAV 两个实现的层级划分、契约、测试信任链，以及新增一个
store 时的落地步骤。

---

## 1. 分层模型与测试信任链

每个 store 都按同一套三层结构组织：

```text
业务代码（ChannelUpload / retire / cleanup）
        │  publish / cleanup 等业务流程测试
        ▼
   ┌────────────────────────────────────────────┐
   │  store.py  把 API 聚合为 ObjectStore 接口     │
   │            （workspace 前缀绑定、校验、幂等、错误映射）│
   └────┬───────────────────────────────────────┘
        │  test_store.py —— 真实 store 经真实 api 访问 fake remote
        ▼
   ┌────────────────────────────────────────────┐
   │  api.py    一个方法对应服务商的一个 API 调用   │
   │            （请求构造、认证、解析、状态码、重试）│
   └────┬───────────────────────────────────────┘
        │  test_api.py —— 真实 api 访问 fake remote
        ▼
   ┌────────────────────────────────────────────┐
   │  fake remote（tests/.../fake_*.py）          │
   │  进程内 Starlette + ASGITransport，协议级仿真  │
   │  只模拟服务商 HTTP API，不模拟 store 层       │
   └────────────────────────────────────────────┘
        ↕  真实测试时，同一 API 位置换成真实服务
        │  test_api_real.py / test_store_real.py
   ┌────────────────────────────────────────────┐
   │  真实对象存储服务 HTTP API（COS / 123pan）    │
   └────────────────────────────────────────────┘
```

fake remote 是服务商 HTTP API 的进程内替身：只实现协议行为（认证、状态码、XML、
302 摘要、直链 CDN 等），不实现 `ObjectStore`、workspace 前缀、幂等删除或校验循环。
store 层测试使用真实 store 与真实 api 访问 fake，不在 fake 上模拟或构造 store 层。

信任链的三个环节缺一不可：

1. **真实测试 → 实现**：`test_api_real.py` / `test_store_real.py` 直接对着真实服务运行，
   固定 ETag、CRC64、302 摘要、错误码、删除可见性延迟等外部事实。
2. **实现 → fake remote**：fake 不是随手写的桩，它必须复刻真实服务的行为。store 层对错误
   分类、幂等删除、校验重试循环的每一条约束，都要求在 fake 上得到同样的回答。
3. **fake remote → 业务代码**：业务测试（`tests/deploy_dev/pack_server/publish/`）通过
   真实 store / api 驱动 `FakeCos` / `FakePan123WebDav`，跑完整的发布、退役流程，
   不 mock store 本身。

**规则：真实服务的行为以真实测试为准。** 真实测试发现了与 fake 不一致的地方，先改 fake
与离线测试对齐真实行为；不要为了通过而放宽真实测试断言。只有真实服务改变行为时，才修改
真实测试与实现。

---

## 2. 目录布局

```text
alasio/deploy_dev/store/
├── __init__.py                 # 重导出 _base 契约名
├── _base/
│   ├── store.py                # ObjectStore / ObjectInfo / ObjectListing / ListProgress / VerifyProgress / Capabilities / 错误
│   └── limiter.py              # Limiter：每操作 + 全通道 CapacityLimiter
├── cos/
│   ├── __init__.py             # 公共导出
│   ├── sign.py                 # COS q-sign-algorithm=sha1 签名
│   ├── utils.py                # 纯函数：日期、key 编码/校验、endpoint、ETag/MD5
│   ├── api.py                  # CosApi：list / head / get / put / delete
│   └── store.py                # CosStore：ObjectStore 实现
└── pan123webdav/
    ├── __init__.py             # 公共导出
    ├── client.py               # WebDavHttpClient：声明可重试状态
    ├── utils.py                # 纯函数：base url、href 解码、location md5 等
    ├── api.py                  # Pan123WebDavApi：propfind / mkcol / upload / digest / get / delete
    ├── api_cdn.py              # Pan123CdnApi：直链 md5
    ├── verify_queue.py         # VerifyQueue / BatchState：候选队列与批次状态
    └── store.py                # Pan123WebDavStore：ObjectStore 实现

tests/deploy_dev/store/
├── _base/
│   ├── test_limiter.py         # Limiter 测试
│   └── test_store.py           # 基类默认 verify_many() 契约测试
├── cos/
│   ├── conftest.py             # fake_cos fixture
│   ├── fake_cos.py             # FakeCos：进程内 COS 服务
│   ├── test_utils.py           # utils 纯函数测试
│   ├── test_sign.py            # 签名测试
│   ├── test_api.py             # API 层对 fake
│   ├── test_store.py           # store 层对 fake
│   ├── test_api_real.py        # API 层对真实 COS（network + 凭据 skip）
│   └── test_store_real.py      # store 层对真实 COS（network + 凭据 skip）
└── pan123webdav/
    ├── conftest.py             # fake_webdav fixture
    ├── fake_pan123webdav.py    # FakePan123WebDav：进程内 123pan WebDAV 服务
    ├── test_utils.py
    ├── test_api.py
    ├── test_api_cdn.py
    ├── test_verify_queue.py
    ├── test_store.py
    ├── test_api_real.py
    └── test_store_real.py

tests/deploy_dev/pack_server/publish/conftest.py   # 业务测试复用 FakeCos
```

新增 store 时保持同样的布局：`alasio/deploy_dev/store/<name>/` 放实现，
`tests/deploy_dev/store/<name>/` 放对应测试与 fake。

---

## 3. 公共契约：`_base`

所有 store 实现 `_base/store.py` 的 `ObjectStore`。调用方只认识这些类型和异步方法。

### 3.1 数据类型

- `ObjectInfo(size, last_modified, md5='', checksum='')`
  - `size`：服务端报告的对象字节数。
  - `last_modified`：服务端时钟的 unix 时间。
  - `md5`：**内容 MD5**，只有服务端能直接给出时才填（COS 单 PUT 的 ETag）。
    123pan listing 没有摘要，所以留空 `''`。
  - `checksum`：除 MD5 以外的内容摘要（COS 是 `x-cos-hash-crc64ecma` 的十进制 CRC64）。
    listing 不携带，只有单对象回答（HEAD / PUT）才有。
- `ObjectListing(objects: Dict[str, ObjectInfo], server_date: float, folders: List[str] = [])`
  - `objects` 的键是相对 workspace 的 key。
  - `server_date` 取服务端响应的 `Date` 头；宽限期判定必须使用服务端时钟，不能用本机时间。
  - `folders` 是 workspace 下的全部子集合相对 key（排序、不含 workspace 根）：扁平 store（COS）与缺失 workspace
    为空列表；123pan 的 `PROPFIND Depth 1` 遍历会在列举过程中记录每个发现的子集合，包括空集合。
    每轮清理只从本轮这份完整 listing 推导候选，不保存跨轮状态；上一轮删除失败的集合仍在 listing 中，
    下一轮自动重新成为候选。
- `ListProgress(key, index, total)`
  - 列举过程中每个列举请求在**真实 API 调用之前**向 `list(on_progress=...)` 的回调报告一次：
    `key` 是即将列举的集合相对 key（`''` 表示 workspace 前缀本身；分页列举的前缀每一页都报 `''`），
    `index` 是该请求在本次列举序列中的序号（1 起，连续递增），
    `total` 是发起该请求时已知的列举请求总数（始终 `>= index`，随子集合或下一页的发现而增长）。
  - 一次请求就返回的列举也会在请求前报告那一次；回调只承载进度事实，不包含日志格式或发布业务。
- `VerifyProgress(relative)`
  - `verify_many()` 的每个证明请求在**被通道接纳、即将交给 worker 发出之前**通过 `on_progress` 回调报告一次；
    `relative` 是即将证明的对象相对 key。它让大批量的 `VARI` 行跟着在途证明推进，而不是开批时
    一次性列出全部候选。回调只承载进度事实，不包含日志格式或发布业务。
- `Capabilities(dirs=False)`
  - 只放 flow 真正读取的能力。目前只有 `dirs`：store 是否有需要回收的空集合。
  - **不要声明没人读取的 flag**；store 不能服务某个 workspace 由 driver 的配置检查拒绝，
    而不是靠一个能力位。
- 错误层级：
  - `StoreError`：所有 store 错误的基类，消息带对象名与原因，不带凭据。
  - `ObjectNotFound(StoreError)`：键不存在。
  - `BucketNotFound(StoreError)`：容器（bucket / base collection）不存在，属于配置错误。
  - `IncompleteStore`：定义在 `alasio.deploy_dev.pack_server.publish.common`，store 内部
    **延迟导入**（避免 store 包在 import 时依赖 publish 流程），当无法证明内容时抛出。

### 3.2 方法语义

| 方法 | 语义 |
| --- | --- |
| `list()` | 返回 workspace 前缀下全部对象与集合（集合见 `ObjectListing.folders`），相对 key；缺失 workspace 返回空 listing，不是错误；可选的 `on_progress` 回调在每个列举请求发起前收到 `ListProgress`（`list()` 签名为 `list(on_progress=None)`） |
| `get(relative)` | 返回 `bytes`；缺失抛 `ObjectNotFound`；空对象返回 `b''` |
| `verify(relative, md5, info, on_progress=None)` | 证明存储字节与本地 MD5 是否一致；`info` 已带 `md5` 时零请求比较；否则向服务端取证（COS HEAD CRC64 / 123pan 302 摘要）；`on_progress` 在第一个真实取证请求发出前（进入 limiter 之后）调用一次；无法证明抛 `IncompleteStore` |
| `verify_many(requests, on_progress=None)` | async 生成器：批量证明 `VerifyRequest`（`relative / info`，不携带本地 md5/size）；每个请求在通道接纳、即将启动 worker 前通过 `on_progress(VerifyProgress)` 报告一次；按完成顺序 yield `VerifyResult(relative, md5, via)`（存储内容的 MD5，`''` 表示对象消失或无法证明；`via` 为 `'webdav'` / `'cdn'`，基类默认实现为 `''`）；默认实现：`info.md5` 非空则产出该 MD5，否则抛 `IncompleteStore`；异常原样传播。消费到结束或在同任务内用 `aclose()` 关闭（生成器内部拥有后台请求任务） |
| `put(relative, file, size, md5, content_type=None, cache_control=None, on_progress=None)` | 单次 PUT 写入整个文件，返回服务端 `ObjectInfo`；每次重试重新打开本地文件；`on_progress` 在进入 limiter 之后、打开本地文件之前调用一次，重试与重传循环不重复调用 |
| `delete(relative, on_progress=None)` | 幂等删除，缺失视为成功；`on_progress` 在第一个 DELETE 请求发出前（进入 limiter 之后）调用一次，重试不重复调用 |
| `remove_dirs(relatives, on_progress=None)` | 只删除确认空的集合；扁平 key 空间是 no-op；绝不递归删非空集合；`build_forest()` 建立最近候选祖先的父子森林，子树用嵌套 nursery 结构化等待（无子候选时不开 nursery），不同目录树并发；`on_progress(relative)` 在每个候选拿到名额、开始检查与删除前调用一次 |
| `aclose()` | 只关闭自建 client，注入的 client 不关闭 |

通用约定：

- **所有 key 都是 workspace 相对路径**。拼接物理前缀（bucket prefix、base url）只发生在
  store 内部；业务代码永远不拼物理 key。
- **重试、限流、HTTP 异常都封在 store / api 内部**，对外只抛 `StoreError` 及其子类。
- **禁止多段 / 分片上传**：对象存储的分片 ETag 不再是内容 MD5，会让 listing 中的跳过判定失效。
- 上传读取本地文件必须经过 `AtomicFile.open()` / `read_chunks()`  Streaming，不把整文件读进内存；
  每次重试重新 open + `stat` 校验长度。
- 写后证明 / 跳过证明不能下载整个对象（除 123pan 的 302 头读取，其响应体不读）——
  例外只有 123pan 的 `verify_many()` 派发到直链的跳过证明请求：正文流式流入 MD5，
  不整块进内存，受 `ReadbackMaxBytes` 与 listing size 双重限制；写后证明（`put` / `verify`）
  永远只走 302。
- **`verify_cdn` 不是公共契约**：它是 `Pan123WebDavStore` 的内部通道，只由
  `verify_many()` 调用，不进入 `ObjectStore` 基类，也不进入 `Capabilities`。失败以
  `CdnVerifyUnavailable(StoreError)` 表示“通道此刻给不出结论”，调用方回退 302，绝不当作
  `ObjectNotFound` 或内容不同。

### 3.3 并发限制 `Limiter`

`_base/limiter.py` 提供按操作名的 `trio.CapacityLimiter` 映射：

- `Limiter(limits, overrides)`，`limits` 必须含 `'default'`（全通道限制）。
- `async with limiter.get('upload'):` 先占操作名额，再占全通道名额。
- 服务只有一个预算的（COS）只定义 `'default'`；按操作限速的（123pan WebDAV）定义
  `propfind / mkcol / upload / get / delete` 加 `'default'`。
- 限流在**调用侧**等待，不靠把并发堆给服务端；重试的等待发生在 limiter 之外。

---

## 4. API 层：`api.py`

API 层只做一件事：**一个方法对应服务商的一个 API / 一个 HTTP 动作**。

- key 相对 bucket 根或 base URL（`''` 表示容器本身），不感知 workspace。
- 负责：URL 与签名 / Basic 认证、请求头、响应解析、状态码与错误码、重试、并发限制。
- **不负责**：404 的语义翻译、空 workspace 处理、幂等删除、校验循环、workspace 前缀。

### 4.1 现有实现对照

| | COS (`CosApi`) | 123pan WebDAV (`Pan123WebDavApi`) |
| --- | --- | --- |
| 构造 | `(bucket, region, secret_id, secret_key, token=None, endpoint=None, client=None, clock=time.time, concurrency=None, timeout=120.0)` | `(base_url, username, password, client=None, timeout=120.0, concurrency=None)` |
| 列举 | `list_page(prefix='', page_size=None, continuation_token=None)` → `CosPage(entries, truncated, next_token, server_date)`（单页请求）；`list(prefix='', page_size=None, on_progress=None)` → `CosListing(entries, server_date)`（跟随 token 翻完所有页） | `propfind(key, depth=0, collection=False)` → `DavPropfind(entries, server_date)` |
| 单对象状态 | `head(key, on_progress=None)` | 不提供 HEAD；内部 `_propfind_info` 用 PROPFIND Depth 0 |
| 写 | `put(key, file, size, md5, content_type=None, cache_control=None, on_progress=None)` | `upload(key, file, size, md5, content_type=None, cache_control=None, on_progress=None)` |
| 内容证明 | ETag=MD5（PUT/list）；`head()` 的 CRC64 | `digest(key, on_progress=None)`：不跟随重定向、不读正文，从 302 `Location` 取 32 位 MD5 |
| 读 | `get(key)` | `get(key)`：手动逐跳跟随，跨 origin 不带 Basic |
| 删 | `delete(key, on_progress=None)` | `delete(key, collection=False, on_progress=None)` |
| 错误 | `CosError(message, status, code)` | `Pan123WebDavError(message, status)`；`DigestUnavailable` 子类 |
| 限流 | `DEFAULT_CONCURRENCY = {'default': 8}` | `{'default': 8, 'propfind': 5, 'mkcol': 2, 'upload': 2, 'get': 5, 'delete': 5}` |

### 4.2 API 层实现要点

- **认证与签名**：COS 签名覆盖解码后的 path（URL 里是逐段转义的 path）；`+` 必须转义为 `%2B`。
  Basic 凭据只保留编码后的 `Authorization`，不保留明文密码。
- **重试**：复用 `AsyncHttpClient.retry()` / `request_once()`。
  - 每次 attempt 在 `async with self._limiter.get(...)` 内执行；
  - 状态码（4xx/5xx）是服务端的回答，不重试；只有传输错误（以及 123pan 的
    `RETRY_STATUSES = 408/423/429/5xx`）重试；
  - PUT 的 body 是一次性流，外层用 `retry()` 包裹每次重新 `AtomicFile.open()` + `stat`
    校验长度 + 重新签名的单次 attempt。
- **超时**：两个 API 构造都接受 `timeout`（默认 `DEFAULT_TIMEOUT = 120.0` 秒），作为单请求的
  read/write 预算；`connect` / `pool` 固定为 `CONNECT_TIMEOUT = 5.0` 秒。配置文件里的
  `TimeoutSeconds` 取值由 msgspec 模型的 `Meta(ge=1)` 约束，COS 的 `CosApi` 只做 `float`
  转换，WebDAV / CDN API 构造仍拒绝非正数。普通请求与 PUT 都使用 `self.timeout`
  （`_request_timeout()`），`CosStore.timeout` 暴露 store 使用的值。
- **解析**：XML 解析失败、缺少必要字段（size / ETag / Content-Length 不可用）都抛
  `CosError` / `Pan123WebDavError`，不要猜值或返回空。
- **错误消息**：带对象名、状态码/错误码，绝不带 SecretKey / 密码 / 签名串。
- **纯函数抽到 `utils.py`**，不往 HTTP；每个函数配 `test_utils.py`。

### 4.3 两个服务商的关键差异（实现里必须保留的知识）

- **COS**：
  - 单 PUT 原子；服务端校验 `Content-MD5`，不符返回 `400 BadDigest` 且**不落盘**。
  - LIST / PUT 的 ETag 是内容 MD5（要检查 32 位 hex 形状，KMS 等场景可能不是）；
    HEAD 另报 `x-cos-hash-crc64ecma`。
  - 缺失键 `404 NoSuchKey`，缺失桶 `404 NoSuchBucket`（HEAD 响应体为空，`code` 可能为 None）。
  - DELETE 缺失键返回 204，删除幂等。
- **123pan WebDAV**：
  - 不是对象存储：ETag = `mtime + size`，不是摘要；`Content-MD5` 收下但不校验。
  - 唯一 WebDAV 服务端内容摘要来自 `GET` 的 302 `Location` 32 位段；请求必须
    `follow_redirects=False`、流式只读响应头，服务端改为直接返回正文且无摘要头时抛
    `DigestUnavailable`（不能升级为下载）。
  - 没有原子替换（覆盖 MOVE 500、条件写被忽略），中断 PUT 会删掉目标键，所以 PUT 必须
    带重试，写后证明只能靠 `digest()`。
  - `PROPFIND` 支持 Depth 0/1/infinity，服务端持续约 5 次/秒且与并发无关；但 `list()` 优先 Depth 1 逐集合遍历，
    同一层集合在 `propfind` / 全通道 limiter 约束下并发请求；集合 DELETE
    是递归的；`MKCOL` 已存在返回 201、缺父返回 409；集合 HEAD 也返回 200 且无
    Last-Modified，所以单对象状态用 PROPFIND Depth 0。
  - 服务层限速是**延迟**而不是 429：调用侧用 `Limiter` 按操作限速，超时需覆盖排队。
- **123pan 公开直链（`api_cdn.py`）**：
  - 形态 `https://vip.123pan.cn/{uid}/pack/{workspace}/{relative path}`，302 到稳定的
    `{uid}.cdn.123clouddisk.com` 同路径地址；无认证、无 ETag / 摘要头，只有正文与
    `content-length` / `last-modified`。
  - `Pan123CdnApi(base_url, client=None, timeout=DEFAULT_READBACK_TIMEOUT=30.0, concurrency=None)`：
    `base_url` 是直链根（含 uid 与多出来的 `pack/` 层，无尾斜杠），复用
    `utils.parse_base_url()` / `encode_key()`；独立 `Limiter`
    （`DEFAULT_CONCURRENCY = {'default': 8}`，不与 WebDAV 共享）；独立超时。
  - `md5(key, max_bytes, expected_size=None)`：GET 跟随重定向（httpx 自带 20 跳上限，
    `TooManyRedirects` 映射为 `Pan123CdnError`），最终必须 200；正文逐块流入
    `hashlib.md5()`；`Content-Length > max_bytes` 先拒绝，流式超限中止；长度与
    `Content-Length` / `expected_size` 不符抛 `Pan123CdnError`。
  - `403` 的 JSON 体解析到 `{code, message}`：`code == 1023` 抛
    `Pan123CdnUnavailable(Pan123CdnError)`（同时表示缺失、直链未启用、路径异常）；其它
    403 / 非 JSON / 其它非 200 状态抛 `Pan123CdnError(status=...)`；零字节对象稳定 CDN
    返回 `416`，映射为 `Pan123CdnError(status=416)`。
  - `CdnHttpClient` 继承 `WebDavHttpClient`：403 返回给调用方读 JSON，不重试；
    `408/423/429/5xx` 与传输错误由 `AsyncHttpClient` 共享重试循环重试。
  - 客户端所有权同 WebDAV API：注入 client 不关闭，自建 client 由 `aclose()` 关闭。

---

## 5. Store 层：`store.py`

store 层把 API 聚合为 `ObjectStore`，并绑定 workspace 前缀。

### 5.1 职责清单

- **前缀绑定**：构造时 `normalize_prefix(prefix)`，保证以 `/` 结尾（防止 `Repo` 列出 `Repo2`）；
  `_object_key(relative)` 校验并拼前缀；listing 结果转回相对 key，过滤前缀外 key 与目录占位符。
- **`list()`**：
  - COS：`list()` 只打开一个 `async with trio.open_nursery() as nursery:`：第一页任务由
    `nursery.start()` 启动，任务在普通 `trio.CapacityLimiter`（名额 = `api.concurrency`）内
    调用 `on_progress(ListProgress(key='', index=index, total=discovered))` 后立刻调用
    `api.list_page(prefix, page_size=PAGE_SIZE, continuation_token=token)`；请求完成后释放名额，
    若该页 `truncated` 则 `discovered += 1` 并通过 `nursery.start()` 把下一页任务挂到同一个 nursery。
    延续 token 使页之间必须顺序进行，但结构一致：nursery 自己等待到最后一页，没有 `pending`
    列表或 channel；单页也报告一次，下一页只有在上页回答后才发现，所以 `total` 等于 `index`；
    `api.list(...)` 保留为 API 层便利方法（跟随 token 翻完所有页，可选 `on_progress` 回调）。
  - 123pan：逐集合 `PROPFIND Depth 1`，`list()` 只打开一个 `async with trio.open_nursery() as nursery:`：
    根集合任务先由 `nursery.start()` 启动，每个任务在自己的 `async with limiter:` 内（普通
    `trio.CapacityLimiter`，名额 = `min(propfind, default)`）调用 `on_progress(ListProgress(key=folder, index=index, total=discovered))`
    后立刻调用 `self.api.propfind()`；请求完成后释放名额，按 key 排序通过 `nursery.start()`
    把子集合任务挂到同一个 nursery 上。nursery 自己负责等待整棵树完成，没有 `pending` 列表、
    channel 或 `acquire_on_behalf_of`；父任务不持有名额等待子任务，因此不会因递归深度死锁。
    每个在父集合回答里发现的子集合都加入 `folders` 集合（含空集合），最终排序写入 `ObjectListing.folders`。
    并发时 `index` 仍按实际回调顺序连续递增，`total` 是回调时已发现的集合总数（因此并发下
    行顺序和 `total` 随调度变化，精确的 `LIST` 行断言由并发为 1 的测试固定）；
    缺失 workspace 先 `PROPFIND Depth 0` 确认 base 集合，base 存在返回空 listing，
    base 也 404 → `BucketNotFound`（根集合的 key 为 `''`，缺失 workspace 时只在根请求前报告一次，确认 base 集合的请求不报告）；
  - `server_date` 取首个响应的 `Date`；无日期时退回本机时间仅作为短缺省。
- **`verify()`**：
  - `info.md5` 非空 → 直接与本地 MD5 比较（零请求）；
  - COS：`info.checksum` 非空 → `api.head()` 取 CRC64 比较；都没有 → `IncompleteStore`；
  - 123pan：`api.digest()` 取服务端 MD5；`DigestUnavailable` → `IncompleteStore`；404 →
    `ObjectNotFound`；
  - `on_progress` 在进入 API limiter 后、第一个 HEAD / digest GET 发出前触发一次，重试不重复触发；
    零请求路径或请求前就拒绝的路径（`info.md5`、`IncompleteStore`）不触发。
- **`put()`**：
  - COS：校验 `size >= 0` 与 `MAX_PUT_SIZE`，委托 `api.put()`；`on_progress` 在通道 limiter 之后、打开并校验本地文件之前触发一次；
  - 123pan：`VERIFY_ATTEMPTS = 3` 循环：先 `_ensure_dirs()`（逐级 MKCOL，缓存
    `_known_dirs`；每个集合一个 `trio.Lock`，并发 put 共享一次 MKCOL，避免
    同一集合并发 MKCOL 触发 423 Locked；首级 404/409 → `BucketNotFound`）→ `api.upload()` →
    `_digest()` 与本地 MD5 比较 → 一致再 `_propfind_info()` 核对 size；不一致记原因并
    重新上传；耗尽后抛 `Pan123WebDavError` 并**保留对象**（下一轮靠摘要重新上传）；`on_progress` 在目录创建与上传 limiter 之后、打开本地文件之前触发一次，验证失败后的重传循环不重复触发。
- **`get()`**：API 404 → `ObjectNotFound`；其它错误原样传播。
- **`delete()`**：吞掉 404（幂等）；`BucketNotFound` 必须继续抛出；`on_progress` 在进入 API limiter 后、
  第一个 DELETE 请求发出前触发一次，重试不重复触发。
- **`remove_dirs()`**：123pan 删除前必须 `PROPFIND Depth 1` 确认只剩集合自身；看不到集合
  自身条目或还有其它条目都保留；单个失败只记 warning，不影响剩余候选。`build_forest()` 按最近候选祖先
  建森林，`remove_tree()` 在子候选非空时用嵌套 nursery 启动子树、退出 nursery 后再删除父目录（叶子候选
  不开 nursery）；不同目录树并发处理，请求仍受共享 `trio.CapacityLimiter(min(propfind, delete))` 约束；
  `on_progress(relative)` 在槽位取得后、PROPFIND 检查前调用一次，供 publish 层打印 `RMDIR` 行。
- **`CAPABILITIES`**：类常量，描述 `dirs`；`channel.py` 用
  `self.store.CAPABILITIES.dirs` 决定退役计划是否产出待删目录。`build_delete_plan()` 复用
  `alasio.ext.path.cleanup.CleanupByPreserved`（纯计算，路径可以是 workspace 相对 key 或绝对路径）：把本轮 listing 的
  `objects` / `folders` 注册为现有条目，把 `keep`（当前与上一代清单文件 + `manifest.json`）
  注册为保留内容，文件和目录候选都来自 `get_cleanup_entries()` 的安全删除顺序（深度优先，一个分支作为整体连续删除）；
  不再自己推导祖先目录。`_retire()` 在 `keys` 为空但 `folders` 非空时仍调用 `remove_dirs()`，
  因此上一轮删除失败的空目录会在下一轮自动重试。

### 5.1.1 123pan 的 CDN 回读与 `verify_many()`

- `Pan123WebDavStore` 构造新增：`direct_base_url=None`、`readback_max_bytes=1 << 20`、
  `readback_timeout=DEFAULT_READBACK_TIMEOUT`、`cdn_concurrency=None`。
  - `direct_base_url` 为空（`None` / `''`）或 `readback_max_bytes == 0`：不创建
    `Pan123CdnApi`，且即使 `readback_max_bytes == 0` 也会校验已填写的直链 URL；
  - 非法直链 URL / 负数或非整数 `readback_max_bytes` 在构造时抛 `ValueError`；
  - 注入的 `client` 同时交给 WebDAV 与 CDN API（共享底层连接池，均不关闭）；自建时
    `aclose()` 关闭两个 API client。
- `verify_cdn(relative, info) -> str`（内部方法，不导出到包公共面）：
  - 未配置直链抛 `CdnVerifyUnavailable(StoreError)`；
  - 调 `api_cdn.md5(self._object_key(relative), max_bytes=readback_max_bytes,
    expected_size=info.size)`；
  - 200 正文读取完整 → 返回正文的小写 hex MD5（不在 store 内与本地 MD5 比较，比较由流程侧 `compare()` 完成）；
  - `Pan123CdnError`（含 403+1023、超时、5xx 耗尽、416 空对象、超限、长度不符）→
    `CdnVerifyUnavailable`；非法 key 请求前 `ValueError`。
- `verify_many(requests, on_progress=None)` async 生成器双向调度（调度原语 `VerifyQueue` / `BatchState` 在 `verify_queue.py`，生成器本身在 `store.py`）：
  - `on_progress(VerifyProgress)` 在 `fill()` 把请求分配给空闲通道槽位并 `start_soon` 对应 worker 之前同步调用一次，
    因此批量开始时最多先报满在途槽位（WebDAV + CDN）的 `VARI` 行，后续随槽位释放逐条推进；
    重试与回退不重复回调。
  - 输入为从 listing 构造的完整候选列表；候选条件：`req.info.size <= readback_max_bytes`、
    键不含 `%`/`#`、`cdn_api` 已配置。其它请求为 WebDAV-only；不根据 key 的路径或内容类型做判断；
  - 所有请求按 `info.size` 排序，构造时一次性预切分为 `VerifyQueue` 的两个列表：`high`（全部请求，`get_webdav()` 取最大端）与 `low`（只含 eligible 请求，`get_cdn()` 取最小端）；eligible 判断（`max_bytes` 上限、键不含 `%`/`#`）只在构造时做一次；
  - 有效槽位：`W = min(api.concurrency['get'], api.default_concurrency)`，`C = Pan123CdnApi.default_concurrency`（未配置直链或 `readback_max_bytes == 0` 时为 0）；`Limiter` 已保证所有 limit 为正整数，直接取用，各自受独立 limiter 约束；
  - 每个通道用 `trio.Semaphore` 持有空闲槽位（`webdav_free` 初值 `W`、`cdn_free` 初值 `C`，带 `max_value` 上限）：`fill()` 总是先非阻塞领取 WebDAV 槽位并从最大端取请求，只有 WebDAV 槽位全满且熔断未打开时才从最小 eligible 端领取 CDN 槽位；请求任务在 `finally` 中释放自己通道的槽位，正常完成后同步调用 `refill()`（`fill()` 后若两个信号量都回到初值则关闭结果 channel，无 `await` 间隙），因此 WebDAV 优先适用于整批而不只是首轮，也不需要独立 dispatcher 任务或额外的唤醒信号量；
  - 每个请求是一次性任务（`webdav_task` / `cdn_task`），每请求只执行一次、yield 一次；任务把 `VerifyResult` 送入带缓冲的 `results` memory channel（容量为请求数），生成器按完成顺序 yield；
  - 批量统计与熔断状态放在 `BatchState(msgspec.Struct)`，由任务共享修改；
  - CDN `CdnVerifyUnavailable`：在该 CDN 任务内直接回退 `_digest()`；连续失败计数 +1，CDN 成功清零；
    连续 `READBACK_FAILURE_LIMIT = 3` 次失败打开本轮熔断，`fill()` 不再派发新的 CDN 任务（在途任务正常结束，
    失败者仍回退），记一条 warning（含回退数量与原因）；
  - WebDAV `ObjectNotFound` → yield `md5=''`；其它 `StoreError` / `IncompleteStore` 为致命错误，
    原样向上传播并取消批次（`BaseExceptionGroup` 解包为原异常）；
  - `via` 标记实际证明通道：直链成功为 `'cdn'`，WebDAV digest 及直链回退均为 `'webdav'`；
    全部结束后记录一条 summary：`readback: N files, X MiB; digest: M files`；
  - 生成器持有后台请求任务的 nursery：必须消费到结束，或在同任务内 `aclose()`（调用方用 `try/finally`）。
- 不变量：`put()` / `verify()` 只走 302；写后证明不调用 `verify_cdn()`；直链回读的候选只由
  store 的调度与 `ReadbackMaxBytes` 决定，publish 流程不区分 key 的内容类型。

### 5.2 错误映射规则

| API 层结果 | store 层结果 |
| --- | --- |
| `404 NoSuchKey`（GET / HEAD / digest） | `ObjectNotFound` |
| `404 NoSuchBucket` / base 集合缺失 | `BucketNotFound`（`cos._translate`；123pan `_check_base_collection`） |
| 123pan workspace 顶层 404（base 存在） | 空 `ObjectListing` |
| 123pan `DigestUnavailable` | `IncompleteStore`（延迟导入） |
| `ValueError`（非法 key / prefix / endpoint） | 构造或请求前直接抛出 |
| 其它状态 / 重试耗尽 | 原 `CosError` / `Pan123WebDavError` 传播（`remove_dirs` 中降级为 warning） |

### 5.3 Driver 与配置（业务接入点）

`alasio/deploy_dev/pack_server/publish/drivers.py` 负责从配置的 remote 构建 store：

- `Driver.create(name, remote, workspace, client=None, concurrency=None)` 是唯一入口：
  `check()` 全部字段（非法 → `ConfigError`），从环境变量读取凭据，返回绑定 workspace 前缀的 store。
- `DRIVERS = {CosRemote: CosDriver(), WebDavRemote: WebDavDriver()}` 按 `type(remote)` 分发，不做字段嗅探。
- COS 与 123pan WebDAV 都已接入发布流程。`CosDriver.check()` 校验 `Bucket`、`Region`、
  `Prefix`、`Endpoint`（与 store 使用同一套解析函数）；凭据从 `EnvPrefix`（默认
  `ALASIO_COS`）下的 `SECRET_ID` / `SECRET_KEY` 读取，`SESSION_TOKEN` 可选；`create()`
  将 `Bucket`、`Region`、凭据、`Endpoint`（空串转为 `None`）、`Prefix` 与 workspace 拼成的
  key 前缀、`Concurrency`（限制在 1..16）和 `TimeoutSeconds` 传给 `CosStore`，store 构造的
  `ValueError` 转为 `ConfigError`。`WebDavDriver.check()` 校验 `BaseUrl`
  （http(s)、无 query/fragment/凭据）、`DirectBaseUrl`（非空时同样规则；即使
  `ReadbackMaxBytes == 0` 也会校验）与 `ReadbackMaxBytes`（非负整数）；凭据从
  `EnvPrefix`（默认 `ALASIO_123PAN_WEBDAV`）下的 `USERNAME` / `PASSWORD` 读取，缺失 →
  `ConfigError` 并指出变量名；用户名含 `:` 拒绝。`create()` 将 `BaseUrl`、
  `DirectBaseUrl`（空串转为 `None`）、`ReadbackMaxBytes`、`TimeoutSeconds`、
  `Concurrency` 与 workspace 前缀传给 `Pan123WebDavStore`，store 构造的 `ValueError`
  转为 `ConfigError`。`DirectBaseUrl` / `ReadbackMaxBytes` 是配置文件字段（不是环境变量）；
  `DirectBaseUrl` 可选，`''` 时禁用 CDN 回读，全部对象只走 WebDAV 302 digest（发布仍正常，只是更慢）。
- 业务测试通过 `create_store(..., client=fake.client())` 注入内存 client，不访问网络；
  123pan 的配置级测试走 `UploadRun(config, client=fake_pan123.client())` + 环境变量，
  单元测试也可直接构造 `Pan123WebDavStore(..., client=fake.client())` 或用
  `fake.store(prefix=...)` 工厂（默认接管 fake 的 `direct_base_url`）。
- publish 流程不判断 key 的内容类型：`VerifyRequest` 只携带 `relative / info`，
  哪些候选走直链由 store 的大小上限与调度决定。
- `ChannelUpload._sync()` 并发路径（`concurrency > 1`）：从 listing 直接分类（缺失与 listing 带 MD5
  的键走 `resolve_local` 任务；其余直接从 listing 构造 `VerifyRequest`，不等待本地 item）；
  一次性交给 `store.verify_many(requests, on_progress=self._verify_progress)` async 生成器消费，`try/finally: await results.aclose()`；
  每个结果只 `nursery.start_soon(handle_result, result)`，handler 内 `await local.item()` 后比较，
  SAME 记录或 `_put`（PUT、本地读取与其他证明并发）；SAME/PUT 行带 `via webdav` / `via cdn`；
  `concurrency == 1` 保留串行 `_resolve()`；
  barrier / `manifest.json` 始终走单键 `_resolve()` → `store.verify()`；
  `dry_run=True` 不写对象，决定行打印 `WOULD PUT`（`RMDIR` 处为 `WOULD RMDIR`）；进度编号由 `_Entry` 在行写出时领取：并发候选的 `VARI` 行不计入编号，
  决定行（SAME/PUT）按实际打印顺序连续领取编号，因此证明按完成顺序返回时编号仍与行顺序一致（`concurrency == 1` 与写后证明的 VARI 行继续复用同一 entry 编号）。
  并发候选的 `VARI` 行由 `verify_many(on_progress=...)` 在证明请求被通道接纳时报告，不在分类循环里一次性打印；
  串行 / barrier / manifest 的 `VARI` 行由 `store.verify(..., on_progress=...)` 在真实取证请求发出前触发；
  写后证明的 `VARI` 行同样由 `on_progress` 触发。
  `snapshot` 调用 `store.list(on_progress=self._list_progress)`，每个列举请求真实调用前打印一行
  `LIST <index>/<total> <key>`（前缀本身的 key 显示 workspace 名）；
  与其他进度行一样先打印再发请求；行格式在 publish 层，store 负责报告列举进度，API 层只负责调用。
  并发写入（PUT / DELETE）另受 `ChannelUpload.write_limit`（容量为 `concurrency` 的信号量）约束；
  PUT 行由 `store.put(..., on_progress=...)` 在进入上传 limiter 后、打开本地文件前触发，
  DELETE 行由 `store.delete(relative, on_progress=...)` 在进入删除 limiter 后、发出请求前触发；
  `RMDIR` 行由 `store.remove_dirs(..., on_progress=...)` 在每个候选取得移除名额后触发，
  `dry_run` 时打印 `WOULD RMDIR` 且不发 `remove_dirs` 请求；
  排队中的任务不占编号也不提前打行，日志反映实际在途的写入而非全部待写键。

---

## 6. 测试信任链细则

### 6.1 真实测试（`test_api_real.py` / `test_store_real.py`）

- 文件级 `pytestmark`：
  - `pytest.mark.network`：本地默认跳过（`tests/conftest.py` 仅在 `env.CI` 时放行），
    本地运行需 `CI=1`；
  - `pytest.mark.skipif(not CONFIGURED, ...)`：缺凭据时跳过；
  - `pytest.mark.parallel`：文件在并发 worker 中可安全并行（每个测试用唯一前缀）。
- 环境变量：
  - COS：`ALAS2026_COS_SECRET_ID` / `ALAS2026_COS_SECRET_KEY` / `ALAS2026_COS_BUCKET`（必需），
    `ALAS2026_COS_REGION` / `ALAS2026_COS_ENDPOINT`（可选覆盖）；
  - 123pan：`ALAS2026_123PAN_USERNAME` / `ALAS2026_123PAN_PASSWORD`（必需），
    `ALAS2026_123PAN_BASE_URL`（可选，默认 `https://webdav.123pan.cn/webdav`），
    `ALAS2026_123PAN_DIRECT_BASE_URL`（可选，形如 `https://vip.123pan.cn/{uid}/pack`；
    仅用于真实测试的 CDN 用例，未设置时只跳过 CDN 用例，其余真实测试照常运行；
    运行时产品配置的直链基址来自配置文件字段 `WebDavRemote.DirectBaseUrl`，不是环境变量）。
  - 凭据只在 `os.environ` 中读取；测试输出与异常中不得出现凭据值。若进程没继承环境变量，
    用外部脚本从系统注册表加载到子进程环境，**不要打印值**。
- 隔离：每个测试在 `tests/` 下用「测试名 + 随机 hex」创建唯一前缀 / 集合；结束时只清理
  自己的前缀，`tests/` 本身永远不删。
- 本地文件：使用 `alasio.testing.filesystem.fs` 内存文件系统（`make_file(fs)` fixture 写入
  `/upload-N-name`），**不要用 `tempfile`**。真实网络请求照常通过 ASGI 之外的 TCP/TLS 发出。
- 真实测试固定的是**服务行为**：列举字段、ETag/MD5 关系、CRC64 固定值、`Content-MD5`
  是否被服务端校验、缺失键/桶错误码、删除幂等与可见性延迟、Unicode/空格/`+` key 的转义、
  集合递归删除、认证失败等。
- 测试辅助的 `probe` fixture 负责创建与清理；`make_file` 生成上传源文件；`delete_folder` /
  `wait_until_*` 处理最终一致性与删除延迟。
- 断言要直接、完整；禁止为了通过而放宽断言或改测试数据，发现实现错误就修实现。

### 6.2 Fake remote（`fake_cos.py` / `fake_pan123webdav.py`）

- 进程内 Starlette app + `httpx2.ASGITransport`，不绑定端口，因此可 `parallel` 运行；
  通过 `fake.client()` 把 `httpx2.AsyncClient` 注入 store / api。
- **只模拟服务商 HTTP API**：fake 实现协议行为与故障注入，不实现 `ObjectStore` 的方法、
  workspace 前缀绑定、404 错误映射或校验重试循环；那些必须由真实的 store / api 代码承担。
  `fake.store_file()`、`fake.ensure_dirs()`、`fake.store_object()` 只是直接布置服务端
  状态（不走 HTTP）的测试辅助，不是 API 调用。
- **协议级独立实现**：fake 自己实现签名校验、`Content-MD5` 校验、XML multistatus 生成、
  CRC64 计算等（不复用被测代码的签名/解析器），否则两端共享同一个误解。
- fake 行为必须与真实测试对齐，例如：
  - COS：`PUT` 返回 201 + ETag + CRC64（无 body）；`Content-MD5` 不符 → 400 `BadDigest` 且
    不落盘；`DELETE` 缺失返回 204；每个响应带 `Date` 头；LIST 支持 `prefix` / `max-keys` /
    `delimiter` / `continuation-token`；`ETag = MD5`；CRC64 为真实 CRC-64/XZ。
  - 123pan：`PROPFIND` 的集合条目 size/etag 为空（404 propstat）；ETag = mtime+size；
    `PUT` 201 无 ETag、不校验 `Content-MD5`；`GET` 302 `Location` 带 MD5 段；`HEAD`
    文件和集合都 200 且无 `Last-Modified`、`Content-Type: text/plain`；集合 `DELETE` 递归；
    `MKCOL` 已存在 201、缺父 409；`MOVE` 覆盖 500；直链 `/{uid}/pack/{key}` 302 到稳定
    CDN，缺失/不可用 403 + code 1023，零字节对象 416。
- 暴露辅助方法供测试使用：
  - COS：`fake.store_object(key, data, ...)` / `fake.get/keys/remove`，或直接操作
    `fake.objects`；`fake.client()`；
  - 123pan：`fake.store_file()`、`fake.ensure_dirs()`、`fake.file()`、`fake.keys()`；API 层
    客户端工厂 `fake.api()`、`fake.cdn_api()`，store 工厂 `fake.store(prefix=..., ...)`
    （默认配置 `direct_base_url`，可覆盖关闭）；`fake.client()`。
- **故障注入字段**是离线测试的核心，真实服务不能按需失败：
  - COS：`fail_next_puts`、`fail_next_requests`、`fail_put_keys`、`fail_delete_keys`、
    `bad_length_keys`、`repeat_token`、`bucket_missing`；
  - 123pan：`fail_next_puts`（删目标键后断连接，模拟中断 PUT）、`fail_next_requests` /
    `fail_next_status`、`fail_put_keys`、`fail_delete_keys`、`direct_get`（`no_digest` /
    `digest_header` / `redirect_no_md5`）、`digest_override`、`wrong_digest_checks`、
    `ghost_deleted_dirs`、`direct_unavailable` / `direct_unavailable_keys`、`direct_fail_keys` /
    `direct_fail_next` / `direct_fail_next_status`、`direct_body_override`、
    `direct_gate` / `direct_gates` / `get_gate` / `get_gate_keys`（`trio.Event` 阻塞，
    用于确定性固定 CDN / WebDAV 完成顺序）。

### 6.3 离线测试（`test_api.py` / `test_store.py`）

- 内容与真实测试一一对应：真实测试固定过的行为，离线测试在 fake 上复现同一断言，从而让
  「真实测试 → 实现 → fake」这条链闭合。
- `test_api.py`：构造与校验、每个 API 方法的请求头/转义/解析/状态码/错误、重试与退避
  （`autojump_clock`）、limiter 行为、`timeout` 接线（GET / HEAD / PUT / DELETE 的请求超时）。
- `test_api_cdn.py`：直链 URL 构造与逐段编码、`%`/`#` 拒绝、302→稳定 CDN 流式 MD5、
  无 Authorization、重定向链与循环、403+1023→`Pan123CdnUnavailable`、416、`max_bytes` /
  `Content-Length` / `expected_size` 校验、共享重试、独立 limiter 与客户端所有权。
- `test_store.py`：前缀绑定与隔离、`list` 全深度/分页/空 workspace、`list(on_progress=...)` 进度事件（COS 每页、123pan 每集合在真实 API 调用前回调，携带 index/total）、`verify` 零请求与
  HEAD/digest 分支、`verify_cdn` 错误映射、`verify_many` 双向调度（整批 WebDAV 优先、`min(get, default)` 有效槽位、回退、熔断、汇总日志）、
  `put` 组合循环与重新上传、`get/delete` 错误映射、`remove_dirs`、`CAPABILITIES`、并发、
  日志（`logger.mock_capture_writer()` 完整断言）。
- `test_verify_queue.py`：`VerifyQueue` 构造时预切分、`get_webdav` / `get_cdn`、边界与 `%`/`#`
  排除、两端共享领取；`BatchState` 默认值与实例隔离。
- `tests/deploy_dev/store/_base/test_store.py`：基类默认 `verify_many()` 按 `info.md5` 产出 /
  无摘要抛 `IncompleteStore`、`on_progress` 在每次产出前报告 `VerifyProgress`、异常传播、空批次。
- 上传的本地文件走 `fs` fixture；store / API 通过注入的 `AsyncHttpClient(fake.client())`
  运行。

### 6.4 业务测试（publish / cleanup 等）

- 使用 `FakeCos` / `FakePan123WebDav` 构造真实 store（通过 `create_store(..., client=fake.client())`
  或 `fake.store(prefix=...)` / 直接构造 store 并注入 `fake.client()`），不在业务测试里 mock
  `store` 方法。
- `ChannelUpload._sync` 并发路径的测试覆盖：候选由 listing 构造一次性交给 `verify_many`、
  结果驱动 SAME/PUT、listing 带 MD5 零请求、缺失键直接上传、本地读取阻塞时网络证明已在进行
  （结果 handler 在 nursery 任务中）、`dry_run` 不写、进度编号连续、`concurrency == 1` 串行路径不变、
  以及完整发布中写后证明阶段直链请求数为 0。
- COS 不走 `verify()` / `verify_many()` 的复杂证明：`TestCosNoReadback` 把两个方法替换为调用即失败的桩，
  断言首次上传、`dry_run`、重复上传、内容变更上传均不触发它们；同时断言 COS store 没有 `verify_cdn` /
  `cdn_api`，请求中无 `HEAD` 或对象回读 `GET`。`tests/deploy_dev/store/cos/test_store.py` 断言 COS store
  不暴露直链方法。
- fake 的协议行为由离线测试和真实测试共同约束；业务测试只关心流程正确性（upload → barrier
  → manifest 顺序、跳过判定、退役计划、错误分类等）。

---

## 7. 新增一个 store 的步骤

1. **探测真实服务**：确认认证方式、列举语义、内容摘要来源、单对象状态、写入与覆盖行为、
   删除语义、错误码、限速与超时。把发现的事实写进真实测试。
2. **实现 `utils.py`**：提取纯函数（URL/路径编码与校验、日期解析、摘要解析、ETag/Href 处理），
   配 `test_utils.py`。
3. **实现 `api.py`**：一个方法对应一个服务 API；处理请求/签名/解析/错误/重试/limiter。
   注意 PUT 的 body 不可复用、响应体不可整读、不能泄漏凭据。
4. **写 `test_api_real.py`**：直接对真实服务固定 API 层的每个行为；配置 `network` +
   `skipif` + `parallel`，使用唯一前缀与 `fs` fixture。
5. **实现 `store.py`**：`ObjectStore` 七件套 + `CAPABILITIES`；完成错误映射与缺失 key/桶区分；
   `remove_dirs` 若服务有集合则先确认空；无法证明内容时抛 `IncompleteStore`。
6. **写 `test_store_real.py`**：固定 workspace 前缀绑定、相对 key 列举、`verify` 路径、
   `put` 写后证明（含 123pan 式重传循环）、幂等删除、错误映射与并发。
7. **实现 `fake_<name>.py`**：独立实现协议（签名/校验/解析），提供故障注入字段与测试辅助；
   在 `conftest.py` 提供 fixture。
8. **写 `test_api.py` / `test_store.py`**：与真实测试内容对齐；用 `autojump_clock` 验证退避，
   用日志捕获断言完整 warning。
9. **接入配置与 driver**：在 `pack_server/model.py` 添加 remote 模型，在
   `publish/drivers.py` 实现 `Driver.check()/create()` 并注册 `DRIVERS`；字段检查在
   `create()` 前完成（非法 → `ConfigError`），凭据从环境变量读取。
10. **业务测试接入**：在 `tests/deploy_dev/pack_server/publish/conftest.py`（或对应业务
    fixture）提供该 fake 的 client/store。
11. **格式化与验证**：`<python> -m alasio.codegen.ruff <files>`；运行离线、业务与（有凭据时）
    真实测试。

---

## 8. 常见陷阱与约定

- **不要把 ETag 当内容摘要**，除非真实测试证明它是 MD5（COS 单 PUT），并且代码检查了 32 位
  hex 形状；123pan 的 ETag 是 `mtime + size`，同秒同大小覆盖不变。
- **不要用 size / mtime 判定相同**；跳过判定必须基于内容证明。
- **不要下载对象做证明**：真实写后证明只接受响应头/302 摘要（COS 的 HEAD CRC64、123pan 的
  `Location` MD5）；响应体有上限或根本不读。
- **不要用分片/续传上传**（会破坏 ETag=MD5 与 123pan 单 PUT 语义）；不要给 123pan 发
  `Content-Range`。
- **缺失 key ≠ 缺失 bucket**：必须通过错误码区分 `ObjectNotFound` 与 `BucketNotFound`。
- **删除**：store 层吞 404（以及 COS 实际返回的 204）；401/403 等认证错误绝不吞。
- **集合删除**：123pan 的 DELETE 递归，`remove_dirs` 必须先 PROPFIND 确认空；`build_forest()` 建森林，
  父集合通过嵌套 nursery 的结构化退出等待自己子树内的候选，不同目录树并发；`dirs=False` 时是 no-op。
- **服务端时钟**：`server_date` 用响应的 `Date` 头，不用本机时间；fake 也必须下发 `Date`。
- **限速**：在调用侧用 `Limiter`；不要靠提高并发提升吞吐；重试等待不计入 limiter 占用。
- **123pan 直链回读**：只由 store 的 `verify_many()` 派发，不按 key 路径判断内容类型；
  `put()` / `verify()` / barrier / manifest 永远是 302，绝不使用直链（写后证明有 CDN 陈旧窗口）；
  整批调度始终 WebDAV 优先：WebDAV 有空闲槽位时不派发新的直链任务，满了才让 CDN 从最小 eligible 端下载；
  403+1023、416、超时、超限、长度不符都回退 302，不能映射为 `ObjectNotFound` 或内容不同；
  连续 3 次失败本轮熔断，剩余全部走 302；键含 `%`/`#` 不进入 CDN 队列。
- **凭据**：只进环境变量；异常消息、日志、`repr` 都不出现；Basic 只保留编码串。
- **真实测试的凭据**：不进入命令输出与上下文，运行真实测试时通过子进程环境注入。
- **测试文件命名**：真实测试必须以 `test_api_real.py` / `test_store_real.py` 结尾，离线测试
  以 `test_api.py` / `test_store.py` 对应；fake 放 `fake_<name>.py`。
- **本地文件与隔离**：测试用 `fs` fixture，不用 `tempfile`；所有真实服务写入都限定在
  `tests/` 下的唯一前缀并自行清理。
- **文档与注释**：代码注释用英文、自描述，不引用历史文档章节；本指南描述当前实现，实现变化
  时同步更新。

---

## 9. 命令速查

```powershell
# <python> 指项目配置的 Python 解释器（参考 AGENTS.md）

# 离线 store 测试（含 fake 服务）
& <python> -m pytest tests/deploy_dev/store -q

# 业务发布流程测试（使用 FakeCos）
& <python> -m pytest tests/deploy_dev/pack_server/publish -q

# 真实服务测试（需要凭据环境变量；CI=1 解除 network 标记的本地跳过）
$env:CI = "1"
& <python> -m pytest `
  tests/deploy_dev/store/cos/test_api_real.py `
  tests/deploy_dev/store/cos/test_store_real.py `
  tests/deploy_dev/store/pan123webdav/test_api_real.py `
  tests/deploy_dev/store/pan123webdav/test_store_real.py -q

# 格式化与语法检查（提交前对改动文件执行）
& <python> -m alasio.codegen.ruff <file1> <file2>
```

真实测试的环境变量未配置时会自动 skip；离线套件不依赖网络，可在本地与 CI 运行。
