# 分发级 cleanup 规则编写指南

本文面向未来要新增或修改 `alasio/deploy_dev/cleanup/` 下分发清理规则的 AI 与开发者。它规定必须执行的作业顺序：**先拟定版本范围 → 下载范围内全部 wheel 看文件清单 → 对代表版本做导入检查 → 确认无误删风险 → 写规则、测试、文档**。设计背景与现有规则的完整清单见历史文档 `doc/2026-12-29_dist-cleanup-rules.md`（只读，不修改）。

---

## 0. 一句话流程

**先定版本范围 → 把范围内每个 release 的 wheel 文件清单都看一遍 → 对代表版本下载完整 wheel 做导入检查 → 确认没有运行期引用 → 才写规则、写测试、跑验证。**

不要凭“这个目录是测试/文档/工具，运行期不用”直接写规则；`mxnet/onnx` 与 `onnxruntime/print_debug_info` 都是这样差点/已经误删的真实教训（见 §5）。

## 1. 先确定对象与版本范围

1. **分发名**：去 PyPI 查（`https://pypi.org/pypi/<dist>/json`），登记名用 PEP 503 归一化（`alasio.deploy.simple_pip.pip_list.normalize_name`）。注意分发名与导入包名不同（`opencv-python` → `cv2`，`pywin32` → `win32`/`pythonwin`/`adodbapi` 等，`mxnet-alas` → `mxnet`）。
2. **参考发布包里实际安装的版本**：只读扫描 `.dist-info` / `.egg-info`（如 `D:\AlasRelease\Alas_2.0.3\Alasio\toolkit\Lib\site-packages`、`AzurLaneAutoScript`、`StarRailCopilot`、`E:\ProgramData\Pycharm\py38deps\envs`），确认当前使用的版本，规则至少要覆盖它们。
3. **拟定检查的版本范围**并写进 docstring。原则：
   - **最低检查版本**：从 PyPI JSON API 取每个 release 的 `upload_time_iso_8601`，只考虑 **2020-01-01 及之后发布**的版本；同时排除明显的早期版本（如 `0.0.1`、`0.0.2` 这类 `0.0.x` 占位号）。例外：项目一直使用 `0.0.x` 版本号时（如 `mxnet-alas 0.0.1 ~ 0.0.5`）全部检查，不按版本号形态排除。
   - **实际使用版本优先**：参考发布包里实际安装的版本必须落在范围内；若它早于 2020 或属于 `0.0.x`（而项目并非一直用 `0.0.x`），则以实际安装版本作为最低边界。
   - **上限**取检查时的 PyPI 最新版本（含重要预发布，如 `2.0.0b1`）；版本多到成百上千 beta（如 `gluoncv` 1500+ 每日 beta）时按上述时间/版本规则过滤抽样，并在文档说明抽样方式。
   - 范围写两处：规则函数 docstring 的 `Tested versions: x ~ y`，以及 `doc/` 计划文档的候选/结论表。规则只对范围内版本负责；范围外（更早的版本）不再分析、不写兼容分支，布局变化按“缺失即 no-op”容忍，但不保证。
   - 区间与版本差异的写法（必须使用列表，版本号在前）：

     ```text
     Tested versions: 1.0.0 ~ 1.32.0

     - 1.0.0 `tools` and `datasets` ship in every release
     - 1.4.0 `quantization` ships
     - 1.5.1 `transformers` ships
     - 1.21.0 `print_debug_info()` imports `transformers.machine_info` lazily
     ```

     多个发行版共用一个规则时分别声明（如 `mxnet 1.0.0 ~ 2.0.0b1 and mxnet-alas 0.0.1 ~ 0.0.5`），列表项前带发行名区分：`- 0.0.1 mxnet-alas ...`、`- 1.9.0 mxnet ...`。

## 2. 下载并检查全部 wheel

所有临时文件放项目 `temp/` 下（建议 `temp/cleanup_audit/<dist>/`，已被 `.gitignore` 忽略），不要在系统 `%TEMP%` 或其他目录留文件；**不要改动参考环境**，真目录核对只用 `FolderRoot(path, dry_run=True)`。

**检查完成后记得删除下载的 wheel**：完整 wheel 一组历史版本可达数百 MB（本轮 34 个 wheel 约 529 MB）；保留 `lists/*.json` 与报告文本（几十 KB）即可。

### 2.1 代理

