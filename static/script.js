(() => {
  "use strict";

  const byId = (id) => document.getElementById(id);
  const fileInput = byId("mediaFile");
  const dropZone = byId("dropZone");
  const fileTab = byId("fileTab");
  const linkTab = byId("linkTab");
  const filePanel = byId("filePanel");
  const linkPanel = byId("linkPanel");
  const historyStorageKey = "anila-conversion-history-v1";
  const themeStorageKey = "anila-theme-v1";
  const maxFileSize = 200 * 1024 * 1024;
  const activeDownloads = new Set();
  let selectedFile = null;
  let toastTimer = null;

  const formatBytes = (bytes) => {
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  };

  const configureAudioQuality = (formatSelectId, qualitySelectId) => {
    const formatSelect = byId(formatSelectId);
    const qualitySelect = byId(qualitySelectId);
    if (!formatSelect || !qualitySelect) return;
    const renderOptions = () => {
      const isWav = formatSelect.value === "wav";
      const options = isWav
        ? [["pcm_s16le", "WAV · 16-bit PCM"], ["pcm_s24le", "WAV · 24-bit PCM"]]
        : [["192k", "MP3 · 192 kb/s"], ["320k", "MP3 · 320 kb/s"], ["128k", "MP3 · 128 kb/s"]];
      qualitySelect.replaceChildren(...options.map(([value, label]) => {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = label;
        return option;
      }));
    };
    formatSelect.addEventListener("change", renderOptions);
    renderOptions();
  };

  configureAudioQuality("outputFormat", "audioQuality");
  configureAudioQuality("linkOutputFormat", "linkAudioQuality");

  const showToast = (message) => {
    const toast = byId("toast");
    if (!toast) return;
    toast.textContent = message;
    toast.classList.remove("hidden");
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => toast.classList.add("hidden"), 3200);
  };

  const showPanel = (panel) => {
    const showFile = panel === "file";
    if (!filePanel || !linkPanel) return;
    filePanel.classList.toggle("hidden", !showFile);
    linkPanel.classList.toggle("hidden", showFile);
    fileTab.classList.toggle("is-active", showFile);
    linkTab.classList.toggle("is-active", !showFile);
    fileTab.setAttribute("aria-selected", String(showFile));
    linkTab.setAttribute("aria-selected", String(!showFile));
  };

  if (fileTab && linkTab) {
    fileTab.addEventListener("click", () => showPanel("file"));
    linkTab.addEventListener("click", () => showPanel("link"));
  }

  const setStatus = (element, message, isError = true) => {
    if (!element) return;
    element.textContent = message;
    if (message) element.dataset.state = isError ? "error" : "success";
    else delete element.dataset.state;
  };

  const revokePreview = () => {
    const audio = byId("audioPreview");
    if (audio && audio.src.startsWith("blob:")) URL.revokeObjectURL(audio.src);
    if (audio) audio.removeAttribute("src");
    if (audio) audio.load();
  };

  const resetConversion = () => {
    const result = byId("conversionResult");
    if (result) result.classList.add("hidden");
    const output = byId("audioOutput");
    if (output) output.classList.add("hidden");
    const download = byId("downloadButton");
    if (download) {
      download.disabled = true;
      delete download.dataset.downloadUrl;
      delete download.dataset.filename;
      delete download.dataset.format;
    }
    const progress = byId("conversionProgress");
    if (progress) progress.value = 0;
    const label = byId("progressLabel");
    if (label) label.textContent = "0%";
    revokePreview();
    setStatus(byId("uploadStatus"), "");
  };

  const selectFile = (file) => {
    if (!fileInput || !file) return;
    if (file.size > maxFileSize) {
      fileInput.value = "";
      selectedFile = null;
      byId("convertButton").disabled = true;
      setStatus(byId("uploadStatus"), "This file is larger than the 200 MB limit.");
      return;
    }
    selectedFile = file;
    fileInput.value = "";
    resetConversion();
    byId("fileName").textContent = file.name;
    byId("fileSize").textContent = formatBytes(file.size);
    byId("fileSummary").classList.remove("hidden");
    byId("dropTitle").innerHTML = "<strong>Choose a different file</strong>";
    byId("convertButton").disabled = false;
  };

  if (fileInput) {
    fileInput.addEventListener("change", () => {
      if (fileInput.files && fileInput.files[0]) selectFile(fileInput.files[0]);
    });
  }
  if (dropZone) {
    ["dragenter", "dragover"].forEach((eventName) => dropZone.addEventListener(eventName, (event) => {
      event.preventDefault();
      dropZone.classList.add("is-dragging");
    }));
    ["dragleave", "drop"].forEach((eventName) => dropZone.addEventListener(eventName, (event) => {
      event.preventDefault();
      dropZone.classList.remove("is-dragging");
    }));
    dropZone.addEventListener("drop", (event) => {
      const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
      if (file) selectFile(file);
    });
  }

  const clearFile = byId("clearFile");
  if (clearFile) {
    clearFile.addEventListener("click", () => {
      selectedFile = null;
      byId("fileSummary").classList.add("hidden");
      byId("dropTitle").innerHTML = 'Drop a video here or <strong>browse files</strong>';
      byId("convertButton").disabled = true;
      resetConversion();
    });
  }

  const updateProgress = (value, label) => {
    const progress = Math.max(0, Math.min(100, value));
    byId("conversionProgress").value = progress;
    byId("progressLabel").textContent = `${progress}%`;
    byId("resultState").textContent = label;
  };

  const readJson = async (response) => {
    let data;
    try {
      data = await response.json();
    } catch {
      throw new Error("The server returned an unreadable response. Please try again.");
    }
    if (!response.ok) throw new Error(data.error || "The server could not complete this request.");
    return data;
  };

  const loadHistory = () => {
    try {
      const history = JSON.parse(localStorage.getItem(historyStorageKey) || "[]");
      return Array.isArray(history)
        ? history.filter((item) => item
          && /^[a-f0-9]{32}$/.test(item.jobId)
          && ["mp3", "wav"].includes(item.format)
          && typeof item.filename === "string")
        : [];
    } catch {
      return [];
    }
  };

  const saveHistoryEntry = (entry) => {
    try {
      const history = [entry, ...loadHistory()].slice(0, 20);
      localStorage.setItem(historyStorageKey, JSON.stringify(history));
      renderHistory();
    } catch {
      showToast("Conversion is ready, but browser history could not be saved.");
    }
  };

  const renderHistory = () => {
    const list = byId("historyList");
    if (!list) return;
    const history = loadHistory();
    list.replaceChildren();
    byId("historyEmpty").classList.toggle("hidden", history.length > 0);
    history.forEach((item) => {
      const row = document.createElement("li");
      row.className = "history-item";
      const badge = document.createElement("span");
      badge.className = "history-format";
      badge.textContent = item.format.toUpperCase();
      const copy = document.createElement("span");
      copy.className = "history-copy";
      const name = document.createElement("strong");
      name.textContent = item.filename;
      const details = document.createElement("span");
      details.textContent = `${formatBytes(Number(item.size) || 0)} · ${new Date(item.createdAt).toLocaleString()}`;
      copy.append(name, details);
      const link = document.createElement("button");
      link.type = "button";
      link.className = "history-download";
      link.dataset.downloadUrl = `/api/download/${item.jobId}/${item.format}`;
      link.dataset.filename = item.filename;
      link.dataset.format = item.format;
      link.textContent = "Download";
      link.setAttribute("aria-label", `Download ${item.filename}`);
      row.append(badge, copy, link);
      list.append(row);
    });
  };

  const pollJob = async (jobId) => {
    const deadline = Date.now() + 20 * 60 * 1000;
    while (Date.now() < deadline) {
      const response = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`, { headers: { Accept: "application/json" } });
      const job = await readJson(response);
      if (job.state === "error") throw new Error(job.error || "Conversion failed.");
      updateProgress(job.progress || 0, job.state === "done" ? "Audio ready" : "Converting audio");
      byId("conversionMessage").textContent = job.message || "Converting your video to audio.";
      if (job.state === "done") return job;
      await new Promise((resolve) => window.setTimeout(resolve, 900));
    }
    throw new Error("The conversion is taking longer than expected. Please try a shorter video.");
  };

  const convertButton = byId("convertButton");
  if (convertButton) {
    convertButton.addEventListener("click", () => {
      if (!selectedFile) return;
      const format = byId("outputFormat").value;
      const quality = byId("audioQuality").value;
      const formData = new FormData();
      formData.append("file", selectedFile, selectedFile.name);
      formData.append("format", format);
      formData.append("quality", quality);
      const result = byId("conversionResult");
      const status = byId("uploadStatus");
      const originalLabel = convertButton.innerHTML;
      result.classList.remove("hidden");
      byId("audioOutput").classList.add("hidden");
      byId("downloadButton").disabled = true;
      convertButton.disabled = true;
      setStatus(status, "");
      byId("conversionMessage").textContent = "Uploading your file securely.";
      updateProgress(0, "Uploading video");

      const xhr = new XMLHttpRequest();
      xhr.open("POST", "/api/convert");
      xhr.setRequestHeader("Accept", "application/json");
      xhr.upload.addEventListener("progress", (event) => {
        if (event.lengthComputable) {
          const progress = Math.round((event.loaded / event.total) * 7);
          updateProgress(progress, "Uploading video");
        }
      });
      xhr.addEventListener("load", async () => {
        let payload;
        try {
          payload = JSON.parse(xhr.responseText);
        } catch {
          setStatus(status, "The server returned an unreadable response. Please try again.");
          convertButton.disabled = false;
          convertButton.innerHTML = originalLabel;
          return;
        }
        if (xhr.status < 200 || xhr.status >= 300) {
          setStatus(status, payload.error || "The server could not accept this file.");
          result.classList.add("hidden");
          convertButton.disabled = false;
          convertButton.innerHTML = originalLabel;
          return;
        }
        try {
          byId("conversionMessage").textContent = "Your upload is ready. Converting audio.";
          const job = await pollJob(payload.job_id);
          const previewUrl = job.file_url;
          const audio = byId("audioPreview");
          audio.src = previewUrl;
          audio.load();
          const download = byId("downloadButton");
          download.dataset.downloadUrl = previewUrl.replace("/api/files/", "/api/download/");
          download.dataset.filename = `${job.filename}.${job.format}`;
          download.dataset.format = job.format;
          download.disabled = false;
          byId("audioOutput").classList.remove("hidden");
          saveHistoryEntry({
            jobId: payload.job_id,
            filename: `${job.filename}.${job.format}`,
            format: job.format,
            size: Number(job.output_size) || 0,
            createdAt: new Date().toISOString(),
          });
          setStatus(status, "Conversion complete. Preview or download your audio.", false);
          showToast("Your audio is ready to preview and download.");
        } catch (error) {
          setStatus(status, error.message || "The conversion could not be completed.");
          byId("conversionMessage").textContent = "Conversion could not be completed.";
        } finally {
          convertButton.disabled = false;
          convertButton.innerHTML = originalLabel;
        }
      });
      xhr.addEventListener("error", () => {
        setStatus(status, "Could not reach the server. Check your connection and try again.");
        result.classList.add("hidden");
        convertButton.disabled = false;
        convertButton.innerHTML = originalLabel;
      });
      xhr.addEventListener("timeout", () => {
        setStatus(status, "The upload took too long. Check your connection and try again.");
        result.classList.add("hidden");
        convertButton.disabled = false;
        convertButton.innerHTML = originalLabel;
      });
      xhr.timeout = 10 * 60 * 1000;
      xhr.send(formData);
    });
  }

  const startAudioDownload = async (button) => {
    if (button.disabled) return;

    let downloadUrl;
    let filename;
    let format;
    try {
      const parsedUrl = new URL(button.dataset.downloadUrl, window.location.href);
      const match = parsedUrl.pathname.match(/^\/api\/(?:files|download)\/([a-f0-9]{32})\/(mp3|wav)$/);
      if (parsedUrl.origin !== window.location.origin || !match || match[2] !== button.dataset.format) {
        throw new Error("This is not a valid ANILA audio download link.");
      }
      downloadUrl = parsedUrl;
      downloadUrl.pathname = `/api/download/${match[1]}/${match[2]}`;
      filename = button.dataset.filename;
      format = match[2];
      if (!filename || filename.includes("/") || filename.includes("\\")) {
        throw new Error("The audio filename is invalid.");
      }
    } catch (error) {
      setStatus(byId("uploadStatus"), error.message || "The audio download link is invalid.");
      return;
    }

    const requestKey = downloadUrl.pathname;
    if (activeDownloads.has(requestKey)) return;
    activeDownloads.add(requestKey);
    const originalMarkup = button.innerHTML;
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    button.textContent = "Checking audio…";
    let initiated = false;

    const restoreButton = () => {
      button.innerHTML = originalMarkup;
      button.disabled = false;
      button.removeAttribute("aria-busy");
      activeDownloads.delete(requestKey);
    };

    try {
      const response = await fetch(downloadUrl.href, {
        method: "GET",
        headers: { Accept: format === "mp3" ? "audio/mpeg" : "audio/wav" },
        cache: "no-store",
        credentials: "same-origin",
      });
      if (!response.ok) {
        let reason = "";
        try {
          const body = await response.json();
          reason = body.error || "";
        } catch {
          reason = "";
        }
        if (response.status === 404) {
          throw new Error(reason || "The converted audio file is missing or expired. Convert the video again.");
        }
        throw new Error(reason || `The server could not prepare the audio file (HTTP ${response.status}).`);
      }

      const contentType = (response.headers.get("content-type") || "").split(";")[0].trim().toLowerCase();
      const expectedType = format === "mp3" ? "audio/mpeg" : "audio/wav";
      if (contentType !== expectedType) {
        throw new Error(`The server returned an unexpected audio type: ${contentType || "unknown"}.`);
      }
      button.textContent = "Starting download…";
      const blob = await response.blob();
      if (!blob || blob.size <= 0) {
        throw new Error("The downloaded audio file is empty.");
      }
      if (blob.type && blob.type.split(";")[0].trim().toLowerCase() !== expectedType) {
        throw new Error(`The downloaded file is not valid ${format.toUpperCase()} audio.`);
      }
      const objectUrl = URL.createObjectURL(blob);

      const downloadLink = document.createElement("a");
      downloadLink.href = objectUrl;
      downloadLink.download = filename;
      downloadLink.hidden = true;
      document.body.append(downloadLink);
      downloadLink.click();
      downloadLink.remove();
      window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1500);
      initiated = true;
      setStatus(byId("uploadStatus"), `Download started: ${filename}. Check your browser's Downloads list.`, false);
      showToast("Audio download started.");
    } catch (error) {
      const message = error instanceof TypeError
        ? "Could not reach the ANILA server to verify this audio file. Check that the server is running."
        : (error.message || "The audio download could not be started.");
      setStatus(byId("uploadStatus"), message);
      showToast(message);
    } finally {
      if (initiated) window.setTimeout(restoreButton, 900);
      else restoreButton();
    }
  };

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-download-url]");
    if (!button) return;
    event.preventDefault();
    void startAudioDownload(button);
  });

  const setUrlResult = (data) => {
    byId("platformBadge").textContent = data.platform.toUpperCase();
    byId("linkResultTitle").textContent = `${data.platform} link recognized`;
    byId("linkResultMessage").textContent = data.message;
    const officialLink = byId("officialLink");
    officialLink.removeAttribute("href");
    officialLink.removeAttribute("download");
    delete officialLink.dataset.downloadUrl;
    delete officialLink.dataset.filename;
    delete officialLink.dataset.format;
    officialLink.target = "_blank";
    if (data.official_content_url) {
      officialLink.href = data.official_content_url;
      officialLink.textContent = "Open official content ↗";
      officialLink.classList.remove("hidden");
    } else {
      officialLink.removeAttribute("href");
      officialLink.classList.add("hidden");
    }
    byId("linkResult").classList.remove("hidden");
    return data;
  };

  const updateLinkProgress = (value, message) => {
    const progress = Math.max(0, Math.min(100, Number(value) || 0));
    byId("linkProgressBar").value = progress;
    byId("linkProgressLabel").textContent = `${progress}%`;
    byId("linkProgressMessage").textContent = message;
    byId("linkProgress").classList.remove("hidden");
  };

  const checkLinkButton = byId("checkLinkButton");
  if (checkLinkButton) {
    checkLinkButton.addEventListener("click", async () => {
      const url = byId("sourceUrl").value.trim();
      byId("linkResult").classList.add("hidden");
      byId("linkProgress").classList.add("hidden");
      setStatus(byId("linkStatus"), "");
      if (!url) {
        setStatus(byId("linkStatus"), "Paste a URL to check first.");
        byId("sourceUrl").focus();
        return;
      }
      checkLinkButton.disabled = true;
      checkLinkButton.setAttribute("aria-busy", "true");
      checkLinkButton.firstChild.textContent = "Checking link… ";
      try {
        const response = await fetch("/api/check-url", {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ url }),
        });
        const data = await readJson(response);
        setUrlResult(data);
        if (data.downloadable) {
          if (!byId("authorizationConfirm").checked) {
            setStatus(byId("linkStatus"), "Confirm that you own this video or have permission to download and convert it.");
            return;
          }
          const format = byId("linkOutputFormat").value;
          const quality = byId("linkAudioQuality").value;
          checkLinkButton.firstChild.textContent = "Preparing audio… ";
          setStatus(byId("linkStatus"), "Downloading and converting the authorized media link…");
          updateLinkProgress(2, "Downloading authorized video");

          const convertResponse = await fetch("/api/convert-link", {
            method: "POST",
            headers: { "Content-Type": "application/json", Accept: "application/json" },
            body: JSON.stringify({ url, format, quality, authorized: true }),
          });
          const jobStart = await readJson(convertResponse);

          const deadline = Date.now() + 6 * 60 * 1000;
          let job = null;
          while (Date.now() < deadline) {
            const jobResponse = await fetch(`/api/jobs/${encodeURIComponent(jobStart.job_id)}`, {
              headers: { Accept: "application/json" },
            });
            job = await readJson(jobResponse);
            if (job.state === "error") throw new Error(job.error || "The direct media conversion failed.");
            if (job.state === "done") break;
            updateLinkProgress(job.progress || 0, job.message || "Preparing your audio");
            checkLinkButton.firstChild.textContent = `Preparing audio ${job.progress || 0}%… `;
            await new Promise((resolve) => window.setTimeout(resolve, 900));
          }
          if (!job || job.state !== "done") {
            throw new Error("The direct media conversion timed out. Try again with a shorter authorized video.");
          }

          const officialLink = byId("officialLink");
          const filename = `${job.filename}.${job.format}`;
          const downloadUrl = job.file_url.replace("/api/files/", "/api/download/");
          officialLink.href = downloadUrl;
          officialLink.download = filename;
          officialLink.dataset.downloadUrl = downloadUrl;
          officialLink.dataset.filename = filename;
          officialLink.dataset.format = job.format;
          officialLink.textContent = `Download ${job.format.toUpperCase()} ↗`;
          officialLink.classList.remove("hidden");
          officialLink.target = "_self";
          updateLinkProgress(100, "Your audio is ready");
          setStatus(byId("linkStatus"), `Audio ready: ${filename}. Download started.`, false);
          checkLinkButton.firstChild.textContent = "Download options ready ";
          void startAudioDownload(officialLink);
        }
      } catch (error) {
        byId("linkProgress").classList.add("hidden");
        setStatus(byId("linkStatus"), error.message || "Could not check this link.");
      } finally {
        checkLinkButton.disabled = false;
        checkLinkButton.removeAttribute("aria-busy");
        checkLinkButton.innerHTML = 'Download Audio <span aria-hidden="true">↓</span>';
      }
    });
  }

  const sourceUrl = byId("sourceUrl");
  if (sourceUrl) {
    sourceUrl.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        checkLinkButton.click();
      }
    });
  }
  const clearUrl = byId("clearUrl");
  if (clearUrl) {
    clearUrl.addEventListener("click", () => {
      sourceUrl.value = "";
      byId("linkResult").classList.add("hidden");
      byId("linkProgress").classList.add("hidden");
      setStatus(byId("linkStatus"), "");
      sourceUrl.focus();
    });
  }
  const pasteButton = byId("pasteButton");
  if (pasteButton) {
    pasteButton.addEventListener("click", async () => {
      try {
        sourceUrl.value = await navigator.clipboard.readText();
        sourceUrl.focus();
      } catch {
        setStatus(byId("linkStatus"), "Clipboard access is unavailable. Paste the link into the field manually.");
      }
    });
  }
  const copyLinkButton = byId("copyLinkButton");
  if (copyLinkButton) {
    copyLinkButton.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(sourceUrl.value.trim());
        showToast("Source link copied.");
      } catch {
        setStatus(byId("linkStatus"), "Could not access the clipboard. Select and copy the URL manually.");
      }
    });
  }

  const clearHistory = byId("clearHistory");
  if (clearHistory) {
    clearHistory.addEventListener("click", () => {
      try {
        localStorage.removeItem(historyStorageKey);
        renderHistory();
        showToast("Local conversion history cleared.");
      } catch {
        showToast("Browser storage could not be cleared.");
      }
    });
    renderHistory();
  }

  const themeToggle = byId("themeToggle");
  const setTheme = (theme) => {
    document.documentElement.dataset.theme = theme;
    if (!themeToggle) return;
    const light = theme === "light";
    themeToggle.setAttribute("aria-label", `Switch to ${light ? "dark" : "light"} theme`);
    const label = themeToggle.querySelector(".theme-label");
    if (label) label.textContent = `${light ? "Dark" : "Light"} mode`;
  };
  let savedTheme = "dark";
  try {
    savedTheme = localStorage.getItem(themeStorageKey) === "light" ? "light" : "dark";
  } catch {
    savedTheme = "dark";
  }
  setTheme(savedTheme);
  if (themeToggle) {
    themeToggle.addEventListener("click", () => {
      const nextTheme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      setTheme(nextTheme);
      try {
        localStorage.setItem(themeStorageKey, nextTheme);
      } catch {
        showToast("Theme changed, but this browser did not save the preference.");
      }
    });
  }

  const navToggle = byId("navToggle");
  const primaryNav = byId("primaryNav");
  if (navToggle && primaryNav) {
    navToggle.addEventListener("click", () => {
      const isOpen = primaryNav.classList.toggle("is-open");
      navToggle.setAttribute("aria-expanded", String(isOpen));
      navToggle.setAttribute("aria-label", isOpen ? "Close navigation" : "Open navigation");
    });
    primaryNav.querySelectorAll("a").forEach((link) => link.addEventListener("click", () => {
      primaryNav.classList.remove("is-open");
      navToggle.setAttribute("aria-expanded", "false");
      navToggle.setAttribute("aria-label", "Open navigation");
    }));
  }

  const videoFileInput = byId("videoFile");
  const videoDropZone = byId("videoDropZone");
  const videoMaxFileSize = 200 * 1024 * 1024;
  const videoExtensions = new Set(["3gp", "avi", "m4v", "mkv", "mov", "mp4", "mpeg", "mpg", "ogv", "ts", "webm", "wmv"]);
  let selectedVideoFile = null;
  let videoConversionActive = false;

  const updateVideoProgress = (value, message) => {
    const progress = Math.max(0, Math.min(100, Number(value) || 0));
    byId("videoProgress").value = progress;
    byId("videoProgressLabel").textContent = `${progress}%`;
    byId("videoProgressMessage").textContent = message;
  };

  const clearVideoOutput = () => {
    const result = byId("videoProgressPanel");
    result.classList.add("hidden");
    const download = byId("videoDownloadButton");
    download.classList.add("hidden");
    download.removeAttribute("href");
    download.removeAttribute("download");
    byId("videoProgress").value = 0;
    byId("videoProgressLabel").textContent = "0%";
  };

  const updateVideoFileDisplay = () => {
    const hasFile = Boolean(selectedVideoFile);
    byId("videoFileSummary").classList.toggle("hidden", !hasFile);
    byId("videoDropTitle").innerHTML = hasFile
      ? "Drop another video here or <strong>browse files</strong>"
      : 'Drop a video here or <strong>browse files</strong>';
    byId("videoFileName").textContent = hasFile ? selectedVideoFile.name : "";
    byId("videoFileSize").textContent = hasFile ? formatBytes(selectedVideoFile.size) : "";
    byId("videoConvertButton").disabled = !hasFile || videoConversionActive;
  };

  const selectVideoFile = (file) => {
    if (!file || videoConversionActive) return;
    const extension = file.name.includes(".") ? file.name.split(".").pop().toLowerCase() : "";
    if (!videoExtensions.has(extension)) {
      selectedVideoFile = null;
      videoFileInput.value = "";
      clearVideoOutput();
      updateVideoFileDisplay();
      setStatus(byId("videoStatus"), "Choose a supported video file (MP4, MOV, MKV, WebM, AVI, or M4V).");
      return;
    }
    if (!file.size || file.size > videoMaxFileSize) {
      selectedVideoFile = null;
      videoFileInput.value = "";
      clearVideoOutput();
      updateVideoFileDisplay();
      setStatus(byId("videoStatus"), file.size ? "This file exceeds the 200 MB limit." : "This video file is empty.");
      return;
    }
    selectedVideoFile = file;
    videoFileInput.value = "";
    clearVideoOutput();
    updateVideoFileDisplay();
    setStatus(byId("videoStatus"), "");
  };

  const convertVideoButton = byId("videoConvertButton");
  const convertVideo = () => {
    if (!selectedVideoFile || videoConversionActive) return;
    videoConversionActive = true;
    const selectedFile = selectedVideoFile;
    const format = byId("videoOutputFormat").value;
    const formData = new FormData();
    formData.append("file", selectedFile, selectedFile.name);
    formData.append("format", format);
    convertVideoButton.disabled = true;
    clearVideoOutput();
    byId("videoProgressPanel").classList.remove("hidden");
    setStatus(byId("videoStatus"), "");
    byId("videoConversionMessage").textContent = "Uploading your video securely.";
    updateVideoProgress(0, "Uploading video");

    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/convert");
    xhr.setRequestHeader("Accept", "application/json");
    xhr.upload.addEventListener("progress", (event) => {
      if (event.lengthComputable) {
        updateVideoProgress(Math.round((event.loaded / event.total) * 8), "Uploading video");
      }
    });
    xhr.addEventListener("load", async () => {
      let payload;
      try {
        payload = JSON.parse(xhr.responseText);
      } catch {
        setStatus(byId("videoStatus"), "The server returned an unreadable response. Please try again.");
        byId("videoProgressPanel").classList.add("hidden");
        finishVideoConversion();
        return;
      }
      if (xhr.status < 200 || xhr.status >= 300) {
        setStatus(byId("videoStatus"), payload.error || "The server could not accept this video.");
        byId("videoProgressPanel").classList.add("hidden");
        finishVideoConversion();
        return;
      }

      try {
        const deadline = Date.now() + 20 * 60 * 1000;
        let job = null;
        while (Date.now() < deadline) {
          const response = await fetch(`/api/jobs/${encodeURIComponent(payload.job_id)}`, {
            headers: { Accept: "application/json" },
          });
          job = await readJson(response);
          if (job.state === "error") throw new Error(job.error || "The video conversion failed.");
          updateVideoProgress(8 + Math.round((Number(job.progress) || 0) * 0.92), job.state === "done" ? "Video ready" : "Converting video");
          byId("videoConversionMessage").textContent = job.message || "Converting your video.";
          if (job.state === "done") break;
          await new Promise((resolve) => window.setTimeout(resolve, 900));
        }
        if (!job || job.state !== "done" || !/^[a-f0-9]{32}$/.test(payload.job_id) || !["mp4", "mov", "mkv", "webm"].includes(job.format)) {
          throw new Error("The video conversion timed out or returned an invalid result. Please try again.");
        }
        const download = byId("videoDownloadButton");
        download.href = `/api/download/${payload.job_id}/${job.format}`;
        download.download = `${job.filename}.${job.format}`;
        download.classList.remove("hidden");
        byId("videoConversionMessage").textContent = `Converted video ready: ${job.filename}.${job.format}`;
        setStatus(byId("videoStatus"), "Conversion complete. Your real video download is ready.", false);
      } catch (error) {
        byId("videoProgressPanel").classList.add("hidden");
        setStatus(byId("videoStatus"), error.message || "The video conversion could not be completed.");
      } finally {
        finishVideoConversion();
      }
    });
    xhr.addEventListener("error", () => {
      byId("videoProgressPanel").classList.add("hidden");
      setStatus(byId("videoStatus"), "Could not reach the server. Check your connection and try again.");
      finishVideoConversion();
    });
    xhr.addEventListener("timeout", () => {
      byId("videoProgressPanel").classList.add("hidden");
      setStatus(byId("videoStatus"), "The upload took too long. Check your connection and try again.");
      finishVideoConversion();
    });
    xhr.timeout = 10 * 60 * 1000;
    xhr.send(formData);
  };

  function finishVideoConversion() {
    videoConversionActive = false;
    updateVideoFileDisplay();
  }

  if (videoFileInput && videoDropZone && convertVideoButton) {
    videoFileInput.addEventListener("change", () => {
      if (videoFileInput.files && videoFileInput.files[0]) selectVideoFile(videoFileInput.files[0]);
    });
    convertVideoButton.addEventListener("click", convertVideo);
    byId("clearVideoFile").addEventListener("click", () => {
      if (videoConversionActive) return;
      selectedVideoFile = null;
      videoFileInput.value = "";
      clearVideoOutput();
      updateVideoFileDisplay();
      setStatus(byId("videoStatus"), "");
    });
    ["dragenter", "dragover"].forEach((eventName) => videoDropZone.addEventListener(eventName, (event) => {
      event.preventDefault();
      if (!videoConversionActive) videoDropZone.classList.add("is-dragging");
    }));
    ["dragleave", "drop"].forEach((eventName) => videoDropZone.addEventListener(eventName, (event) => {
      event.preventDefault();
      videoDropZone.classList.remove("is-dragging");
    }));
    videoDropZone.addEventListener("drop", (event) => {
      if (!videoConversionActive) selectVideoFile(event.dataTransfer && event.dataTransfer.files[0]);
    });
    updateVideoFileDisplay();
  }

  const year = byId("year");
  if (year) year.textContent = String(new Date().getFullYear());
})();
