/* Modular VoxCPM2 Khmer + Smart Khmer TTS Upgrade for #voice-studio-modal */
(function () {
  "use strict";

  const _state = {
    engine: localStorage.getItem("vxc_engine") === "voxcpm2" ? "voxcpm2" : "edge",
    model: localStorage.getItem("vxc_model") || "ravuthz/VoxCPM2-khmer",
    preset: localStorage.getItem("vxc_preset") || "",
    steps: Number(localStorage.getItem("vxc_steps") || 8),
    normalizeKhmer: localStorage.getItem("vxc_norm_km") !== "0",
    workerOnline: false,
    workerUrl: "http://127.0.0.1:8790",
    loadedModel: "",
    presets: {
      news_anchor: { label: "📰 ព័ត៌មាន", style: "Clear, confident, articulate broadcast narrator, medium-steady pace, neutral studio tone" },
      storyteller: { label: "📖 និទានរឿង", style: "Warm, expressive, gentle storytelling voice, natural pauses, engaging tone" },
      short_reel: { label: "⚡ Reel/TikTok", style: "Energetic, youthful, crisp social media presenter, slightly faster upbeat pace" },
      teacher: { label: "🎓 គ្រូបង្រៀន", style: "Calm, patient, encouraging educator voice, clear pronunciation, measured pace" },
    },
    profiles: [],
    selectedProfileId: "",
    refBlob: null,
    refName: "",
    refPreviewUrl: "",
    lastSrtText: "",
    lastSrtForText: "",
  };

  let _initialized = false;
  let _origOpenVoiceStudio = null;
  let _origSpeakAll = null;
  let _origExportAudio = null;
  let _origFetchAudio = null;
  let _origRenderRecClips = null;

  function _esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function _alert(msg) {
    if (typeof window.appAlert === "function") window.appAlert(msg);
    else window.alert(msg);
  }

  function _setStatus(msg) {
    const el = document.getElementById("vs-tts-status");
    if (el) el.textContent = msg || "";
  }

  function _b64ToUtf8(b64) {
    if (!b64) return "";
    try {
      const bin = atob(b64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      return new TextDecoder("utf-8").decode(bytes);
    } catch (_) {
      return "";
    }
  }

  function _saveBlob(blob, fname) {
    if (typeof window._studioSaveBlobUniversal === "function") {
      return window._studioSaveBlobUniversal(blob, fname);
    }
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = fname;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
      try { a.remove(); URL.revokeObjectURL(url); } catch (_) { }
    }, 300);
  }

  function _injectUI() {
    if (_initialized || document.getElementById("vxc-engine-bar")) return;
    const panel = document.getElementById("vs-panel-tts");
    if (!panel) return;
    const boxes = panel.querySelectorAll(":scope > .vs-box");
    if (boxes.length < 2) return;
    const textBox = boxes[0];
    const voiceBox = boxes[1];

    // 1. Add Khmer Number Normalizer row inside textBox
    const normWrap = document.createElement("div");
    normWrap.innerHTML = `
      <div class="vxc-norm-row">
        <label class="vxc-norm-toggle">
          <input type="checkbox" id="vxc-norm-km-chk" ${_state.normalizeKhmer ? "checked" : ""} />
          <span>🔢 បម្លែងលេខ → អក្សរខ្មែរ (2026, $50, 100%)</span>
        </label>
        <button type="button" class="vs-chip" id="vxc-norm-preview-btn">👁️ មើលអក្សរ</button>
      </div>
      <div id="vxc-norm-preview" class="vxc-norm-preview">
        <div id="vxc-norm-preview-txt"></div>
        <div class="vxc-norm-preview-actions">
          <button type="button" class="vs-chip" id="vxc-norm-apply-btn">✅ យកទៅដាក់ក្នុងប្រអប់</button>
          <button type="button" class="vs-chip" id="vxc-norm-close-btn">✕ បិទ</button>
        </div>
      </div>`;
    textBox.appendChild(normWrap);

    // 2. Insert Engine Switcher Bar before voiceBox
    const engBar = document.createElement("div");
    engBar.id = "vxc-engine-bar";
    engBar.className = "vxc-engine-bar";
    engBar.innerHTML = `
      <div class="vxc-engine-tabs">
        <button type="button" class="vxc-eng-btn" id="vxc-eng-edge">⚡ Edge-TTS (លឿន)</button>
        <button type="button" class="vxc-eng-btn" id="vxc-eng-voxcpm2">🎙️ VoxCPM2 Khmer (48kHz)</button>
      </div>
      <div class="vxc-status-row">
        <span id="vxc-status-pill" class="vxc-status-pill offline">🔴 កំពុងពិនិត្យ Worker...</span>
        <button type="button" class="vs-chip" id="vxc-refresh-btn" title="Refresh VoxCPM2 Worker status & profiles">🔄 Refresh</button>
      </div>`;
    panel.insertBefore(engBar, voiceBox);

    // 3. Tag Edge-TTS-only control groups (lang/gender/voice grid and rate/pitch grid)
    const directChildren = Array.from(voiceBox.children);
    const edgeGroups = directChildren.slice(0, 2);
    edgeGroups.forEach((el) => el.classList.add("vxc-edge-group"));

    // 4. Insert VoxCPM2 panel inside voiceBox (above effect chips)
    const vxcPanel = document.createElement("div");
    vxcPanel.id = "vxc-panel";
    vxcPanel.className = "vxc-panel";
    vxcPanel.innerHTML = `
      <div class="vxc-grid-2">
        <div>
          <div class="vxc-label">🧠 Model AI</div>
          <select id="vxc-model" class="vs-select">
            <option value="ravuthz/VoxCPM2-khmer">Khmer Fine-tune (ravuthz)</option>
            <option value="openbmb/VoxCPM2">Multilingual Base (30+ ភាសា)</option>
          </select>
        </div>
        <div>
          <div class="vxc-label">⚙️ ល្បឿន / គុណភាព (CPU)</div>
          <select id="vxc-steps" class="vs-select">
            <option value="6">⚡ លឿន (6 steps)</option>
            <option value="8">⚖️ តុល្យភាព (8 steps)</option>
            <option value="10">✨ ស្តង់ដារ (10 steps)</option>
            <option value="12">💎 ច្បាស់ខ្លាំង (12 steps)</option>
          </select>
        </div>
      </div>

      <div>
        <div class="vxc-label">🎨 ស្ទាយ៍សំឡេង AI (Voice Design Presets)</div>
        <div class="vs-row" id="vxc-preset-chips"></div>
      </div>

      <div>
        <div class="vxc-label">✍️ Style Prompt ផ្ទាល់ខ្លួន (អង់គ្លេស — Optional)</div>
        <input type="text" id="vxc-style-input" class="vxc-input" placeholder="ឧ. Warm, clear Khmer female narrator, calm pace" />
      </div>

      <div class="vxc-clone-box">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;">
          <span style="font-size:12px;font-weight:700;">🧬 Voice Cloning (5–15 វិនាទី)</span>
          <button type="button" class="vs-chip" id="vxc-ref-pick-btn">📁 Upload សំឡេងគំរូ</button>
          <input type="file" id="vxc-ref-file" accept="audio/*" style="display:none;" />
        </div>

        <div style="display:flex;gap:6px;align-items:center;">
          <select id="vxc-profile-sel" class="vs-select" style="flex:1;">
            <option value="">— មិនប្រើសំឡេង Clone (Default) —</option>
          </select>
          <button type="button" class="vs-chip" id="vxc-profile-play-btn" title="ស្តាប់សំឡេង Clone">▶</button>
          <button type="button" class="vs-chip" id="vxc-profile-del-btn" title="លុប Profile">🗑️</button>
        </div>

        <div id="vxc-ref-badge" class="vxc-clone-active-badge">
          <span id="vxc-ref-badge-txt" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"></span>
          <div style="display:flex;gap:4px;flex-shrink:0;">
            <button type="button" class="vs-chip" id="vxc-ref-save-btn">💾 Save Profile</button>
            <button type="button" class="vs-chip" id="vxc-ref-clear-btn">✕</button>
          </div>
        </div>

        <input type="text" id="vxc-prompt-text" class="vxc-input" placeholder="Ultimate Clone: វាយអត្ថបទដែលនិយាយក្នុងសំឡេងគំរូ (Optional)" />
        <div class="vxc-hint">💡 អ្នកអាចថតសំឡេងក្នុង Tab <b>🎧 Audio Recorder</b> រួចចុច <b>🧬 Clone</b> ឬ Upload ឯកសារ 5–15 វិនាទី។</div>
      </div>`;
    voiceBox.insertBefore(vxcPanel, voiceBox.firstChild);

    // 5. Insert Auto .SRT export button right below the 4 action buttons grid
    const player = document.getElementById("vs-player");
    const srtRow = document.createElement("div");
    srtRow.className = "vxc-srt-row";
    srtRow.innerHTML = `<button type="button" class="vs-btn vxc-srt-btn" id="vxc-srt-btn">📝 Save Subtitle (.SRT) សម្រាប់ Edit Video</button>`;
    if (player && player.parentNode === voiceBox) {
      voiceBox.insertBefore(srtRow, player);
    } else {
      voiceBox.appendChild(srtRow);
    }

    // Bind UI values & events
    document.getElementById("vxc-model").value = _state.model;
    document.getElementById("vxc-steps").value = String(_state.steps);

    document.getElementById("vxc-norm-km-chk").addEventListener("change", (e) => {
      _state.normalizeKhmer = !!e.target.checked;
      localStorage.setItem("vxc_norm_km", _state.normalizeKhmer ? "1" : "0");
    });
    document.getElementById("vxc-norm-preview-btn").addEventListener("click", _previewNormalizeKhmer);
    document.getElementById("vxc-norm-close-btn").addEventListener("click", () => {
      document.getElementById("vxc-norm-preview").style.display = "none";
    });
    document.getElementById("vxc-norm-apply-btn").addEventListener("click", () => {
      const txtEl = document.getElementById("vxc-norm-preview-txt");
      const ta = document.getElementById("vs-tts-text");
      if (txtEl && ta && txtEl.textContent.trim()) {
        ta.value = txtEl.textContent;
        if (typeof window.vsSyncTtsMeta === "function") window.vsSyncTtsMeta();
      }
      document.getElementById("vxc-norm-preview").style.display = "none";
    });

    document.getElementById("vxc-eng-edge").addEventListener("click", () => _setEngine("edge"));
    document.getElementById("vxc-eng-voxcpm2").addEventListener("click", () => _setEngine("voxcpm2"));
    document.getElementById("vxc-refresh-btn").addEventListener("click", () => {
      _refreshStatus();
      _refreshProfiles();
    });

    document.getElementById("vxc-model").addEventListener("change", (e) => {
      _state.model = e.target.value;
      localStorage.setItem("vxc_model", _state.model);
    });
    document.getElementById("vxc-steps").addEventListener("change", (e) => {
      _state.steps = Number(e.target.value || 8);
      localStorage.setItem("vxc_steps", String(_state.steps));
    });

    document.getElementById("vxc-ref-pick-btn").addEventListener("click", () => {
      document.getElementById("vxc-ref-file").click();
    });
    document.getElementById("vxc-ref-file").addEventListener("change", (e) => {
      const f = e.target.files && e.target.files[0];
      e.target.value = "";
      if (!f) return;
      _setActiveRefBlob(f, f.name);
    });
    document.getElementById("vxc-ref-clear-btn").addEventListener("click", _clearActiveRef);
    document.getElementById("vxc-ref-save-btn").addEventListener("click", _saveActiveRefAsProfile);
    document.getElementById("vxc-profile-sel").addEventListener("change", (e) => {
      _state.selectedProfileId = e.target.value || "";
      if (_state.selectedProfileId) {
        _clearActiveRef();
        const found = _state.profiles.find((p) => p.id === _state.selectedProfileId);
        if (found && found.prompt_text && !document.getElementById("vxc-prompt-text").value.trim()) {
          document.getElementById("vxc-prompt-text").value = found.prompt_text;
        }
      }
    });
    document.getElementById("vxc-profile-play-btn").addEventListener("click", _playSelectedProfile);
    document.getElementById("vxc-profile-del-btn").addEventListener("click", _deleteSelectedProfile);
    document.getElementById("vxc-srt-btn").addEventListener("click", _exportSrt);

    _renderPresetChips();
    _applyEngineUI();
    _initialized = true;
  }

  function _renderPresetChips() {
    const box = document.getElementById("vxc-preset-chips");
    if (!box) return;
    const labels = {
      news_anchor: "📰 អ្នកអានព័ត៌មាន",
      storyteller: "📖 និទានរឿង",
      short_reel: "⚡ Reel/TikTok",
      teacher: "🎓 គ្រូបង្រៀន",
    };
    const items = [["", "✨ ធម្មតា"]];
    Object.keys(_state.presets || {}).forEach((k) => {
      items.push([k, labels[k] || k]);
    });
    box.innerHTML = items.map(([k, lbl]) =>
      `<button type="button" class="vs-chip ${_state.preset === k ? "active" : ""}" data-vxc-preset="${_esc(k)}">${_esc(lbl)}</button>`
    ).join("");
    box.querySelectorAll("[data-vxc-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        _state.preset = btn.getAttribute("data-vxc-preset") || "";
        localStorage.setItem("vxc_preset", _state.preset);
        _renderPresetChips();
        const styleIn = document.getElementById("vxc-style-input");
        if (styleIn && _state.preset && _state.presets[_state.preset]) {
          styleIn.placeholder = _state.presets[_state.preset].style || "Style prompt...";
        }
      });
    });
  }

  function _applyEngineUI() {
    const isVxc = _state.engine === "voxcpm2";
    const edgeBtn = document.getElementById("vxc-eng-edge");
    const vxcBtn = document.getElementById("vxc-eng-voxcpm2");
    const vxcPanel = document.getElementById("vxc-panel");
    if (edgeBtn) edgeBtn.classList.toggle("active", !isVxc);
    if (vxcBtn) vxcBtn.classList.toggle("active", isVxc);
    if (vxcPanel) vxcPanel.classList.toggle("active", isVxc);
    document.querySelectorAll(".vxc-edge-group").forEach((el) => {
      el.classList.toggle("vxc-edge-hidden", isVxc);
    });
    const badge = document.getElementById("vs-engine-badge");
    if (badge && isVxc) {
      badge.textContent = _state.workerOnline ? "🟢 VoxCPM2 48kHz" : "🔴 Worker Offline";
    }
  }

  function _setEngine(eng) {
    _state.engine = eng === "voxcpm2" ? "voxcpm2" : "edge";
    localStorage.setItem("vxc_engine", _state.engine);
    _applyEngineUI();
    if (_state.engine === "voxcpm2") {
      _refreshStatus();
      _refreshProfiles();
    }
  }

  async function _refreshStatus() {
    const pill = document.getElementById("vxc-status-pill");
    try {
      const r = await fetch("/api/tts/voxcpm/status", { cache: "no-store" });
      if (!r.ok) throw new Error("HTTP " + r.status);
      const d = await r.json();
      _state.workerOnline = !!d.online;
      _state.workerUrl = d.worker_url || _state.workerUrl;
      _state.loadedModel = d.loaded_model || "";
      if (d.presets && typeof d.presets === "object") {
        _state.presets = { ..._state.presets, ...d.presets };
        _renderPresetChips();
      }
      if (pill) {
        pill.className = "vxc-status-pill " + (_state.workerOnline ? "online" : "offline");
        if (_state.workerOnline) {
          const mLabel = _state.loadedModel ? ` (${_state.loadedModel.split("/").pop()})` : " (Ready)";
          pill.textContent = `🟢 VoxCPM2 Online${mLabel}`;
        } else {
          pill.textContent = "🔴 Worker Offline — បើក START_VOXCPM_WORKER.bat";
        }
      }
      if (_state.engine === "voxcpm2") _applyEngineUI();
    } catch (_) {
      _state.workerOnline = false;
      if (pill) {
        pill.className = "vxc-status-pill offline";
        pill.textContent = "🔴 Worker Offline";
      }
    }
  }

  async function _refreshProfiles() {
    try {
      const r = await fetch("/api/tts/clone-profiles", { cache: "no-store" });
      if (!r.ok) return;
      const d = await r.json();
      _state.profiles = Array.isArray(d.profiles) ? d.profiles : [];
      const sel = document.getElementById("vxc-profile-sel");
      if (!sel) return;
      const prev = _state.selectedProfileId;
      sel.innerHTML = `<option value="">— មិនប្រើសំឡេង Clone (Default) —</option>` +
        _state.profiles.map((p) => `<option value="${_esc(p.id)}">🧬 ${_esc(p.name)}</option>`).join("");
      if (prev && _state.profiles.some((p) => p.id === prev)) sel.value = prev;
      else _state.selectedProfileId = "";
    } catch (_) { }
  }

  function _setActiveRefBlob(blob, name) {
    if (_state.refPreviewUrl) {
      try { URL.revokeObjectURL(_state.refPreviewUrl); } catch (_) { }
    }
    _state.refBlob = blob;
    _state.refName = name || "reference.wav";
    _state.refPreviewUrl = URL.createObjectURL(blob);
    _state.selectedProfileId = "";
    const sel = document.getElementById("vxc-profile-sel");
    if (sel) sel.value = "";
    const badge = document.getElementById("vxc-ref-badge");
    const txt = document.getElementById("vxc-ref-badge-txt");
    if (txt) txt.textContent = `🎵 ${_state.refName}`;
    if (badge) badge.classList.add("show");
  }

  function _clearActiveRef() {
    if (_state.refPreviewUrl) {
      try { URL.revokeObjectURL(_state.refPreviewUrl); } catch (_) { }
    }
    _state.refBlob = null;
    _state.refName = "";
    _state.refPreviewUrl = "";
    const badge = document.getElementById("vxc-ref-badge");
    if (badge) badge.classList.remove("show");
  }

  async function _saveActiveRefAsProfile() {
    if (!_state.refBlob) return;
    const name = window.prompt("ដាក់ឈ្មោះសម្រាប់សំឡេង Clone នេះ (ឧ. សំឡេងខ្ញុំ):", (_state.refName || "My Voice").replace(/\.[^.]+$/, ""));
    if (!name || !name.trim()) return;
    const promptTxt = (document.getElementById("vxc-prompt-text") || {}).value || "";
    const fd = new FormData();
    fd.append("name", name.trim());
    fd.append("prompt_text", promptTxt.trim());
    fd.append("file", _state.refBlob, _state.refName || "ref.wav");
    try {
      _setStatus("⏳ កំពុងរក្សាទុកសំឡេង Clone...");
      const r = await fetch("/api/tts/clone-profiles", { method: "POST", body: fd });
      const d = await r.json();
      if (!r.ok || !d.ok) throw new Error(d.detail || `HTTP ${r.status}`);
      await _refreshProfiles();
      _clearActiveRef();
      _state.selectedProfileId = d.profile.id;
      const sel = document.getElementById("vxc-profile-sel");
      if (sel) sel.value = d.profile.id;
      _setStatus(`✅ រក្សាទុក "${d.profile.name}" រួចរាល់!`);
    } catch (e) {
      _setStatus("");
      _alert("Save Clone Profile Error: " + (e.message || e));
    }
  }

  function _playSelectedProfile() {
    const pid = _state.selectedProfileId;
    const pl = document.getElementById("vs-player");
    if (!pl) return;
    if (_state.refPreviewUrl) {
      pl.src = _state.refPreviewUrl;
      pl.style.display = "block";
      pl.play().catch(() => { });
      return;
    }
    if (!pid) { _alert("សូមជ្រើស Profile សំឡេង Clone ជាមុនសិន!"); return; }
    pl.src = `/api/tts/clone-profiles/${encodeURIComponent(pid)}/audio`;
    pl.style.display = "block";
    pl.play().catch(() => { });
  }

  async function _deleteSelectedProfile() {
    const pid = _state.selectedProfileId;
    if (!pid) return;
    const found = _state.profiles.find((p) => p.id === pid);
    if (!window.confirm(`លុបសំឡេង Clone "${found ? found.name : pid}"?`)) return;
    try {
      const r = await fetch(`/api/tts/clone-profiles/${encodeURIComponent(pid)}`, { method: "DELETE" });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      _state.selectedProfileId = "";
      await _refreshProfiles();
      _setStatus("🗑️ បានលុប Profile រួចរាល់");
    } catch (e) {
      _alert("Delete failed: " + (e.message || e));
    }
  }

  async function _previewNormalizeKhmer() {
    const ta = document.getElementById("vs-tts-text");
    const box = document.getElementById("vxc-norm-preview");
    const txtEl = document.getElementById("vxc-norm-preview-txt");
    if (!ta || !box || !txtEl) return;
    const raw = (ta.value || "").trim();
    if (!raw) { _alert("សូមវាយអត្ថបទជាមុនសិន!"); return; }
    try {
      const r = await fetch("/api/tts/normalize-khmer", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: raw, force: true }),
      });
      const d = await r.json();
      if (!r.ok || !d.ok) throw new Error(d.detail || `HTTP ${r.status}`);
      txtEl.textContent = d.normalized || raw;
      box.style.display = "block";
    } catch (e) {
      _alert("Normalize Error: " + (e.message || e));
    }
  }

  async function _fetchVoxCpmBlob(text, signal) {
    const fd = new FormData();
    fd.append("text", text);
    fd.append("model", _state.model || "ravuthz/VoxCPM2-khmer");
    fd.append("preset", _state.preset || "");
    fd.append("style", ((document.getElementById("vxc-style-input") || {}).value || "").trim());
    fd.append("cfg_value", "2.0");
    fd.append("inference_timesteps", String(_state.steps || 8));
    fd.append("normalize_khmer", _state.normalizeKhmer ? "true" : "false");
    fd.append("prompt_text", ((document.getElementById("vxc-prompt-text") || {}).value || "").trim());
    if (_state.refBlob) {
      fd.append("reference_file", _state.refBlob, _state.refName || "reference.wav");
    } else if (_state.selectedProfileId) {
      fd.append("profile_id", _state.selectedProfileId);
    }

    const res = await fetch("/api/tts/voxcpm", { method: "POST", body: fd, signal });
    if (!res.ok) {
      let msg = `HTTP ${res.status}`;
      try {
        const d = await res.json();
        if (d && d.detail) msg = d.detail;
      } catch (_) { }
      throw new Error(msg);
    }
    const srtB64 = res.headers.get("X-Srt-Base64") || "";
    if (srtB64) {
      _state.lastSrtText = _b64ToUtf8(srtB64);
      _state.lastSrtForText = text.trim();
    }
    const wavBlob = await res.blob();
    const eff = typeof _VS_EFFECT !== "undefined" ? _VS_EFFECT : "normal";
    if (eff && eff !== "normal" && typeof window._vsApplyEffectToAudioBlob === "function") {
      return await window._vsApplyEffectToAudioBlob(wavBlob, eff);
    }
    return wavBlob;
  }

  async function _exportSrt() {
    const txt = ((document.getElementById("vs-tts-text") || {}).value || "").trim();
    if (!txt) { _alert("សូមវាយអត្ថបទជាមុនសិន!"); return; }
    if (_state.lastSrtText && _state.lastSrtForText === txt) {
      _saveBlob(new Blob([_state.lastSrtText], { type: "text/plain;charset=utf-8" }), `subtitle_${Date.now()}.srt`);
      _setStatus("📝 Saved .SRT (VoxCPM2)!");
      return;
    }
    _setStatus("⏳ កំពុងបង្កើត Subtitle .SRT...");
    try {
      const voice = (document.getElementById("vs-voice") || {}).value || "km-KH-SreymomNeural";
      const rate = Number((document.getElementById("vs-rate") || {}).value || 1.0);
      const pitch = Number((document.getElementById("vs-pitch") || {}).value || 1.0);
      const r = await fetch("/api/tts/srt", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: txt, voice, rate, pitch, normalize_khmer: _state.normalizeKhmer }),
      });
      const d = await r.json();
      if (!r.ok || !d.ok) throw new Error(d.detail || `HTTP ${r.status}`);
      _state.lastSrtText = d.srt || "";
      _state.lastSrtForText = txt;
      _saveBlob(new Blob([_state.lastSrtText], { type: "text/plain;charset=utf-8" }), `subtitle_${Date.now()}.srt`);
      _setStatus(`📝 Saved .SRT (${d.chunks || 1} lines)!`);
    } catch (e) {
      _setStatus("");
      _alert("SRT Error: " + (e.message || e));
    }
  }

  window.vxcUseRecordedClipForClone = function (idx) {
    const clips = typeof _VS_CLIPS !== "undefined" ? _VS_CLIPS : [];
    const c = clips[idx];
    if (!c || !c.blob) return;
    _injectUI();
    _setActiveRefBlob(c.blob, `${c.name || "recording"}.${c.ext || "webm"}`);
    if (typeof window.vsSwitchTab === "function") window.vsSwitchTab("tts");
    _setEngine("voxcpm2");
    _setStatus(`🧬 ភ្ជាប់ "${c.name}" សម្រាប់ Clone រួចរាល់!`);
  };

  function _installHooks() {
    if (typeof window.openVoiceStudioModal === "function" && !_origOpenVoiceStudio) {
      _origOpenVoiceStudio = window.openVoiceStudioModal;
      window.openVoiceStudioModal = function () {
        const res = _origOpenVoiceStudio.apply(this, arguments);
        _injectUI();
        _refreshStatus();
        _refreshProfiles();
        return res;
      };
    }

    if (typeof window._vsFetchAndProcessAudio === "function" && !_origFetchAudio) {
      _origFetchAudio = window._vsFetchAndProcessAudio;
      window._vsFetchAndProcessAudio = async function (text, signal) {
        if (_state.engine === "voxcpm2") {
          return await _fetchVoxCpmBlob(text, signal);
        }
        const voice = (document.getElementById("vs-voice") || {}).value || "km-KH-SreymomNeural";
        const rate = Number((document.getElementById("vs-rate") || {}).value || 1.0);
        const pitch = Number((document.getElementById("vs-pitch") || {}).value || 1.0);
        const eff = typeof _VS_EFFECT !== "undefined" ? _VS_EFFECT : "normal";
        const normFlag = _state.normalizeKhmer ? 1 : 0;
        const key = `${voice}|${rate}|${pitch}|${eff}|n${normFlag}|${text}`;
        if (typeof _VS_TTS_CACHE !== "undefined" && _VS_TTS_CACHE.has(key)) {
          return _VS_TTS_CACHE.get(key);
        }
        const res = await fetch("/api/tts", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text, voice, rate, pitch, effect: eff, normalize_khmer: _state.normalizeKhmer }),
          signal,
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const mp3Blob = await res.blob();
        const finalBlob = typeof window._vsApplyEffectToAudioBlob === "function"
          ? await window._vsApplyEffectToAudioBlob(mp3Blob, eff)
          : mp3Blob;
        if (typeof _VS_TTS_CACHE !== "undefined") _VS_TTS_CACHE.set(key, finalBlob);
        return finalBlob;
      };
    }

    if (typeof window.vsSpeakAll === "function" && !_origSpeakAll) {
      _origSpeakAll = window.vsSpeakAll;
      window.vsSpeakAll = async function () {
        if (_state.engine !== "voxcpm2") {
          return await _origSpeakAll.apply(this, arguments);
        }
        const txt = ((document.getElementById("vs-tts-text") || {}).value || "").trim();
        if (!txt) { _alert("សូមវាយអត្ថបទជាមុនសិន!"); return; }
        if (typeof window.vsStopAll === "function") window.vsStopAll();
        const sBtn = document.getElementById("vs-speak-btn");
        const stBtn = document.getElementById("vs-stop-btn");
        const pl = document.getElementById("vs-player");
        const abortCtrl = new AbortController();
        if (typeof _VS_TTS_ABORT !== "undefined") _VS_TTS_ABORT = abortCtrl;
        if (sBtn) sBtn.disabled = true;
        if (stBtn) stBtn.disabled = false;
        _setStatus("⏳ VoxCPM2 កំពុងបង្កើតសំឡេង 48 kHz (CPU)...");
        try {
          const blob = await _fetchVoxCpmBlob(txt, abortCtrl.signal);
          const u = URL.createObjectURL(blob);
          if (pl) {
            pl.src = u;
            pl.style.display = "block";
            await new Promise((resolve) => {
              pl.onended = () => { URL.revokeObjectURL(u); resolve(); };
              pl.onerror = () => { URL.revokeObjectURL(u); resolve(); };
              pl.play().catch(resolve);
            });
          }
          _setStatus("✅ រួចរាល់ (48 kHz · SRT Ready)");
        } catch (e) {
          if (e.name !== "AbortError") {
            _setStatus("⚠️ " + (e.message || e));
            _alert("VoxCPM2 Error: " + (e.message || e));
          }
        } finally {
          if (sBtn) sBtn.disabled = false;
          if (stBtn) stBtn.disabled = true;
        }
      };
    }

    if (typeof window.vsExportAudio === "function" && !_origExportAudio) {
      _origExportAudio = window.vsExportAudio;
      window.vsExportAudio = async function (mode, overrideTarget) {
        if (_state.engine !== "voxcpm2") {
          return await _origExportAudio.apply(this, arguments);
        }
        const txt = ((document.getElementById("vs-tts-text") || {}).value || "").trim();
        if (!txt) { _alert("សូមវាយអត្ថបទជាមុនសិន!"); return; }
        const tg = overrideTarget || (typeof activeTarget !== "undefined" ? activeTarget : null);
        if (mode === "send" && !tg && typeof window._studioOpenSendTargetModal === "function") {
          window._studioOpenSendTargetModal((picked) => window.vsExportAudio("send", picked));
          return;
        }
        _setStatus("⏳ VoxCPM2 កំពុងបង្កើតសំឡេង 48 kHz...");
        try {
          const blob = await _fetchVoxCpmBlob(txt.slice(0, 4500));
          const eff = typeof _VS_EFFECT !== "undefined" ? _VS_EFFECT : "normal";
          const fname = `voxcpm2_${eff}_${Date.now()}.wav`;
          if (mode === "save") {
            await _saveBlob(blob, fname);
            _setStatus("✅ Saved WAV (48 kHz)!");
          } else {
            if (typeof window._vsUploadAndSendVoiceBlob === "function") {
              await window._vsUploadAndSendVoiceBlob(blob, fname, tg, txt);
            }
            _setStatus("✅ Sent VoxCPM2 voice to chat!");
            if (overrideTarget) _alert(`✅ Voice sent to ${(tg && tg.name) || "Chat"}!`);
          }
        } catch (e) {
          _setStatus("❌ " + (e.message || e));
          _alert("VoxCPM2 Error: " + (e.message || e));
        }
      };
    }

    if (typeof window._vsRenderRecClips === "function" && !_origRenderRecClips) {
      _origRenderRecClips = window._vsRenderRecClips;
      window._vsRenderRecClips = function () {
        const res = _origRenderRecClips.apply(this, arguments);
        const box = document.getElementById("vs-rec-clips");
        if (box) {
          const cards = Array.from(box.children);
          cards.forEach((card, idx) => {
            if (card.querySelector(".vxc-clone-rec-btn")) return;
            const btnRow = card.querySelector("div > div:last-child");
            if (!btnRow) return;
            const b = document.createElement("button");
            b.type = "button";
            b.className = "vs-btn vxc-clone-rec-btn";
            b.style.padding = "4px 8px";
            b.style.fontSize = "11.5px";
            b.textContent = "🧬 Clone";
            b.addEventListener("click", () => window.vxcUseRecordedClipForClone(idx));
            btnRow.insertBefore(b, btnRow.firstChild);
          });
        }
        return res;
      };
    }
  }

  function _boot() {
    _injectUI();
    _installHooks();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", _boot);
  } else {
    _boot();
  }
})();
