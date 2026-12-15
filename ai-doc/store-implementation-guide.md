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
│   ├── store.py                # ObjectStore / ObjectInfo / ObjectListing / Capabilities / 错误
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
    └── store.py                # Pan123WebDavStore：ObjectStore 实现

tests/deploy_dev/store/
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
- `ObjectListing(objects: Dict[str, ObjectInfo], server_date: float)`
  - `objects` 的键是相对 workspace 的 key。
  - `server_date` 取服务端响应的 `Date` 头；宽限期判定必须使用服务端时钟，不能用本机时间。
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
| `list()` | 返回 workspace 前缀下全部对象，相对 key；缺失 workspace 返回空 listing，不是错误 |
| `get(relative)` | 返回 `bytes`；缺失抛 `ObjectNotFound`；空对象返回 `b''` |
| `verify(relative, md5, info)` | 证明存储字节与本地 MD5 是否一致；`info` 已带 `md5` 时零请求比较；否则向服务端取证（COS HEAD CRC64 / 123pan 302 摘要）；无法证明抛 `IncompleteStore` |
| `put(relative, file, size, md5, content_type=None, cache_control=None)` | 单次 PUT 写入整个文件，返回服务端 `ObjectInfo`；每次重试重新打开本地文件 |
| `delete(relative)` | 幂等删除，缺失视为成功 |
| `remove_dirs(relatives)` | 只删除确认空的集合；扁平 key 空间是 no-op；绝不递归删非空集合 |
| `aclose()` | 只关闭自建 client，注入的 client 不关闭 |

通用约定：

- **所有 key 都是 workspace 相对路径**。拼接物理前缀（bucket prefix、base url）只发生在
  store 内部；业务代码永远不拼物理 key。
- **重试、限流、HTTP 异常都封在 store / api 内部**，对外只抛 `StoreError` 及其子类。
- **禁止多段 / 分片上传**：对象存储的分片 ETag 不再是内容 MD5，会让 listing 中的跳过判定失效。
- 上传读取本地文件必须经过 `AtomicFile.open()` / `read_chunks()`  Streaming，不把整文件读进内存；
  每次重试重新 open + `stat` 校验长度。
- 写后证明 / 跳过证明不能下载整个对象（除 123pan 的 302 头读取，其响应体不读）。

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
| 构造 | `(bucket, region, secret_id, secret_key, token=None, endpoint=None, client=None, clock=time.time, concurrency=None)` | `(base_url, username, password, client=None, timeout=120.0, concurrency=None)` |
| 列举 | `list(prefix='', page_size=None)` → `CosListing(entries, server_date)` | `propfind(key, depth=0, collection=False)` → `DavPropfind(entries, server_date)` |
| 单对象状态 | `head(key)` | 不提供 HEAD；内部 `_propfind_info` 用 PROPFIND Depth 0 |
| 写 | `put(key, file, size, md5, content_type=None, cache_control=None)` | `upload(key, file, size, md5, content_type=None, cache_control=None)` |
| 内容证明 | ETag=MD5（PUT/list）；`head()` 的 CRC64 | `digest(key)`：不跟随重定向、不读正文，从 302 `Location` 取 32 位 MD5 |
| 读 | `get(key)` | `get(key)`：手动逐跳跟随，跨 origin 不带 Basic |
| 删 | `delete(key)` | `delete(key, collection=False)` |
| 错误 | `CosError(message, status, code)` | `Pan123WebDavError(message, status)`；`DigestUnavailable` 子类 |
| 限流 | `DEFAULT_CONCURRENCY = {'default': 8}` | `{'default': 8, 'propfind': 8, 'mkcol': 2, 'upload': 2, 'get': 5, 'delete': 5}` |

### 4.2 API 层实现要点

- **认证与签名**：COS 签名覆盖解码后的 path（URL 里是逐段转义的 path）；`+` 必须转义为 `%2B`。
  Basic 凭据只保留编码后的 `Authorization`，不保留明文密码。
