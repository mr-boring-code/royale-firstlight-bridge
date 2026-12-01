# Royale FirstLight Bridge

[简体中文](README.zh-CN.md) · English

Run FirstLight General on Windows with an Android 12L emulator. The desktop launcher shows the live game feed, status, and deck. The BuildABot local web UI is also available.

- Keeps card submissions pending until the screen confirms a play, with one alternate-tile retry after a confirmed failure.
- Excludes the back row from troop and building deployment and keeps the model running when a destroyed tower is first read at zero HP.
- Keeps General's normal WAIT policy and the 7-elixir, 2-second `force_act` rule. An early defense decision can use eligible cards and legal tiles in a lane where a friendly princess tower is taking damage.
- Leaves matchmaking and menu clicks to the player. The launcher stops the bot when it recognizes the results screen.

## Windows player quick start

1. Extract the entire Windows x64 player ZIP to a writable folder. Double-click **General.exe**. On MuMu, start an **Android 12L (SDK 32)** instance with ADB enabled, then open Clash Royale.
2. The Chinese setup panel checks the vision models, FirstLight environment and General weights, policy compatibility, actual inference, and the game connection. If prompted, download the vision models with **下载识别模型** or select an existing models folder with **使用已有识别模型**. The installer reuses a neighboring `FirstLight_CR` or a folder you select with **选择 FirstLight 文件夹**. **下载或安装 FirstLight** asks before downloading fixed source, weights, and private Python packages. Select **CPU** and click **重试检查** if CUDA inference fails.
3. If several suitable MuMu instances are running, choose by name, Android version and ADB address and click **连接所选实例**. On the game's **Decks** tab, scroll to the top so all eight cards are visible. Click **读取游戏卡组**, check their order, and confirm.
4. Return to the lobby and wait for **已就绪，去游戏里点 Battle**. If a new button style is unrecognized, click **我已在大厅，校准 Battle 按钮**, check the outlined button in the preview, and confirm. The app checks another screen before saving its local button sample.
5. Click **Battle** yourself. General stops at settlement and keeps the final view. Return to the lobby and click **准备下一局** before starting another match. Later launches reuse the saved settings and deck. General can open the saved MuMu instance and game, then verifies the connection again.

The package contains the desktop Python runtime. FirstLight's policy environment uses its own Windows Python environment and does not require the offline Android engine or JDK/NDK. The source ZIP and the local web entry point remain available for developers. Build the player ZIP on Windows from a locked Python 3.12 environment with `python -m tools.build_windows_player <output.zip>`.

## Windows setup

Use Python 3.12, [uv](https://docs.astral.sh/uv/), Git, and an Android 12L emulator reachable by ADB. Keep this checkout beside [FirstLight CR](https://github.com/Jaasssoooonnnnn/FirstLight_CR). The policy service only needs FirstLight's Python environment and General checkpoint. The visual bridge does not use FirstLight's offline Android engine.

Source builds require Rust 1.82 or newer and a native linker. Run `uv run python -m tools.build_scheduler` before starting from source or running tests, and rebuild after changing the Rust scheduler. The Windows player ZIP includes the compiled module.

1. Set up the BuildABot environment, ADB, and detector weights from this repository root.

   ```cmd
   uv sync --extra dev
   uv run python main.py install
   copy config.example.yaml config.yaml
   ```

2. Set `adb.device_serial` in `config.yaml` to the emulator's ADB serial. The desktop launcher uses `bot.deck` as its initial deck until you save one in the window.
3. Install FirstLight's Python dependencies in its own `.venv`. This integration was tested with [FirstLight commit `4c82496`](https://github.com/Jaasssoooonnnnn/FirstLight_CR/commit/4c82496ad5af49a3c7ea2392f26ff7bac33d9707). Use a PyTorch build compatible with your GPU or set `"device": "cpu"` in `bridge/config.json`. Obtain `checkpoints/General/checkpoint-step-00000460.pt` from the [FirstLight checkpoint directory](https://github.com/Jaasssoooonnnnn/FirstLight_CR/tree/main/checkpoints).
4. Apply the included [FirstLight service compatibility patch](patches/firstlight/force-act-service.patch) if your FirstLight checkout does not already pass `force_act` from the JSON service to the policy session. Run this from the bridge repository root.

   ```cmd
   git -C ..\FirstLight_CR apply ..\royale-firstlight-bridge\patches\firstlight\force-act-service.patch
   ```

   Adjust the bridge folder name in that command if you cloned it under a different name.
5. Double-click **`Start-General-Desktop.vbs`**. The launcher connects to the configured ADB serial and can start the MuMu instance with that address. After **「已就绪，去游戏里点 Battle」** appears, start the match manually in the game. The window has **Stop General** and **Exit** controls and holds the final frame when it detects the results screen.

## Switch decks from the desktop window

In the game, open **Decks**, scroll to the top, and leave all eight cards visible. Click **读取游戏卡组** (Read game deck) in the desktop window, review the order, and confirm. The launcher reads the page again before applying the deck and asks you to reread it if the cards changed. The clipboard import option also works. Both paths use one ordered deck for BuildABot and FirstLight and save it locally under `debug/general-desktop/`.

Screen reading expects the supported four-column, two-row Decks layout, normal card forms, and the default Princess Tower. Review the preview before applying it. For a different page layout, use the share-link import. Use `tools/calibrate_screens.py` if your game's lobby or results screen needs calibration.

## Browser launcher

Run `Start-General.cmd` and click **Start** at `http://127.0.0.1:8765/`. For this entry point, keep `bot.deck` in `config.yaml` and `own_deck` in `bridge/config.json` in the same order. The local API exposes card IDs at `/api/meta`.

## Verify without a game

```cmd
Start-General.cmd --check
uv run python -m tools.general_desktop --check
uv run pytest tests/test_bridge.py tests/test_valid_tiles.py tests/test_screencap.py
```

Both checks run General against a synthetic hand without connecting to the emulator. The desktop check also validates the saved deck. The browser check confirms that the web UI starts with the bot stopped.

## Project notes

- [Bridge configuration and behavior](bridge/README.md)
- [Original BuildABot documentation and contributor credits](UPSTREAM.md)
- [BuildABot MIT license](LICENSE.md)
- [FirstLight compatibility patch notices](patches/firstlight/NOTICE)

Based on [BuildABot 2.0 at `e8daa01`](https://github.com/Pbatch/ClashRoyaleBuildABot/commit/e8daa011b0bc991d1e0ff7f082fabd003bc24fff) by Peter Batchelor and contributors. The separate FirstLight CR project and the service patch use the Apache 2.0 license. This project is unaffiliated with Supercell. Game APKs and model weights are obtained separately.
