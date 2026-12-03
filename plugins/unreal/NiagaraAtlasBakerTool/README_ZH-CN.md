# Niagara Atlas Baker Tool

一个独立的 Unreal Editor 插件，给美术直接使用。

它的目标很单一：

- 选择一个 `Niagara System`
- 设置单帧分辨率和 atlas 布局/时间参数
- 点击 `Bake Atlas`
- 直接输出一张带透明度的 atlas PNG
- 可选地自动导入为 Unreal `Texture2D` 资产并自动打开查看

这个插件不依赖：

- TAAgent MCP
- Python
- Pillow
- 外部安装器
- 系统环境变量

它只在 Unreal Editor 内工作，删除插件目录即可完整卸载。

## 安装

### 美术使用：Launcher 引擎预编译包

使用与自己的引擎版本、平台对应的预编译包，例如 `Launcher UE 5.7.4 / Win64`。源码引擎项目里的 DLL 不应直接分发给 Launcher 引擎用户，即使显示的版本号相同，构建标识和二进制也可能不兼容。

1. 关闭 Unreal Editor。已有旧插件时，先把整个旧目录移到项目之外备份，避免混用旧 DLL。
2. 将分发包中的 `NiagaraAtlasBakerTool` 文件夹复制到：

`<YourProject>/Plugins/NiagaraAtlasBakerTool`

3. 确认 `.uplugin` 直接位于上述目录，且保留包内 `Binaries`、`Intermediate`、`Source` 等文件夹。
4. 使用对应版本的引擎打开项目；必要时在插件管理器中启用插件并重启。
5. 进入 `Window -> Niagara Atlas Baker`。

使用匹配的预编译包无需在美术电脑上编译本插件。如果仍提示模块缺失或版本不同，请检查引擎版本、是否混入旧文件，以及项目和引擎目录中是否装了两份插件。项目中的其他 C++ 模块和插件仍需各自匹配该引擎。

### 开发者：从源码制作分发包

本仓库目录是插件源码，需要由装有 Visual Studio C++ 工具链和 Windows SDK 的电脑编译。Launcher 引擎同样可以编译这个插件，无需编译整个引擎。

使用目标版本的引擎运行以下 PowerShell 命令，替换示例路径：

```powershell
& 'D:\Epic\Engine\UE_5.7\Engine\Build\BatchFiles\RunUAT.bat' BuildPlugin `
  '-Plugin=D:\TAAgent\plugins\unreal\NiagaraAtlasBakerTool\NiagaraAtlasBakerTool.uplugin' `
  '-Package=D:\PluginPackages\NiagaraAtlasBakerTool-Launcher-5.7.4-Win64' `
  -HostPlatforms=Win64 -NoTargetPlatforms -Unattended -UTF8Output
```

`-Package` 必须使用专用的新输出目录；BuildPlugin 会清空已存在的输出目录，不能指向源码、项目或引擎目录。插件仅含 Editor 模块，因此只构建 Win64 编辑器模块。

将成功生成的整个输出目录作为插件分发，安装时将文件夹命名为 `NiagaraAtlasBakerTool`。不要只复制 DLL，也不要手动修改 `.modules` 的 BuildId 来绕过兼容性检查。不同引擎版本或自定义引擎构建应分别编译和验证。

## 使用

1. 在 Content Browser 选中一个 `Niagara System`，或者先打开该 Niagara。
2. 打开 `Window -> Niagara Atlas Baker`。
3. 点击 `Use Selected/Open Niagara`，自动带入当前 Niagara。
4. 如果你需要调整 atlas 里特效的放大缩小、取景范围或构图，不是在这个窗口里直接拖，而是点 `Open Niagara Editor`，到 Niagara 原生 Baker 预览里调整相机/缩放。
5. 回到这个窗口，设置：
   - `FrameWidth / FrameHeight`
   - 是否沿用 Niagara 自带 Baker 时间
   - 是否沿用 Niagara 自带 atlas 布局
   - 输出目录
   - 是否导入回项目
   - 导入资产路径和资产名
   - 如果要手动指定 `Import Destination Path`，必须先关闭 `Use Niagara Asset Folder`，否则仍然会导入到当前 Niagara 所在目录
   - `Import Optimization` 下的压缩模式、Mip 和 Streaming 策略
6. 点击 `Bake Atlas`。

完成后会得到：

- 一张 atlas PNG 文件
- 一个可直接在 UE 中打开查看的 `Texture2D` 资产（如果勾选导入）

## 默认行为

- 默认输出到源 Niagara 资产所在磁盘目录
- 默认导入到源 Niagara 资产所在 Unreal 目录
- 默认 atlas 资产名：`T_<NiagaraName>_Atlas`
- 默认 atlas 文件名：`<NiagaraName>_Atlas.png`
- 默认打开导入后的 atlas 贴图
- 导入后的 atlas 贴图默认使用 Texture Group = World（场景）
- 导入后的 atlas 贴图默认 X/Y Tiling Method = Wrap
- atlas 的取景、缩放和构图跟随 Niagara 原生 Baker 当前相机设置
- 默认使用平台压缩格式导入 atlas，并生成 mip、允许 streaming，整体行为更接近常规 DXT 风格贴图

## 覆盖同名 Atlas

- 如果目标路径下已经存在同名 atlas `Texture2D`，再次 Bake 时会原地更新该贴图内容和导入设置，不再先删除再重建。
- 这样可以避免编辑器里同名资产被删除后立刻重建时的包/对象冲突，降低覆盖同名 atlas 时的报错和崩溃风险。

## 导入优化

- `Compression Mode = Platform Default Compressed`：默认选项，优先走项目常规压缩链路，通常会得到接近 DXT5 的资源形态。
- `Compression Mode = High Quality BC7 (Desktop)`：桌面平台更高质量的压缩方案，显存占用和 DXT5 同级，但边缘和渐变通常更稳。
- `Compression Mode = Lossless BGRA8`：无损兜底模式，保留未压缩导入，适合排查压缩伪影或处理极端敏感的特效 atlas。
- `Generate Mipmaps`：开启后 atlas 会生成 mip，通常更省运行时显存，也能参与 streaming；如果远处出现帧串色，可以关掉再试。
- `Allow Texture Streaming`：仅在生成 mip 时生效，让 atlas 进入纹理流送池，减少常驻内存压力。

## 卸载

1. 关闭 Unreal Editor。
2. 删除项目里的：

`<YourProject>/Plugins/NiagaraAtlasBakerTool`

如果还想删掉生成内容，再手动删除：

- 生成的 atlas PNG
- 导入出的 atlas `Texture2D`

插件本身不会修改引擎，也不会往系统里安装任何东西。

## 说明

当前实现直接在插件内部完成：

- Niagara 预览渲染
- Beauty + Alpha 合成
- atlas 拼图
- PNG 导出
- `Texture2D` 资产导入

不会生成中间序列帧，不会依赖项目里的 Python 工具链。