- **重试**：复用 `AsyncHttpClient.retry()` / `request_once()`。
  - 每次 attempt 在 `async with self._limiter.get(...)` 内执行；
  - 状态码（4xx/5xx）是服务端的回答，不重试；只有传输错误（以及 123pan 的
    `RETRY_STATUSES = 408/423/429/5xx`）重试；
  - PUT 的 body 是一次性流，外层用 `retry()` 包裹每次重新 `AtomicFile.open()` + `stat`
    校验长度 + 重新签名的单次 attempt。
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
  - 唯一服务端内容摘要来自 `GET` 的 302 `Location` 32 位段；请求必须
    `follow_redirects=False`、流式只读响应头，服务端改为直接返回正文且无摘要头时抛
    `DigestUnavailable`（不能升级为下载）。
  - 没有原子替换（覆盖 MOVE 500、条件写被忽略），中断 PUT 会删掉目标键，所以 PUT 必须
    带重试，写后证明只能靠 `digest()`。
  - `PROPFIND` 支持 Depth 0/1/infinity，但 `list()` 优先 Depth 1 逐集合遍历；集合 DELETE
    是递归的；`MKCOL` 已存在返回 201、缺父返回 409；集合 HEAD 也返回 200 且无
    Last-Modified，所以单对象状态用 PROPFIND Depth 0。
  - 服务层限速是**延迟**而不是 429：调用侧用 `Limiter` 按操作限速，超时需覆盖排队。

---

## 5. Store 层：`store.py`

store 层把 API 聚合为 `ObjectStore`，并绑定 workspace 前缀。

### 5.1 职责清单

- **前缀绑定**：构造时 `normalize_prefix(prefix)`，保证以 `/` 结尾（防止 `Repo` 列出 `Repo2`）；
  `_object_key(relative)` 校验并拼前缀；listing 结果转回相对 key，过滤前缀外 key 与目录占位符。
- **`list()`**：
  - COS：`api.list(prefix)` 一页 1000 个，跟随 continuation token；
  - 123pan：逐集合 `PROPFIND Depth 1`；缺失 workspace 先 `PROPFIND Depth 0` 确认 base 集合，
    base 存在返回空 listing，base 也 404 → `BucketNotFound`；
  - `server_date` 取首个响应的 `Date`；无日期时退回本机时间仅作为短缺省。
- **`verify()`**：
  - `info.md5` 非空 → 直接与本地 MD5 比较（零请求）；
  - COS：`info.checksum` 非空 → `api.head()` 取 CRC64 比较；都没有 → `IncompleteStore`；
  - 123pan：`api.digest()` 取服务端 MD5；`DigestUnavailable` → `IncompleteStore`；404 →
    `ObjectNotFound`。
- **`put()`**：
  - COS：校验 `size >= 0` 与 `MAX_PUT_SIZE`，委托 `api.put()`；
  - 123pan：`VERIFY_ATTEMPTS = 3` 循环：先 `_ensure_dirs()`（逐级 MKCOL，缓存
    `_known_dirs`，首级 404/409 → `BucketNotFound`）→ `api.upload()` →
    `_digest()` 与本地 MD5 比较 → 一致再 `_propfind_info()` 核对 size；不一致记原因并
    重新上传；耗尽后抛 `Pan123WebDavError` 并**保留对象**（下一轮靠摘要重新上传）。
- **`get()`**：API 404 → `ObjectNotFound`；其它错误原样传播。
- **`delete()`**：吞掉 404（幂等）；`BucketNotFound` 必须继续抛出。
- **`remove_dirs()`**：123pan 删除前必须 `PROPFIND Depth 1` 确认只剩集合自身；看不到集合
  自身条目或还有其它条目都保留；单个失败只记 warning，不影响剩余候选。
- **`CAPABILITIES`**：类常量，描述 `dirs`；`channel.py` 用
  `self.store.CAPABILITIES.dirs` 决定退役计划是否产出待删目录。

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
- `DRIVERS = {CosRemote: CosDriver()}` 按 `type(remote)` 分发，不做字段嗅探。
- 目前仅 COS 接入发布流程；123pan WebDAV 只有 api/store 与测试，driver 与 remote 模型
  接入是后续工作。