本机访问 PyPI 必须走系统代理：Windows 注册表 `HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings` 的 `ProxyServer`（实测 `http://127.0.0.1:7890`，`ProxyEnable=1`，确认端口可连）。`pip` 配置里的 aliyun 镜像直连会 TLS 失败，`pip download` 要加 `--proxy http://127.0.0.1:7890`；脚本里用 urllib 的 `ProxyHandler`：

```python
PROXY = "http://127.0.0.1:7890"
OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({"http": PROXY, "https": PROXY})
)
```

`curl.exe -x http://127.0.0.1:7890 -o NUL -w "%{http_code}" https://pypi.org/pypi/<dist>/json` 可用于手工验证连通性。

### 2.2 第一遍：只拉 zip 中央目录列全部文件（默认做法）

对范围内**每个** release 的选中 wheel 发 `Range` 请求：读最后 66 KB 找 EOCD（`PK\x05\x06`）得到中央目录 offset/size，不足时再 `Range` 拉中央目录（zip64 走 `PK\x06\x07` + `PK\x06\x06`）。一个 wheel 只下载几 KB 到几十 KB，几百个版本几分钟可扫完。

选择要看的 wheel：优先 `win_amd64` + 项目 Python（3.8，`cp38`），其次任意 `win_amd64`，其次 `py3-none-any`；同一 release 选一个即可（Python 源码跨平台一致；C 头文件/`.lib` 等平台差异另说明）。

归一化时必须处理两个坑：

- 老 wheel 把文件放在 `<dist>-<ver>.data/purelib/` 或 `platlib/` 下，要剥掉这个前缀；`.dist-info` / `.egg-info` 目录整体跳过；目录项（以 `/` 结尾）忽略。
- 统计前先把路径统一成相对 site-packages 的 `/` 分隔路径。

每个版本的完整文件清单存成 JSON（`temp/cleanup_audit/<dist>/lists/<version>.json`，含 `filename` / `size` / `files`），后续统计全部离线基于它。

第一遍要输出的内容：

1. 每个候选删除路径在各版本是否存在（起止版本、缺失版本）；
2. `must_exist` 锚点在各版本是否存在（范围内任一版本缺失，就要改锚点或不作该断言）；
3. 分类候选：
   - 目录：`tests/ test/ testing/ _tests/`、`examples/ demos/ samples/`、`docs/ doc/`、`benchmark/ benchmark/`、`ci/`、`build/`；
   - 后缀：`*.pyi`、`*.lib`、`*.chm`、`*.pdb`、C/C++ 源与头文件 `*.c *.h *.cc *.cpp *.hpp`、`*.a`；
   - 其它：不在主包目录里的顶层条目（`dmlc_tracker/`、顶层 `include/`、`libgtest*.a` 等，最容易漏）。
4. 对每项记录：涉及版本、文件数、未压缩体积（完整 wheel 阶段用 `ZipInfo.file_size` 计算）。

### 2.3 第二遍：下载代表性完整 wheel 做导入检查

代表版本至少包含：当前使用版本、范围两端、每个出现布局变化的边界版本、有异常顶层目录的版本。下载完整 wheel 到 `temp/cleanup_audit/wheels/`（校验 `getsize == size`），然后：

1. 按 §2.2 归一化得到完整文件列表；
2. 按“拟删除路径 + `generic.py` 规则（`DOC_NAME_PREFIX` 文档名前缀、Cython 源）”把文件分成 removed / kept；
3. 对每个 kept 的 `.py` / `.pyi` 做 AST import 解析：绝对 import、`import x as y`、`from x import y`、相对 import（`__init__.py` 的包名就是模块路径；`from ...onnx import export_model` 这种 level=3 要正确解析到顶层包）；
4. 命中被删模块前缀的引用全部列出：文件、目标模块、是否在函数体内；
5. 对 kept 文件再做原始文本搜索，覆盖 `importlib.import_module("...")`、`__import__`、`importlib.util.find_spec`、字符串里的模块名等 AST 看不到的引用。

相对 import 解析（`level` 偏移容易写错）：

```python
if node.level:
    base_parts = pkg.split(".") if pkg else []
    cut = node.level - 1
    base = base_parts[: len(base_parts) - cut] if cut else base_parts
    target = ".".join(base + ([node.module] if node.module else []))
else:
    target = node.module or ""
# pkg：__init__.py 就是包名本身；普通模块是模块路径去掉最后一段
```

## 3. 误删判定：看到“没人 import”之后还要查什么

按风险从高到低逐条过：

