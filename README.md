# Moviemaker Flow Skills：純雲端 Google Flow 製片工作流（圖片・影片・聲音全由 Flow 生成）

> 本專案改作自「[山獅霸的多重宇宙（mathruffian-dot）](https://github.com/mathruffian-dot)」之純雲端 Google Flow 製片工作流（程式碼依 **MIT**、文件與技能文字依 **CC BY-NC 4.0** 授權保留出處），並升級了防切音、ASR 驗收與單次濾鏡無縫組裝管線。

本方案定位為**純雲端 Google Flow** 短劇／教學短片製片工作流：每支片 1–3 分鐘、16:9 或 9:16、24fps。劇本由 AI agent（Antigravity / Claude Code / Codex）協作，**所有圖片（角色定妝、首幀、封面）、影片與聲音（角色對白、旁白、環境音效）全部由 Google Flow（`flow.google.com`）透過官方 `chrome-devtools` MCP 雲端生成**；本版**已全面暫停本機 ComfyUI 與本機配音／換聲工具**，**不需要任何獨立顯示卡、不需下載影片/生圖模型權重**。

> 原專案的本人照片、本人克隆聲音、API 金鑰、第三方素材、角色定妝照都沒有放進來。

## 1. 這份是給誰的

| 項目 | 內容 |
|---|---|
| 帳號需求 | 已訂閱 **Google AI Pro**（每月 1,000+ Flow 點數）或 **Google AI Ultra** 的 Google 帳號 |
| 本機硬體 | **一般文書筆電即可**（Windows / macOS / Linux；不需獨立顯卡、不裝 ComfyUI、不跑本機 AI 模型） |
| 瀏覽器控制 | 官方 **Chrome DevTools MCP**（`chrome-devtools-mcp --autoConnect`），直接沿用專用 Chrome 設定檔的已登入狀態，不需安裝非官方擴充套件 |
| 模型建議 | 影片與原生聲音主力使用 **`Omni 1.2 Flash`** 或 **`Veo 3.1 - Lite`**；圖片使用 Flow 圖像模式（兩者皆務必鎖定 **`x 1`** 省點數） |

詳細操作：[flow/README.md](flow/README.md)、[docs/hardware.md](docs/hardware.md)、[AGENT_SETUP.md](AGENT_SETUP.md)

### 三分鐘上手（純 Google Flow 版，PowerShell）

```powershell
# 1. 安裝官方 Chrome DevTools MCP 設定（固定版本 1.15.0，預設不建 .bak 備份；--dry-run 只顯示新增條目）
python setup/install_chrome_devtools_mcp.py

# 2. 在你的 AI 用戶端刷新 MCP 伺服器，並在專用 Chrome 設定檔開啟：
#    chrome://inspect/#remote-debugging  → 勾選 Allow remote debugging for this browser instance
#    並登入 https://flow.google.com/

# 3. 設定環境變數（cmd.exe 可直接執行 configs\profile.cmd）、檢查分鏡台詞字數（4 秒鏡建議 ≤ 8 字）
$env:VIDEO_BACKEND = "flow"; $env:IMAGE_BACKEND = "flow"; $env:AUDIO_BACKEND = "flow"; $env:LOCAL_COMFYUI = "paused"
python flow/flow_stage.py check-lines pipeline/template_flow/shots_example.json
```

> ⚠️ **授權與條款提醒**：本 repo 程式碼為 **MIT**、文件為 **CC BY-NC 4.0**。使用 **Google Flow** 須遵守 Google 服務條款，遇 reCAPTCHA 或登入驗證須由使用者親自操作，不得繞過。公開發布 AI 生成影片與圖像時，請依平台規範標示為 AI 生成內容。

## 2. 流程一覽

```
選題 → 劇本 ─✅─→ Flow 生圖（角色定妝／首幀，鎖定 x 1）─✅─→ Flow 生片＋原生聲音（對白／旁白／音效，鎖定 x 1）
     → 下載（1080p 已提升畫質）→ flow_stage.py collect 驗證歸檔
     → ffmpeg 純剪接組裝（1080p / 手機版 / -16 LUFS / 字幕）→ 審查與片尾 ─✅─→ Flow 封面＋YouTube 上架包
                                                                       ✅ = 人工驗收關卡
```

## 3. 目錄

```
README.md
AGENT_SETUP.md              ⭐ 給 AI agent 與使用者的極簡安裝手冊（僅 Chrome DevTools MCP + ffmpeg）
flow/
  README.md                 ⭐ Google Flow 純雲端規格、點數防呆與四大避坑指南
  flow_stage.py             ⭐ 首幀暫存（TEMP 限制繞開）、Downloads 歸檔驗證、4 秒台詞字數檢查
setup/
  install_chrome_devtools_mcp.py  一鍵註冊官方 chrome-devtools-mcp（自動 --autoConnect）
agent/
  CLAUDE.md範本.md          純 Google Flow 版專案規則範本
  skills/flow-video/        ⭐ Google Flow 純雲端拍片技能（圖片＋影片＋聲音全由 Flow 生成）
  skills/moviemaker-drama/  短劇編劇與分鏡檢查技能（已改作強化 4 秒鏡 ≤ 8 字規則）
  skills/upload-pack/       封面與 YouTube 上架包技能（封面改用 Flow 生圖）
  skills/codex-review/      外部審核副手技能
pipeline/
  template_flow/            ⭐ Flow 版 3 鏡範例分鏡（shots_example.json）與純 ffmpeg 組裝腳本（assemble_flow.py）
tools/                      純 CPU / ffmpeg / 品質審查工具（preflight、framecheck、stutter、blurcheck 等）
sfx/                        58 個 Freesound CC0 音效
templates/                  片尾範本與素材
configs/profile.cmd         純 Google Flow 版環境變數（LOCAL_COMFYUI=paused）
```

## 4. 四個實測經驗（動工前必讀）

1. **只用官方 `chrome-devtools-mcp --autoConnect`**：實測第三方 `google-flow-mcp`（v0.2.3）寫死舊網域與英文 UI 標籤，在繁體中文 `flow.google.com` 會卡死逾時；官方 `chrome-devtools` 數秒即可繼承專用 Chrome 登入態。
2. **上傳檔案一定要先中轉系統暫存目錄**：`chrome-devtools-mcp` 預設僅允許上傳 `os.tmpdir()`（`$env:TEMP`）或已設定 workspace roots 內的檔案，直接傳專案路徑會被擋 `Access denied`；一律先跑 `python flow/flow_stage.py stage <圖片>`（若首幀剛在同一個 Flow 專案生成，直接從媒體庫點選即可）。
3. **4 秒鏡台詞嚴格控制在 6–8 字（避開開頭前搖切尾音）**：`Omni 1.2 Flash` 4 秒鏡實際匯出約 **3.92 秒**，且開頭常有 1–1.5 秒動作前搖才開口，真正說話僅約 2.4 秒；建議 **≤ 8 字** 並在提示詞寫明**一開鏡立刻講話**，9 字以上請拆鏡或改用長秒數（JSON 標注 `"duration": 8`），開拍前跑 `flow_stage.py check-lines --strict`。
4. **收檔即驗音訊＋單次濾鏡無縫組裝**：每鏡下載 1080p 後以 `flow_stage.py collect --dialogue "..." --asr --strict-audio` 立即檢查末 0.25s 尾音與 Whisper 逐字完整性；最後由 `assemble_flow.py`（單次 `filter_complex concat`，支援 `--intro`/`--outro`）統一 1920×1080 @ 24fps CFR、字幕與 −16 LUFS 響度，消除傳統 `-f concat -c copy` 造成的時間洞與頓挫。

### 本版相較原專案之修改說明（依 CC BY-NC 4.0 標示）
- 將 `shanshiba-drama` 改名為 `moviemaker-drama`，強化 4 秒鏡台詞上限為 `6–8 字` 與「開鏡即講、不加長前搖」規則。
- 強化 `flow/flow_stage.py`：4 秒預設 `--max-chars 8`（支援依 JSON `duration` 動態計算）、新增末 0.25s `TAIL_HOT` 與 `faster-whisper` 逐字驗收（`collect --asr`、`audio-check`）。
- 重構 `pipeline/template_flow/assemble_flow.py`：改為單次 `-filter_complex concat`、幀對齊 `atrim/apad`、支援 `--intro`/`--outro` 字卡一次串接。

## 5. 授權

| 內容 | 授權 | 檔案 |
|---|---|---|
| 本 repo 程式碼（`*.py`、`*.cmd`、設定檔） | **MIT** | [LICENSE](LICENSE) |
| 本 repo 文件與素材（`*.md`、技能文字、範例圖） | **CC BY-NC 4.0** | [LICENSE-docs.md](LICENSE-docs.md) |
| 第三方工具與 CC0 音效 | 各自授權 | [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) |
