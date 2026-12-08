"use strict";

(() => {
  const $ = id => document.getElementById(id);
  const state = {
    info: null, project: null, regions: [], selected: -1, tracks: [], selectedTrackId: null, drawMode: "replace", time: 0,
    targetImage: null, previewImage: null, mode: "target", showRegions: true,
    busy: false, analyzing: false, previewing: false, loadingFrame: false,
    frameSeq: 0, previewSeq: 0, revision: 0, frameAbort: null, previewAbort: null,
    drag: null, job: null, pollTimer: null, seekTimer: null, frameFailed: false, exited: false,
    nativePaths: { target: null, reference: null }, nativeRequests: new Map(), lastVideoContainer: "mp4", userPresets: [], presetsApiReady: false, presetsSaving: false,
    tracking: false, trackSeq: 0, previewStats: null,
    updateResult: null, updateChecking: false, updatePromise: null, updateAbort: null, updateOpening: false, updateReturnFocus: null,
  };
  const canvas = $("videoCanvas");
  const ctx = canvas.getContext("2d");
  const controls = ["offsetInput", "scaleInput", "shiftXInput", "shiftYInput", "featherInput", "colorMatchInput", "startInput", "endInput", "edgeModeInput", "maskModeInput", "differenceThresholdInput", "donorGuardInput", "donorThresholdInput", "donorBlockSizeInput", "unsafePolicyInput"];
  const exportFieldMap = {
    video_enabled: "videoEnabledInput", audio_enabled: "audioEnabledInput", container: "exportContainerInput", video_codec: "videoCodecInput",
    field_order: "fieldOrderInput", pixel_aspect: "pixelAspectInput", rate_control: "rateControlInput", crf: "crfInput",
    video_bitrate_mbps: "videoBitrateInput", max_bitrate_mbps: "maxBitrateInput", encoder_preset: "encoderPresetInput",
    audio_codec: "audioCodecInput", sample_rate: "sampleRateInput", channels: "audioChannelsInput", audio_bitrate_kbps: "audioBitrateInput",
  };
  const presetStorageKey = "local-video-repair.export-presets.v2";
  const isNative = () => window.__LOCAL_VIDEO_REPAIR_NATIVE__ === true && !!window.chrome?.webview?.postMessage;
  const clamp = (value, min, max) => Math.max(min, Math.min(max, value));
  const numberValue = (id, fallback = 0) => Number.isFinite($(id).valueAsNumber) ? $(id).valueAsNumber : fallback;
  const isActiveJob = () => state.job && ["queued", "running"].includes(state.job.status);
  const maxTime = () => state.project ? Math.max(0, state.project.target.duration - 1 / state.project.target.fps) : 0;
  const formatTime = seconds => {
    const ms = Math.max(0, Math.round((Number(seconds) || 0) * 1000));
    const h = Math.floor(ms / 3600000), m = Math.floor(ms / 60000) % 60, s = Math.floor(ms / 1000) % 60;
    return `${h ? `${String(h).padStart(2, "0")}:` : ""}${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}.${String(ms % 1000).padStart(3, "0")}`;
  };
  const shortTime = seconds => formatTime(seconds).replace(/\.\d{3}$/, "");
  const icon = name => {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
    use.setAttribute("href", `#i-${name}`); svg.append(use); svg.setAttribute("aria-hidden", "true"); return svg;
  };
  function notify(message, error = false) {
    const notice = $("notice"), text = $("noticeText"), more = $("noticeMoreBtn");
    text.textContent = message;
    notice.classList.toggle("error", error);
    notice.setAttribute("role", error ? "alert" : "status");
    /* Long status text is folded to two lines; errors always stay fully visible. */
    notice.classList.toggle("collapsed", !error);
    notice.hidden = false;
    more.textContent = "展开"; more.setAttribute("aria-expanded", "false"); more.hidden = true;
    requestAnimationFrame(() => { if (notice.classList.contains("collapsed")) more.hidden = text.scrollHeight <= text.clientHeight + 1; });
  }
  function exportNotice(message, error = false) {
    $("exportValidation").textContent = message;
    $("exportValidation").classList.toggle("error", error);
  }
  function errorText(error) { return error?.message || "发生未知错误，请重试。"; }
  function controlLabel(id) {
    return $(id).closest("label")?.textContent?.trim() || document.querySelector(`label[for="${id}"]`)?.textContent?.trim() || $(id).previousElementSibling?.textContent?.trim() || "修复参数";
  }
  /* Folded groups are opened before an error names a field inside them. */
  function revealControl(id) {
    for (let node = $(id).parentElement; node; node = node.parentElement) if (node.tagName === "DETAILS") node.open = true;
    if (!$(id).closest("#exportDialog")) $(id).scrollIntoView({ block: "nearest" });
  }
  async function request(url, options = {}) {
    let response;
    try { response = await fetch(url, options); }
    catch (error) {
      if (error.name === "AbortError") throw error;
      throw new Error("无法连接本地服务，请确认软件仍在运行后重试。");
    }
    if (!response.ok) {
      let message = `请求失败（${response.status}）`;
      try { const body = await response.json(); message = typeof body.detail === "string" ? body.detail : (body.error || body.message || message); }
      catch { /* The status remains useful for a non-JSON server error. */ }
      throw new Error(typeof message === "string" ? message : JSON.stringify(message));
    }
    return response;
  }
  async function jsonRequest(url, data, options = {}) {
    const response = await request(url, { ...options, method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
    return response.json();
  }
  async function imageFromResponse(response) {
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    try {
      const image = new Image(); image.src = url;
      await image.decode(); return image;
    } finally { URL.revokeObjectURL(url); }
  }
  function nativeRequest(action, path) {
    if (!isNative()) return Promise.reject(new Error("此功能需要桌面版；浏览器中可手动输入本机路径。"));
    const id = `ui-${Date.now()}-${Math.random().toString(36).slice(2)}`;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => { state.nativeRequests.delete(id); reject(new Error("本机文件选择器未响应，请重试。")); }, 300000);
      state.nativeRequests.set(id, { resolve, reject, timer });
      try { window.chrome.webview.postMessage(JSON.stringify({ id, action, ...(path ? { path } : {}) })); }
      catch (error) { clearTimeout(timer); state.nativeRequests.delete(id); reject(error); }
    });
  }
  window.addEventListener("video-repair-native", event => {
    const detail = event.detail || {}, pending = state.nativeRequests.get(detail.id);
    if (!pending) return;
    clearTimeout(pending.timer); state.nativeRequests.delete(detail.id);
    if (detail.error) pending.reject(new Error(detail.error));
    else pending.resolve(detail.cancelled ? null : detail.path || null);
  });
  function allowedReleaseUrl(value) {
    const releases = "https://github.com/n4na41/VideoRepair/releases";
    if (typeof value !== "string" || value.length > 2048 || /[\\\s\u0000-\u001f\u007f]/.test(value)) return null;
    if (value === releases) return value;
    if (!value.startsWith(`${releases}/tag/`)) return null;
    try {
      const segment = value.slice(`${releases}/tag/`.length);
      if (!segment || segment.length > 768) return null;
      const tag = decodeURIComponent(segment);
      /* The backend emits ASCII SemVer tags with Python quote(tag, safe=''). */
      if (tag.length > 128 || /[^0-9A-Za-z.+-]/.test(tag)) return null;
      const version = /^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$/.exec(tag);
      if (!version || (version[4] && version[4].split(".").some(part => /^\d+$/.test(part) && part.length > 1 && part.startsWith("0")))) return null;
      /* Exact spelling rejects raw +, lowercase escapes, escaped unreserved bytes and double encoding. */
      if (encodeURIComponent(tag) !== segment) return null;
      const url = new URL(value);
      if (url.protocol !== "https:" || url.hostname !== "github.com" || url.username || url.password || url.port || url.search || url.hash) return null;
      return url.href === value ? value : null;
    } catch { return null; }
  }
  function normalizedUpdateResult(data) {
    const statuses = ["update_available", "up_to_date", "no_release", "unavailable", "invalid_release"];
    if (!data || typeof data !== "object" || !statuses.includes(data.status)) throw new Error("更新服务返回的数据无效。");
    const text = (value, limit) => typeof value === "string" ? value.slice(0, limit) : "";
    const result = {
      status: data.status, current_version: text(data.current_version, 120) || state.info?.version || "0.0.1", latest_version: text(data.latest_version, 120) || null,
      release_url: allowedReleaseUrl(data.release_url), release_name: text(data.release_name, 240), release_notes: text(data.release_notes, 60000),
      message: text(data.message, 2000), checked_at: typeof data.checked_at === "string" ? data.checked_at : null, cached: data.cached === true,
    };
    if (result.status === "update_available" && (!result.latest_version || !result.release_url)) {
      result.status = "invalid_release"; result.release_url = null; result.message = "发布信息不完整或发布页地址无效，暂时无法确认更新。";
    }
    return result;
  }
  function displayVersion(value) { return String(value || "0.0.1").startsWith("v") ? String(value) : `v${value || "0.0.1"}`; }
  function renderUpdates() {
    if (state.exited) return;
    const result = state.updateResult, checking = state.updateChecking, available = result?.status === "update_available";
    $("updatesEntryBtn").disabled = checking; $("updatesEntryBtn").textContent = checking ? "检查中…" : "检查更新";
    $("checkUpdatesBtn").disabled = checking; $("checkUpdatesBtn").textContent = checking ? "正在检查…" : "重新检查";
    $("updatesDialog").setAttribute("aria-busy", String(checking));
    $("updateBadgeBtn").hidden = !available;
    $("updateBadgeBtn").textContent = available ? `发现新版本 ${displayVersion(result.latest_version)}` : "发现新版本";
    $("updateHint").hidden = !available;
    $("updateHint").textContent = available ? "可查看发布说明，当前编辑不受影响。" : "";
    $("currentVersionLabel").textContent = displayVersion(state.info?.version || result?.current_version || "0.0.1");
    $("latestVersionLabel").textContent = result?.latest_version ? displayVersion(result.latest_version) : result?.status === "no_release" ? "尚无正式发布" : "尚未确认";
    const titles = { update_available: "发现新版本", up_to_date: "当前已是最新版本", no_release: "仓库尚无正式发布", unavailable: "暂时无法检查更新", invalid_release: "发布信息暂不可用" };
    const descriptions = {
      update_available: "可前往 GitHub 发布页查看新版本和下载说明。当前工作可继续。",
      up_to_date: "当前版本与最新正式发布一致。",
      no_release: "仓库还没有可用于更新的正式 Release，当前版本仍可正常使用。",
      unavailable: "网络或更新服务暂不可用，请稍后手动重试。",
      invalid_release: "未能确认有效的版本号或发布页，请稍后重试。",
    };
    $("updateStatusTitle").textContent = checking ? "正在检查更新…" : titles[result?.status] || "检查软件更新";
    $("updateStatusText").textContent = checking ? "正在查询 GitHub 的正式发布，可关闭此窗口继续编辑。" : result?.message || descriptions[result?.status] || "检查 GitHub 仓库是否有新版本发布。";
    const checkedAt = result?.checked_at ? new Date(result.checked_at) : null;
    $("updateCheckedAt").hidden = !checkedAt || !Number.isFinite(checkedAt.getTime());
    $("updateCheckedAt").textContent = checkedAt && Number.isFinite(checkedAt.getTime()) ? `检查时间：${checkedAt.toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })}${result.cached ? " · 缓存结果" : ""}` : "";
    const hasNotes = !!result && ["update_available", "up_to_date"].includes(result.status) && !!(result.release_notes || result.release_name);
    $("releaseNotesSection").hidden = !hasNotes; $("releaseName").hidden = !result?.release_name;
    $("releaseName").textContent = result?.release_name || "";
    $("releaseNotes").textContent = result?.release_notes || "此版本未提供发布说明。";
    $("openReleaseBtn").hidden = !result?.release_url || !["update_available", "up_to_date", "no_release"].includes(result.status);
    $("openReleaseBtn").disabled = checking || state.updateOpening;
    $("openReleaseBtn").textContent = state.updateOpening ? "正在打开…" : available ? "打开发布页 ↗" : "查看发布页 ↗";
  }
  function openUpdatesDialog() {
    if (state.exited) return;
    if (!$("updatesDialog").open) {
      state.updateReturnFocus = document.activeElement;
      $("updatesDialog").showModal();
    }
    renderUpdates();
  }
  function closeUpdatesDialog() { $("updatesDialog").close(); }
  function checkUpdates(force = false, manual = false) {
    if (manual) openUpdatesDialog();
    if (state.exited) return Promise.resolve(null);
    if (state.updateChecking) return state.updatePromise;
    state.updateChecking = true; state.updateAbort = new AbortController(); renderUpdates();
    const timer = setTimeout(() => state.updateAbort?.abort(), 8000);
    state.updatePromise = (async () => {
      try {
        const response = await request(`/api/updates?force=${force ? "true" : "false"}`, { signal: state.updateAbort.signal });
        const result = normalizedUpdateResult(await response.json());
        if (!state.exited) state.updateResult = result;
        return result;
      } catch {
        if (!state.exited) state.updateResult = { status: "unavailable", current_version: state.info?.version || "0.0.1", latest_version: null, release_url: null, release_name: "", release_notes: "", checked_at: null, cached: false, message: "暂时无法检查更新，请检查网络或稍后重试。当前导入、编辑和导出不受影响。" };
        return null;
      } finally {
        clearTimeout(timer); state.updateChecking = false; state.updateAbort = null; renderUpdates();
      }
    })();
    return state.updatePromise;
  }
  async function openReleasePage() {
    const url = allowedReleaseUrl(state.updateResult?.release_url);
    if (!url || state.updateOpening) return;
    state.updateOpening = true; renderUpdates();
    try {
      if (isNative()) await nativeRequest("open_external", url);
      else window.open(url, "_blank", "noopener,noreferrer");
    } catch (error) { $("updateStatusText").textContent = `无法打开发布页：${errorText(error)}`; }
    finally { state.updateOpening = false; $("openReleaseBtn").disabled = state.updateChecking; $("openReleaseBtn").textContent = state.updateResult?.status === "update_available" ? "打开发布页 ↗" : "查看发布页 ↗"; }
  }
  function baseExportSettings() {
    return {
      video_enabled: true, audio_enabled: state.project ? !!state.project.target.has_audio : true,
      container: "mp4", video_codec: "h264", width: null, height: null, fps: null,
      field_order: "progressive", pixel_aspect: "1:1", rate_control: "crf", crf: 16,
      video_bitrate_mbps: 12, max_bitrate_mbps: 20, encoder_preset: "veryfast",
      audio_codec: "aac", sample_rate: 48000, channels: 2, audio_bitrate_kbps: 192, preset_name: "source_high",
    };
  }
  function populateSourceValues() {
    if (!state.project) return;
    const target = state.project.target;
    if ($("matchSizeInput").checked) { $("exportWidthInput").value = target.width; $("exportHeightInput").value = target.height; }
    if ($("matchFpsInput").checked) $("exportFpsInput").value = Number(Number(target.fps).toFixed(6));
  }
  function collectExportSettings() {
    const value = key => $(exportFieldMap[key]).value;
    const settings = {
      video_enabled: $("videoEnabledInput").checked, audio_enabled: $("audioEnabledInput").checked,
      container: value("container"), video_codec: value("video_codec"),
      width: $("matchSizeInput").checked ? null : numberValue("exportWidthInput"), height: $("matchSizeInput").checked ? null : numberValue("exportHeightInput"),
      fps: $("matchFpsInput").checked ? null : numberValue("exportFpsInput"), field_order: value("field_order"), pixel_aspect: value("pixel_aspect").trim(),
      rate_control: value("rate_control"), crf: numberValue("crfInput", 16), video_bitrate_mbps: numberValue("videoBitrateInput", 12), max_bitrate_mbps: numberValue("maxBitrateInput", 20),
      encoder_preset: value("encoder_preset"), audio_codec: value("audio_codec"), sample_rate: value("sample_rate") === "" ? null : Number(value("sample_rate")),
      channels: Number(value("channels")), audio_bitrate_kbps: numberValue("audioBitrateInput", 192), preset_name: $("exportPresetInput").value,
    };
    /* Disabled media controls keep their UI values, while the request uses valid inactive defaults. */
    const defaults = baseExportSettings();
    if (!settings.video_enabled) for (const key of ["video_codec", "width", "height", "fps", "field_order", "pixel_aspect", "rate_control", "crf", "video_bitrate_mbps", "max_bitrate_mbps", "encoder_preset"]) settings[key] = defaults[key];
    if (!settings.audio_enabled) for (const key of ["audio_codec", "sample_rate", "channels", "audio_bitrate_kbps"]) settings[key] = defaults[key];
    return settings;
  }
  function setExportSettings(settings) {
    const data = { ...baseExportSettings(), ...settings };
    for (const [key, id] of Object.entries(exportFieldMap)) {
      if ($(id).type === "checkbox") $(id).checked = !!data[key];
      else $(id).value = data[key] === null ? "" : data[key];
    }
    $("matchSizeInput").checked = data.width === null && data.height === null;
    $("matchFpsInput").checked = data.fps === null;
    if (data.width !== null) $("exportWidthInput").value = data.width;
    if (data.height !== null) $("exportHeightInput").value = data.height;
    if (data.fps !== null) $("exportFpsInput").value = data.fps;
    if (state.project && !state.project.target.has_audio) $("audioEnabledInput").checked = false;
    if ([...$("exportPresetInput").options].some(option => option.value === data.preset_name)) $("exportPresetInput").value = data.preset_name;
    else $("exportPresetInput").value = "custom";
    populateSourceValues(); syncExportUI("preset");
  }
  function applyExportPreset(name) {
    const preset = baseExportSettings(); preset.preset_name = name;
    if (name === "source_medium") Object.assign(preset, { crf: 23, video_bitrate_mbps: 8, max_bitrate_mbps: 12 });
    if (name === "1080p") Object.assign(preset, { width: 1920, height: 1080, crf: 18, video_bitrate_mbps: 12, max_bitrate_mbps: 20 });
    if (name === "720p") Object.assign(preset, { width: 1280, height: 720, crf: 18, video_bitrate_mbps: 6, max_bitrate_mbps: 10 });
    if (name === "4k") Object.assign(preset, { width: 3840, height: 2160, crf: 18, video_bitrate_mbps: 45, max_bitrate_mbps: 60 });
    if (name === "lossless") Object.assign(preset, { container: "mkv", video_codec: "ffv1", audio_codec: "copy", sample_rate: null, channels: 0 });
    const user = state.userPresets.find(item => item.id === name);
    if (user) { setExportSettings({ ...preset, ...user.settings, preset_name: user.id }); return; }
    if (name !== "custom") setExportSettings(preset);
    else syncExportUI("preset");
  }
  function renderPresetOptions() {
    for (const option of [...$("exportPresetInput").options]) if (option.dataset.userPreset) option.remove();
    for (const preset of state.userPresets) {
      const option = document.createElement("option"); option.value = preset.id; option.textContent = `自存 · ${preset.name}`; option.dataset.userPreset = "true";
      $("exportPresetInput").append(option);
    }
  }
  function validPresets(presets) {
    if (!Array.isArray(presets)) throw new Error("预设服务返回的数据无效。");
    return presets.filter(item => item && typeof item.id === "string" && typeof item.name === "string" && item.settings && typeof item.settings === "object" && !Array.isArray(item.settings)).slice(0, 30);
  }
  function cachePresets() {
    try { localStorage.setItem(presetStorageKey, JSON.stringify(state.userPresets)); } catch { /* The backend is the persistent source. */ }
  }
  async function loadPresets() {
    try {
      const response = await request("/api/export-presets");
      const data = await response.json();
      state.userPresets = validPresets(data.presets); state.presetsApiReady = true; cachePresets();
    } catch {
      state.presetsApiReady = false;
      if (!state.userPresets.length) {
        try { state.userPresets = validPresets(JSON.parse(localStorage.getItem(presetStorageKey) || "[]")); } catch { /* Retain the current list on a failed load. */ }
      }
    }
    renderPresetOptions();
  }
  async function persistPresets(mutate) {
    if (state.presetsSaving) return false;
    state.presetsSaving = true; $("savePresetBtn").disabled = true; $("deletePresetBtn").disabled = true;
    try {
      /* Read before writing so a failed startup load cannot overwrite unseen saved presets. */
      const currentResponse = await request("/api/export-presets");
      const current = validPresets((await currentResponse.json()).presets);
      const response = await request("/api/export-presets", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ presets: mutate(current) }) });
      state.userPresets = validPresets((await response.json()).presets); state.presetsApiReady = true;
      cachePresets(); renderPresetOptions(); return true;
    } catch (error) {
      exportNotice(`预设保存失败：${errorText(error)}。当前导出参数仍可使用，已有预设保持不变。`, true); return false;
    } finally { state.presetsSaving = false; $("savePresetBtn").disabled = false; $("deletePresetBtn").disabled = false; }
  }
  async function savePreset() {
    const name = $("presetNameInput").value.trim();
    if (!name) { exportNotice("请为自定义预设输入一个名称。", true); $("presetNameInput").focus(); return; }
    const current = state.userPresets.find(item => item.name === name);
    const preset = { id: current?.id || `saved-${Date.now()}`, name, settings: collectExportSettings() };
    const saved = await persistPresets(currentList => {
      const sameName = currentList.find(item => item.name === name); if (sameName) preset.id = sameName.id;
      return [...currentList.filter(item => item.id !== preset.id), preset].slice(-30);
    });
    if (!saved) return;
    $("exportPresetInput").value = preset.id; $("savePresetRow").hidden = true;
    exportNotice(`已在这台设备保存预设“${name}”。`); syncExportSummary();
  }
  async function deletePreset() {
    const selected = $("exportPresetInput").value;
    if (!state.userPresets.some(item => item.id === selected)) { exportNotice("请先选择一个自存预设。", true); return; }
    if (!await persistPresets(currentList => currentList.filter(item => item.id !== selected))) return;
    $("exportPresetInput").value = "custom"; exportNotice("已删除所选自存预设，当前参数保持可用。");
  }
  function syncOutputExtension() {
    const name = $("outputNameInput").value.trim();
    if (!name) return;
    $("outputNameInput").value = `${name.replace(/\.(mp4|mov|mkv|m4a|wav)$/i, "")}.${$("exportContainerInput").value}`;
  }
  function syncExportUI(changed = "") {
    const video = $("videoEnabledInput").checked;
    let container = $("exportContainerInput").value;
    const audioToggle = $("audioEnabledInput");
    if (state.project && !state.project.target.has_audio) audioToggle.checked = false;
    audioToggle.disabled = !!state.project && !state.project.target.has_audio;
    $("noAudioNote").hidden = !state.project || !!state.project.target.has_audio;
    if (changed === "videoEnabledInput") {
      if (!video && ["mp4", "mov", "mkv"].includes(container)) { state.lastVideoContainer = container; container = "m4a"; $("exportContainerInput").value = container; }
      if (video && ["m4a", "wav"].includes(container)) { container = state.lastVideoContainer || "mp4"; $("exportContainerInput").value = container; }
    }
    if (changed === "exportContainerInput") {
      if (["m4a", "wav"].includes(container)) $("videoEnabledInput").checked = false;
      else { $("videoEnabledInput").checked = true; state.lastVideoContainer = container; }
    }
    const videoOn = $("videoEnabledInput").checked;
    if (!videoOn && !["m4a", "wav"].includes(container)) { container = "m4a"; $("exportContainerInput").value = container; }
    if (changed === "videoCodecInput" && $("videoCodecInput").value === "ffv1" && videoOn) { container = "mkv"; $("exportContainerInput").value = container; }
    if (changed === "audioCodecInput" && audioToggle.checked) {
      if ($("audioCodecInput").value === "copy" && videoOn) { container = "mkv"; $("exportContainerInput").value = container; }
      if ($("audioCodecInput").value === "pcm_s16le" && !["mkv", "mov", "wav"].includes(container)) { container = videoOn ? "mov" : "wav"; $("exportContainerInput").value = container; }
    }
    for (const option of $("exportContainerInput").options) option.disabled = videoOn ? ["m4a", "wav"].includes(option.value) : !["m4a", "wav"].includes(option.value);
    if (videoOn && $("videoCodecInput").value === "ffv1" && container !== "mkv") $("videoCodecInput").value = "h264";
    /* Keep FFV1 selectable from any video container; selecting it switches to MKV. */
    for (const option of $("videoCodecInput").options) option.disabled = false;
    const audioAllowed = container === "m4a" ? ["aac"] : container === "wav" ? ["pcm_s16le"] : container === "mkv" ? ["aac", "copy", "pcm_s16le"] : container === "mov" ? ["aac", "pcm_s16le"] : ["aac"];
    for (const option of $("audioCodecInput").options) option.disabled = !audioAllowed.includes(option.value);
    if (!audioAllowed.includes($("audioCodecInput").value)) $("audioCodecInput").value = audioAllowed[0];
    $("videoExportFields").disabled = !videoOn; $("audioExportFields").disabled = !audioToggle.checked;
    $("exportWidthInput").disabled = $("matchSizeInput").checked; $("exportHeightInput").disabled = $("matchSizeInput").checked; $("exportFpsInput").disabled = $("matchFpsInput").checked;
    const copy = $("audioCodecInput").value === "copy";
    $("sampleRateInput").disabled = copy; $("audioChannelsInput").disabled = copy; $("audioBitrateInput").disabled = copy || $("audioCodecInput").value === "pcm_s16le";
    $("audioCodecHint").textContent = copy ? "直接保留源音频，采样率、声道和音频码率不做更改。" : $("audioCodecInput").value === "pcm_s16le" ? "PCM 码率由采样率、声道及 16 位深度确定。" : "导出目标视频的音轨，原版素材音频不参与合成。";
    const ffv1 = $("videoCodecInput").value === "ffv1";
    const progressiveOnly = ["hevc", "ffv1"].includes($("videoCodecInput").value);
    if (progressiveOnly) $("fieldOrderInput").value = "progressive";
    $("fieldOrderInput").disabled = progressiveOnly; $("fieldOrderHint").hidden = !progressiveOnly;
    $("compressedVideoFields").hidden = ffv1; $("losslessNote").hidden = !ffv1;
    $("crfField").hidden = $("rateControlInput").value !== "crf";
    $("bitrateFields").hidden = $("rateControlInput").value === "crf"; $("maxBitrateField").hidden = $("rateControlInput").value !== "vbr";
    populateSourceValues(); syncOutputExtension(); syncExportSummary(); updateButtons();
    if (!videoOn && !audioToggle.checked) exportNotice("视频和音频至少需要启用一项。", true);
    else if (changed !== "preset") exportNotice("所有媒体在本机处理。修改输出参数后，可检查右侧摘要。");
  }
  function sourcePixelPreserved(settings) {
    if (!state.project || !settings.video_enabled || settings.video_codec !== "ffv1") return false;
    const target = state.project.target;
    const sourceSar = String(target.pixel_aspect || target.sample_aspect_ratio || "1:1");
    const sourceField = target.field_order || "progressive";
    const normalizedField = ["unknown", "progressive"].includes(sourceField) ? "progressive" : sourceField;
    return (settings.width === null || settings.width === target.width) && (settings.height === null || settings.height === target.height) &&
      (settings.fps === null || Math.abs(Number(settings.fps) - target.fps) < .0001) && settings.field_order === normalizedField && settings.pixel_aspect === sourceSar;
  }
  function syncExportSummary() {
    if (!state.project) return;
    const settings = collectExportSettings(), source = state.project.target;
    const codecs = { h264: "H.264", hevc: "HEVC", ffv1: "FFV1", aac: "AAC", copy: "源音频复制", pcm_s16le: "PCM 16 位" };
    const fps = settings.fps ?? source.fps, width = settings.width ?? source.width, height = settings.height ?? source.height;
    $("sourceExportSummary").textContent = `${source.name}\n${source.width} × ${source.height} · ${Number(source.fps).toFixed(3).replace(/0+$/, "").replace(/\.$/, "")} fps · ${formatTime(source.duration)}\n${source.has_audio ? "包含目标视频音轨" : "没有音轨"}`;
    const parts = [];
    if (settings.video_enabled) parts.push(`${codecs[settings.video_codec]} · ${width} × ${height} · ${Number(fps).toFixed(3).replace(/0+$/, "").replace(/\.$/, "")} fps`, `${({ progressive: "逐行", tff: "上场优先", bff: "下场优先" })[settings.field_order]} · 像素 ${settings.pixel_aspect || "—"}`, settings.video_codec === "ffv1" ? "视频无损编码" : settings.rate_control === "crf" ? `恒定质量 · CRF ${settings.crf}` : `${settings.rate_control.toUpperCase()} · ${settings.video_bitrate_mbps} Mbps${settings.rate_control === "vbr" ? ` / 最大 ${settings.max_bitrate_mbps} Mbps` : ""}`);
    if (settings.audio_enabled) parts.push(`${codecs[settings.audio_codec]}${settings.audio_codec !== "copy" ? ` · ${settings.sample_rate ?? "源"} Hz · ${settings.channels === 0 ? "源声道" : settings.channels === 1 ? "单声道" : "立体声"}${settings.audio_codec === "aac" ? ` · ${settings.audio_bitrate_kbps} kbps` : ""}` : " · 不重新编码"}`);
    else parts.push("不导出音频");
    const start = numberValue("startInput"), end = $("endInput").value === "" ? source.duration : numberValue("endInput");
    parts.push(`${settings.container.toUpperCase()} · 导出范围 ${formatTime(start)} – ${formatTime(Math.min(end, source.duration))}`);
    $("outputExportSummary").textContent = parts.join("\n");
    $("exportPreservationNote").textContent = !settings.video_enabled ? "仅导出目标视频的音轨，局部画面修复不会写入音频文件。" : sourcePixelPreserved(settings) ? "保持源画面参数：FFV1 可保留选区外的解码像素。" : settings.video_codec === "ffv1" ? "当前有输出变换：FFV1 编码无损，但选区外像素会随缩放、帧率或场序等设置变化。" : "输出包含整画面重新编码；局部修复始终只从原版取回选区内容。";
    $("exportQuickSummary").textContent = `${settings.video_enabled ? `${codecs[settings.video_codec]} · ${settings.width === null && settings.height === null ? "匹配源" : `${width} × ${height}`}` : "仅音频"} · ${settings.container.toUpperCase()}`;
    $("audioNote").textContent = settings.audio_enabled ? (settings.audio_codec === "copy" ? "复制目标视频音频" : "导出目标视频音频") : "不导出音频";
    const duration = Math.max(0, Math.min(end, source.duration) - start);
    let bits = 0;
    if (settings.video_enabled && settings.video_codec !== "ffv1" && settings.rate_control !== "crf") bits += settings.video_bitrate_mbps * 1000000;
    else if (settings.video_enabled) { $("estimatedSize").textContent = settings.video_codec === "ffv1" ? "无损编码，取决于内容" : "恒定质量，取决于内容"; return; }
    if (settings.audio_enabled) bits += settings.audio_codec === "pcm_s16le" ? (settings.sample_rate || 48000) * (settings.channels || 2) * 16 : settings.audio_codec === "aac" ? settings.audio_bitrate_kbps * 1000 : 0;
    const mb = bits * duration / 8 / 1000000;
    $("estimatedSize").textContent = bits > 0 ? (mb >= 1000 ? `约 ${(mb / 1000).toFixed(2)} GB` : `约 ${mb.toFixed(1)} MB`) : "取决于源音频码率";
  }
  function validateExportSettings(settings) {
    if (!settings.video_enabled && !settings.audio_enabled) throw new Error("视频和音频至少需要启用一项。");
    if (settings.audio_enabled && !state.project.target.has_audio) throw new Error("目标视频没有音轨，请启用视频导出。");
    if (settings.video_enabled && !["mp4", "mov", "mkv"].includes(settings.container)) throw new Error("视频导出请选择 MP4、MOV 或 MKV。");
    if (!settings.video_enabled && !["m4a", "wav"].includes(settings.container)) throw new Error("仅音频导出请选择 M4A 或 WAV。");
    if (settings.video_enabled) {
      const required = ["pixelAspectInput", ...(!$("matchSizeInput").checked ? ["exportWidthInput", "exportHeightInput"] : []), ...(!$("matchFpsInput").checked ? ["exportFpsInput"] : [])];
      if (settings.video_codec !== "ffv1") required.push(...(settings.rate_control === "crf" ? ["crfInput"] : settings.rate_control === "vbr" ? ["videoBitrateInput", "maxBitrateInput"] : ["videoBitrateInput"]));
      if (required.some(id => $(id).value.trim() === "")) throw new Error("请完整填写已启用的视频参数，或使用“匹配源”。");
      for (const [value, label] of [[settings.width, "宽度"], [settings.height, "高度"]]) if (value !== null && (!Number.isInteger(value) || value < 2 || value > 8192)) throw new Error(`${label}需为 2–8192 的整数。`);
      if (["h264", "hevc"].includes(settings.video_codec) && [(settings.width ?? state.project.target.width), (settings.height ?? state.project.target.height)].some(value => value % 2)) throw new Error("H.264 / HEVC 的输出宽度和高度必须为偶数。");
      if (settings.fps !== null && (!Number.isFinite(settings.fps) || settings.fps < 1 || settings.fps > 240)) throw new Error("帧率需在 1–240 fps 之间。");
      if (!/^\d+(?:\.\d+)?:\d+(?:\.\d+)?$/.test(settings.pixel_aspect) || settings.pixel_aspect.split(":").some(value => Number(value) <= 0)) throw new Error("像素宽高比需为正数比例，例如 1:1 或 4:3。");
      const [sarWidth, sarHeight] = settings.pixel_aspect.split(":").map(Number);
      if (sarWidth / sarHeight < .1 || sarWidth / sarHeight > 10) throw new Error("像素宽高比需在 0.1–10 之间，例如 1:1 或 4:3。");
      if (settings.video_codec === "ffv1" && settings.container !== "mkv") throw new Error("FFV1 视频编码需要使用 MKV 封装。");
      if (settings.video_codec === "ffv1" && settings.field_order !== "progressive") throw new Error("FFV1 请使用逐行扫描；隔行导出请选择 H.264。");
      if (settings.video_codec === "hevc" && settings.field_order !== "progressive") throw new Error("HEVC 请使用逐行扫描；隔行导出请选择 H.264。");
      if (settings.field_order !== "progressive" && (settings.height ?? state.project.target.height) % 4) throw new Error("隔行视频的输出高度必须能被 4 整除。");
      if (settings.video_codec !== "ffv1") {
        if (settings.rate_control === "crf" && (!Number.isFinite(settings.crf) || settings.crf < 0 || settings.crf > 51)) throw new Error("CRF 质量值需在 0–51 之间。");
        if (settings.rate_control !== "crf" && (settings.video_bitrate_mbps < .05 || settings.video_bitrate_mbps > 500)) throw new Error("视频目标码率需在 0.05–500 Mbps 之间。");
        if (settings.rate_control === "vbr" && (settings.max_bitrate_mbps < settings.video_bitrate_mbps || settings.max_bitrate_mbps > 500)) throw new Error("最大码率需大于或等于目标码率，且不超过 500 Mbps。");
      }
    }
    if (settings.audio_enabled) {
      if (settings.audio_codec === "aac" && $("audioBitrateInput").value.trim() === "") throw new Error("请填写 AAC 音频码率。");
      if (settings.container === "m4a" && settings.audio_codec !== "aac") throw new Error("M4A 需要使用 AAC 音频。");
      if (settings.container === "wav" && settings.audio_codec !== "pcm_s16le") throw new Error("WAV 需要使用 PCM 音频。");
      if (settings.audio_codec === "copy" && settings.container !== "mkv") throw new Error("直接复制源音频需要使用 MKV 封装。");
      if (settings.audio_codec === "pcm_s16le" && !["mkv", "mov", "wav"].includes(settings.container)) throw new Error("PCM 音频需要使用 MKV、MOV 或 WAV。");
      if (settings.audio_codec !== "copy" && settings.sample_rate !== null && (settings.sample_rate < 8000 || settings.sample_rate > 96000)) throw new Error("音频采样率需在 8000–96000 Hz 之间。");
      if (settings.audio_codec === "aac" && (settings.audio_bitrate_kbps < 32 || settings.audio_bitrate_kbps > 512)) throw new Error("AAC 音频码率需在 32–512 kbps 之间。");
    }
    const name = $("outputNameInput").value.trim();
    if (/[\\/:*?"<>|]/.test(name) || /[. ]$/.test(name)) throw new Error("文件名不能包含路径或 Windows 保留符号，也不能以句点或空格结尾。");
  }
  function drawExportPreview() {
    if (!state.project) return;
    const image = state.previewImage || state.targetImage, output = $("exportPreviewCanvas");
    output.width = state.project.target.width; output.height = state.project.target.height;
    const context = output.getContext("2d"); context.clearRect(0, 0, output.width, output.height);
    if (image) context.drawImage(image, 0, 0, output.width, output.height);
    $("exportPreviewCaption").textContent = `${state.previewImage ? "已修复的当前帧" : "当前目标帧；可返回工作台生成修复预览"} · ${formatTime(state.time)}。输出变换在局部合成后执行。`;
  }
  function openExportDialog() {
    if (!state.project || isActiveJob() || state.busy) return;
    syncExportUI("preset"); drawExportPreview(); exportNotice("所有媒体在本机处理。确认保存目录与输出参数后开始导出。");
    $("videoAdvancedDetails").open = false; $("audioSectionToggle").setAttribute("aria-expanded", "false"); $("audioExportFields").hidden = true;
    $("exportDialog").showModal(); document.body.classList.add("export-open");
    $("exportBtn").classList.remove("primary"); $("exportBtn").classList.add("secondary");
  }
  function closeExportDialog() { $("exportDialog").close(); document.body.classList.remove("export-open"); updateButtons(); }
  function updateButtons() {
    if (state.exited) return;
    const available = !!state.project;
    const blocked = state.busy || state.analyzing || state.tracking;
    $("shutdownBtn").disabled = blocked;
    for (const id of ["sampleBtn", "emptySampleBtn", "uploadBtn", "pathBtn"]) $(id).disabled = blocked || isActiveJob();
    $("analyzeBtn").disabled = !available || blocked;
    $("analyzeBtn").querySelector("span").textContent = state.analyzing ? "正在匹配与检测…" : "自动对齐与检测";
    $("exportBtn").disabled = !available || blocked || isActiveJob();
    $("exportSettingsBtn").disabled = !available || blocked || isActiveJob();
    $("startExportBtn").disabled = !available || blocked || isActiveJob() || (!$("videoEnabledInput").checked && !$("audioEnabledInput").checked);
    $("startExportBtn").querySelector("span").textContent = state.busy ? "正在创建任务…" : "开始导出";
    $("previewBtn").disabled = !available || !hasReplacement() || blocked || state.previewing;
    $("previewBtn").querySelector("span").textContent = state.previewing ? "正在生成预览…" : "预览当前帧";
    $("previewViewBtn").disabled = !state.previewImage;
    $("exportBtn").classList.toggle("primary", state.job?.status !== "completed" && !$("exportDialog").open);
    $("exportBtn").classList.toggle("secondary", state.job?.status === "completed" || $("exportDialog").open);
    $("exportBtn").querySelector("span").textContent = isActiveJob() ? "正在导出…" : (state.job?.status === "completed" ? "再次导出" : "导出修复视频");
    $("frameLoading").hidden = !(state.loadingFrame || state.analyzing);
    $("frameLoadingText").textContent = state.analyzing ? "正在匹配时间、画面与水印区域…" : "正在载入画面…";
    $("prevFrameBtn").disabled = !available || blocked || state.time <= 0;
    $("nextFrameBtn").disabled = !available || blocked || state.time >= maxTime();
    $("addRegionBtn").disabled = !available || blocked;
    $("addProtectTrackBtn").disabled = !available || blocked;
    $("convertTrackBtn").disabled = !available || state.selected < 0 || blocked;
    $("autoTrackBtn").disabled = !available || state.selected < 0 || blocked;
    $("autoTrackBtn").querySelector("span").textContent = state.tracking ? "正在追踪…" : "自动跟踪当前框";
    if (selectedTrack()) $("upsertKeyframeBtn").disabled = blocked || !trackIsActive(selectedTrack());
  }
  function setBusy(value) { state.busy = value; updateButtons(); }
  function invalidatePreview() {
    state.revision++; state.previewSeq++;
    state.previewAbort?.abort(); state.previewing = false;
    state.previewImage = null;
    state.previewStats = null; $("previewReport").hidden = true;
    setMode("target"); updateButtons();
  }
  function setMode(mode) {
    state.mode = mode === "preview" && state.previewImage ? "preview" : "target";
    $("targetViewBtn").classList.toggle("active", state.mode === "target");
    $("previewViewBtn").classList.toggle("active", state.mode === "preview");
    $("targetViewBtn").setAttribute("aria-pressed", String(state.mode === "target"));
    $("previewViewBtn").setAttribute("aria-pressed", String(state.mode === "preview"));
    $("viewerLabel").textContent = state.mode === "preview" ? "修复预览 · 当前帧" : "待修复画面";
    $("viewerLabel").classList.toggle("preview", state.mode === "preview");
    draw();
    if ($("exportDialog").open) drawExportPreview();
  }
  function normalizedRegion(region) {
    const video = state.project.target;
    const x = clamp(Math.round(Number(region.x) || 0), 0, video.width - 1);
    const y = clamp(Math.round(Number(region.y) || 0), 0, video.height - 1);
    return { x, y, width: clamp(Math.round(Number(region.width) || 1), 1, video.width - x), height: clamp(Math.round(Number(region.height) || 1), 1, video.height - y) };
  }
  const selectedTrack = () => state.tracks.find(track => track.id === state.selectedTrackId) || null;
  const hasReplacement = () => state.regions.length > 0 || state.tracks.some(track => track.mode === "replace");
  function trackIsActive(track, time = state.time) {
    return time >= track.start_time && time < (track.end_time ?? state.project?.target.duration ?? Infinity);
  }
  function regionAtTrackTime(track, time = state.time) {
    const frames = track.keyframes;
    if (!frames.length) return null;
    if (time <= frames[0].time) return normalizedRegion(frames[0]);
    for (let index = 1; index < frames.length; index++) {
      const previous = frames[index - 1], next = frames[index];
      if (time <= next.time) {
        if (time === next.time) return normalizedRegion(next);
        if (track.interpolation === "hold") return normalizedRegion(previous);
        const fraction = (time - previous.time) / (next.time - previous.time), region = {};
        for (const key of ["x", "y", "width", "height"]) region[key] = previous[key] + (next[key] - previous[key]) * fraction;
        return normalizedRegion(region);
      }
    }
    return normalizedRegion(frames[frames.length - 1]);
  }
  function selectedRect() {
    const track = selectedTrack();
    return track ? regionAtTrackTime(track) : state.regions[state.selected] || null;
  }
  function openTracks() { $("tracksDetails").open = true; }
  function setDrawMode(mode) {
    state.drawMode = mode; $("replaceToolInput").checked = mode === "replace"; $("protectToolInput").checked = mode === "protect";
    $("addRegionBtn").setAttribute("aria-label", mode === "protect" ? "添加保护区域" : "添加静态修补区域");
  }
  function selectStatic(index) { state.selected = index; state.selectedTrackId = null; setDrawMode("replace"); renderRegions(); draw(); }
  function selectTrack(id) { state.selected = -1; state.selectedTrackId = id; if (selectedTrack()) { setDrawMode(selectedTrack().mode); openTracks(); } renderRegions(); draw(); }
  function newTrack(region, mode = "replace") {
    const count = state.tracks.filter(track => track.mode === mode).length + 1;
    return { id: `track-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`, name: `${mode === "protect" ? "主体保护" : "文字修补"} ${count}`, mode, start_time: 0, end_time: null, interpolation: "linear", keyframes: [{ time: state.time, ...normalizedRegion(region) }] };
  }
  function validateKeyframes(raw) {
    if (!Array.isArray(raw) || !raw.length || raw.length > 2000) throw new Error("每条轨道需要 1–2000 个关键帧。");
    const source = state.project.target, result = raw.map(frame => {
      if (!frame || typeof frame !== "object" || !Number.isFinite(Number(frame.time)) || Number(frame.time) < 0 || Number(frame.time) > source.duration + 1e-7) throw new Error("关键帧时间必须位于目标视频内，且为绝对秒。");
      const region = {};
      for (const key of ["x", "y", "width", "height"]) {
        if (!Number.isInteger(Number(frame[key]))) throw new Error("关键帧坐标与宽高必须是整数像素。");
        region[key] = Number(frame[key]);
      }
      if (region.x < 0 || region.y < 0 || region.width < 1 || region.height < 1 || region.x + region.width > source.width || region.y + region.height > source.height) throw new Error("关键帧矩形必须完整位于目标画面以内。");
      return { time: Number(frame.time), ...region };
    }).sort((a, b) => a.time - b.time);
    if (result.some((frame, index) => index && frame.time === result[index - 1].time)) throw new Error("关键帧时间不能重复。");
    return result;
  }
  function normalizedTrack(raw) {
    if (!raw || !["replace", "protect"].includes(raw.mode)) throw new Error("轨道用途无效。");
    const start = Number(raw.start_time ?? 0), end = raw.end_time === null || raw.end_time === undefined ? null : Number(raw.end_time);
    if (!Number.isFinite(start) || start < 0 || start >= state.project.target.duration || (end !== null && (!Number.isFinite(end) || end <= start || end > state.project.target.duration))) throw new Error("轨道生效范围无效：起点需早于终点，且位于目标视频内。");
    const keyframes = validateKeyframes(raw.keyframes);
    if (keyframes.some(frame => frame.time < start - 1e-7 || frame.time > (end ?? state.project.target.duration) + 1e-7)) throw new Error("关键帧需位于轨道生效区间内。可先调整轨道范围，或在 JSON 中修改关键帧。");
    return { id: String(raw.id || `track-${Date.now()}`).slice(0, 120), name: String(raw.name || (raw.mode === "protect" ? "主体保护" : "文字修补")).slice(0, 80), mode: raw.mode, start_time: start, end_time: end, interpolation: raw.interpolation === "hold" ? "hold" : "linear", keyframes };
  }
  function upsertTrackFrame(track, region, time = state.time) {
    if (!trackIsActive(track, time)) throw new Error("当前时间不在轨道生效范围内，请定位到范围内再添加关键帧。");
    const keyframe = { time, ...normalizedRegion(region) };
    const epsilon = .1 / state.project.target.fps;
    const index = track.keyframes.findIndex(frame => Math.abs(frame.time - time) < epsilon);
    if (index >= 0) track.keyframes[index] = keyframe; else track.keyframes.push(keyframe);
    track.keyframes.sort((a, b) => a.time - b.time);
  }
  function writeSelectedRect(region) {
    const track = selectedTrack();
    if (track) upsertTrackFrame(track, region);
    else if (state.selected >= 0) state.regions[state.selected] = normalizedRegion(region);
  }
  function removeTrack(id) {
    const index = state.tracks.findIndex(track => track.id === id); if (index < 0) return;
    state.tracks.splice(index, 1);
    if (state.selectedTrackId === id) state.selectedTrackId = state.tracks[Math.min(index, state.tracks.length - 1)]?.id || null;
    regionChanged();
  }
  function addProtectTrack() {
    if (!state.project) return;
    if (state.tracks.length >= 32) { notify("最多可添加 32 条动态或保护轨道。", true); return; }
    const rect = selectedRect() || { x: state.project.target.width * .25, y: state.project.target.height * .2, width: state.project.target.width * .5, height: state.project.target.height * .6 };
    const track = newTrack(rect, "protect"); state.tracks.push(track); state.selected = -1; state.selectedTrackId = track.id;
    setDrawMode("protect"); openTracks();
    regionChanged(); notify("已添加主体保护区。该区域优先保留目标像素，可按时间调整关键帧。");
  }
  function convertSelectionToTrack() {
    if (state.selected < 0 || !state.regions[state.selected]) return;
    if (state.tracks.length >= 32) { notify("最多可添加 32 条动态或保护轨道。", true); return; }
    const track = newTrack(state.regions[state.selected]); state.regions.splice(state.selected, 1); state.tracks.push(track);
    state.selected = -1; state.selectedTrackId = track.id; regionChanged(); openTracks();
    notify("已将静态框转为修补轨道。定位新的时间并移动框，可添加关键帧。");
  }
  function renderTracks() {
    $("trackList").replaceChildren();
    for (const track of state.tracks) {
      const active = trackIsActive(track), row = document.createElement("div");
      row.className = `region-row track-row ${track.mode}${track.id === state.selectedTrackId ? " selected" : ""}${active ? "" : " inactive"}`;
      const button = document.createElement("button"); button.type = "button"; button.className = "region-select"; button.setAttribute("aria-pressed", String(track.id === state.selectedTrackId));
      const marker = document.createElement("span"); marker.textContent = track.mode === "protect" ? "保" : "补";
      const copy = document.createElement("span"), title = document.createElement("strong"), detail = document.createElement("small");
      title.textContent = track.name; detail.textContent = `${track.mode === "protect" ? "保护" : "修补"} · ${active ? "当前生效" : "当前未生效"} · ${track.keyframes.length} 关键帧`;
      copy.append(title, detail); button.append(marker, copy); button.addEventListener("click", () => selectTrack(track.id));
      const remove = document.createElement("button"); remove.type = "button"; remove.className = "icon-button"; remove.setAttribute("aria-label", `删除轨道 ${track.name}`); remove.append(icon("trash")); remove.addEventListener("click", () => removeTrack(track.id));
      row.append(button, remove); $("trackList").append(row);
    }
    $("trackCount").textContent = String(state.tracks.length); $("trackEmpty").hidden = !!state.tracks.length;
    const track = selectedTrack(); $("trackEditor").hidden = !track;
    if (!track) return;
    for (const [id, value] of [["trackNameInput", track.name], ["trackModeInput", track.mode], ["trackInterpolationInput", track.interpolation], ["trackStartInput", track.start_time], ["trackEndInput", track.end_time ?? ""]]) if (document.activeElement !== $(id)) $(id).value = value;
    $("trackStartInput").max = state.project.target.duration; $("trackEndInput").max = state.project.target.duration;
    $("trackActiveLabel").textContent = trackIsActive(track) ? "当前生效" : "当前未生效";
    $("keyframeCount").textContent = String(track.keyframes.length); $("keyframeTimeLabel").textContent = formatTime(state.time);
    $("upsertKeyframeBtn").disabled = !trackIsActive(track) || state.tracking;
    $("keyframeList").replaceChildren();
    for (const frame of track.keyframes) {
      const row = document.createElement("div"); row.className = "keyframe-row";
      const button = document.createElement("button"); button.type = "button"; button.className = "keyframe-jump"; button.textContent = `${formatTime(frame.time)} · ${frame.x}, ${frame.y} · ${frame.width}×${frame.height}`;
      button.classList.toggle("current", Math.abs(frame.time - state.time) < .1 / state.project.target.fps); button.setAttribute("aria-label", `定位关键帧 ${formatTime(frame.time)}`); button.addEventListener("click", () => seek(frame.time, true));
      const remove = document.createElement("button"); remove.type = "button"; remove.className = "icon-button"; remove.disabled = track.keyframes.length <= 1; remove.setAttribute("aria-label", `删除关键帧 ${formatTime(frame.time)}`); remove.append(icon("close"));
      remove.addEventListener("click", () => { track.keyframes = track.keyframes.filter(item => item !== frame); regionChanged(); });
      row.append(button, remove); $("keyframeList").append(row);
    }
    if (document.activeElement !== $("keyframeJsonInput")) $("keyframeJsonInput").value = JSON.stringify(track.keyframes, null, 2);
  }
  async function autoTrackSelection() {
    const region = state.regions[state.selected]; if (!region || state.tracking) return;
    if (state.tracks.length >= 32) { notify("最多可添加 32 条动态或保护轨道。", true); return; }
    const project = state.project, seq = ++state.trackSeq, revision = state.revision;
    state.tracking = true; updateButtons(); notify("正在追踪当前选区。完成后仍需逐段检查关键帧；追踪失败会保留原静态框。");
    try {
      const end = Math.min(project.target.duration, state.time + 15), start = Math.max(0, end - 30);
      const result = await jsonRequest(`/api/projects/${encodeURIComponent(project.id)}/track`, { time: state.time, start_time: start, end_time: end, region: { ...region }, mode: "replace", name: `文字追踪 ${state.tracks.length + 1}` });
      if (seq !== state.trackSeq || state.project !== project) return;
      if (revision !== state.revision || !state.regions.includes(region)) { notify("追踪期间选区已修改，本次结果未应用。原选区保持可用，请重新追踪。"); return; }
      const track = normalizedTrack(result.track);
      if (state.tracks.some(item => item.id === track.id)) track.id = `track-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
      state.regions.splice(state.regions.indexOf(region), 1); state.tracks.push(track); state.selected = -1; state.selectedTrackId = track.id;
      regionChanged(); openTracks(); notify(result.message || "追踪完成，静态框已转为动态轨道。请检查字幕变化与遮挡处。");
    } catch (error) { if (seq === state.trackSeq && state.project === project) notify(`追踪失败：${errorText(error)}。原静态框已保留，可改用手动关键帧。`, true); }
    finally { if (seq === state.trackSeq) { state.tracking = false; updateButtons(); } }
  }
  /* The stage height is fluid on desktop, so the canvas is sized explicitly to keep its aspect ratio. */
  function fitCanvas() {
    if (!state.project || !canvas.width || !canvas.height) return;
    const stage = $("viewerStage"), width = stage.clientWidth, height = stage.clientHeight;
    if (width <= 0 || height <= 0) return;
    const scale = Math.min(width / canvas.width, height / canvas.height);
    canvas.style.width = `${Math.max(1, Math.floor(canvas.width * scale))}px`;
    canvas.style.height = `${Math.max(1, Math.floor(canvas.height * scale))}px`;
  }
  function draw() {
    if (!state.project) return;
    const image = state.mode === "preview" ? state.previewImage : state.targetImage;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    if (image) ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
    if (!state.showRegions) return;
    const ratio = canvas.width / (canvas.getBoundingClientRect().width || canvas.width);
    const tokens = getComputedStyle(document.documentElement);
    const replaceColor = tokens.getPropertyValue("--action").trim(), protectColor = tokens.getPropertyValue("--protection").trim();
    const entries = state.regions.map((region, index) => ({ region, active: state.selected === index && !state.selectedTrackId, mode: "replace", label: `修补 ${index + 1}` }));
    for (const track of state.tracks) if (trackIsActive(track)) entries.push({ region: regionAtTrackTime(track), active: state.selectedTrackId === track.id, mode: track.mode, label: `${track.mode === "protect" ? "保护" : "轨道"} · ${track.name.slice(0, 10)}` });
    entries.forEach(({ region, active, mode, label }) => {
      if (!region) return;
      const color = mode === "protect" ? protectColor : replaceColor;
      ctx.save();
      ctx.strokeStyle = color; ctx.fillStyle = mode === "protect" ? "rgba(189,189,189,.08)" : "rgba(100,216,164,.08)";
      ctx.lineWidth = (active ? 2 : 1) * ratio;
      ctx.setLineDash(mode === "protect" ? [6 * ratio, 4 * ratio] : []);
      ctx.fillRect(region.x, region.y, region.width, region.height);
      ctx.strokeRect(region.x, region.y, region.width, region.height);
      ctx.setLineDash([]);
      if (active) {
        const size = 5 * ratio;
        ctx.fillStyle = color;
        for (const [x, y] of [[region.x, region.y], [region.x + region.width, region.y], [region.x, region.y + region.height], [region.x + region.width, region.y + region.height]]) ctx.fillRect(x - size / 2, y - size / 2, size, size);
      }
      const fontSize = 11 * ratio, labelH = 20 * ratio, labelW = Math.min(canvas.width, Math.max(46, label.length * 11 + 10) * ratio);
      const labelY = region.y >= labelH ? region.y - labelH : region.y;
      const labelX = Math.min(region.x, canvas.width - labelW);
      ctx.fillStyle = color; ctx.fillRect(labelX, labelY, labelW, labelH);
      ctx.font = `600 ${fontSize}px "Microsoft YaHei UI",sans-serif`; ctx.textBaseline = "middle"; ctx.fillStyle = "#181818";
      ctx.fillText(label, labelX + 5 * ratio, labelY + labelH / 2);
      ctx.restore();
    });
  }
  function syncCoordinateInputs() {
    const track = selectedTrack(), region = selectedRect();
    $("regionCoordinates").hidden = !region;
    $("coordinateSelectionLabel").hidden = !region;
    $("coordinateSelectionLabel").textContent = track ? `${track.mode === "protect" ? "保护" : "修补"}轨道：${track.name} · ${formatTime(state.time)}${trackIsActive(track) ? " · 调整将写入关键帧" : " · 当前未生效"}` : `静态修补区域 ${state.selected + 1} · 全局修复时间内生效`;
    if (!region) return;
    for (const [key, id] of [["x", "regionX"], ["y", "regionY"], ["width", "regionWidth"], ["height", "regionHeight"]]) {
      if (document.activeElement !== $(id)) $(id).value = region[key];
      $(id).disabled = !!track && !trackIsActive(track);
    }
  }
  function renderRegions() {
    $("regionList").replaceChildren();
    state.regions.forEach((region, index) => {
      const row = document.createElement("div"); row.className = `region-row${index === state.selected ? " selected" : ""}`;
      const select = document.createElement("button"); select.type = "button"; select.className = "region-select";
      select.setAttribute("aria-label", `选择区域 ${index + 1}，位置 ${region.x},${region.y}，尺寸 ${region.width} × ${region.height}`);
      select.setAttribute("aria-pressed", String(index === state.selected));
      const num = document.createElement("span"); num.textContent = String(index + 1);
      const copy = document.createElement("span"), title = document.createElement("strong"), size = document.createElement("small");
      title.textContent = `区域 ${index + 1}`; size.textContent = `${region.width} × ${region.height} px`; copy.append(title, size); select.append(num, copy);
      select.addEventListener("click", () => selectStatic(index));
      const remove = document.createElement("button"); remove.type = "button"; remove.className = "icon-button";
      remove.setAttribute("aria-label", `删除区域 ${index + 1}`); remove.append(icon("trash")); remove.addEventListener("click", () => removeRegion(index));
      row.append(select, remove); $("regionList").append(row);
    });
    $("regionCount").textContent = String(state.regions.length);
    $("regionEmpty").hidden = !!state.regions.length;
    const activeTracks = state.tracks.filter(track => trackIsActive(track));
    $("selectionSummary").textContent = state.regions.length || state.tracks.length ? `${state.regions.length} 静态区 · ${activeTracks.filter(track => track.mode === "replace").length} 修补轨道 · ${activeTracks.filter(track => track.mode === "protect").length} 保护区生效` : "尚未选择修复区域";
    $("step2").classList.toggle("done", hasReplacement());
    renderTracks(); syncCoordinateInputs(); updateButtons();
  }
  function regionChanged() { invalidatePreview(); renderRegions(); draw(); }
  function removeRegion(index) {
    state.regions.splice(index, 1); state.selected = state.regions.length ? Math.min(index, state.regions.length - 1) : -1; state.selectedTrackId = null; regionChanged();
  }
  function addRegion() {
    if (!state.project) return;
    if (state.drawMode === "protect") { addProtectTrack(); return; }
    if (state.regions.length >= 32) { notify("最多可添加 32 个静态修补区域。", true); return; }
    const { width, height } = state.project.target;
    const w = Math.max(8, Math.round(width * .2)), h = Math.max(8, Math.round(height * .1));
    state.regions.push(normalizedRegion({ x: (width - w) / 2, y: (height - h) / 2, width: w, height: h }));
    state.selected = state.regions.length - 1; state.selectedTrackId = null; regionChanged();
    $("regionX").focus(); $("regionX").select();
  }
  function updateTimeline() {
    if (!state.project) return;
    $("timeSlider").value = state.time;
    if (document.activeElement !== $("timeInput")) $("timeInput").value = state.time.toFixed(3);
    $("timeSlider").setAttribute("aria-valuetext", formatTime(state.time));
    $("playhead").style.left = `${maxTime() > 0 ? state.time / maxTime() * 100 : 0}%`;
    $("framePosition").textContent = `第 ${Math.min(state.project.target.frames, Math.round(state.time * state.project.target.fps) + 1)} / ${state.project.target.frames} 帧`;
    updateReferenceCaption(); renderRegions(); updateButtons();
  }
  function updateReferenceCaption() {
    if (!state.project) return;
    const rawTime = state.time + numberValue("offsetInput");
    const last = Math.max(0, state.project.reference.duration - 1 / state.project.reference.fps);
    $("referenceTime").textContent = formatTime(clamp(rawTime, 0, last));
    $("referenceEdge").hidden = rawTime >= 0 && rawTime <= last;
    $("referenceEdge").textContent = $("edgeModeInput").value === "hold" ? (rawTime < 0 ? "首帧补齐" : "尾帧补齐") : "素材时间不足";
  }
  async function loadFrames() {
    if (!state.project) return;
    const project = state.project, seq = ++state.frameSeq;
    state.frameAbort?.abort(); state.frameAbort = new AbortController();
    state.loadingFrame = true; state.frameFailed = false; $("viewerEmpty").hidden = true; updateButtons();
    const time = state.time;
    const referenceTime = clamp(time + numberValue("offsetInput"), 0, Math.max(0, project.reference.duration - 1 / project.reference.fps));
    const frameUrl = (kind, seconds) => `/api/projects/${encodeURIComponent(project.id)}/frame?kind=${kind}&time=${seconds.toFixed(6)}`;
    const signal = state.frameAbort.signal;
    const targetTask = request(frameUrl("target", time), { signal }).then(imageFromResponse).then(image => {
      if (seq !== state.frameSeq || state.project !== project) return;
      state.targetImage = image; draw();
    });
    const referenceTask = request(frameUrl("reference", referenceTime), { signal }).then(imageFromResponse).then(image => {
      if (seq !== state.frameSeq || state.project !== project) return;
      /* Keep a durable image URL in the sidebar after the response blob is released. */
      const buffer = document.createElement("canvas"); buffer.width = image.naturalWidth; buffer.height = image.naturalHeight;
      buffer.getContext("2d").drawImage(image, 0, 0); $("referenceImage").src = buffer.toDataURL("image/jpeg", .85);
    });
    const results = await Promise.allSettled([targetTask, referenceTask]);
    if (seq !== state.frameSeq || state.project !== project) return;
    state.loadingFrame = false;
    const failed = results.find(result => result.status === "rejected" && result.reason.name !== "AbortError");
    if (failed) {
      if (results[0].status === "rejected") { state.targetImage = null; state.frameFailed = true; draw(); $("viewerEmpty").hidden = false; }
      notify(`载入画面失败：${errorText(failed.reason)}`, true);
    }
    updateButtons();
  }
  function seek(value, immediate = false) {
    if (!state.project) return;
    const requested = Number(value) || 0;
    state.time = clamp(Math.round(requested * state.project.target.fps) / state.project.target.fps, 0, maxTime());
    invalidatePreview(); updateTimeline(); clearTimeout(state.seekTimer);
    if (immediate) loadFrames(); else state.seekTimer = setTimeout(loadFrames, 120);
  }
  function buildFilmstrip() {
    const project = state.project;
    $("filmstrip").replaceChildren(); $("timelineRuler").replaceChildren();
    for (let index = 0; index < 7; index++) {
      const img = document.createElement("img"); img.alt = ""; img.loading = "lazy"; img.draggable = false;
      img.src = `/api/projects/${encodeURIComponent(project.id)}/frame?kind=target&time=${(maxTime() * (index + .5) / 7).toFixed(6)}`;
      img.addEventListener("error", () => { img.style.visibility = "hidden"; });
      $("filmstrip").append(img);
    }
    for (let index = 0; index <= 4; index++) { const tick = document.createElement("span"); tick.textContent = shortTime(project.target.duration * index / 4); $("timelineRuler").append(tick); }
  }
  function resetConfig() {
    for (const [id, value] of [["offsetInput", 0], ["scaleInput", 1], ["shiftXInput", 0], ["shiftYInput", 0], ["featherInput", 3], ["startInput", 0], ["endInput", ""], ["edgeModeInput", "hold"], ["maskModeInput", "rectangle"], ["differenceThresholdInput", 18], ["donorThresholdInput", .65], ["donorBlockSizeInput", 16], ["unsafePolicyInput", "keep_target"]]) $(id).value = value;
    $("colorMatchInput").checked = false;
    $("donorGuardInput").checked = true; $("differenceThresholdField").hidden = true;
    state.drawMode = "replace"; $("replaceToolInput").checked = true; $("protectToolInput").checked = false;
    $("alignmentBadge").textContent = "待检测"; $("alignmentBadge").classList.remove("matched");
  }
  async function openProject(project, autoAnalyze = false) {
    if (!project?.id || !project.target?.width || !project.reference?.width) throw new Error("服务返回的项目信息不完整，请重新载入素材。");
    state.frameAbort?.abort(); state.previewAbort?.abort(); clearTimeout(state.pollTimer); state.frameSeq++; state.previewSeq++; state.trackSeq++;
    state.project = project; state.regions = []; state.selected = -1; state.time = 0; state.targetImage = null; state.previewImage = null; state.job = null;
    state.mode = "target"; state.showRegions = true; state.previewing = false; state.loadingFrame = false; state.tracking = false;
    state.tracks = []; state.selectedTrackId = null; state.previewStats = null; $("previewReport").hidden = true;
    canvas.width = project.target.width; canvas.height = project.target.height;
    canvas.style.width = ""; canvas.style.height = "";
    resetConfig();
    $("outputNameInput").value = `${project.target.name.replace(/\.[^.]+$/, "")}_修复.mp4`;
    if (!$("outputDirInput").value) $("outputDirInput").value = state.info?.export_defaults?.output_dir || state.info?.defaults?.output_dir || "";
    setExportSettings(baseExportSettings());
    document.body.classList.add("has-project");
    /* Once loaded, importing collapses so the canvas and timeline own the first screen. */
    $("importDetails").open = false;
    $("importSummaryTitle").textContent = "更换素材";
    $("importSummaryHint").textContent = `${project.target.name} + ${project.reference.name}`;
    $("tracksDetails").open = false; $("donorDetails").open = false;
    for (const id of ["editorContent", "inspectorContent", "referencePanel", "exportBtn"]) $(id).hidden = false;
    for (const id of ["emptyState", "inspectorEmpty", "jobPanel"]) $(id).hidden = true;
    $("projectLabel").textContent = project.target.name;
    $("targetFileName").textContent = project.target.name; $("referenceFileName").textContent = project.reference.name;
    $("targetName").textContent = project.target.name; $("targetName").title = project.target.name;
    $("viewerResolution").textContent = `${project.target.width} × ${project.target.height}`;
    $("durationLabel").textContent = formatTime(project.target.duration);
    $("referenceMeta").textContent = `${project.reference.width} × ${project.reference.height} · ${Number(project.reference.fps).toFixed(2).replace(/\.00$/, "")} fps`;
    $("timeSlider").max = maxTime(); $("timeSlider").step = 1 / project.target.fps; $("timeInput").max = maxTime();
    $("startInput").max = project.target.duration; $("endInput").max = project.target.duration;
    $("step1").classList.add("done"); $("step3").classList.remove("done");
    $("toggleRegionsBtn").textContent = "隐藏选区"; $("toggleRegionsBtn").setAttribute("aria-pressed", "true");
    renderRegions(); updateTimeline(); setMode("target"); fitCanvas();
    if (autoAnalyze) await analyze(false);
    else notify("素材已载入。先自动对齐并检测，或直接在画面上框选需要修复的区域。");
    buildFilmstrip(); await loadFrames();
  }
  async function loadSample() {
    if (!state.info?.sample_available || state.busy || isActiveJob()) return;
    setBusy(true); notify("正在载入提供的视频，并分析原版素材与水印区域…");
    try {
      const project = await jsonRequest("/api/projects", { target_path: state.info.sample_paths.target, reference_path: state.info.sample_paths.reference });
      await openProject(project, true);
    } catch (error) { notify(`示例载入失败：${errorText(error)}`, true); }
    finally { setBusy(false); }
  }
  async function analyze(refreshFrames = true) {
    if (!state.project || state.analyzing) return;
    const project = state.project;
    state.analyzing = true; updateButtons();
    notify("正在匹配原版的时间与画面，检测可能需要一些时间…");
    try {
      const result = await jsonRequest(`/api/projects/${encodeURIComponent(project.id)}/analyze`, { time: state.time });
      if (state.project !== project) return;
      for (const [key, id, fallback] of [["offset_seconds", "offsetInput", 0], ["scale", "scaleInput", 1], ["shift_x", "shiftXInput", 0], ["shift_y", "shiftYInput", 0]]) $(id).value = Number.isFinite(Number(result[key])) ? Number(Number(result[key]).toFixed(6)) : fallback;
      state.regions = (Array.isArray(result.regions) ? result.regions : []).map(normalizedRegion); state.selected = state.regions.length ? 0 : -1; state.selectedTrackId = null;
      const suggestedProtections = (Array.isArray(result.protection_regions) ? result.protection_regions : []).slice(0, Math.max(0, 32 - state.tracks.length));
      let addedProtections = 0;
      for (const region of suggestedProtections) {
        const rect = normalizedRegion(region);
        if (state.tracks.some(track => track.mode === "protect" && track.start_time === 0 && track.end_time === null && track.keyframes.length === 1 && ["x", "y", "width", "height"].every(key => track.keyframes[0][key] === rect[key]))) continue;
        const protection = newTrack(region, "protect"); protection.name = `分析建议保护 ${state.tracks.filter(track => track.mode === "protect").length + 1}`;
        protection.keyframes[0].time = 0; state.tracks.push(protection); addedProtections++;
      }
      invalidatePreview(); renderRegions(); updateReferenceCaption();
      const confidence = Number(result.confidence);
      $("alignmentBadge").textContent = Number.isFinite(confidence) ? `匹配 ${Math.round(clamp(confidence, 0, 1) * 100)}%` : "已检测";
      $("alignmentBadge").classList.add("matched");
      const analysisMessage = result.message || (state.regions.length ? `检测完成，已建议 ${state.regions.length} 个局部区域。请检查画面，再生成预览。` : "已完成素材对齐。未找到可靠修补区域，请在画面上手动框选。");
      notify(`${analysisMessage}${addedProtections ? ` 已添加 ${addedProtections} 个疑似原版劣化保护区。` : ""} 分析基于持续差分，不是 OCR 或全文字幕识别。`);
      if (refreshFrames) await loadFrames();
    } catch (error) { if (state.project === project) notify(`自动检测失败：${errorText(error)}。可手动设置偏移与选区后继续。`, true); }
    finally { state.analyzing = false; updateButtons(); }
  }
  function repairConfig(forExport = false) {
    if (!state.project) throw new Error("请先载入两段视频。");
    const settings = forExport ? collectExportSettings() : null;
    if (forExport) validateExportSettings(settings);
    if (!hasReplacement() && (!forExport || settings.video_enabled)) throw new Error("请先框选静态修补区或添加修补轨道。保护区用于保留目标，不能单独作为修补范围。仅音频导出无需选区。");
    for (const id of controls) {
      if ($(id).type === "number" && $(id).value !== "" && !$(id).checkValidity()) {
        revealControl(id);
        throw new Error(`请检查“${controlLabel(id)}”的输入值。`);
      }
    }
    for (const id of ["offsetInput", "scaleInput", "shiftXInput", "shiftYInput", "featherInput", "startInput", "differenceThresholdInput", "donorThresholdInput", "donorBlockSizeInput"]) if ($(id).value.trim() === "") { revealControl(id); throw new Error("请完整填写修复数值参数。"); }
    const start = numberValue("startInput"), end = $("endInput").value === "" ? null : numberValue("endInput");
    if (start >= state.project.target.duration || (end !== null && end <= start)) throw new Error("修复时间范围无效：起点必须早于终点，且位于视频时长以内。");
    return {
      regions: state.regions.map(region => ({ ...region })), offset_seconds: numberValue("offsetInput"), scale: numberValue("scaleInput", 1),
      shift_x: numberValue("shiftXInput"), shift_y: numberValue("shiftYInput"), feather: numberValue("featherInput", 3),
      color_match: $("colorMatchInput").checked, quality: forExport && settings.video_codec === "ffv1" ? "lossless" : "high",
      start_time: start, end_time: end, edge_mode: $("edgeModeInput").value,
      tracks: state.tracks.map(normalizedTrack), mask_mode: $("maskModeInput").value, difference_threshold: numberValue("differenceThresholdInput", 18),
      donor_guard: { enabled: $("donorGuardInput").checked, threshold: numberValue("donorThresholdInput", .65), block_size: numberValue("donorBlockSizeInput", 16) }, unsafe_policy: $("unsafePolicyInput").value,
      ...(forExport ? { export_settings: settings, output_name: $("outputNameInput").value.trim() || null, output_dir: $("outputDirInput").value.trim() || null } : {}),
    };
  }
  async function preview() {
    let config;
    try { config = repairConfig(); } catch (error) { notify(errorText(error), true); return; }
    const project = state.project, revision = state.revision, seq = ++state.previewSeq;
    state.previewAbort?.abort(); state.previewAbort = new AbortController(); state.previewing = true; updateButtons();
    try {
      const response = await request(`/api/projects/${encodeURIComponent(project.id)}/preview-report`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...config, time: state.time }), signal: state.previewAbort.signal });
      const report = await response.json();
      if (!/^data:image\/png;base64,[A-Za-z0-9+/=\s]+$/.test(report.image_url || "")) throw new Error("预览服务未返回有效的 PNG 图像。");
      const image = new Image(); image.src = report.image_url; await image.decode();
      if (seq !== state.previewSeq || revision !== state.revision || state.project !== project) return;
      state.previewImage = image; state.previewStats = report.stats || {}; setMode("preview"); renderPreviewReport();
      const skipped = reportHasSkipped(state.previewStats);
      notify(skipped ? `已生成 ${formatTime(state.time)} 的预览：有疑似劣化或信心不足的像素保留目标，尚未全部修补。请查看下方报告。` : `已生成 ${formatTime(state.time)} 的局部修复预览。保护区保留目标，可切换原画面对比。`);
      $("step3").classList.add("done");
    } catch (error) { if (error.name !== "AbortError" && seq === state.previewSeq) notify(`预览失败：${errorText(error)}`, true); }
    finally { if (seq === state.previewSeq) { state.previewing = false; updateButtons(); } }
  }
  function reportHasSkipped(stats) { return Number(stats?.skipped_pixels || 0) > 0 || (Array.isArray(stats?.skipped_regions) ? stats.skipped_regions.length > 0 : Number(stats?.skipped_regions || 0) > 0) || Number(stats?.unresolved_pixels || 0) > 0 || Number(stats?.unresolved_frames || 0) > 0; }
  function reportSummary(stats = {}) {
    const parts = [];
    const numeric = value => Number.isFinite(Number(value)) ? Number(value) : 0;
    for (const [key, label] of [["replaced_pixels", "替换像素"], ["protected_pixels", "保护像素"], ["skipped_pixels", "跳过像素"], ["unresolved_pixels", "未修补像素"]]) if (stats[key] !== undefined) parts.push(`${label} ${numeric(stats[key]).toLocaleString()}`);
    if (stats.skipped_regions !== undefined) parts.push(`跳过区域 ${Array.isArray(stats.skipped_regions) ? stats.skipped_regions.length : numeric(stats.skipped_regions)}`);
    if (stats.unresolved_frames !== undefined && numeric(stats.unresolved_frames)) parts.push(`存在未修补的帧 ${numeric(stats.unresolved_frames)}`);
    if (Array.isArray(stats.unresolved_ranges) && stats.unresolved_ranges.length) {
      const ranges = stats.unresolved_ranges.slice(0, 5).map(range => `${formatTime(range.start_time ?? range.start ?? range[0])}–${formatTime(range.end_time ?? range.end ?? range[1])}`);
      parts.push(`需检查时间段 ${ranges.join("、")}${stats.unresolved_ranges.length > 5 ? " 等" : ""}`);
    }
    if (stats.outside_region_pixels_unchanged === true || stats.composite_outside_region_pixels_unchanged === true) parts.push("局部合成选区外像素保持目标");
    if (Array.isArray(stats.warnings)) for (const warning of stats.warnings) if (typeof warning === "string") parts.push(warning);
    if (stats.unresolved && typeof stats.unresolved === "string") parts.push(stats.unresolved);
    return parts.length ? parts.join("；") : "预览已生成，请逐帧检查字幕边缘、移动轨道及保护主体。";
  }
  function renderPreviewReport() {
    $("previewReport").hidden = !state.previewStats; if (!state.previewStats) return;
    $("previewReportBadge").textContent = reportHasSkipped(state.previewStats) ? "含未修补区域" : "请核对预览";
    $("previewReportText").textContent = reportSummary(state.previewStats);
    $("previewReport").classList.toggle("unresolved", reportHasSkipped(state.previewStats));
  }
  function renderJob() {
    const job = state.job; if (!job) return;
    $("jobPanel").hidden = false;
    const progress = clamp(Number(job.progress) || 0, 0, 1);
    $("jobProgress").value = progress; $("jobPercent").textContent = `${Math.round(progress * 100)}%`;
    $("jobMessage").textContent = job.error || job.message || "准备处理视频…";
    $("cancelJobBtn").hidden = !isActiveJob();
    $("downloadLink").hidden = job.status !== "completed" || !job.download_url;
    $("jobOutputPath").hidden = job.status !== "completed" || !job.output_path;
    $("jobOutputPath").textContent = job.output_path ? `已保存：${job.output_path}` : "";
    $("revealOutputBtn").hidden = job.status !== "completed" || !job.output_path;
    $("revealOutputBtn").textContent = isNative() ? "在文件夹中显示" : "复制保存路径";
    $("jobTitle").textContent = job.status === "completed" && reportHasSkipped(job.stats) ? "导出完成 · 有待检查" : ({ queued: "等待处理", running: "正在导出", completed: "导出完成", failed: "导出失败", cancelled: "已取消导出" })[job.status] || "导出任务";
    if (job.status === "completed" && job.download_url) {
      /* Downloads are restricted to this local server, even if an unexpected URL is returned. */
      const link = new URL(job.download_url, location.origin);
      if (link.origin === location.origin) { $("downloadLink").href = link.href; $("downloadLink").download = job.output_name || "repaired-video"; }
      else { $("downloadLink").hidden = true; notify("服务返回了无效的下载地址。", true); }
    }
    const clamped = Number(job.stats?.clamped_frames || 0);
    const statsParts = [];
    if (clamped) statsParts.push(`${clamped} 帧的原版时间不足，已在选区内使用首帧 / 尾帧补齐。`);
    if (job.stats) statsParts.push(reportSummary(job.stats));
    if (reportHasSkipped(job.stats)) statsParts.push("部分像素保留目标，仍可能含水印或字幕，尚未全部修补。");
    $("jobStats").hidden = !statsParts.length; $("jobStats").textContent = statsParts.join(" ");
    updateButtons();
  }
  async function pollJob(jobId) {
    try {
      const response = await request(`/api/jobs/${encodeURIComponent(jobId)}`);
      const job = await response.json();
      if (state.job?.id !== jobId) return;
      state.job = job; renderJob();
      if (isActiveJob()) state.pollTimer = setTimeout(() => pollJob(jobId), 900);
      else if (job.status === "completed") {
        $("step3").classList.add("done");
        const saved = job.output_path ? `已保存到：${job.output_path}` : "可在右侧下载。";
        notify(reportHasSkipped(job.stats) ? `已导出，但有保留目标的候选像素，需检查水印或字幕残留。${saved} 请按报告中的时间段定位检查。` : `导出完成，${saved} 请检查字幕边缘、移动轨道与保护区。`);
      }
      else if (job.status === "failed") notify(`导出失败：${job.error || job.message || "请调整参数后重试。"}`, true);
    } catch (error) {
      if (state.job?.id !== jobId) return;
      $("jobMessage").textContent = `暂时无法获取进度，正在重连：${errorText(error)}`;
      state.pollTimer = setTimeout(() => pollJob(jobId), 2500);
    }
  }
  async function exportVideo() {
    if (isActiveJob() || state.busy) return;
    let config;
    try { config = repairConfig(true); } catch (error) { exportNotice(errorText(error), true); return; }
    setBusy(true);
    try {
      state.job = await jsonRequest(`/api/projects/${encodeURIComponent(state.project.id)}/jobs`, config);
      closeExportDialog();
      renderJob(); clearTimeout(state.pollTimer); pollJob(state.job.id);
      notify(config.export_settings.video_enabled ? "导出任务已创建。将先局部合成，再按所选视频和音频参数输出。" : "音频导出任务已创建，将使用目标视频的音轨。");
      if (window.innerWidth < 980) $("jobPanel").scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (error) { exportNotice(`无法开始导出：${errorText(error)}`, true); notify(`无法开始导出：${errorText(error)}`, true); }
    finally { setBusy(false); }
  }
  async function shutdown() {
    $("shutdownBtn").disabled = true;
    try {
      if (isNative()) { await nativeRequest("close_window"); $("shutdownBtn").disabled = false; return; }
      const response = await request("/api/shutdown", { method: "POST" });
      const result = await response.json();
      state.exited = true; state.frameSeq++; state.previewSeq++;
      state.frameAbort?.abort(); state.previewAbort?.abort();
      clearTimeout(state.pollTimer); clearTimeout(state.seekTimer);
      const screen = document.createElement("main"); screen.className = "empty-state exit-screen"; screen.setAttribute("role", "status");
      const heading = document.createElement("h1"); heading.textContent = "本地工具已退出";
      const message = document.createElement("p"); message.textContent = result.message || "可以关闭这个页面。";
      const hint = document.createElement("p"); hint.className = "empty-hint"; hint.textContent = "再次使用时，请重新打开软件。";
      screen.append(icon("check"), heading, message, hint); document.body.replaceChildren(screen);
    } catch (error) { notify(`退出失败：${errorText(error)}`, true); $("shutdownBtn").disabled = false; }
  }
  function canvasPoint(event) {
    const rect = canvas.getBoundingClientRect();
    return { x: clamp((event.clientX - rect.left) * canvas.width / rect.width, 0, canvas.width), y: clamp((event.clientY - rect.top) * canvas.height / rect.height, 0, canvas.height) };
  }
  canvas.addEventListener("pointerdown", event => {
    if (!state.project || !state.targetImage || state.analyzing || state.busy || state.tracking || event.button !== 0) return;
    event.preventDefault(); canvas.focus();
    const point = canvasPoint(event);
    const contains = region => region && point.x >= region.x && point.x <= region.x + region.width && point.y >= region.y && point.y <= region.y + region.height;
    const trackHit = event.shiftKey ? null : [...state.tracks].reverse().find(track => track.mode === state.drawMode && trackIsActive(track) && contains(regionAtTrackTime(track)));
    const hit = event.shiftKey || trackHit || state.drawMode === "protect" ? -1 : state.regions.findLastIndex(contains);
    if (!trackHit && hit < 0 && ((state.drawMode === "protect" && state.tracks.length >= 32) || (state.drawMode === "replace" && state.regions.length >= 32))) { notify("静态选区和动态轨道分别最多 32 个。", true); return; }
    invalidatePreview(); state.showRegions = true; $("toggleRegionsBtn").textContent = "隐藏选区"; $("toggleRegionsBtn").setAttribute("aria-pressed", "true");
    if (trackHit) {
      state.selected = -1; state.selectedTrackId = trackHit.id;
      state.drag = { kind: "move", start: point, original: regionAtTrackTime(trackHit), originalFrames: trackHit.keyframes.map(frame => ({ ...frame })), trackId: trackHit.id, pointerId: event.pointerId };
    } else if (hit >= 0) { state.selected = hit; state.selectedTrackId = null; state.drag = { kind: "move", start: point, original: { ...state.regions[hit] }, pointerId: event.pointerId }; }
    else if (state.drawMode === "protect") {
      const track = newTrack({ ...point, width: 1, height: 1 }, "protect"); state.tracks.push(track); state.selected = -1; state.selectedTrackId = track.id; openTracks();
      state.drag = { kind: "draw", start: point, trackId: track.id, pointerId: event.pointerId };
    } else { state.regions.push(normalizedRegion({ ...point, width: 1, height: 1 })); state.selected = state.regions.length - 1; state.selectedTrackId = null; state.drag = { kind: "draw", start: point, pointerId: event.pointerId }; }
    canvas.setPointerCapture(event.pointerId); renderRegions(); draw();
  });
  canvas.addEventListener("pointermove", event => {
    if (!state.drag || event.pointerId !== state.drag.pointerId) return;
    const point = canvasPoint(event), drag = state.drag;
    const region = drag.kind === "draw" ? normalizedRegion({ x: Math.min(point.x, drag.start.x), y: Math.min(point.y, drag.start.y), width: Math.abs(point.x - drag.start.x), height: Math.abs(point.y - drag.start.y) }) : normalizedRegion({ ...drag.original, x: clamp(drag.original.x + point.x - drag.start.x, 0, canvas.width - drag.original.width), y: clamp(drag.original.y + point.y - drag.start.y, 0, canvas.height - drag.original.height) });
    writeSelectedRect(region);
    syncCoordinateInputs(); draw();
  });
  function endDrag(event) {
    if (!state.drag || event.pointerId !== state.drag.pointerId) return;
    const drag = state.drag, region = selectedRect(); state.drag = null;
    if (canvas.hasPointerCapture(event.pointerId)) canvas.releasePointerCapture(event.pointerId);
    if (event.type === "pointercancel") rollbackDrag(drag);
    else if (drag.kind === "draw" && region && (region.width < 3 || region.height < 3)) rollbackDrag(drag);
    renderRegions(); draw();
  }
  function rollbackDrag(drag) {
    if (drag.trackId) {
      const track = state.tracks.find(item => item.id === drag.trackId);
      if (drag.kind === "draw") { state.tracks = state.tracks.filter(item => item.id !== drag.trackId); state.selectedTrackId = null; }
      else if (track) track.keyframes = drag.originalFrames;
    } else if (drag.kind === "draw") { state.regions.splice(state.selected, 1); state.selected = state.regions.length - 1; }
    else state.regions[state.selected] = drag.original;
  }
  canvas.addEventListener("pointerup", endDrag); canvas.addEventListener("pointercancel", endDrag);
  canvas.addEventListener("keydown", event => {
    if (event.key === "Escape" && state.drag) { const drag = state.drag; state.drag = null; rollbackDrag(drag); if (canvas.hasPointerCapture(drag.pointerId)) canvas.releasePointerCapture(drag.pointerId); renderRegions(); draw(); event.preventDefault(); return; }
    if (!state.project || state.tracking || !selectedRect()) return;
    if (event.key === "Delete" || event.key === "Backspace") { event.preventDefault(); if (state.selectedTrackId) removeTrack(state.selectedTrackId); else removeRegion(state.selected); return; }
    const movement = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[event.key];
    if (movement) {
      event.preventDefault(); const region = { ...selectedRect() }, amount = event.shiftKey ? 10 : 1;
      region.x = clamp(region.x + movement[0] * amount, 0, canvas.width - region.width); region.y = clamp(region.y + movement[1] * amount, 0, canvas.height - region.height);
      try { writeSelectedRect(region); regionChanged(); } catch (error) { notify(errorText(error), true); }
    }
  });
  for (const [id, key] of [["regionX", "x"], ["regionY", "y"], ["regionWidth", "width"], ["regionHeight", "height"]]) {
    $(id).addEventListener("change", () => {
      const current = selectedRect(); if (!current) return;
      try { writeSelectedRect({ ...current, [key]: numberValue(id, key === "width" || key === "height" ? 1 : 0) }); $(id).value = selectedRect()[key]; regionChanged(); }
      catch (error) { $(id).value = current[key]; notify(errorText(error), true); }
    });
  }
  for (const id of controls) $(id).addEventListener("input", () => {
    invalidatePreview();
    if (id === "offsetInput" && state.project) { updateReferenceCaption(); clearTimeout(state.seekTimer); state.seekTimer = setTimeout(loadFrames, 220); }
    if (id === "edgeModeInput") updateReferenceCaption();
    if (id === "maskModeInput") $("differenceThresholdField").hidden = $("maskModeInput").value !== "difference";
  });
  $("uploadForm").addEventListener("submit", async event => {
    event.preventDefault(); if (state.busy || isActiveJob()) return;
    if (isNative()) {
      if (!state.nativePaths.target || !state.nativePaths.reference) { notify("请先选择待修复视频和对应的原版素材。", true); return; }
      setBusy(true); notify("正在读取本机选中的视频素材…");
      try { const project = await jsonRequest("/api/projects", { target_path: state.nativePaths.target, reference_path: state.nativePaths.reference }); await openProject(project); }
      catch (error) { notify(`素材载入失败：${errorText(error)}`, true); }
      finally { setBusy(false); }
      return;
    }
    const target = $("targetFile").files[0], reference = $("referenceFile").files[0];
    if (!target || !reference) { notify("请选择待修复视频和对应的原版素材。", true); return; }
    const body = new FormData(); body.append("target", target); body.append("reference", reference); setBusy(true); notify("正在载入两段视频…大文件可能需要一些时间。");
    try { const response = await request("/api/projects/upload", { method: "POST", body }); await openProject(await response.json()); }
    catch (error) { notify(`素材载入失败：${errorText(error)}`, true); } finally { setBusy(false); }
  });
  for (const [id, kind, label] of [["targetFile", "target", "targetFileName"], ["referenceFile", "reference", "referenceFileName"]]) $(id).addEventListener("click", async event => {
    if (!isNative()) return;
    event.preventDefault();
    try {
      const path = await nativeRequest("pick_video");
      if (path) { state.nativePaths[kind] = path; $(label).textContent = path.split(/[\\/]/).pop(); $(kind === "target" ? "targetPath" : "referencePath").value = path; }
    } catch (error) { notify(`选择视频失败：${errorText(error)}`, true); }
  });
  for (const [id, label] of [["targetFile", "targetFileName"], ["referenceFile", "referenceFileName"]]) $(id).addEventListener("change", () => { $(label).textContent = $(id).files[0]?.name || (id === "targetFile" ? "选择带水印的视频" : "选择对应的无水印原版"); });
  $("pathForm").addEventListener("submit", async event => {
    event.preventDefault(); if (state.busy || isActiveJob()) return;
    setBusy(true); notify("正在读取本机视频路径…");
    try { const project = await jsonRequest("/api/projects", { target_path: $("targetPath").value.trim(), reference_path: $("referencePath").value.trim() }); await openProject(project); }
    catch (error) { notify(`路径载入失败：${errorText(error)}`, true); } finally { setBusy(false); }
  });
  $("cancelJobBtn").addEventListener("click", async () => {
    if (!isActiveJob()) return;
    const id = state.job.id; $("cancelJobBtn").disabled = true;
    try { await request(`/api/jobs/${encodeURIComponent(id)}/cancel`, { method: "POST" }); clearTimeout(state.pollTimer); await pollJob(id); }
    catch (error) { notify(`无法取消任务：${errorText(error)}`, true); }
    finally { $("cancelJobBtn").disabled = false; }
  });
  $("sampleBtn").addEventListener("click", loadSample); $("emptySampleBtn").addEventListener("click", loadSample);
  $("analyzeBtn").addEventListener("click", () => analyze()); $("addRegionBtn").addEventListener("click", addRegion);
  $("addProtectTrackBtn").addEventListener("click", addProtectTrack); $("convertTrackBtn").addEventListener("click", convertSelectionToTrack); $("autoTrackBtn").addEventListener("click", autoTrackSelection);
  for (const [id, mode] of [["replaceToolInput", "replace"], ["protectToolInput", "protect"]]) $(id).addEventListener("change", () => { if ($(id).checked) setDrawMode(mode); });
  for (const [id, key] of [["trackNameInput", "name"], ["trackModeInput", "mode"], ["trackInterpolationInput", "interpolation"], ["trackStartInput", "start_time"], ["trackEndInput", "end_time"]]) $(id).addEventListener("change", () => {
    const track = selectedTrack(); if (!track) return;
    const value = key === "start_time" ? numberValue(id) : key === "end_time" ? ($(id).value === "" ? null : numberValue(id)) : $(id).value.trim();
    try {
      const candidate = { ...track, [key]: value };
      if (key === "start_time" || key === "end_time") {
        const start = candidate.start_time, end = candidate.end_time ?? state.project.target.duration;
        if (!Number.isFinite(start) || start < 0 || start >= end || end > state.project.target.duration) throw new Error("轨道生效范围无效，请检查起点与终点。");
        const boundaryStart = regionAtTrackTime(track, start), boundaryEnd = regionAtTrackTime(track, end);
        candidate.keyframes = [{ time: start, ...boundaryStart }, ...track.keyframes.filter(frame => frame.time > start && frame.time < end), { time: end, ...boundaryEnd }];
      }
      const validated = normalizedTrack(candidate); Object.assign(track, validated); regionChanged();
    }
    catch (error) { $(id).value = track[key] ?? ""; notify(errorText(error), true); }
  });
  $("upsertKeyframeBtn").addEventListener("click", () => {
    const track = selectedTrack(), region = selectedRect(); if (!track || !region) return;
    try { upsertTrackFrame(track, region); regionChanged(); notify(`已记录 ${formatTime(state.time)} 的关键帧，可调整上方坐标或拖动框。`); }
    catch (error) { notify(errorText(error), true); }
  });
  $("applyKeyframeJsonBtn").addEventListener("click", () => {
    const track = selectedTrack(); if (!track) return;
    try { const updated = normalizedTrack({ ...track, keyframes: JSON.parse($("keyframeJsonInput").value) }); track.keyframes = updated.keyframes; regionChanged(); notify(`已应用 ${updated.keyframes.length} 个关键帧。请定位各时间检查轨道。`); }
    catch (error) { notify(`关键帧未应用：${errorText(error)}`, true); }
  });
  $("previewBtn").addEventListener("click", preview); $("exportBtn").addEventListener("click", openExportDialog);
  $("exportSettingsBtn").addEventListener("click", openExportDialog);
  $("closeExportBtn").addEventListener("click", closeExportDialog); $("cancelExportBtn").addEventListener("click", closeExportDialog);
  $("exportDialog").addEventListener("close", () => { document.body.classList.remove("export-open"); updateButtons(); });
  $("exportDialog").addEventListener("cancel", event => { if (state.busy) event.preventDefault(); });
  $("exportForm").addEventListener("submit", event => { event.preventDefault(); exportVideo(); });
  $("exportPresetInput").addEventListener("change", () => applyExportPreset($("exportPresetInput").value));
  $("toggleSavePresetBtn").addEventListener("click", () => { $("savePresetRow").hidden = !$("savePresetRow").hidden; if (!$("savePresetRow").hidden) $("presetNameInput").focus(); });
  $("savePresetBtn").addEventListener("click", savePreset); $("deletePresetBtn").addEventListener("click", deletePreset);
  const exportControlIds = [...Object.values(exportFieldMap), "matchSizeInput", "matchFpsInput", "exportWidthInput", "exportHeightInput", "exportFpsInput"];
  for (const id of exportControlIds) $(id).addEventListener("input", () => { $("exportPresetInput").value = "custom"; syncExportUI(id); });
  $("outputNameInput").addEventListener("change", syncOutputExtension);
  $("outputDirInput").addEventListener("input", () => exportNotice("请输入已有文件夹的完整路径；同名文件会提示，请修改文件名。"));
  $("matchAllSourceBtn").addEventListener("click", () => {
    $("matchSizeInput").checked = true; $("matchFpsInput").checked = true;
    const target = state.project?.target;
    const field = target?.field_order || "progressive";
    $("fieldOrderInput").value = ["tff", "bff"].includes(field) ? field : "progressive";
    $("pixelAspectInput").value = target?.pixel_aspect || target?.sample_aspect_ratio || "1:1";
    $("exportPresetInput").value = "custom"; syncExportUI("match");
  });
  for (const kind of ["video", "audio"]) {
    $(`${kind}SectionToggle`).addEventListener("click", () => {
      const button = $(`${kind}SectionToggle`), fields = $(`${kind}ExportFields`), expanded = button.getAttribute("aria-expanded") === "true";
      button.setAttribute("aria-expanded", String(!expanded)); fields.hidden = expanded;
    });
    /* Turning a stream on reveals its settings; they stay reachable when turned off. */
    $(`${kind}EnabledInput`).addEventListener("change", () => {
      if (!$(`${kind}EnabledInput`).checked) return;
      $(`${kind}SectionToggle`).setAttribute("aria-expanded", "true"); $(`${kind}ExportFields`).hidden = false;
    });
  }
  $("pickDirectoryBtn").addEventListener("click", async () => {
    if (!isNative()) { $("outputDirInput").focus(); $("outputDirInput").select(); exportNotice("浏览器中请直接输入本机文件夹完整路径；桌面版支持选择文件夹。"); return; }
    $("pickDirectoryBtn").disabled = true;
    try { const path = await nativeRequest("pick_directory", $("outputDirInput").value.trim()); if (path) { $("outputDirInput").value = path; exportNotice("已选择本机保存目录。"); } }
    catch (error) { exportNotice(`选择目录失败：${errorText(error)}`, true); }
    finally { $("pickDirectoryBtn").disabled = false; }
  });
  $("revealOutputBtn").addEventListener("click", async () => {
    const path = state.job?.output_path; if (!path) return;
    try {
      if (isNative()) await nativeRequest("reveal_path", path);
      else { await navigator.clipboard.writeText(path); notify(`已复制保存路径：${path}`); }
    } catch (error) { notify(`文件已保存至 ${path}。${errorText(error)}`, true); }
  });
  $("shutdownBtn").addEventListener("click", shutdown);
  $("updatesEntryBtn").addEventListener("click", () => { void checkUpdates(true, true); });
  $("checkUpdatesBtn").addEventListener("click", () => { void checkUpdates(true, true); });
  $("updateBadgeBtn").addEventListener("click", openUpdatesDialog);
  $("closeUpdatesBtn").addEventListener("click", closeUpdatesDialog);
  $("openReleaseBtn").addEventListener("click", openReleasePage);
  $("updatesDialog").addEventListener("close", () => {
    if (state.updateReturnFocus?.isConnected && typeof state.updateReturnFocus.focus === "function") state.updateReturnFocus.focus();
    state.updateReturnFocus = null;
  });
  $("targetViewBtn").addEventListener("click", () => setMode("target")); $("previewViewBtn").addEventListener("click", () => setMode("preview"));
  $("dismissNotice").addEventListener("click", () => { $("notice").hidden = true; });
  $("noticeMoreBtn").addEventListener("click", () => {
    const collapsed = $("notice").classList.toggle("collapsed");
    $("noticeMoreBtn").textContent = collapsed ? "展开" : "收起"; $("noticeMoreBtn").setAttribute("aria-expanded", String(!collapsed));
  });
  $("timeSlider").addEventListener("input", event => seek(event.target.value));
  $("timeSlider").addEventListener("change", event => seek(event.target.value, true));
  $("timeInput").addEventListener("change", event => seek(event.target.value, true));
  $("timeInput").addEventListener("input", event => { if (Number.isFinite(event.target.valueAsNumber)) seek(event.target.value); });
  $("prevFrameBtn").addEventListener("click", () => seek(state.time - 1 / state.project.target.fps, true));
  $("nextFrameBtn").addEventListener("click", () => seek(state.time + 1 / state.project.target.fps, true));
  $("toggleRegionsBtn").addEventListener("click", () => { state.showRegions = !state.showRegions; $("toggleRegionsBtn").textContent = state.showRegions ? "隐藏选区" : "显示选区"; $("toggleRegionsBtn").setAttribute("aria-pressed", String(state.showRegions)); draw(); });
  new ResizeObserver(() => { fitCanvas(); draw(); }).observe($("viewerStage"));
  async function initialize() {
    updateButtons(); await loadPresets();
    if (isNative()) { $("uploadForm").noValidate = true; $("targetFile").required = false; $("referenceFile").required = false; }
    $("directoryHint").textContent = isNative() ? "选择本机目录，或直接输入完整路径。" : "浏览器中可手动输入本机目录，桌面版支持选择文件夹。";
    updateButtons();
    try {
      const response = await request("/api/info"); state.info = await response.json();
      $("appVersion").textContent = `本地工作台 · ${displayVersion(state.info.version || "0.0.1")}`;
      $("outputDirInput").value = state.info.export_defaults?.output_dir || state.info.defaults?.output_dir || "";
      const samples = !!state.info.sample_available && !!state.info.sample_paths?.target && !!state.info.sample_paths?.reference;
      $("sampleBtn").hidden = !samples; $("emptySampleBtn").hidden = !samples;
      $("emptyImportHint").textContent = samples ? "已找到你提供的原版与水印视频，也可自行导入素材。" : "先选择待修复视频与原版素材，即可开始。";
      void checkUpdates(false, false);
    } catch (error) { notify(errorText(error), true); }
  }
  initialize();
})();
