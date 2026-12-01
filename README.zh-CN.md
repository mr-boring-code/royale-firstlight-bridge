# Royale FirstLight Bridge

简体中文 · [English](README.md)

在 Windows 上通过 BuildABot 的本地网页界面运行 FirstLight General，支持 Android 12L 模拟器。程序通过 ADB `screencap` 读取游戏画面，再通过 BuildABot 的外部策略 API 执行出牌点击。

- 提交出牌后等待画面确认。确认失败后，换一个合法落点重试一次。
- 部队和建筑避开最底一排。首次读到已摧毁塔的血量为 0 时，模型可以继续运行。
- 保留 General 的 WAIT 策略和 `force_act` 规则。当圣水至少为 7、满足触发条件且连续 WAIT 2 秒时，模型会选择一张合法牌。我方公主塔正在掉血时，定向防守也可以提前让模型从能应对受压一路的牌和合法落点中选择。
- 玩家手动开始匹配和操作菜单。启动器识别到结算画面后会停止机器人。

## Windows 安装与启动

准备 Python 3.12、[uv](https://docs.astral.sh/uv/)、Git，以及可用 ADB 连接的 Android 12L 模拟器。把本仓库和 [FirstLight CR](https://github.com/Jaasssoooonnnnn/FirstLight_CR) 放在同一个上级目录下。策略服务需要 FirstLight 的 Python 环境和 General 模型权重，视觉桥接直接使用模拟器画面。

1. 在本仓库根目录安装 BuildABot 的依赖、ADB 和视觉识别模型，再复制配置模板。

   ```cmd
   uv sync --extra dev
   uv run python main.py install
   copy config.example.yaml config.yaml
   ```

2. 在 `config.yaml` 中把 `adb.device_serial` 改为模拟器的 ADB 序列号，并让 `bot.deck` 与游戏里装备的卡组一致。默认 `own_deck` 对应示例卡组。换卡组时，在 `bridge/config.json` 的 `own_deck` 里填写八张卡的 ID，顺序与 `bot.deck` 一致。可通过本地 API 的 `/api/meta` 查询卡牌 ID。
3. 在 FirstLight 自己的 `.venv` 里安装 Python 依赖。本项目使用 [FirstLight 提交 `4c82496`](https://github.com/Jaasssoooonnnnn/FirstLight_CR/commit/4c82496ad5af49a3c7ea2392f26ff7bac33d9707) 验证。使用与 GPU 兼容的 PyTorch 版本，或在 `bridge/config.json` 中设置 `"device": "cpu"`。从 [FirstLight 模型目录](https://github.com/Jaasssoooonnnnn/FirstLight_CR/tree/main/checkpoints) 获取 `checkpoints/General/checkpoint-step-00000460.pt`。
4. 如果当前 FirstLight 的 JSON 服务还没有把 `force_act` 传给策略会话，请在本仓库根目录应用 [FirstLight 兼容补丁](patches/firstlight/force-act-service.patch)。

   ```cmd
   git -C ..\FirstLight_CR apply ..\royale-firstlight-bridge\patches\firstlight\force-act-service.patch
   ```

   如果克隆时用了不同的文件夹名，将命令里的 `royale-firstlight-bridge` 改为实际目录名。
5. 在模拟器里打开游戏，再从 CMD 运行启动器。浏览器会打开本地界面 `http://127.0.0.1:8765/`。先点网页里的 **Start** 启用机器人，再去模拟器手动开始对局。网页里的 **Pause** 可暂停，**Stop** 可停止机器人。在 CMD 按 `Ctrl+C` 可以退出整个启动器。

   ```cmd
   Start-General.cmd
   ```

## 离线自检

```cmd
Start-General.cmd --check
uv run pytest tests/test_bridge.py tests/test_valid_tiles.py tests/test_screencap.py
```

`--check` 使用合成手牌加载 General，并检查网页界面启动时机器人处于停止状态。这个模式不连接模拟器。如果游戏客户端的结算画面布局不同，可以用 `tools/calibrate_screens.py` 和本机截图校准。校准结果保存在本地。

## 项目资料

- [桥接配置与行为说明](bridge/README.md)
- [BuildABot 上游文档与贡献者名单](UPSTREAM.md)
- [BuildABot MIT 许可证](LICENSE.md)
- [FirstLight 兼容补丁声明](patches/firstlight/NOTICE)

本项目基于 Peter Batchelor 和贡献者开发的 [BuildABot 2.0（提交 `e8daa01`）](https://github.com/Pbatch/ClashRoyaleBuildABot/commit/e8daa011b0bc991d1e0ff7f082fabd003bc24fff)。独立的 FirstLight CR 项目及其服务补丁采用 Apache 2.0 许可证。本项目与 Supercell 无关联。游戏 APK 和模型权重需另行获取。