1. **导入期强引用**：顶层 `import` / `from ... import` 直接指向被删模块。保留文件有这种引用且会被导入，就不能删。
2. **`__init__.py` 级联导入**：`pkg/__init__.py` 里的 `from . import sub` 会执行 `sub/__init__.py`。必须沿 `from . import X` 把导入闭包展开，逐个检查闭包里的文件是否引用被删模块。真实案例：`mxnet/__init__.py` → `contrib/__init__.py` 的 `from . import onnx` → `mxnet/contrib/onnx/__init__.py` 的 `from ...onnx import export_model`。
3. **函数体内的惰性 import**：不影响 `import pkg` 与主流程，只影响被调用的函数/CLI。必须写进注释与文档，例如 `onnxruntime` 1.21.0+ 的 `print_debug_info()` 在 CUDA + `cpuinfo`/`py3nvml` 环境下惰性 `from .transformers.machine_info import get_device_info`，删掉 `transformers/` 后该调试函数打印不了设备信息，但 `import onnxruntime` 与会话推理不受影响；`machine_info` 自身依赖 torch/tensorflow/pkg_resources，一般不为它单独保留文件。
4. **动态导入与字符串引用**：`importlib.import_module`、`__import__`、`getattr(pkg, name)`、`pkgutil.iter_modules` 扫目录、插件注册表里的模块路径字符串。原始文本搜索 + 人工判断。
5. **数据与资源文件永远不删**：模型权重/字典/时区表/字体/图片/DLL。例：`pponnxcr` 与 `cnocr` 的 `.txt` 是 OCR 字典，`dateutil/zoneinfo/*.tar.gz`，`matplotlib/mpl-data/{fonts,images,stylelib}`，`uiautomator2cache/`（预热清单 import 它），`*.dll / .pyd / .so`。
6. **通用规则已覆盖的不要重复写**：`generic.py` 已删 `README*`、`LICENSE*`、`NOTICE*`、`thirdparty*`、`changelog*` 等前缀与 `*.pyx/.pxd/.pxi`；不符合前缀的文档（如 `onnxruntime/Privacy.md`）默认保留。
7. **版本分支只在真有布局差异时使用**；绝大多数规则与版本无关，参数照收不用。必须分支时用数值版本比较（不要字符串比 `'1.9'` 与 `'1.10'`），并在 docstring 的 `- 版本` 列表写明边界。
8. **边界决策**：某个目录只在部分版本会坏导入（如 `mxnet/onnx` 仅 1.9.0+/mxnet-alas 0.0.3+ 被 `mxnet.contrib.onnx` 引用），而保留成本很小，就整个规则都不删它，写进“明确不能删”清单，不按版本拆分删除。

9. **上游打到顶层的通用目录要限版本、缩小删除范围**：个别 wheel 会把仓库的 `tests/` 打进 site-packages 顶层（如 gluoncv 0.8.0+ 的 `top_level.txt` 含 `tests`），与其他分发的同名目录会合并。规则必须用版本门卫（低于首个带该目录的版本直接 `return`，如 `< 0.8.0` 的 gluoncv 不碰 `tests/`），并且只删本分发特有的子目录（`tests/auto`、`tests/model_zoo`、`tests/model_zoo_torch`、`tests/unittests`），仅当该顶层目录已无任何文件时才删目录本身。

## 4. 规则与测试的写法

### 4.1 规则函数

- 文件：`alasio/deploy_dev/cleanup/dep/cleanup_<domain>.py`（adb、http、asgi、async、log、text、file、numpy、misc、packaging、pywin32、zope、nn、alasio 等按域分；一个分发只属于一个文件）。
- 签名：`cleanup_xxx(root, version)`，装饰器 `@cleanup_rule('name')` 或多别名 `@cleanup_rule('opencv-python', 'opencv-python-headless')`、`@cleanup_rule('mxnet', 'mxnet-alas')`。
- 函数体只写路径操作，不写声明式模式表：`(root / 'pkg/tests').folder_rmtree()`、`(root / 'pkg/testing.py').file_remove()`；必须保留的关键文件用 `(root / 'pkg/__init__.py').must_exist()` 声明。不存在的目录自动 no-op。
- docstring 必须包含：删什么/为什么、`Tested versions: x ~ y`、`- 版本 说明` 列表、Args（`root`、`version`）。代码注释用英文。
- 模块 docstring 只写一句话说明领域，**不写 Usage 或大段总述**；每个删除项的依据写在对应 `folder_rmtree()` / `file_remove()` 行的正上方，保留项的原因写在对应 `must_exist()` 行上方；不引用历史文档章节。
- 规则模块由 `cleanup/dep/__init__.py::load_rules()`（`@alasio.backport.once.run_once` 装饰）在第一次 `rule_of()`（定义在 `cleanup/__init__.py`，顶层导入 `load_rules`，无局部 import）时显式导入（`from alasio.deploy_dev.cleanup.dep import cleanup_http, cleanup_nn, cleanup_stdlib`），**不会在导入 `alasio.deploy_dev.cleanup` 时加载**；新增规则文件时把模块名加进 `load_rules()` 的导入列表。测试从 `alasio.deploy_dev.cleanup.dep.cleanup_<domain>` 导入规则函数。**不得把 `cleanup_xx` 规则函数加入 `__all__` 或对外导出**（规则函数是内部函数，调用方只用 `cleanup_distribution()` / `cleanup_all()`）。

