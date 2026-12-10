---
name: flow-video
description: 使用官方 chrome-devtools MCP 操作 Google Flow（flow.google.com）生成短片所需的所有圖片（定妝、首幀、封面）、影片與原生聲音（對白、旁白、音效），並以 ffmpeg 剪接成片。本版已全面暫停本機 ComfyUI 與本機配音／換聲工具。
---

# flow-video：純雲端 Google Flow 拍片技能（圖片・影片・聲音全由 Flow 生成）

> **模式鎖定**：本技能全面使用 **Google Flow（`https://flow.google.com/`）** 生成**圖片（首幀／定妝／封面）、影片與原生聲音（對白／旁白／音效）**。
> **已暫停所有本機 ComfyUI、Ming-3.0-TTS、cosy_vc / BreezyVoice、Qwen-Image、MiniMax H3 等本機生成工具**，切勿在本流程中啟動或呼叫 ComfyUI。

---

## 0. 安全與點數紅線（必守）

1. **未獲得使用者明確授權扣點前，絕不點擊「核准」或「一律核准」**；送件前依 Flow 介面即時顯示預估點數並回報使用者。
2. **遇 reCAPTCHA／帳號驗證／風控提示（`unusual activity`）立刻停手**：請使用者在專用 Chrome 視窗親自完成，嚴禁嘗試任何繞過動作。
3. **循序低併發送件**：一次送 1 張圖或 1 鏡影片，等生成完並確認／下載後，再送下一項；嚴禁多執行緒併發。
4. **圖片與影片皆鎖定 `x 1`**：Flow 圖像模式預設可能是 `x 2`（甚至 `x 4`），每次切換圖像或影片模式時都務必確認「生成結果數量」鎖定為 **`x 1`**，避免多扣點數。

---

## 1. 連線與工作區確認

1. 呼叫 `chrome-devtools` `list_pages` 確認是否連上 Chrome。
   - 若找不到 `DevToolsActivePort` 或逾時：請使用者開啟專用 Chrome 設定檔，前往 `chrome://inspect/#remote-debugging` 勾選 **`Allow remote debugging for this browser instance`**，並在出現提示時點擊「允許」。
2. 找到或開啟 `https://flow.google.com/`（或既有的 `/project/<uuid>` 分頁），用 `take_snapshot` 確認已登入且進入 Flow 工作區。
3. 展開垂直選單（Angular CDK Overlay）後若擋住其他按鈕，按 `Escape`（`press_key`）或點面板關閉鈕收起再操作。

---

## 2. 第一階段：使用 Google Flow 生成圖片（角色定妝／場景母版／首幀／封面）

1. 在 Flow 提示詞面板切換至**圖像模式**（如 `Nano Banana 2.1` / Flow 圖像模型）。
2. 點開設定確認：
   - 顯示比例：`16:9`（橫式）或 `9:16`（直式）
   - 生成結果數量：強制鎖定 **`x 1`**（非常重要，預設常為 `x 2`）
   - 生成前需確認：`一律`
3. **建立角色與場景一致性**：
   - 先生成主角定妝照與關鍵場景母版。
   - 生成後續鏡頭首幀時，直接在專案媒體庫選取先前產出的角色定妝／場景圖片作為參考圖（或用 `python flow/flow_stage.py stage <本地圖片>` 中轉至系統暫存目錄後透過 `upload_file` 上傳），再填寫首幀描述。
   - 動作鏡的首幀只畫「動作開始前」的單一姿勢，避免畫面被切分成上下／左右兩格。
4. 點擊生成，取得使用者授權後點單次「**核准**」。
5. 生成完成後於右側／清單人工或截圖確認畫質、手腳與文字（避免亂碼字）；確認可用後即可直接在專案媒體庫留存給下一階段使用，或下載保存至 `first/<shot_id>.png`。

---

## 3. 第二階段：使用 Google Flow 生成影片與原生聲音（對白・旁白・音效）

1. 在 Flow 提示詞面板切換至**影片模式**，點開設定鎖定：
   - 模型：`Omni 1.2 Flash`（預設）或 `Veo 3.1 - Lite`
   - 顯示比例：與首幀一致（`16:9` 或 `9:16`）
   - 生成結果數量：強制鎖定 **`x 1`**
   - 生成前需確認：`一律`
2. **掛載首幀圖片**：
   - 若首幀已在同一個 Flow 專案媒體庫中：點「在提示詞輸入框新增素材」→ 點選該張首幀圖 →「新增至提示詞」。
   - 若首幀在本機檔案：先執行中轉避免 `chrome-devtools-mcp` 路徑限制：
     ```powershell
     python flow/flow_stage.py stage <首幀路徑>
     ```
     對「上傳媒體」呼叫 `upload_file` 傳入暫存路徑，`take_snapshot` 確認進度到達 `100%`。
   - **選圖防呆**：當專案媒體庫已有舊圖時，新圖上傳完右側預覽仍可能停在舊圖；**務必先在素材清單顯式點擊剛上傳的新檔名確認選取，再點「新增至提示詞」**。