- 业务测试通过 `create_store(..., client=fake.client())` 注入内存 client，不访问网络；
  123pan 尚无 driver，测试直接构造 `Pan123WebDavStore(..., client=fake.client())`。
  fake 只提供传输层 `client()` 与 API 层客户端工厂（`api()` / `cdn_api()`），不提供 store
  工厂。

---

## 6. 测试信任链细则

### 6.1 真实测试（`test_api_real.py` / `test_store_real.py`）

- 文件级 `pytestmark`：
  - `pytest.mark.network`：本地默认跳过（`tests/conftest.py` 仅在 `env.CI` 时放行），
    本地运行需 `CI=1`；
  - `pytest.mark.skipif(not CONFIGURED, ...)`：缺凭据时跳过；
  - `pytest.mark.parallel`：文件在并发 worker 中可安全并行（每个测试用唯一前缀）。
- 环境变量：
  - COS：`ALAS2026_COS_SECRET_ID` / `ALAS2026_COS_SECRET_KEY`（必需），
    `ALAS2026_COS_BUCKET` / `ALAS2026_COS_REGION` / `ALAS2026_COS_ENDPOINT`（可选覆盖）；
  - 123pan：`ALAS2026_123PAN_USERNAME` / `ALAS2026_123PAN_PASSWORD`（必需），
    `ALAS2026_123PAN_BASE_URL`（可选）。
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
    客户端工厂 `fake.api()`、`fake.cdn_api()`；`fake.client()`。
- **故障注入字段**是离线测试的核心，真实服务不能按需失败：
  - COS：`fail_next_puts`、`fail_next_requests`、`fail_put_keys`、`fail_delete_keys`、
    `bad_length_keys`、`repeat_token`、`bucket_missing`；
  - 123pan：`fail_next_puts`（删目标键后断连接，模拟中断 PUT）、`fail_next_requests` /
    `fail_next_status`、`fail_put_keys`、`fail_delete_keys`、`direct_get`（`no_digest` /
    `digest_header` / `redirect_no_md5`）、`digest_override`、`wrong_digest_checks`、
    `ghost_deleted_dirs`、`direct_unavailable` / `direct_unavailable_keys`、`direct_fail_keys` /
    `direct_fail_next` / `direct_fail_next_status`、`direct_body_override`。

### 6.3 离线测试（`test_api.py` / `test_store.py`）

- 内容与真实测试一一对应：真实测试固定过的行为，离线测试在 fake 上复现同一断言，从而让
  「真实测试 → 实现 → fake」这条链闭合。
- `test_api.py`：构造与校验、每个 API 方法的请求头/转义/解析/状态码/错误、重试与退避
  （`autojump_clock`）、limiter 行为。
- `test_store.py`：前缀绑定与隔离、`list` 全深度/分页/空 workspace、`verify` 零请求与
  HEAD/digest 分支、`put` 组合循环与重新上传、`get/delete` 错误映射、`remove_dirs`、
  `CAPABILITIES`、并发、日志（`logger.mock_capture_writer()` 完整断言）。
- 上传的本地文件走 `fs` fixture；store / API 通过注入的 `AsyncHttpClient(fake.client())`
  运行。

### 6.4 业务测试（publish / cleanup 等）

- 使用 `FakeCos` / `FakePan123WebDav` 构造真实 store（通过 `create_store(..., client=fake.client())`
  或直接构造 store 并注入 `fake.client()`），不在业务测试里 mock `store` 方法。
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
- **集合删除**：123pan 的 DELETE 递归，`remove_dirs` 必须先 PROPFIND 确认空；`dirs=False` 时
  是 no-op。
- **服务端时钟**：`server_date` 用响应的 `Date` 头，不用本机时间；fake 也必须下发 `Date`。
- **限速**：在调用侧用 `Limiter`；不要靠提高并发提升吞吐；重试等待不计入 limiter 占用。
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