- **检查过但没有可删文件的依赖也要注册空规则**：写一个函数体只有 docstring 的 `cleanup_xxx`（`@cleanup_rule('<name>')`），写明 `Tested versions: x ~ y` 与 `- 版本 说明`，说明为什么没有可删内容（运行期读取的数据、未启用的候选等）。不要直接不写规则：后来者需要从注册表与 docstring 看出这个库已经检查过。

### 4.2 测试

`tests/deploy_dev/cleanup/test_cleanup_<domain>.py`：

- 用 `TreeRoot` 与 `FolderRoot`（`fs` fixture）两棵树验证**存活文件集合完全一致**。
- 每个规则至少覆盖：删除项确实消失；锚点缺失时 `root.missing` 正确；登记名（含大小写/下划线别名）`rule_of(...)` 指向同一函数；别名发行版走 `cleanup_distribution` 行为一致。
- **保留文件必须断言**（防未来误删）：把实际核对过的保留项写进断言或保留清单（如 `mxnet/onnx/__init__.py`、`mxnet/contrib/__init__.py`、`onnxruntime/capi/*.pyd`、`mxnet/notebook/__init__.py`）。

- 空规则也要测：`rule_of(name)` 指向该函数，`cleanup_distribution` 跑完后安装树不变、`root.missing == []`。
- 带版本分支的规则测边界版本；无分支的用范围内代表版本号即可。
- fixture 的文件布局按 §2 真实 wheel 清单来，不要凭印象发明路径。

## 5. 真实教训（写规则前必读）

| 案例 | 错误做法 | 后果 | 正确做法 |
| --- | --- | --- | --- |
| `mxnet/onnx`（mxnet 1.9.0+、mxnet-alas 0.0.3+） | 认为是模型导出工具、推理不用就删 `mxnet/onnx/` | `import mxnet` 直接 `ModuleNotFoundError`：`mxnet/__init__.py` → `from . import contrib` → `contrib/__init__.py` → `from . import onnx` → `contrib/onnx/__init__.py` → `from ...onnx import export_model`，全链路无 try/except | 按 §3.2 展开 `from . import` 闭包；整个目录不删，记入“明确不能删” |
| `onnxruntime/transformers` | 只看顶层 `onnxruntime/__init__.py` 的 import | 1.21.0+ 的 `print_debug_info()` 在 CUDA 构建上惰性 import `transformers.machine_info`，删后仅调试打印缺设备信息 | 保留删除，注释写明版本与代价，不能声称“完全没人引用” |
| 老 wheel 的 `<dist>.data/purelib/` | 按顶层 `*.data` 过滤后得到“零文件”误判 | 误报 `must_exist` 缺失、误判目录不存在 | 剥离 `.data/purelib/` 前缀，先人工核对一个老版本清单 |
| `pponnxcr` / `cnocr` 的 `.txt` | 把 `.txt` 当文档删 | OCR 字典丢失，识别功能坏 | 数据文件不删；注册空规则函数并在 `Tested versions` 记录范围、说明字典是运行期数据，不写删除逻辑 |
| `mxnet-alas` 与 `mxnet` | 给两个发行名各写一份规则 | 重复逻辑、行为漂移 | 一个装饰器多参数 + 函数去重，两个名字都测 |
| gluoncv 顶层 `tests/` | 直接删整个 site-packages 的 `tests/`，或对 0.8.0 以前版本也执行 | 其他分发的同名 `tests/` 目录被连带删除 | 上游把仓库 tests 打进 wheel 顶层（`top_level.txt` 含 `tests`）；版本门卫 `< 0.8.0` 直接返回，只删 gluoncv 的四个子目录，空目录才删顶层 `tests/` |

## 6. 验证与文档收尾