3. **檢查台詞長度（防 4 秒切音）**：
   - `Omni 1.2 Flash` 預設 4 秒實際匯出約 **3.92 秒**，且開頭常有 **1.0–1.5 秒動作前搖才開口**，真正留給台詞的時間僅約 **2.4 秒**。
   - **4 秒鏡嚴格控制在 6–8 個中文字以內**；若一句一定要講 **9 字以上**，請拆成兩鏡，或在 Flow 設定改選 **6–8 秒** 並在 `shots.json` 加上 `"duration": 8`。送件前務必執行：
     ```powershell
     python flow/flow_stage.py check-lines <shots.json> --strict
     ```
4. **撰寫含原生聲音的提示詞（`fill`）**：
   - 明確寫出：`Create 1 video (16:9, Omni 1.2 Flash, 4 seconds) using the attached image as the starting frame:`＋鏡頭景別與動作＋聲音指示＋限制句 `no new people appear, no extra text, no cuts`。
   - **禁止在 4 秒鏡寫「先猶豫／先大動作／先結巴 1 秒再開口」**：要求角色**一開鏡立刻開口說話**並邊說邊做動作，句末預留 0.3–0.5 秒呼吸收尾，避免撞牆切斷尾音。
   - **露嘴對白**：寫清楚台灣口音國語、說話情緒、說完微停閉嘴，例：`Immediately speaks cheerfully in natural Taiwanese Mandarin while gesturing gently: 「這題其實超簡單！」 then holds a warm calm smile.`
   - **旁白／不露嘴鏡頭**：若本鏡不露臉但需要聲音，直接在提示詞指定由 Flow 生成乾淨旁白與環境音，例：`From the first beat, an off-screen Taiwanese Mandarin narrator speaks calmly and clearly: 「拆成三步就看懂。」 Subtle classroom chalk sound and ambient room tone, nobody on screen speaks.`
   - **純音效空景**：明確描述環境聲與動作音，並註明 `no spoken dialogue`。
   - **鏡頭尾韻與銜接動作（防切換生硬）**：不要讓角色一講完瞬間僵住成靜止蠟像，在句末加入自然的微動態延伸（如 `soft subtle breathing and slow ambient camera push-in`），且同場景接鏡善用編輯器的「**儲存影格**」存下上一鏡末幀當下一鏡首幀，或運用 Flow 首尾雙影格做動作連戲。
5. 點擊生成；看到「要開始生成這 1 部影片嗎？這會消耗 X 點。」且已獲使用者授權時，點單次「**核准**」（不點「一律核准」）。
6. 以 `schedule`（每次 30–45 秒，**禁止使用 shell sleep**）等待生成完成，看到「在編輯器中開啟影片」後點進編輯器。
7. 點「下載媒體」→ 選 **`1080p 已提升畫質`**（需逐鏡串行下載，不可同時升畫質；無反應時可用 `list_network_requests(resourceTypes=["media"])` 檢查網路串流）。
8. 歸檔並**當場驗收音訊與尾音是否被切斷**（確認視訊、音訊、末 0.25s 尾音無截斷與 Whisper 逐字完整）：
   ```powershell
   python flow/flow_stage.py collect --file "$env:USERPROFILE\Downloads\<剛下載的檔名>.mp4" --out <鏡頭資料夾>/flow_raw.mp4 --dialogue "<本鏡台詞>" --asr --strict-audio
   python flow/flow_stage.py clean
   ```
   全部收齊後亦可一次總檢：`python flow/flow_stage.py audio-check <shots.json> --work-dir <work_dir> --asr --strict`。
9. 若該鏡台詞被切斷（`TAIL_HOT` / `ASR_TRUNCATED` / `ASR_AT_WALL`）、念錯或出現多餘人物／變形，立即重抽該鏡（可精簡台詞為 ≤8 字、改「開鏡即講」、或改長秒數），**不使用本機 ComfyUI / cosy_vc / Ming-3.0-TTS 重配**。

---

## 4. 第三階段：純 `ffmpeg` 單次濾鏡組裝、流暢轉場與自審

