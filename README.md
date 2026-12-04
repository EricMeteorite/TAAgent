# TA Agent Workspace

**AI-Powered Technical Artist** - 一个具备专业 TA 能力的智能代理。

## Windows 首次安装

1. 在 GitHub 点 **Code → Download ZIP**，将压缩包完整解压到准备长期存放 TAAgent 的文件夹。
2. 打开并登录平时使用的 AI 客户端一次，然后双击解压目录里的 **安装TAAgent.bat**。首次安装需要联网，电脑缺少 Python 时会自动下载到 TAAgent 文件夹。
3. 看到客户端名称和“已配置”后，完全退出并重新打开该客户端。可以直接说：“用 TAAgent 帮我找这个 UE 项目里的睡眠特效。” 第一次使用时告诉 AI 项目的 `.uproject` 路径。

安装程序会实测两个 MCP 服务，并用临时测试项目执行一次 Niagara 查询。可自动配置 Codex、Cursor、Claude Desktop、Claude Code、VS Code 默认配置文件、Gemini CLI 和 CodeBuddy CLI。其他支持本地 MCP 的 AI 可以导入生成的通用配置。解压目录也是运行目录，请保留。UE 内播放需要能打开目标项目的引擎。[客户端配置与卸载说明](docs/DEPLOYMENT_ZH-CN.md#6-如何接到-mcp-客户端里)

## 核心理念

TA Agent 不只是被动响应工具调用，而是具备：
- **TA 领域知识**（材质、渲染、性能、管线）
- **问题分解能力**（分析→诊断→方案→执行）
- **工具编排能力**（选择合适的 MCP 工具组合）
- **学习迭代能力**（从结果中学习）


## 架构

```
┌─────────────────────────────────────────────────────────────────────────┐
│                            TA Agent Core                                │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐                   │
│  │   Persona    │  │  Knowledge   │  │    Skills    │                   │
│  │   TA 身份    │  │  领域知识     │  │  工作流 SOP  │                   │
│  └──────────────┘  └──────────────┘  └──────────────┘                   │
└───────────────────────────────┬─────────────────────────────────────────┘
                                │
         ┌──────────────────────┼──────────────────────┐
         ▼                      ▼                      ▼
┌─────────────────┐    ┌─────────────────┐    ┌─────────────────┐
│  Analysis MCP   │    │   Creation MCP  │    │  Validation MCP │
│  分析类工具      │    │   创作类工具     │    │   验证类工具     │
├─────────────────┤    ├─────────────────┤    ├─────────────────┤
│ • RenderDoc     │    │ • Unreal Engine │    │ • Lookdev       │
│ • PIX (未来)    │    │ • Unity (未来)  │    │ • Performance   │
│ • Nsight (未来) │    │ • Blender (未来)│    │ • Quality Check │
└─────────────────┘    └─────────────────┘    └─────────────────┘
```

---

## 项目结构

```
TA Agent
|
├── mcps/                         # MCP Server
│   ├── renderdoc_mcp/            # RenderDoc 分析 MCP
│   │   ├── mcp_server/           # 服务端实现
│   │   └── README.md
│   │
│   ├── ue_pie_regression/        # 独立 PIE 回归、组件缩放与材质槽断言
│   └── unreal_render_mcp/        # UE 创作类 MCP
│       ├── server.py             # 主入口
│       ├── handlers/             # 请求处理器
│       └── tools/                # 工具实现
│
├── src/extension/                # RenderDoc Python 扩展
│
├── docs/                         # 用户文档与技术参考
│   ├── DEPLOYMENT_ZH-CN.md       # 独立部署与使用手册
│   └── reference/                # 从旧工作流迁移出的项目参考资料
│
├── plugins/unreal/               # UE C++ 插件
│   └── UnrealMCP/RenderingMCP/   # UE 项目
│       └── Plugins/
│           ├── UnrealMCP/        # MCP 插件源码
│           └── AssetValidation/  # Niagara 验证与 Overdraw 分析插件
│
├── config/                       # 配置模板
├── unreal/                       # Unreal CLI harness 与辅助脚本
├── .taagent-local/               # 本地自包含运行时（生成）
└── tools/                        # 辅助工具
```

---

## MCP 概览

### RenderDoc MCP - 分析类

GPU 捕获分析与资产提取工具。

| 类别 | 工具 |
|------|------|
| **捕获** | `get_capture_status`, `open_capture`, `list_captures`, `get_frame_summary` |
| **Draw Call** | `get_draw_calls`, `get_draw_call_details`, `find_draws_by_*`, `get_action_timings` |
| **Shader** | `get_shader_info`, `get_pipeline_state` |
| **纹理** | `get_texture_info`, `get_texture_data`, `save_texture` |
| **网格** | `get_mesh_data`, `export_mesh_as_fbx`, `export_mesh_csv` |

### Unreal Render MCP - 创作类

UE 资产与场景操作工具。

| 类别 | 工具 |
|------|------|
| **通用资产** | `create_asset`, `delete_asset`, `get_assets`, `set_asset_properties`, `batch_*` |
| **通用 Actor** | `spawn_actor`, `delete_actor`, `get_actors`, `set_actor_properties`, `batch_*` |
| **Blueprint** | `get_blueprint_info`, `read_blueprint_content`, `analyze_blueprint_graph`, `create_blueprint_variable`, `delete_blueprint_variable`, `set_blueprint_variable_properties(properties={...})`；支持 Level Sequence 内嵌 Director Blueprint 路径 |
| **材质图** | `build_material_graph`, `get_material_graph` |
| **纹理** | `import_texture` |
| **网格** | `import_fbx` |
| **Niagara** | `get_niagara_emitter`, `get_niagara_graph`, `update_niagara_emitter`, `update_niagara_graph` |
| **视口** | `get_viewport_screenshot` |

> 详细文档见 `docs/reference/mcp-tools/`

### UE PIE 回归

已有的 `unreal-render` MCP 提供 `run_pie_regression`。更新后重启该服务即可使用。工具启动指定编辑器和已保存的测试地图，检查 PIE 日志及对象追踪中的组件世界缩放。已在 Win64 的 UE 5.7.4 验证，追踪读取器支持 Object Trace 的 transport 4 / protocol 7。

根据测试地图填写编辑器、项目、地图、Actor 的运行时对象名及组件名。示例假设地图里放置了两个 `BP_ScaleProbe` 实例，构造脚本将根组件的 X 缩放赋给 `Sphere` 世界缩放的三个轴。第一个实例保持默认缩放，第二个实例的根组件 X 缩放设为 2。`input_root_component` 和 `expected_actor_scale` 可成对省略。相对文件路径以配置文件所在目录为基准。[PIE 配置示例](config/pie_regression.example.json)

要检查材质，在 `cases` 中指定组件、从 0 起算的槽号和期望资产。组件直接使用资产时填写 `expected_material`。如果蓝图会为槽创建动态材质实例（MID），填写 `expected_material_parent`，它要求槽里的实际对象是 MID，并核对其直接父材质。两种材质断言任选其一，均可与 `expected_world_scale` 放在同一用例中。例如：

```json
{
  "id": "skybox-material",
  "actor": "BP_LightStudio_C_0",
  "component": "Skybox",
  "material_slot": 0,
  "expected_material_parent": "/Game/StarterContent/Blueprints/Assets/M_LightStage_Skybox_HDRI.M_LightStage_Skybox_HDRI"
}
```

运行时，工具从专属 PIE 编辑器的原生日志读取静态网格组件的材质覆盖。槽没有覆盖时，按组件实际引用的网格读取默认材质槽。工具按完整组件路径与同场 Object Trace 对照，报告保留槽对象、类、直接父路径和原始日志行号。布局前后比较 MID 时以类和直接父路径为准，每次 PIE 新分配的实例名仍会记录。检查针对采样时的组件材质赋值。仅有 `.utrace` 或缺少可定位到槽的运行时证据时，材质项返回 `unverified`。

```powershell
python -m mcps.ue_pie_regression run --config path/to/pie.json
```

使用已安装 TAAgent 的 Python 环境即可从其他目录运行。安装后也可使用 `taagent-pie run --config path/to/pie.json`。默认将每次运行的证据写到配置文件旁的 `PIERegressionResults` 子目录，可用 `--output-dir` 指定输出父目录。标准输出包含 JSON 结果，退出码 0 表示通过，1 表示断言失败，2 表示缺少有效证据或配置无效。

完成采样后，工具会保留 `result.json`、编辑器日志和原生追踪。报告中的 `cases` 列出各实例的预期值和实测值，`log.blueprint_errors` 收录本次编辑器进程的蓝图编译或运行错误，`log.engine_diagnostics` 按启动、游戏运行和退出阶段汇总其他引擎错误并附上原始日志行号。

MCP 工具 `run_pie_regression(config_path, output_dir)` 接受配置文件的绝对路径，省略 `output_dir` 可使用默认目录。只需要回归工具的客户端可运行 `.\tools\generate_local_mcp_config.ps1 -PieOnly`，使用生成的 `.taagent-local/config/mcp_config.pie-only.json` 单独连接 `ue-pie-regression`。该独立服务也提供 `evaluate_pie_trace(config_path, trace_path)`，可重查已有追踪；命令行为 `python -m mcps.ue_pie_regression evaluate --config path/to/pie.json --trace capture.utrace`。离线结果只涵盖该追踪中的观测值。

#### 验证游戏按键

`unreal-render` 的 `run_pie_input_comparison` 会从同一个已保存项目制作两份副本，各启动一局 PIE。示例假设测试关卡在第一次按下空格时，将方向光的偏航角从 0° 改为 45°。将配置保存为 `input.json`，按自己的测试关卡填写路径、对象名和预期角度。

```json
{
  "editor_exe": "../UnrealEngine/Engine/Binaries/Win64/UnrealEditor.exe",
  "project": "../Sample/Sample.uproject",
  "map": "/Game/Tests/InputRotation",
  "interaction": {
    "actor": "DirectionalLight_0",
    "component": "LightComponent0",
    "key": "SpaceBar",
    "property": "world_rotation",
    "initial_rotator": [0, 0, 0],
    "target_rotator": [0, 45, 0],
    "initial_tolerance": 0.15,
    "warmup_seconds": 5,
    "hold_seconds": 0.25,
    "timeout_seconds": 3
  }
}
```

调用示例为 `run_pie_input_comparison(config_path="D:/Tests/input.json", output_dir="D:/Tests/results")`。输出目录应位于源项目之外，省略时使用系统临时目录。

旋转按 UE 的 `[Pitch, Yaw, Roll]` 填写，单位为度。两局都预热 5 秒并核实相同的初始姿态。按键局按住空格 0.25 秒，要求灯在按下起算的 3 秒内到达目标姿态，角度误差至多 0.15°。对照局跳过空格，在相同的 3 秒内要求灯保持初始姿态。两局均满足条件才返回 `pass`。观察到的行为与预期不符会返回 `fail`。如果缺少可识别的窗口、组件或覆盖观察时段的追踪证据，结果为 `unverified`。

总报告的 `result_path` 指向 `result.json`。其中 `runs.press.observation.first_hit.seconds` 给出从按键到追踪首次记录目标姿态的耗时，`runs.skip.observation` 保留对照局的结果。

### 蓝图布局与 PIE 对照

`unreal-render` 的 `run_blueprint_layout_regression` 将工程复制到独立目录，在副本中整理三个节点，并对照整理前后的图和 PIE 结果。独立蓝图资产用 `blueprint` 指定资产路径。可以用 `selection_request` 描述两个数据来源连接到同一节点的图段，也可用 `graph` 和 `selection` 指定图名及三个节点的对象名或 GUID。[独立蓝图与组件断言的配置示例](config/blueprint_layout_regression.example.json)

```powershell
python -m mcps.ue_blueprint_regression --config path/to/layout.json
```

**整理关卡蓝图并实测按键**。以上节的 `input.json` 为基础，保留 `editor_exe`、`project`、`map` 和整个 `interaction`，将下面四个字段加入同一个 JSON 对象，存为 `layout.json`。

```json
{
  "level_blueprint": true,
  "graph": "EventGraph",
  "selection": [
    "K2Node_InputKey_0",
    "K2Node_MultiGate_0",
    "K2Node_CallFunction_0"
  ],
  "layout": {"shape": "exec_chain", "column_gap": 192}
}
```

调用 `run_blueprint_layout_regression(config_path="D:/Tests/layout.json", output_dir="D:/Tests/results")`。这里的 `level_blueprint` 指向 `map` 的持久关卡（Persistent Level）里的 `EventGraph`。三个示例对象名分别代表空格事件、`MultiGate` 和 `Out 0` 连接的 `SetWorldRotation`。在自己的地图上先调用只读定位工具 `find_blueprint_layout_selection`，得到唯一匹配后，把返回的 `selection` 填入配置。`exec_chain` 沿两条执行线从左到右排列三个节点，`column_gap` 的单位为图表单位。

工具在整理前执行一次按键与空白对照。基线通过后，保存整理后的副本，重开核对全部引脚和连线、选区外节点位置，并确认重复整理的移动数为零。随后再运行一次按键与空白对照，共四局 PIE。这个例子要求两次按键局都将方向光从 `[0, 0, 0]` 转到 `[0, 45, 0]`，两次空白对照都保持初始姿态。报告的 `stages.baseline_pie` 和 `stages.after_pie` 分别包含各自的 `runs.press`、`runs.skip` 和原始追踪路径。

要先查看匹配位置，可调用同一 MCP 的 `find_blueprint_layout_selection(config_path, selection_request, output_dir)`。项目、地图和蓝图确定搜索范围，配置中的 `graph` 可进一步限定图名。只读定位会导出图并返回候选，不要求打开蓝图手工点选，也无需提供 PIE 断言。[只读配置示例](config/blueprint_selection.example.json)

**关卡蓝图只读定位。** 在配置中提供 `editor_exe`、`project`、`map` 和 `"level_blueprint": true`，将需要查找的内容通过 `selection_request` 传入。默认读取持久关卡的 `EventGraph`。例如：

```powershell
python -m mcps.ue_blueprint_regression --find --config path/to/level.json --selection-request "找出第一次按空格调整方向光的那段。"
```

定位器在独立项目副本里导出已保存的图。如果空格事件连接到顺序执行的 `MultiGate`，会沿 `SpaceBar.Pressed` 和首个输出查找旋转方向光的调用。`candidates` 提供触发条件、目标对象、图中配置的角度和跨选区连线的两个端点。多个分支都符合“调整方向光”时，结果为 `ambiguous`，顶层 `selection` 为空。用“第二次按空格”或具体引脚名 `Out 1` 可以进一步限定。只有图中能确定执行顺序时，工具才会将按键次数对应到具体分支。

```powershell
python -m mcps.ue_blueprint_regression --find --config path/to/find.json --selection-request "把 BP_ScaleProbe 里设置向量参数的那段排整齐"
```

独立蓝图资产支持描述设置世界缩放、相对缩放、材质、材质向量参数或标量参数的调用。“球体”等别名按组件名中的完整词匹配，显式组件名按全名匹配。结果的 `resolution` 字段给出定位结论。如果有多处设置向量参数的调用，可以根据候选补充参数名，例如“把 BP_ScaleProbe 里设置名为「Color」的向量参数的那段排整齐”。唯一且符合三节点布局的 `matched` 结果给出图名和三个 GUID。直接在完整回归配置上使用同一描述即可整理副本并运行 PIE。

```powershell
python -m mcps.ue_blueprint_regression --config path/to/layout.json --selection-request "把 BP_ScaleProbe 里给球体设置世界缩放的那段排整齐"
```

两个 MCP 工具也接受独立的 `selection_request` 参数。独立参数仅覆盖本次调用的配置选择。

默认输出父目录是系统临时目录下的 `TAAgentBlueprintRegression`。可用 `--output-dir` 指向原项目外的证据目录，相对路径以配置文件为基准。基线 PIE 通过后，工具才会整理副本。重开后按引脚核对整图连线，再整理一次并核对零移动，最后对照布局前后的游戏实测。标准输出为 JSON，退出码 0 表示通过，1 表示失败，2 表示未能验证。

在 Win64 UE 5.7.4 上，独立 `/Game` 蓝图资产（`.uasset`）使用 UE 原生包序列化器重存。持久关卡蓝图（`.umap`）使用 UE 原生导出的完整图定位目标节点，在副本中等长改写已有的 `int32` 坐标，并逐字节核对整包其余内容。地图写入目前验证的格式为未烹饪的单文件编辑器地图，包头版本为 `LegacyFileVersion=-8`、`FileVersionUE4=522`、`FileVersionUE5=1004`。遇到其他版本或缺少可定位的坐标字段时，结果为 `unverified`。

若本机引擎缺少项目可省略的插件模块，可在该次配置的 `disable_plugins` 数组中列出插件名。工具仅在这次独立启动的编辑器进程中应用该设置。每次运行的 `result.json` 都包含临时项目路径、各阶段的结论和证据路径。

---

### 从项目外查找 Niagara、转换成 UMG 并验证播放

`find_niagara_effects` 读取指定 `.uproject` 和项目插件中保存的资源，输出可复查的目录、原始缩略图、UMG 路径和 Niagara 控件名。传入 `project`、`query` 和项目以外的 `output_dir`。后续用 `search_niagara_catalog(catalog_path, query)` 即可搜索同一份目录。可传 `aliases` 记录团队的中文叫法。目录或资源包读取失败时，搜索会保留已找到的结果，未命中时返回 `incomplete`。旧索引缺少目录读取记录，重新扫描即可补齐。

`convert_niagara_to_ui` 接受完整的 `editor` 可执行文件路径、`project`、源 `system`、新控件的 `output_package` 和 `output_dir`。工具读取项目 UMG 实际保存的材质映射、同目录的 UI 材质或同母材质的现有实例。一个特效有多种外观时，用 `reference_widget` 和 `reference_control` 选择具体用法。可明确指定 `material_remap`。项目需要已有的 Niagara UI Renderer 运行模块和适配其资产版本的 UE 编辑器。

转换在独立资源副本中执行。交付目录 `deliverable/Content` 只包含新建的 UMG 和本次新建的 UI 材质实例，控件继续引用原 Niagara 系统。原项目路径冲突、GPU 模拟、不支持的渲染器、未能安全转译的参数和不可见的播放都会在报告中说明。默认用 Android Low 预览重新打开控件并进入 PIE，记录粒子数、画面变化和编辑器着色器统计。制作或播放日志出现蓝图错误时，报告保留原始诊断，本次结果无法通过验收。有同源 UMG 映射时，还会对比两组同步播放的 UI 帧。用 `size`、`duration`、`samples` 指定检查窗口，按特效设置 `max_particles`、`max_renderers`、`max_pixel_texture_samples` 或 `max_changed_fraction`。变化像素反映指定窗口的可见面积。帧耗和实际透明叠绘成本需要单独测量。

```powershell
python -m mcps.ue_niagara_ui find find-request.json
python -m mcps.ue_niagara_ui search path/to/catalog.json Storm
python -m mcps.ue_niagara_ui convert convert-request.json
```

## 技术参考主题

| 主题 | 用途 | 适用场景 |
|------|------|----------|
| **renderdoc** | GPU 捕获逆向分析 | 分析渲染技术、提取资产、复现效果 |
| **materials** | UE 材质系统操作 | 创建/修改材质、分析材质图 |
| **niagara** | Niagara 粒子系统 | 创建/优化粒子效果、Stateless 转换 |
| **lookdev** | 物理灯光与材质校准 | HDRI 处理、灯光匹配、材质校准 |

> 详细文档见 `docs/reference/`

---

## 初始化

### 环境要求

| 依赖 | 版本 |
|------|------|
| Python | 3.10+，Windows 双击安装可自动准备 |
| RenderDoc | 1.20+ |
| Unreal Engine | 5.3+ (推荐 5.7) |

### 首次设置

```bash
# 仅准备本地环境和配置文件
powershell -ExecutionPolicy Bypass -File .\tools\setup_local.ps1

# 同时测试服务并连接本机的 AI 客户端，与双击安装TAAgent.bat 相同
powershell -ExecutionPolicy Bypass -File .\tools\setup_local.ps1 -ConnectClients
```

这会在 `.taagent-local/` 下创建本地虚拟环境、缓存、IPC 目录和 MCP 配置，不污染系统 Python 与系统级配置。

### MCP 配置

任意支持自定义 MCP Server 的客户端都可以使用下面的配置结构：

```json
{
  "mcpServers": {
    "renderdoc": {
      "command": "python",
      "args": ["-m", "mcp_server.server"],
      "cwd": "D:/ABSOLUTE/PATH/TO/TAAgent/mcps/renderdoc_mcp"
    },
    "unreal-render": {
      "command": "python",
      "args": ["server.py"],
      "cwd": "D:/ABSOLUTE/PATH/TO/TAAgent/mcps/unreal_render_mcp"
    }
  }
}
```

也可以直接运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\tools\generate_local_mcp_config.ps1
```

它会基于当前仓库路径生成本地可用的 MCP 配置，输出到 `.taagent-local/config/mcp_config.local.json`。

### 开发提醒

| 修改了... | 需要操作 |
|-----------|----------|
| MCP 服务器代码 | `Ctrl+Shift+P` → `Reload Window` |
| UE 插件代码 | 重新编译 UE 项目 |
| RenderDoc 扩展 | 重启 RenderDoc |

---

## 编译

```bash
# Windows 推荐入口
TAAgent.bat

# 或直接运行 tools/ 下的 PowerShell 脚本：
# tools/setup_local.ps1
# tools/open_renderdoc_local.ps1
# tools/trigger_renderdoc_live_capture.ps1
# tools/start_renderdoc_mcp.ps1
# tools/start_unreal_mcp.ps1
```

---

## 许可证

MIT License
