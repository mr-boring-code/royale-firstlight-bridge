# Royale FirstLight Bridge

简体中文 · [English](README.md)

在 Windows 上运行 FirstLight General，支持 Android 12L 模拟器。桌面启动器显示实时画面、状态和卡组，也可以使用 BuildABot 的本地网页界面。

- 提交出牌后等待画面确认。确认失败后，换一个合法落点重试一次。
- 部队和建筑避开最底一排。首次读到已摧毁塔的血量为 0 时，模型可以继续运行。
- 保留 General 的 WAIT 策略和 `force_act` 规则。当圣水至少为 7、满足触发条件且连续 WAIT 2 秒时，模型会选择一张合法牌。我方公主塔正在掉血时，定向防守也可以提前让模型从能应对受压一路的牌和合法落点中选择。
- 玩家手动开始匹配和操作菜单。启动器识别到结算画面后会停止机器人。

## Windows 玩家版快速入门

1. 将 Windows x64 玩家版 ZIP **全部解压**到可写目录，双击 **General.exe**。在 MuMu 打开 **Android 12L（SDK 32）** 实例、启用 ADB，并打开皇室战争。
2. 启动检查会逐项显示画面识别、FirstLight 和权重、策略兼容、实际推理与连接结果。需要模型时点 **下载识别模型**，也可点 **使用已有识别模型** 选择完整的模型目录。向导会查找同级 `FirstLight_CR`，也可以点 **选择 FirstLight 文件夹**。点 **下载或安装 FirstLight** 时会先说明来源与安装范围。CUDA 推理失败时，选择 **CPU**，再点 **重试检查**。
3. 有多个可用的 MuMu 实例时，按名称、Android 版本和 ADB 地址选择，点 **连接所选实例**。第一次使用，在游戏的 **卡组（Decks）** 页回到顶部，让八张牌完整显示。点 **读取游戏卡组**，核对顺序并确认。
4. 回到大厅，等窗口显示 **已就绪，去游戏里点 Battle**。如果大厅按钮样式未被识别，点 **我已在大厅，校准 Battle 按钮**，核对截图预览中的白框再确认。向导会重新取图，确认按钮特征后才保存。
5. 在游戏里手动点 **Battle**。结算后窗口保留最后画面。回到大厅，想再玩时点 **准备下一局**。以后双击会使用保存的设置与出战卡组，按需打开已选的 MuMu 实例和游戏，并重新检查连接。

玩家包附带桌面 Python。FirstLight 只使用它的策略所需环境，无需离线 Android 引擎、JDK 或 NDK。源码 ZIP 与本地网页入口供开发者使用。可在 Windows 使用锁定的 Python 3.12 环境运行 `python -m tools.build_windows_player <output.zip>` 构建玩家包。

## Windows 安装与启动

准备 Python 3.12、[uv](https://docs.astral.sh/uv/)、Git，以及可用 ADB 连接的 Android 12L 模拟器。把本仓库和 [FirstLight CR](https://github.com/Jaasssoooonnnnn/FirstLight_CR) 放在同一个上级目录下。策略服务需要 FirstLight 的 Python 环境和 General 模型权重，视觉桥接直接使用模拟器画面。

源码开发还需要 Rust 1.82 或更高版本和本机链接工具。首次运行、运行测试或修改 Rust 调度代码后，先执行 `uv run python -m tools.build_scheduler`。Windows 玩家 ZIP 已附带编译好的调度模块。

1. 在本仓库根目录安装 BuildABot 的依赖、ADB 和视觉识别模型，再复制配置模板。

   ```cmd
   uv sync --extra dev
   uv run python main.py install
   copy config.example.yaml config.yaml
   ```

2. 在 `config.yaml` 中把 `adb.device_serial` 改为模拟器的实际 ADB 序列号。桌面版首次读取 `bot.deck` 作为默认卡组，也可以从窗口读取并保存游戏卡组。
3. 在 FirstLight 自己的 `.venv` 里安装 Python 依赖。本项目使用 [FirstLight 提交 `4c82496`](https://github.com/Jaasssoooonnnnn/FirstLight_CR/commit/4c82496ad5af49a3c7ea2392f26ff7bac33d9707) 验证。使用与 GPU 兼容的 PyTorch 版本，或在 `bridge/config.json` 中设置 `"device": "cpu"`。从 [FirstLight 模型目录](https://github.com/Jaasssoooonnnnn/FirstLight_CR/tree/main/checkpoints) 获取 `checkpoints/General/checkpoint-step-00000460.pt`。
4. 如果当前 FirstLight 的 JSON 服务还没有把 `force_act` 传给策略会话，请在本仓库根目录应用 [FirstLight 兼容补丁](patches/firstlight/force-act-service.patch)。

   ```cmd
   git -C ..\FirstLight_CR apply ..\royale-firstlight-bridge\patches\firstlight\force-act-service.patch
   ```

   如果克隆时用了不同的文件夹名，将命令里的 `royale-firstlight-bridge` 改为实际目录名。
5. 双击 **`Start-General-Desktop.vbs`** 打开桌面窗口。启动器会按配置的 ADB 地址连接模拟器，并可启动地址匹配的 MuMu 实例。看到 **「已就绪，去游戏里点 Battle」** 后，再在游戏里手动开始。窗口提供 **「停止 General」** 与 **「退出」**，识别到结算后会停止并保留画面。

## 在桌面窗口换卡组

在模拟器里打开游戏的 **卡组（Decks）** 页，回到顶部并完整显示八张牌。点桌面窗口的 **「读取游戏卡组」**，核对顺序后确认。确认时会复读画面，如果卡组已变更，窗口会请你重新读取。也可以使用 **「从剪贴板导入」**。两种方式都按相同顺序更新 BuildABot 和 FirstLight。桌面记录存放在本机的 `debug/general-desktop/`。

读取画面目前按当前客户端的四列两行卡组页布局识别八张普通卡，塔兵仅支持默认公主塔。请核对预览中的卡牌和顺序。游戏页使用不同布局时，可使用分享链接导入。大厅或结算识别需要校准时，可使用 `tools/calibrate_screens.py`。

## 网页启动器

运行 `Start-General.cmd`，打开 `http://127.0.0.1:8765/` 后点 **Start**。此入口使用 `config.yaml` 的 `bot.deck` 与 `bridge/config.json` 的 `own_deck`，两者必须始终同顺序。可通过本地 API 的 `/api/meta` 查询卡牌 ID。

## 离线自检

```cmd
Start-General.cmd --check
uv run python -m tools.general_desktop --check
uv run pytest tests/test_bridge.py tests/test_valid_tiles.py tests/test_screencap.py
```

两个自检都用合成手牌验证 General 推理，无需连接模拟器。桌面自检还会验证已保存的卡组，网页自检会确认网页界面启动时机器人处于停止状态。

## 项目资料

- [桥接配置与行为说明](bridge/README.md)
- [BuildABot 上游文档与贡献者名单](UPSTREAM.md)
- [BuildABot MIT 许可证](LICENSE.md)
- [FirstLight 兼容补丁声明](patches/firstlight/NOTICE)

本项目基于 Peter Batchelor 和贡献者开发的 [BuildABot 2.0（提交 `e8daa01`）](https://github.com/Pbatch/ClashRoyaleBuildABot/commit/e8daa011b0bc991d1e0ff7f082fabd003bc24fff)。独立的 FirstLight CR 项目及其服务补丁采用 Apache 2.0 许可证。本项目与 Supercell 无关联。游戏 APK 和模型权重需另行获取。