1. 编辑 Python 后执行格式化与静态检查：

   ```powershell
   & "E:\ProgramFiles\Anaconda3\envs\alasio\python.exe" -m alasio.codegen.ruff <files>
   ```

   禁止直接跑 `ruff`（项目只用选定规则集）。

2. 运行测试：

   ```powershell
   & "E:\ProgramFiles\Anaconda3\envs\alasio\python.exe" -m pytest tests/deploy_dev/cleanup -q
   ```

3. 新文件执行 `git add <file>`（禁止 `git add .`）；只提交本次相关文件，`doc/` 下过程文档按项目约定不提交。
4. 核对结论记录到当前计划文档的候选表/结论表：版本范围、各版本目录存在性、新候选（待确认）、明确不能删的路径与原因；不修改历史文档。
5. 参考环境（`D:\AlasRelease\*`、`E:\ProgramData\Pycharm\py38deps\envs`）只能只读核对；真目录规则验证用 `FolderRoot(path, dry_run=True)` 或临时目录。

6. 收尾清理：**删除本次下载的 wheel**（`temp/cleanup_audit/wheels/*.whl` 等），不要把 wheel 留在 `temp/` 以外或拷贝进仓库；保留每个版本的文件清单 JSON 与检查报告便于复查结论。

## 7. 附录：可复用检查脚本要点

脚本放 `temp/cleanup_audit/`，不提交。

```python
# 1) 元数据
import json
import urllib.request

PROXY = "http://127.0.0.1:7890"
OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({"http": PROXY, "https": PROXY})
)

def wheel_index(dist):
    with OPENER.open(f"https://pypi.org/pypi/{dist}/json", timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    picks = {}
    for version, files in data["releases"].items():
        wheels = [f for f in files if f["packagetype"] == "bdist_wheel"]
        if not wheels:
            continue
        win = [f for f in wheels if "win_amd64" in f["filename"]]
        picks[version] = next(
            (f for f in win if "cp38" in f["filename"]),
            win[0] if win else next(
                (f for f in wheels if "py3-none-any" in f["filename"]), wheels[0]
            ),
        )
    return picks

# 2) Range 读中央目录列文件名（含 zip64）
import struct

def fetch_range(url, start, end):
    req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{end}"})
    with OPENER.open(req, timeout=60) as resp:
        return resp.read()

def list_names(url, size):
    tail_start = max(0, size - 66000)
    tail = fetch_range(url, tail_start, size - 1)
    pos = tail.rfind(b"PK\x05\x06")
    _sig, _d, _cd, _ed, entries, cd_size, cd_offset, _cl = struct.unpack_from(
        "<4s4H2LH", tail, pos
    )
    if cd_offset == 0xFFFFFFFF or entries == 0xFFFF or cd_size == 0xFFFFFFFF:
        loc = tail.rfind(b"PK\x06\x07", 0, pos)
        z64 = struct.unpack_from("<Q", tail, loc + 8)[0]
        chunk = fetch_range(url, z64, z64 + 55)
        entries, cd_size, cd_offset = struct.unpack_from("<QQQ", chunk, 32)
    if cd_offset >= tail_start and cd_offset + cd_size <= size:
        buf = tail[cd_offset - tail_start:cd_offset - tail_start + cd_size]
    else:
        buf = fetch_range(url, cd_offset, cd_offset + cd_size - 1)
    names = []
    p = 0
    while p + 46 <= len(buf) and buf[p:p + 4] == b"PK\x01\x02":
        name_len, extra_len, comment_len = struct.unpack_from("<HHH", buf, p + 28)
        names.append(buf[p + 46:p + 46 + name_len].decode("utf-8", "replace"))
        p += 46 + name_len + extra_len + comment_len
    return names

# 3) 归一化：剥 dist-info / .data/purelib|platlib，忽略目录项
def normalize(name):
    if name.endswith("/"):
        return None
    parts = name.split("/")
    if parts[0].endswith((".dist-info", ".egg-info")):
        return None
    if parts[0].endswith(".data"):
        if len(parts) >= 3 and parts[1] in ("purelib", "platlib"):
            return "/".join(parts[2:])
        return None
    return name
```

完整 wheel 部分：用 `zipfile.ZipFile` 读文件，用 §2.3 的 AST 逻辑收集 imports 并与被删模块列表比对，再对源码做字符串搜索兜底；下载用 `OPENER.open(url)` 分块写入并校验大小。检查完把 `temp/cleanup_audit/` 留在 `temp/`（gitignored），不要拷贝进仓库，结论写入计划文档。