1. 所有鏡頭歸檔為 `<work_dir>/<shot_id>/flow_raw.mp4` 後，執行純 `ffmpeg` 組裝（**單次濾鏡無縫串接＋智能平滑轉場**）：
   - 預設啟用 `--transition-mode auto`：自動比對相鄰鏡頭跨場明暗色差與 `shots.json` 欄位（可選 `"scene"`、`"transition"`：`cut`／`dissolve`／`fadeblack`／`smoothleft` 等、`"transition_sec"`），**跨場自動 `fadeblack` 漸黑消弭閃白衝擊、同場自動安全 `dissolve`（0.25s）＋音訊 `acrossfade` 消弭底噪斷層**，且以語音活性窗口保護對白絕不被吃字，並於轉場重疊區間自動避開字幕重影。
   - **依劇情分段背景音樂（BGM Cue Sheet）與自動壓低混音（防一曲到底單調、防蓋過對白）**：
     - 建議依劇本情緒段落規劃 **2–4 段不同氛圍的聲音**（例如：懸疑夜戲 → 輕快喜劇 → 急迫危機 → 刻意靜音留白／低沉尾韻），以 `media-use`（已登入 HyperFrames / HeyGen 免費音樂庫）分別依段落情緒取曲（記得每用一次同一語句提醒使用者使用紀錄）：
       `npx hyperframes media-use resolve --type bgm --intent "<段落氛圍英文關鍵詞>" --project <專案目錄> --json`
       另存至 `<片>/audio/bgm_cue1.wav`、`bgm_cue2.wav`…；短促情緒過場（如震動、警訊、反轉留白）也可直接配 `"file": "none"` 做純環境靜音停拍。
     - 於 `shots.json` 頂層寫入 **`"bgm_cues"`** 陣列（推薦用鏡號區間 `"from_shot"`／`"to_shot"`，由 `assemble_flow.py` 自動對齊 `xfade` 後的真實時間碼；亦可填 `"start"`／`"end"` 秒數、`"vol"`、`"crossfade"` 預設 `1.2s` 與 `"mood"` 備註）：
       ```json
       "bgm_vol": 0.22,
       "bgm_cues": [
         {"from_shot": "INTRO", "to_shot": "S04", "file": "audio/cue1_mystery.wav", "vol": 0.20, "mood": "深夜懸疑"},
         {"from_shot": "S05",   "to_shot": "S10", "file": "audio/cue2_comedy.wav",  "vol": 0.22, "crossfade": 1.2, "mood": "校園輕喜劇"},
         {"from_shot": "S11",   "to_shot": "S12", "file": "none", "mood": "關鍵驚呼前靜音留白"},
         {"from_shot": "S13",   "to_shot": "S17", "file": "audio/cue3_omen.wav",    "vol": 0.24, "mood": "預兆收尾"}
       ]
       ```
       （單首背景音樂仍相容頂層 `"bgm": "audio/bgm.wav"` 或 `--bgm <路徑>`。）
     - `assemble_flow.py` 會依各段起訖自動無縫 `acrossfade` 循環、各段交界以 `crossfade` 平滑漸變（接 `"none"` 留白時各自淡出淡入）、對齊基準響度並微挖人聲頻段（`highpass 70Hz`＋`2.2 kHz -3 dB`）、以前景原音作 **`sidechaincompress` 自動壓低（開口自動退讓約 5–7 dB，靜默與過場自然回升）**，最後再統一收至 `−16 LUFS`；片頭 `0.6s` 淡入、片尾 `2.2s` 淡出。
   - 若刻意需要純硬切節奏，可加上 `--transition-mode none` 或於特定鏡寫 `"transition": "cut"`；若要停用 `shots.json` 內的全部背景音樂（含 `bgm_cues`）可傳 `--bgm none`。
   ```powershell
   python pipeline/template_flow/assemble_flow.py <shots.json> --work-dir <work_dir> --out-dir <out_dir> [--intro <片頭圖或片> --outro <片尾圖或片>] [--bgm <bgm檔>]
   ```
2. 對**單鏡原始檔**與**最終實際交付的 1080p 成片（含片頭尾）**執行完整自審：
   ```powershell
   python tools/stutter.py check <work_dir>/S01/flow_raw.mp4 ...   # 逐鏡檢查（stutter.py 只適用無剪接單鏡）
   tools\preflight.cmd check <out_dir>\<最終成片>_1080p.mp4          # 含規格、-16 LUFS、跳過剪接點的頓挫篩檢
   ```
   並逐格檢視 `review_1fps.jpg` 與開聲實播確認畫面、尾音緩衝、字幕同步無誤後再交片。

## 5. 實戰踩雷速查（完整版見 `docs/08_實戰踩雷_短劇四集.md`）

- **特殊肢體數量的生物**（四角鹿等）：寫出結構（左右各兩根、一高一低），掛正面清楚的定妝圖；用正面或斜前方，不用純側面。首幀逐隻數過才送影片，影片抽格再數一次。
- **台詞**：長鏡短句寫 `says it exactly once, then closes his mouth`；生僻字念錯就改用字，不靠重生。
- **內容政策**被擋會退點：改成平實的動作描述再送。
- **chrome-devtools 全部逾時**：請使用者按「允許遠端偵錯」或重開 Chrome。
- **1080p 下載**要 60–80 秒；先查 Downloads 的修改時間再判定失敗。
- **秒數滑桿**：`input[type=range]` 值＝秒數−3。
- **配樂**：取曲後先量平均音量，太小聲的換曲或單段調高 `vol`。
