let books = [];
let currentView = "new"; // "new" | "detail" | "reader"
let currentBookId = null;
let currentBookDetail = null;
let settingsData = null;
let amazonStatus = null;
let translateImmediately = false;
let selectedTargetLang = "vi";
let selectedSpeedProfile = "safe";

const SPEED_HINTS = {
  safe: "🛡️ 2.2–4.8s/trang + tự nghỉ 8–15s mỗi 25–40 trang; vừa lật vừa đọc chữ ngầm nên vẫn nhanh & đọc thử được ngay.",
  balanced: "⚖️ 1.4–2.8s/trang + tự nghỉ 5–9s mỗi 35–50 trang; cân bằng tốc độ và độ an toàn tài khoản.",
  fast: "⚡ 0.7–1.2s/trang, không quãng nghỉ — chỉ nên dùng khi test nhanh vài chục trang đầu."
};

const LANG_META = {
  vi: { icon: "🇻🇳", label: "Tiếng Việt" },
  en: { icon: "🇬🇧", label: "Tiếng Anh" },
  ja: { icon: "🇯🇵", label: "Tiếng Nhật" }
};

// Reader state
let previewData = null;
let readerMode = "auto";
let readerChapterIdx = 0;
let readerPageIdx = 0;
let readerTotalPages = 1;
let readerStridePx = 0;
let readerLayout = "horizontal"; // "horizontal" | "vertical"
let readerSpreadCols = 1; // 1 | 2
let readerImgIdx = 0;
let readerFontSize = 16;

const $ = (id) => document.getElementById(id);

async function api(path, options = {}) {
  const resp = await fetch(path, options);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `HTTP ${resp.status}`);
  }
  return data;
}

async function loadEnvironmentLabel() {
  try {
    const health = await api("/api/health");
    if (health.env === "dev") {
      $("environmentBadge").hidden = false;
      document.title = "Moneta [DEV]";
    }
  } catch (_) {}
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function isProviderReady(provider) {
  if (!settingsData) return false;
  if (provider === "gemini_sub") return Boolean(settingsData.has_gemini_sub);
  if (provider === "chatgpt_sub") return Boolean(settingsData.has_chatgpt_sub);
  if (provider === "openai") return Boolean(settingsData.has_openai_key);
  if (provider === "gemini") return Boolean(settingsData.has_gemini_key);
  return false;
}

function hasAnyAiReady() {
  if (!settingsData) return false;
  return Boolean(
    settingsData.has_gemini_sub ||
      settingsData.has_chatgpt_sub ||
      settingsData.has_openai_key ||
      settingsData.has_gemini_key
  );
}

function switchView(view) {
  currentView = view;
  $("viewNew").style.display = view === "new" ? "flex" : "none";
  $("viewDetail").style.display = view === "detail" ? "flex" : "none";
  $("viewReader").style.display = view === "reader" ? "flex" : "none";
  if (view === "new") {
    currentBookId = null;
    renderSidebar();
    updateMissingAiBanner();
  }
}

function detectKnownBookForInput() {
  const raw = ($("autoKindleInput")?.value || "").trim().toUpperCase();
  if (!raw) return null;
  const m = raw.match(/(?:ASIN=|\/DP\/|\/GP\/PRODUCT\/|\/GP\/AW\/D\/|^)([A-Z0-9]{10})(?:[/?#\s]|$)/);
  const asin = m ? m[1] : null;
  if (!asin) return null;
  return books.find((b) => (b.asin || "").toUpperCase() === asin) || null;
}

function syncNewBookWorkflowUI() {
  const langPanel = $("newTranslateLangPanel");
  if (langPanel) {
    langPanel.style.display = translateImmediately ? "block" : "none";
  }
  document.querySelectorAll(".tr-opt-btn").forEach((btn) => {
    const isYes = btn.dataset.translate === "yes";
    btn.classList.toggle("active", isYes === translateImmediately);
  });

  const known = detectKnownBookForInput();
  const knownSrc = known?.source_lang || "";
  if (knownSrc && selectedTargetLang === knownSrc) {
    const fallback = ["vi", "en", "ja"].find((c) => c !== knownSrc) || "vi";
    selectedTargetLang = fallback;
  }

  document.querySelectorAll(".lang-pill").forEach((pill) => {
    const code = pill.dataset.lang;
    const sameAsSrc = Boolean(knownSrc && code === knownSrc);
    pill.disabled = sameAsSrc;
    pill.classList.toggle("active", code === selectedTargetLang && !sameAsSrc);
  });

  const hintEl = $("newLangHint");
  if (hintEl) {
    if (knownSrc && LANG_META[knownSrc]) {
      hintEl.textContent = `Sách này có ngôn ngữ gốc là ${LANG_META[knownSrc].label}, nên chỉ cần dịch sang các ngôn ngữ còn lại.`;
    } else {
      hintEl.textContent =
        "Phụ thuộc ngôn ngữ gốc của sách (nếu trùng ngôn ngữ gốc, hệ thống sẽ giữ nguyên bản gốc).";
    }
  }
  updateMissingAiBanner();
}

function updateMissingAiBanner() {
  const chosenProvider =
    currentView === "detail"
      ? $("detailProviderSelect").value
      : $("autoProviderSelect").value;
  const ready = isProviderReady(chosenProvider);
  const banner = $("missingAiBanner");
  const autoRunBtn = $("autoRunBtn");

  if (!ready && currentView !== "reader") {
    banner.style.display = "flex";
    const amazonOk = amazonStatus?.has_profile;
    $("missingAiTitle").textContent = amazonOk
      ? "⚠️ Đã kết nối Amazon nhưng chưa kết nối AI đã chọn"
      : "⚠️ Chưa kết nối công cụ AI xử lý";
    $("missingAiDesc").textContent =
      "Bạn vẫn có thể tải trang sách về máy trước, rồi đăng nhập Gemini / ChatGPT (hoặc nhập API Key) để tạo .EPUB sau.";
    if (autoRunBtn) {
      autoRunBtn.textContent = "📥 Tải trang sách về trước";
    }
  } else {
    banner.style.display = "none";
    if (autoRunBtn) {
      const targetLabel = LANG_META[selectedTargetLang]?.label || selectedTargetLang;
      autoRunBtn.textContent = translateImmediately
        ? `⚡ Lấy Bản gốc + Dịch ${targetLabel}`
        : "⚡ Lấy Bản gốc (.EPUB)";
    }
  }
}

function syncSpeedProfileUI() {
  document.querySelectorAll(".speed-pill").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.speed === selectedSpeedProfile);
  });
  const hint = $("speedProfileHint");
  if (hint) {
    hint.textContent = SPEED_HINTS[selectedSpeedProfile] || SPEED_HINTS.safe;
  }
  const badge = $("todayQuotaBadge");
  if (badge) {
    const today = amazonStatus?.today_captured_books;
    const count = Number(today?.count || 0);
    if (count > 0) {
      badge.style.display = "inline-block";
      badge.classList.toggle("warn", count >= 3);
      badge.textContent =
        count >= 3
          ? `⚠️ Hôm nay đã tải ${count} cuốn (khuyến nghị ≤ 3 cuốn/ngày)`
          : `Hôm nay đã tải: ${count} cuốn`;
    } else {
      badge.style.display = "none";
    }
  }
}

function extractAsinFromInput(rawInput) {
  const raw = String(rawInput || "").trim().toUpperCase();
  if (!raw) return "";
  const m = raw.match(/(?:ASIN=|\/DP\/|\/GP\/PRODUCT\/|\/GP\/AW\/D\/|^)([A-Z0-9]{10})(?:[/?#\s]|$)/);
  return m ? m[1] : "";
}

function confirmDailySafetyIfNeeded(rawInput) {
  const today = amazonStatus?.today_captured_books;
  const count = Number(today?.count || 0);
  if (count < 3) return true;
  const asin = extractAsinFromInput(rawInput);
  const seen = Array.isArray(today?.asins) ? today.asins : [];
  if (asin && seen.includes(asin)) return true;
  return confirm(
    `💡 Nhắc nhẹ bảo vệ tài khoản Amazon:\n` +
      `Hôm nay bạn đã tải ${count} cuốn sách khác nhau (mức an toàn khuyến nghị là 1–3 cuốn/ngày).\n\n` +
      `Nếu tiếp tục, bạn nên giữ chế độ "🛡️ An toàn". Bạn có muốn tiếp tục tải cuốn này không?`
  );
}

async function loadSettings() {
  settingsData = await api("/api/settings");
  const defProv = settingsData.provider || "gemini_sub";
  if ($("autoProviderSelect")) $("autoProviderSelect").value = defProv;
  if ($("detailProviderSelect")) $("detailProviderSelect").value = defProv;
  selectedSpeedProfile = settingsData.capture_speed || "safe";
  syncSpeedProfileUI();

  const anyAi = hasAnyAiReady();
  $("aiDot").className = `dot ${anyAi ? "ok" : "warn"}`;
  if (settingsData.has_gemini_sub) {
    $("aiLabel").textContent = "Gemini Sub: Sẵn sàng";
  } else if (settingsData.has_chatgpt_sub) {
    $("aiLabel").textContent = "ChatGPT Sub: Sẵn sàng";
  } else if (settingsData.has_openai_key || settingsData.has_gemini_key) {
    $("aiLabel").textContent = "API Key: Sẵn sàng";
  } else {
    $("aiLabel").textContent = "AI: Chưa kết nối";
  }

  updateMissingAiBanner();
}

async function loadAmazonStatus() {
  try {
    amazonStatus = await api("/api/amazon/status");
    const hasProf = Boolean(amazonStatus.has_profile);
    $("amazonDot").className = `dot ${hasProf ? "ok" : "warn"}`;
    $("amazonLabel").textContent = hasProf
      ? "Amazon: Đã đăng nhập"
      : "Amazon: Chưa đăng nhập";

    const libBooks = amazonStatus.library?.books || [];
    renderLibraryDropdown(libBooks);

    const latestAmazonJob = [amazonStatus.auth_job, amazonStatus.library_job]
      .filter(Boolean)
      .sort((a, b) => Date.parse(b.updated_at || b.created_at) - Date.parse(a.updated_at || a.created_at))[0];
    if (latestAmazonJob) {
      $("autoLoginHint").textContent =
        latestAmazonJob.error || latestAmazonJob.message || "";
    }
    renderBrowserSessionBanner();
    syncSpeedProfileUI();
    updateMissingAiBanner();
  } catch (_) {}
}

function renderBrowserSessionBanner() {
  const banner = $("browserSessionBanner");
  if (!banner) return;
  const session = amazonStatus?.browser_session;
  const active = Boolean(session?.active);
  banner.style.display = active ? "flex" : "none";
  if (!active) return;

  const owner = session.owner || {};
  const label = owner.label || "Một tác vụ Kindle";
  const reference = owner.asin
    ? `ASIN ${owner.asin}`
    : owner.book_id && !owner.book_id.startsWith("__")
    ? owner.book_id
    : "";
  const started = session.started_at
    ? new Date(session.started_at).toLocaleTimeString()
    : "";
  const details = [reference, started ? `bắt đầu lúc ${started}` : ""]
    .filter(Boolean)
    .join(" · ");
  const isStopping = Boolean(session.stop_requested);
  $("browserSessionTitle").textContent = isStopping
    ? `Đang dừng: ${label}`
    : `${label} đang dùng trình duyệt Kindle`;
  $("browserSessionDetails").textContent = isStopping
    ? `${details ? `${details}. ` : ""}Đang chờ đóng phiên trình duyệt an toàn.`
    : `${details ? `${details}. ` : ""}Các tác vụ Kindle khác đang chờ phiên này hoàn tất.`;
  const stopBtn = $("stopBrowserSessionBtn");
  stopBtn.disabled = isStopping;
  stopBtn.textContent = isStopping ? "⏳ Đang dừng…" : "⏹ Dừng phiên Kindle";
}

function sleepMs(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitForJob(job, onUpdate = () => {}) {
  let current = job;
  while (current?.status === "running") {
    onUpdate(current);
    await sleepMs(800);
    current = await api(`/api/jobs/${encodeURIComponent(current.job_id)}`);
  }
  onUpdate(current);
  return current;
}

function renderLibraryDropdown(libBooks) {
  const sel = $("libraryBookSelect");
  if (!libBooks || !libBooks.length) {
    sel.style.display = "none";
    return;
  }
  sel.style.display = "block";
  sel.innerHTML =
    '<option value="">— Chọn nhanh sách từ kệ Amazon của bạn —</option>';
  for (const b of libBooks) {
    const opt = document.createElement("option");
    opt.value = b.asin;
    opt.dataset.domain = b.domain || "read.amazon.co.jp";
    opt.textContent = `${b.title}${b.author ? " — " + b.author : ""} (${b.asin})`;
    sel.appendChild(opt);
  }
}

async function loadBooks(keepView = true) {
  const res = await api("/api/books");
  books = res.books || [];
  renderSidebar();
  if (currentBookId) {
    const stillExists = books.some((b) => b.book_id === currentBookId);
    if (stillExists) {
      await refreshCurrentBook();
    } else {
      switchView("new");
    }
  } else if (!keepView && books.length > 0) {
    await selectBook(books[0].book_id);
  }
}

function renderSidebar() {
  const listEl = $("bookList");
  const isNew = currentView === "new";
  $("navNewBookBtn").className = isNew
    ? "btn btn-primary btn-block"
    : "btn btn-secondary btn-block";

  if (!books.length) {
    listEl.innerHTML = `<div style="color:#64748b;font-size:12px;padding:6px;">Chưa có sách nào.</div>`;
    return;
  }

  listEl.innerHTML = books
    .map((b) => {
      const running = b.latest_job?.status === "running";
      let statusHtml = `<span>${b.page_count} trang</span>`;
      if (running) {
        statusHtml = `<span class="tag-running">⏳ Đang chạy</span>`;
      } else if (b.capture_state === "partial") {
        statusHtml = `<span class="tag-partial">⏸ Lấy dở</span>`;
      } else if (b.exports?.length) {
        statusHtml = `<span class="tag-ready">✅ ${b.exports.length} EPUB</span>`;
      }
      return `
      <div class="book-item ${b.book_id === currentBookId ? "active" : ""}" data-id="${escapeHtml(b.book_id)}">
        <div class="book-item-title">${escapeHtml(b.title)}</div>
        <div class="book-item-meta">
          <span>${b.page_count} trang</span>
          ${statusHtml}
        </div>
      </div>`;
    })
    .join("");

  listEl.querySelectorAll(".book-item").forEach((el) => {
    el.addEventListener("click", () => selectBook(el.dataset.id));
  });
}

async function selectBook(bookId) {
  currentBookId = bookId;
  switchView("detail");
  renderSidebar();
  await refreshCurrentBook();
}

async function refreshCurrentBook() {
  if (!currentBookId) return;
  currentBookDetail = await api(`/api/books/${encodeURIComponent(currentBookId)}`);
  if (currentView === "detail") {
    renderDetailView();
  }
}

function renderDetailView() {
  const b = currentBookDetail;
  if (!b) return;

  $("detailTitleText").textContent = b.title || b.book_id;
  const dirText =
    b.reading_direction === "left"
      ? "Chữ dọc (lật trái)"
      : "Chữ ngang (lật phải)";
  const stateLabel =
    b.capture_state === "complete"
      ? "Đã lấy đủ trang"
      : b.capture_state === "partial"
      ? "Chưa lấy hết sách"
      : "Chưa có trang";
  $("detailSubtext").textContent = `${b.author || "Unknown"} • ${b.page_count} trang • ${stateLabel} • ${dirText}`;

  if ($("detailMetaEdit").style.display === "none") {
    $("editBookTitle").value = b.title || "";
    $("editBookAuthor").value = b.author || "";
    $("editBookDirection").value = b.reading_direction || "left";
  }

  $("openReaderBtn").disabled = b.page_count === 0;

  // Send to Kindle domain link
  const dom = (b.domain || "").includes("amazon.com") && !(b.domain || "").includes("co.jp")
    ? "https://www.amazon.com/sendtokindle"
    : "https://www.amazon.co.jp/sendtokindle";
  $("sendToKindleLink").href = dom;

  // Job Progress Panel
  const job = b.latest_job;
  const isRunning = job?.status === "running";
  renderJobBanner(job);

  // Capture recovery banner: show the next action when an Autopilot book is empty.
  const isAutopilot = b.source_type === "autopilot";
  const showPartial = b.capture_state === "partial" && !isRunning;
  const showEmptyCapture = isAutopilot && b.capture_state === "empty" && !isRunning;
  const showCaptureHelp = showPartial || showEmptyCapture;
  $("partialBanner").style.display = showCaptureHelp ? "flex" : "none";
  if (showCaptureHelp) {
    const session = amazonStatus?.browser_session;
    const sessionOwner = session?.active ? session.owner?.label : "";
    if (showEmptyCapture) {
      const previousFailed = ["failed", "stopped"].includes(b.latest_job?.status);
      $("partialTitle").textContent = previousFailed
        ? "⚠️ Chưa lấy được trang Kindle"
        : "📥 Sách chưa có trang Kindle";
      $("partialDesc").textContent = sessionOwner
        ? `${sessionOwner} đang giữ trình duyệt Kindle. Hãy đợi xong hoặc dừng phiên đó rồi thử lại.`
        : previousFailed
        ? "Lần lấy trước chưa thành công. Xem nhật ký phía trên, rồi thử lấy trang lại để tạo EPUB."
        : "Chưa có trang nguồn nên chưa thể tạo EPUB. Hãy lấy trang Kindle trước.";
      $("resumeCaptureBtn").textContent = previousFailed
        ? "↻ Thử lại lấy trang Kindle"
        : "📥 Lấy trang Kindle";
    } else {
      $("partialTitle").textContent = `⏸ Sách chưa lấy đủ trang (hiện có ${b.page_count} trang)`;
      $("partialDesc").textContent = sessionOwner
        ? `${sessionOwner} đang giữ trình duyệt Kindle. Hãy đợi xong hoặc dừng phiên đó rồi lấy nốt.`
        : "Hãy lấy nốt các trang còn lại để hoàn tất Bản gốc trước khi dịch sang ngôn ngữ khác.";
      $("resumeCaptureBtn").textContent = "▶ Lấy nốt các trang còn lại";
    }
    $("resumeCaptureBtn").disabled = isRunning || Boolean(session?.active);
    $("resumeCaptureBtn").title = sessionOwner
      ? `Trình duyệt Kindle đang được dùng bởi ${sessionOwner}.`
      : "Tiếp tục lấy trang Kindle cho sách này.";
    $("partialViewImagesBtn").style.display = b.page_count > 0 ? "inline-flex" : "none";
  }

  // Editions Matrix
  renderEditionsMatrix(b, isRunning);
  updateMissingAiBanner();
}

function renderJobBanner(job) {
  const panel = $("jobPanel");
  if (!job) {
    panel.style.display = "none";
    return;
  }
  panel.style.display = "block";
  const pill = $("jobStatusBadge");
  pill.className = `status-pill ${job.status}`;
  const statusMap = {
    running: "Đang chạy",
    completed: "Hoàn tất",
    failed: "Có lỗi",
    stopped: "Đã dừng"
  };
  pill.textContent = statusMap[job.status] || job.status;
  $("jobMessage").textContent = job.message || "";
  $("jobTokenBadge").textContent = `${(job.total_tokens || 0).toLocaleString()} tokens`;
  $("stopJobBtn").style.display = job.status === "running" ? "inline-flex" : "none";
  const canResume =
    ["stopped", "failed"].includes(job.status) &&
    job.job_type === "process_export" &&
    job.request &&
    Object.keys(job.request).length > 0;
  $("resumeJobBtn").style.display = canResume ? "inline-flex" : "none";
  $("livePreviewWhileRunningBtn").style.display =
    job.status === "running" && currentBookDetail?.page_count > 0 ? "inline-flex" : "none";

  let pct = 0;
  if (job.total > 0) {
    pct = Math.min(100, Math.round((job.done / job.total) * 100));
  } else if (job.status === "completed") {
    pct = 100;
  }
  $("jobProgressBar").style.width = `${pct}%`;
  $("jobLogs").textContent = (job.logs || []).join("\n");
}

function renderEditionsMatrix(b, isRunning) {
  const ed = b.editions || {};
  const hasPages = b.page_count > 0;
  const prov = $("detailProviderSelect").value;
  const aiReady = isProviderReady(prov);
  const srcLang = b.source_lang || "";
  const srcLangName = LANG_META[srcLang]?.label || "";
  const isPartialCapture = b.capture_state === "partial";
  const isAutopilot = b.source_type === "autopilot";
  const originalReady = Boolean(ed.original?.ready);
  const originalComplete = isAutopilot
    ? b.capture_state === "complete" && originalReady
    : originalReady;

  const rows = [];

  // Row 1: Original edition
  const origInfo = ed.original || { ready: false, filename: "", size_kb: 0 };
  const origTitle = srcLangName ? `📖 Bản gốc (${srcLangName})` : "📖 Bản gốc";
  let origStateHtml = "";
  let origActionsHtml = "";

  if (origInfo.ready && isPartialCapture) {
    const dlUrl = `/api/books/${encodeURIComponent(b.book_id)}/exports/${encodeURIComponent(origInfo.filename)}`;
    origStateHtml = `<span class="edition-state partial">⚠️ Bản tạm ${b.page_count} trang (${origInfo.size_kb} KB — chưa đủ sách)</span>`;
    origActionsHtml = `
      <button type="button" class="btn btn-secondary btn-sm ed-preview-btn" data-rmode="original">👁 Đọc thử</button>
      <a class="btn btn-secondary btn-sm" href="${dlUrl}" download>⬇️ Lưu bản tạm</a>
    `;
  } else if (origInfo.ready) {
    const dlUrl = `/api/books/${encodeURIComponent(b.book_id)}/exports/${encodeURIComponent(origInfo.filename)}`;
    origStateHtml = `<span class="edition-state ready">✅ Đã xong (${origInfo.size_kb} KB)</span>`;
    origActionsHtml = `
      <button type="button" class="btn btn-secondary btn-sm ed-preview-btn" data-rmode="original">👁 Đọc thử</button>
      <a class="btn btn-primary btn-sm" href="${dlUrl}" download>⬇️ Lưu .EPUB</a>
      <button type="button" class="btn btn-secondary btn-sm ed-build-btn" data-mode="original" data-lang="vi" data-force="1" title="Đóng gói lại file EPUB Bản gốc từ dữ liệu OCR đã có. File EPUB cũ sẽ bị ghi đè." ${isRunning || !aiReady ? "disabled" : ""}>↻ Tạo lại</button>
    `;
  } else {
    origStateHtml = !hasPages
      ? `<span class="edition-state">Chưa có trang Kindle — hãy lấy trang trước để tạo EPUB</span>`
      : isPartialCapture
      ? `<span class="edition-state">Mới có ${b.page_count} trang (chưa đủ sách)</span>`
      : `<span class="edition-state">Chưa tạo</span>`;
    const createOrigLabel = isPartialCapture
      ? `Tạo bản tạm (${b.page_count} trang)`
      : "✨ Tạo Bản gốc";
    const createOrigDisabled = !hasPages || isRunning || !aiReady;
    const createOrigReason = !hasPages
      ? "Chưa có trang Kindle. Hãy bấm ‘Lấy trang Kindle’ phía trên trước."
      : isRunning
      ? "Đang có tiến trình xử lý sách."
      : !aiReady
      ? "Hãy kết nối công cụ AI để OCR và tạo EPUB."
      : "";
    origActionsHtml = `
      <button type="button" class="btn btn-secondary btn-sm ed-build-btn" data-mode="original" data-lang="vi" data-force="0" title="${createOrigReason}" ${createOrigDisabled ? "disabled" : ""}>${createOrigLabel}</button>
    `;
  }

  rows.push(`
    <div class="edition-row">
      <div class="edition-info">
        <span class="edition-title">${origTitle}</span>
        ${origStateHtml}
      </div>
      <div class="edition-actions">${origActionsHtml}</div>
    </div>
  `);

  // Translation rows (exclude detected source language)
  const targetLangs = ["vi", "en", "ja"].filter((code) => code !== srcLang);
  for (const code of targetLangs) {
    const meta = LANG_META[code];
    const info = ed[code] || { ready: false, filename: "", size_kb: 0 };
    let stateHtml = "";
    let actionsHtml = "";

    if (info.partial && !isRunning && originalComplete) {
      const pd = info.partial;
      const prog = pd.total ? `${pd.done}/${pd.total} cụm` : `${pd.done} cụm`;
      const oldNote = info.ready ? " — đang có bản dịch cũ" : "";
      stateHtml = `<span class="edition-state partial">⏸ Dịch dở ${prog}${oldNote}</span>`;
      const dlOld = info.ready
        ? `<a class="btn btn-secondary btn-sm" href="/api/books/${encodeURIComponent(b.book_id)}/exports/${encodeURIComponent(info.filename)}" download title="Tải bản dịch cũ (hoàn chỉnh)">⬇️ Bản cũ</a>`
        : "";
      actionsHtml = `
        <button type="button" class="btn btn-secondary btn-sm ed-preview-btn" data-rmode="${code}" title="Xem phần đã dịch xong">👁 Đọc thử</button>
        ${dlOld}
        <button type="button" class="btn btn-primary btn-sm ed-build-btn" data-mode="translated" data-lang="${code}" data-force="0" title="Dịch tiếp các cụm còn lại, giữ nguyên phần đã dịch." ${!aiReady ? "disabled" : ""}>▶ Tiếp tục dịch</button>
        <button type="button" class="btn btn-secondary btn-sm ed-build-btn" data-mode="translated" data-lang="${code}" data-force="1" title="Dịch lại TỪ ĐẦU: toàn bộ bản dịch cũ (và bảng thuật ngữ) sẽ bị ghi đè, tốn thêm token." ${!aiReady ? "disabled" : ""}>↻ Dịch lại</button>
      `;
    } else if (info.ready && (!isAutopilot || !isPartialCapture)) {
      const dlUrl = `/api/books/${encodeURIComponent(b.book_id)}/exports/${encodeURIComponent(info.filename)}`;
      stateHtml = `<span class="edition-state ready">✅ Đã xong (${info.size_kb} KB)</span>`;
      actionsHtml = `
        <button type="button" class="btn btn-secondary btn-sm ed-preview-btn" data-rmode="${code}">👁 Đọc thử</button>
        <a class="btn btn-primary btn-sm" href="${dlUrl}" download>⬇️ Lưu .EPUB</a>
        <button type="button" class="btn btn-secondary btn-sm ed-build-btn" data-mode="translated" data-lang="${code}" data-force="1" title="Dịch lại TỪ ĐẦU: toàn bộ bản dịch cũ (và bảng thuật ngữ) sẽ bị ghi đè, tốn thêm token. Muốn dịch tiếp phần dở thì dùng nút ▶ Tiếp tục." ${!originalComplete || isRunning || !aiReady ? "disabled" : ""}>↻ Dịch lại</button>
      `;
    } else {
      if (isAutopilot && isPartialCapture) {
        stateHtml = `<span class="edition-state">Cần lấy đủ trang bản gốc trước</span>`;
      } else if (!originalReady) {
        stateHtml = `<span class="edition-state">Cần tạo xong Bản gốc trước</span>`;
      } else {
        stateHtml = `<span class="edition-state">Chưa dịch</span>`;
      }
      const btnClass = code === "vi" ? "btn btn-primary btn-sm" : "btn btn-secondary btn-sm";
      const disabledAttr = !originalComplete || !hasPages || isRunning || !aiReady ? "disabled" : "";
      actionsHtml = `
        <button type="button" class="${btnClass} ed-build-btn" data-mode="translated" data-lang="${code}" data-force="0" ${disabledAttr}>✨ Dịch ${meta.label}</button>
      `;
    }

    rows.push(`
      <div class="edition-row">
        <div class="edition-info">
          <span class="edition-title">${meta.icon} ${meta.label}</span>
          ${stateHtml}
        </div>
        <div class="edition-actions">${actionsHtml}</div>
      </div>
    `);
  }

  $("editionsMatrix").innerHTML = rows.join("");

  document.querySelectorAll(".ed-preview-btn").forEach((btn) => {
    btn.addEventListener("click", () => openReader(btn.dataset.rmode));
  });
  document.querySelectorAll(".ed-build-btn").forEach((btn) => {
    btn.addEventListener("click", () =>
      triggerProcessEdition(
        btn.dataset.mode,
        btn.dataset.lang,
        btn.dataset.force === "1"
      )
    );
  });
}

async function triggerProcessEdition(mode, targetLang, forceTranslate = false) {
  if (!currentBookId) return;
  if (forceTranslate && mode === "translated" && !confirm("Dịch lại từ đầu? Bản dịch cũ sẽ bị ghi đè.")) return;
  const prov = $("detailProviderSelect").value;
  if (!isProviderReady(prov)) {
    updateMissingAiBanner();
    alert("Vui lòng đăng nhập Gemini / ChatGPT hoặc nhập API Key trước.");
    return;
  }
  try {
    await api(`/api/books/${encodeURIComponent(currentBookId)}/process`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        mode,
        target_lang: targetLang,
        provider: prov,
        force_translate: forceTranslate
      })
    });
    await refreshCurrentBook();
  } catch (err) {
    alert(err.message);
  }
}

/* ================= IN-APP READER (LIVE PREVIEW) ================= */
async function openReader(preferredMode = "auto") {
  if (!currentBookId) return;
  readerMode = preferredMode || "auto";
  readerChapterIdx = 0;
  readerPageIdx = 0;
  switchView("reader");
  await loadPreviewData();
}

async function loadPreviewData() {
  if (!currentBookId) return;
  previewData = await api(
    `/api/books/${encodeURIComponent(currentBookId)}/preview?mode=${encodeURIComponent(readerMode)}`
  );
  readerMode = previewData.active_mode;
  renderReader();
}

function renderReader() {
  if (!previewData) return;
  $("readerBookTitle").textContent = previewData.title || previewData.book_id;
  $("readerCoverBtn").setAttribute("aria-label", `Xem bìa EPUB của ${previewData.title || previewData.book_id}`);

  const isRunning = currentBookDetail?.latest_job?.status === "running";
  $("readerPartialPill").style.display = isRunning ? "inline-block" : "none";

  // Notice when partial
  const notice = $("readerPartialNotice");
  if (previewData.is_partial_preview && previewData.active_mode !== "images") {
    notice.style.display = "block";
    notice.textContent = `⏳ Đang xem nội dung của ${previewData.processed_pages}/${previewData.page_count} trang đã xử lý xong.`;
  } else if (previewData.capture_state === "partial" && previewData.active_mode === "images") {
    notice.style.display = "block";
    notice.textContent = `⏸ Đang xem ${previewData.page_count} trang ảnh đã lấy về máy (chưa tới cuối sách).`;
  } else {
    notice.style.display = "none";
  }

  // Mode buttons
  const avail = new Set(previewData.available_modes || []);
  document.querySelectorAll(".rmode-btn").forEach((btn) => {
    const m = btn.dataset.rmode;
    if (m === "vi" || m === "en" || m === "ja") {
      btn.style.display = avail.has(m) ? "inline-block" : "none";
    }
    btn.classList.toggle("active", m === previewData.active_mode);
    btn.disabled = !avail.has(m);
  });

  // Download button if EPUB exists for this mode
  const dlBtn = $("readerDownloadBtn");
  const edInfo = (previewData.editions || {})[previewData.active_mode];
  if (edInfo?.ready && edInfo.filename) {
    dlBtn.style.display = "inline-flex";
    dlBtn.href = `/api/books/${encodeURIComponent(previewData.book_id)}/exports/${encodeURIComponent(edInfo.filename)}`;
  } else {
    dlBtn.style.display = "none";
  }

  if (previewData.active_mode === "images") {
    $("readerTextShell").style.display = "none";
    $("readerImagesShell").style.display = "flex";
    if ($("readerLayoutBtn")) $("readerLayoutBtn").style.display = "none";
    if ($("readerSpreadBtn")) $("readerSpreadBtn").style.display = "none";
    renderReaderImages();
  } else {
    $("readerImagesShell").style.display = "none";
    $("readerTextShell").style.display = "grid";
    if ($("readerLayoutBtn")) $("readerLayoutBtn").style.display = "inline-flex";
    renderReaderChapters(false);
  }
}

function renderReaderCoverDialog() {
  if (!previewData) return;
  const image = $("readerCoverImage");
  const url = previewData.cover_url || "";
  $("readerCoverMetadata").textContent = `${previewData.title || previewData.book_id} · ${previewData.author || "Chưa rõ tác giả"} · Dùng chung cho các phiên bản`;
  $("readerCoverError").style.display = "none";
  $("readerCoverRetryBtn").style.display = "none";
  $("readerCoverEmpty").style.display = url ? "none" : "grid";
  $("readerCoverLoading").style.display = url ? "grid" : "none";
  image.style.display = "none";
  image.onload = () => {
    $("readerCoverLoading").style.display = "none";
    $("readerCoverEmpty").style.display = "none";
    image.style.display = "block";
  };
  image.onerror = () => {
    $("readerCoverLoading").style.display = "none";
    image.style.display = "none";
    $("readerCoverEmpty").style.display = "grid";
    $("readerCoverError").textContent = "Không tải được ảnh bìa. Hãy chọn ảnh khác hoặc thử tải lại.";
    $("readerCoverError").style.display = "block";
    $("readerCoverRetryBtn").style.display = "inline-flex";
  };
  if (url) {
    image.src = url + (url.includes("?") ? "&" : "?") + "v=" + Date.now();
  } else {
    image.removeAttribute("src");
  }
}

function openReaderCoverDialog() {
  $("readerCoverDialog").style.display = "grid";
  renderReaderCoverDialog();
}

function closeReaderCoverDialog() {
  $("readerCoverDialog").style.display = "none";
}

async function uploadReaderCover(file) {
  if (!file || !currentBookId) return;
  const form = new FormData();
  form.append("file", file);
  try {
    const result = await api(`/api/books/${encodeURIComponent(currentBookId)}/cover`, {
      method: "POST",
      body: form
    });
    previewData.cover_url = result.cover_url;
    renderReaderCoverDialog();
  } catch (err) {
    $("readerCoverError").textContent = err.message;
    $("readerCoverError").style.display = "block";
  } finally {
    $("readerCoverFile").value = "";
  }
}

function renderReaderChapters(goToLastPage = false) {
  const chapters = previewData.chapters || [];
  const tocEl = $("readerTocSidebar");
  const pageEl = $("readerPageContent");
  pageEl.style.fontSize = `${readerFontSize}px`;

  if (!chapters.length) {
    $("readerTextShell").classList.add("no-toc");
    tocEl.style.display = "none";
    pageEl.innerHTML = `<p class="muted-text">Chưa có nội dung chữ để hiển thị.</p>`;
    readerPageIdx = 0;
    readerTotalPages = 1;
    layoutReaderPages(false);
    return;
  }

  if (readerChapterIdx >= chapters.length) {
    readerChapterIdx = 0;
    readerPageIdx = 0;
  }

  if (chapters.length > 1) {
    $("readerTextShell").classList.remove("no-toc");
    tocEl.style.display = "flex";
    tocEl.innerHTML = chapters
      .map(
        (ch, i) =>
          `<button type="button" class="toc-item ${i === readerChapterIdx ? "active" : ""}" data-idx="${i}">${escapeHtml(ch.title)}</button>`
      )
      .join("");
    tocEl.querySelectorAll(".toc-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        readerChapterIdx = Number(btn.dataset.idx);
        readerPageIdx = 0;
        renderReaderChapters(false);
      });
    });
  } else {
    $("readerTextShell").classList.add("no-toc");
    tocEl.style.display = "none";
  }

  const ch = chapters[readerChapterIdx];
  const html = (ch.blocks || [])
    .map((blk) => {
      if (blk.type === "heading") {
        const tag = blk.level >= 1 && blk.level <= 3 ? `h${blk.level}` : "h2";
        return `<${tag}>${escapeHtml(blk.text)}</${tag}>`;
      }
      if (blk.type === "illustration" && blk.image_url) {
        const cap = blk.text ? `<figcaption>${escapeHtml(blk.text)}</figcaption>` : "";
        return `<figure><img src="${blk.image_url}" alt="${escapeHtml(blk.text)}" />${cap}</figure>`;
      }
      if (blk.type === "table" && blk.table_rows?.length) {
        const cap = blk.text ? `<p><strong>${escapeHtml(blk.text)}</strong></p>` : "";
        const rows = blk.table_rows
          .map((row, rIdx) => {
            const cell = rIdx === 0 && blk.table_rows.length > 1 ? "th" : "td";
            return `<tr>${row.map((c) => `<${cell}>${escapeHtml(c)}</${cell}>`).join("")}</tr>`;
          })
          .join("");
        return `${cap}<table>${rows}</table>`;
      }
      return `<p>${escapeHtml(blk.text)}</p>`;
    })
    .join("");

  pageEl.innerHTML = html || `<p class="muted-text">Chương này chưa có đoạn văn nào.</p>`;
  pageEl.querySelectorAll("img").forEach((img) => {
    img.addEventListener("load", () => layoutReaderPages(false), { once: true });
  });

  if ($("readerPageViewport")) {
    $("readerPageViewport").scrollTop = 0;
  }
  requestAnimationFrame(() => layoutReaderPages(goToLastPage));
}

function layoutReaderPages(goToLastPage = false) {
  const viewport = $("readerPageViewport");
  const inner = $("readerPageViewportInner");
  const pageEl = $("readerPageContent");
  const layoutBtn = $("readerLayoutBtn");
  const spreadBtn = $("readerSpreadBtn");
  const navBar = $("readerPageNav");
  if (!viewport || !inner || !pageEl) return;

  const isHoriz = readerLayout === "horizontal";
  viewport.classList.toggle("reader-viewport--horizontal", isHoriz);
  viewport.classList.toggle("reader-viewport--vertical", !isHoriz);
  pageEl.classList.toggle("reader-page--horizontal", isHoriz);

  if (layoutBtn) {
    layoutBtn.textContent = isHoriz ? "📖 Đọc ngang" : "📜 Cuộn dọc";
  }
  if (spreadBtn) {
    spreadBtn.style.display = isHoriz ? "inline-flex" : "none";
    spreadBtn.textContent = readerSpreadCols === 2 ? "2 trang" : "1 trang";
  }
  if (navBar) {
    navBar.style.display = isHoriz ? "flex" : "none";
  }

  if (!isHoriz) {
    pageEl.style.width = "";
    pageEl.style.columnWidth = "";
    pageEl.style.columnGap = "";
    pageEl.style.columnRule = "";
    pageEl.style.transform = "";
    return;
  }

  const innerW = inner.clientWidth;
  if (innerW <= 0) return;

  const cols = readerSpreadCols === 2 && innerW >= 640 ? 2 : 1;
  const gap = cols === 2 ? 44 : 32;
  const colW = cols === 2 ? Math.floor((innerW - gap) / 2) : innerW;

  pageEl.style.width = `${cols === 2 ? colW * 2 + gap : colW}px`;
  pageEl.style.columnWidth = `${colW}px`;
  pageEl.style.columnGap = `${gap}px`;
  pageEl.style.columnRule = cols === 2 ? "1px solid #e2e8f0" : "none";

  readerStridePx = cols * (colW + gap);
  const totalCols = Math.max(1, Math.round((pageEl.scrollWidth + gap) / (colW + gap)));
  readerTotalPages = Math.max(1, Math.ceil(totalCols / cols));

  if (goToLastPage) {
    readerPageIdx = readerTotalPages - 1;
  } else {
    readerPageIdx = Math.max(0, Math.min(readerPageIdx, readerTotalPages - 1));
  }
  applyReaderPageOffset();
}

function applyReaderPageOffset() {
  const pageEl = $("readerPageContent");
  const chapters = previewData?.chapters || [];
  const chTitle = chapters[readerChapterIdx]?.title || "";
  if (pageEl && readerLayout === "horizontal") {
    pageEl.style.transform = `translateX(-${readerPageIdx * readerStridePx}px)`;
  }

  const ind = $("readerPageIndicator");
  if (ind) {
    const chShort = chTitle.length > 34 ? `${chTitle.slice(0, 34)}…` : chTitle;
    ind.textContent = chShort
      ? `Trang ${readerPageIdx + 1} / ${readerTotalPages} · ${chShort}`
      : `Trang ${readerPageIdx + 1} / ${readerTotalPages}`;
  }
  const fill = $("readerPageProgressFill");
  if (fill) {
    const pct = Math.round(((readerPageIdx + 1) / Math.max(1, readerTotalPages)) * 100);
    fill.style.width = `${pct}%`;
  }

  const atFirst = readerChapterIdx === 0 && readerPageIdx === 0;
  const atLast = readerChapterIdx >= chapters.length - 1 && readerPageIdx >= readerTotalPages - 1;
  if ($("readerPrevPageBtn")) $("readerPrevPageBtn").disabled = atFirst;
  if ($("readerTapPrev")) $("readerTapPrev").disabled = atFirst;
  if ($("readerNextPageBtn")) $("readerNextPageBtn").disabled = atLast;
  if ($("readerTapNext")) $("readerTapNext").disabled = atLast;
}

function turnReaderPage(delta) {
  if (readerLayout !== "horizontal") return;
  const chapters = previewData?.chapters || [];
  if (!chapters.length) return;
  if (delta > 0) {
    if (readerPageIdx + 1 < readerTotalPages) {
      readerPageIdx += 1;
      applyReaderPageOffset();
    } else if (readerChapterIdx + 1 < chapters.length) {
      readerChapterIdx += 1;
      readerPageIdx = 0;
      renderReaderChapters(false);
    }
  } else if (delta < 0) {
    if (readerPageIdx > 0) {
      readerPageIdx -= 1;
      applyReaderPageOffset();
    } else if (readerChapterIdx > 0) {
      readerChapterIdx -= 1;
      renderReaderChapters(true);
    }
  }
}

function renderReaderImages() {
  const pages = previewData.pages || [];
  if (!pages.length) return;
  if (readerImgIdx >= pages.length) readerImgIdx = pages.length - 1;
  if (readerImgIdx < 0) readerImgIdx = 0;

  const pname = pages[readerImgIdx];
  const baseUrl = `/api/books/${encodeURIComponent(previewData.book_id)}/pages/`;
  $("readerMainImg").src = `${baseUrl}${encodeURIComponent(pname)}`;

  const sel = $("imgPageSelect");
  sel.innerHTML = pages
    .map((p, i) => `<option value="${i}" ${i === readerImgIdx ? "selected" : ""}>Trang ${i + 1} / ${pages.length}</option>`)
    .join("");

  const strip = $("readerThumbStrip");
  strip.innerHTML = pages
    .map(
      (p, i) => `
      <div class="thumb-chip ${i === readerImgIdx ? "active" : ""}" data-idx="${i}">
        <img loading="lazy" src="${baseUrl}${encodeURIComponent(p)}" alt="${escapeHtml(p)}" />
        <span>${i + 1}</span>
      </div>`
    )
    .join("");

  strip.querySelectorAll(".thumb-chip").forEach((el) => {
    el.addEventListener("click", () => {
      readerImgIdx = Number(el.dataset.idx);
      renderReaderImages();
    });
  });
}

/* ================= EVENT LISTENERS ================= */
$("navNewBookBtn").addEventListener("click", () => switchView("new"));
$("toggleShelfBtn").addEventListener("click", () => {
  const p = $("shelfPanel");
  p.style.display = p.style.display === "none" ? "flex" : "none";
});

document.querySelectorAll(".tr-opt-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    translateImmediately = btn.dataset.translate === "yes";
    syncNewBookWorkflowUI();
  });
});

document.querySelectorAll(".lang-pill").forEach((pill) => {
  pill.addEventListener("click", () => {
    if (pill.disabled) return;
    selectedTargetLang = pill.dataset.lang || "vi";
    syncNewBookWorkflowUI();
  });
});

$("autoKindleInput").addEventListener("input", syncNewBookWorkflowUI);

document.querySelectorAll(".speed-pill").forEach((btn) => {
  btn.addEventListener("click", () => {
    selectedSpeedProfile = btn.dataset.speed || "safe";
    syncSpeedProfileUI();
    api("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ capture_speed: selectedSpeedProfile })
    }).catch(() => {});
  });
});

$("autoProviderSelect").addEventListener("change", updateMissingAiBanner);
$("detailProviderSelect").addEventListener("change", () => {
  updateMissingAiBanner();
  if (currentBookDetail) {
    renderEditionsMatrix(
      currentBookDetail,
      currentBookDetail.latest_job?.status === "running"
    );
  }
});

$("libraryBookSelect").addEventListener("change", () => {
  const sel = $("libraryBookSelect");
  if (!sel.value) return;
  const dom = sel.selectedOptions[0]?.dataset?.domain || $("autoDomainSelect").value;
  $("autoDomainSelect").value = dom;
  $("autoKindleInput").value = `https://${dom}/?asin=${sel.value}`;
  syncNewBookWorkflowUI();
});

async function triggerAmazonLogin(domain) {
  try {
    const job = await api("/api/amazon/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ domain })
    });
    $("autoLoginHint").textContent =
      job.message || "Hãy đăng nhập trên cửa sổ Chrome vừa mở...";
  } catch (err) {
    alert(err.message);
  }
}

$("amazonLoginBtn").addEventListener("click", () =>
  triggerAmazonLogin($("autoDomainSelect").value)
);
$("setLoginAmazonJpBtn").addEventListener("click", () =>
  triggerAmazonLogin("read.amazon.co.jp")
);
$("setLoginAmazonComBtn").addEventListener("click", () =>
  triggerAmazonLogin("read.amazon.com")
);

$("stopBrowserSessionBtn").addEventListener("click", async () => {
  const btn = $("stopBrowserSessionBtn");
  btn.disabled = true;
  btn.textContent = "⏳ Đang gửi yêu cầu dừng…";
  try {
    await api("/api/kindle-browser/stop", { method: "POST" });
    await loadAmazonStatus();
  } catch (err) {
    btn.disabled = false;
    btn.textContent = "⏹ Dừng phiên Kindle";
    alert(err.message);
  }
});

$("amazonLibraryBtn").addEventListener("click", async () => {
  const domain = $("autoDomainSelect").value;
  const btn = $("amazonLibraryBtn");
  btn.disabled = true;
  btn.textContent = "⏳ Đang quét...";
  try {
    const job = await api("/api/amazon/library", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ domain })
    });
    const finalJob = await waitForJob(job, (current) => {
      if (current?.status === "running") {
        btn.textContent = "⏳ Đang quét...";
        $("autoLoginHint").textContent = current.message || "Đang quét thư viện Kindle…";
      }
    });
    if (finalJob?.status === "failed") {
      throw new Error(finalJob.error || finalJob.message || "Không quét được thư viện Kindle.");
    }
    await loadAmazonStatus();
    if (finalJob?.status === "stopped") {
      $("autoLoginHint").textContent = finalJob.message || "Đã dừng quét thư viện Kindle.";
      return;
    }
    const foundBooks = amazonStatus?.library?.books || [];
    renderLibraryDropdown(foundBooks);
    $("autoLoginHint").textContent = `Đã tìm thấy ${foundBooks.length} sách trên ${domain}.`;
  } catch (err) {
    $("autoLoginHint").textContent = err.message;
  } finally {
    btn.disabled = false;
    btn.textContent = "🔄 Quét kệ sách";
  }
});

$("autoRunBtn").addEventListener("click", async () => {
  const kindleInput = $("autoKindleInput").value.trim();
  if (!kindleInput) {
    alert("Hãy dán link sách Kindle hoặc nhập mã ASIN (10 ký tự).");
    $("autoKindleInput").focus();
    return;
  }
  if (!confirmDailySafetyIfNeeded(kindleInput)) return;

  const prov = $("autoProviderSelect").value;
  const captureOnly = !isProviderReady(prov);

  const mode = translateImmediately ? "translated" : "original";
  const targetLang = selectedTargetLang || "vi";

  try {
    const res = await api("/api/autopilot/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        kindle_input: kindleInput,
        domain: $("autoDomainSelect").value,
        direction: $("autoDirectionSelect").value,
        mode,
        target_lang: targetLang,
        provider: prov,
        max_pages: Number($("autoMaxPages").value) || 1000,
        speed_profile: selectedSpeedProfile,
        headless: $("autoHeadlessCheck").checked,
        capture_only: captureOnly
      })
    });
    currentBookId = res.book_id;
    switchView("detail");
    await loadBooks(true);
  } catch (err) {
    alert(err.message);
  }
});

// Detail Header Actions
$("editMetaToggleBtn").addEventListener("click", () => {
  $("detailTitleDisplay").style.display = "none";
  $("detailMetaEdit").style.display = "flex";
});
$("cancelEditMetaBtn").addEventListener("click", () => {
  $("detailMetaEdit").style.display = "none";
  $("detailTitleDisplay").style.display = "block";
});
$("saveMetaBtn").addEventListener("click", async () => {
  if (!currentBookId) return;
  try {
    await api(`/api/books/${encodeURIComponent(currentBookId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title: $("editBookTitle").value.trim(),
        author: $("editBookAuthor").value.trim(),
        reading_direction: $("editBookDirection").value
      })
    });
    $("detailMetaEdit").style.display = "none";
    $("detailTitleDisplay").style.display = "block";
    await loadBooks(true);
  } catch (err) {
    alert(err.message);
  }
});

$("deleteBookBtn").addEventListener("click", async () => {
  if (!currentBookId) return;
  if (!confirm("Bạn có chắc muốn xóa toàn bộ dữ liệu của cuốn sách này?")) return;
  try {
    await api(`/api/books/${encodeURIComponent(currentBookId)}`, { method: "DELETE" });
    switchView("new");
    await loadBooks(true);
  } catch (err) {
    alert(err.message);
  }
});

$("openReaderBtn").addEventListener("click", () => openReader("auto"));
$("livePreviewWhileRunningBtn").addEventListener("click", () => openReader("auto"));
$("partialViewImagesBtn").addEventListener("click", () => openReader("images"));

function buildCaptureRetryRequest(book) {
  const saved = book.last_autopilot_request || {};
  const provider = saved.provider || $("detailProviderSelect").value;
  return {
    kindle_input: saved.kindle_input || book.asin,
    domain: saved.domain || book.domain || "read.amazon.co.jp",
    direction: saved.direction || "auto",
    mode: saved.mode || "original",
    target_lang: saved.target_lang || "vi",
    provider,
    max_pages: Number(saved.max_pages) || 1000,
    delay: Number(saved.delay) || 0.8,
    speed_profile: saved.speed_profile || selectedSpeedProfile,
    headless: saved.headless ?? false,
    resume: book.page_count > 0,
    capture_only: Boolean(saved.capture_only) || !isProviderReady(provider)
  };
}

$("resumeCaptureBtn").addEventListener("click", async () => {
  const b = currentBookDetail;
  if (!b) return;
  try {
    if (b.asin) {
      await api("/api/autopilot/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(buildCaptureRetryRequest(b))
      });
    } else {
      await api(`/api/books/${encodeURIComponent(b.book_id)}/mac-capture`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          direction: b.reading_direction || "left",
          resume: true
        })
      });
    }
    await refreshCurrentBook();
    const res = await api("/api/books");
    books = res.books || [];
    renderSidebar();
  } catch (err) {
    alert(err.message);
  }
});

$("resumeJobBtn").addEventListener("click", async () => {
  const job = currentBookDetail?.latest_job;
  if (!currentBookId || !job?.request) return;
  try {
    await api(`/api/books/${encodeURIComponent(currentBookId)}/process`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...job.request, force_ocr: false, force_translate: false })
    });
    await refreshCurrentBook();
  } catch (err) {
    alert(err.message);
  }
});

$("stopJobBtn").addEventListener("click", async () => {
  if (!currentBookId) return;
  await api(`/api/books/${encodeURIComponent(currentBookId)}/stop`, { method: "POST" });
  await refreshCurrentBook();
});

// Manual Mac / Upload
$("createManualMacBtn").addEventListener("click", () => {
  $("newBookTitle").value = "";
  $("newBookAuthor").value = "";
  $("newBookModal").style.display = "flex";
});
$("cancelNewBookBtn").addEventListener("click", () => ($("newBookModal").style.display = "none"));
$("confirmNewBookBtn").addEventListener("click", async () => {
  const title = $("newBookTitle").value.trim() || "Sách Kindle mới";
  const author = $("newBookAuthor").value.trim() || "Unknown";
  const reading_direction = $("newBookDirection").value;
  try {
    const created = await api("/api/books", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title, author, reading_direction, source_type: "mac" })
    });
    $("newBookModal").style.display = "none";
    await selectBook(created.book_id);
    $("manualCaptureDetails").open = true;
    await loadBooks(true);
  } catch (err) {
    alert(err.message);
  }
});

async function triggerMacCapture(maxPagesOverride = null) {
  if (!currentBookId) return;
  try {
    await api(`/api/books/${encodeURIComponent(currentBookId)}/mac-capture`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        direction: currentBookDetail?.reading_direction || "left",
        max_pages: maxPagesOverride || Number($("macMaxPages").value) || 1000,
        delay: Number($("macDelay").value) || 1.2,
        same_limit: 3,
        display: Number($("macDisplay").value) || 1,
        countdown: 5,
        resume: $("macResume").checked
      })
    });
    await refreshCurrentBook();
  } catch (err) {
    alert(err.message);
  }
}
$("macQuickTestBtn").addEventListener("click", () => triggerMacCapture(5));
$("macStartBtn").addEventListener("click", () => triggerMacCapture(null));

$("uploadBtn").addEventListener("click", async () => {
  if (!currentBookId) return;
  const files = $("uploadInput").files;
  if (!files || !files.length) {
    alert("Hãy chọn ít nhất 1 file ảnh.");
    return;
  }
  const fd = new FormData();
  for (const f of files) fd.append("files", f);
  try {
    await api(`/api/books/${encodeURIComponent(currentBookId)}/upload-pages`, {
      method: "POST",
      body: fd
    });
    $("uploadInput").value = "";
    await loadBooks(true);
  } catch (err) {
    alert(err.message);
  }
});

// Reader Controls
$("readerBackBtn").addEventListener("click", () => {
  switchView("detail");
  refreshCurrentBook();
});
$("readerCoverBtn").addEventListener("click", openReaderCoverDialog);
$("readerCoverCloseBtn").addEventListener("click", closeReaderCoverDialog);
$("readerCoverRetryBtn").addEventListener("click", renderReaderCoverDialog);
$("readerCoverDialog").addEventListener("click", (event) => {
  if (event.target === $("readerCoverDialog")) closeReaderCoverDialog();
});
$("readerCoverFile").addEventListener("change", (event) => {
  uploadReaderCover(event.target.files?.[0]);
});
document.querySelectorAll(".rmode-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    if (btn.disabled) return;
    readerMode = btn.dataset.rmode;
    readerChapterIdx = 0;
    readerPageIdx = 0;
    loadPreviewData();
  });
});
$("readerRefreshBtn").addEventListener("click", loadPreviewData);
$("readerLayoutBtn").addEventListener("click", () => {
  readerLayout = readerLayout === "horizontal" ? "vertical" : "horizontal";
  readerPageIdx = 0;
  layoutReaderPages(false);
});
$("readerSpreadBtn").addEventListener("click", () => {
  readerSpreadCols = readerSpreadCols === 1 ? 2 : 1;
  readerPageIdx = 0;
  layoutReaderPages(false);
});
$("readerPrevPageBtn").addEventListener("click", () => turnReaderPage(-1));
$("readerNextPageBtn").addEventListener("click", () => turnReaderPage(1));
$("readerTapPrev").addEventListener("click", () => turnReaderPage(-1));
$("readerTapNext").addEventListener("click", () => turnReaderPage(1));

$("readerFontMinusBtn").addEventListener("click", () => {
  readerFontSize = Math.max(12, readerFontSize - 2);
  $("readerPageContent").style.fontSize = `${readerFontSize}px`;
  layoutReaderPages(false);
});
$("readerFontPlusBtn").addEventListener("click", () => {
  readerFontSize = Math.min(26, readerFontSize + 2);
  $("readerPageContent").style.fontSize = `${readerFontSize}px`;
  layoutReaderPages(false);
});

let _readerWheelCooldown = 0;
$("readerPageViewport").addEventListener(
  "wheel",
  (e) => {
    if (readerLayout !== "horizontal" || currentView !== "reader") return;
    if (Math.abs(e.deltaX) > Math.abs(e.deltaY) && Math.abs(e.deltaX) > 18) {
      e.preventDefault();
      const now = Date.now();
      if (now - _readerWheelCooldown < 260) return;
      _readerWheelCooldown = now;
      turnReaderPage(e.deltaX > 0 ? 1 : -1);
    }
  },
  { passive: false }
);

window.addEventListener("resize", () => {
  if (currentView === "reader" && readerLayout === "horizontal" && previewData?.active_mode !== "images") {
    layoutReaderPages(false);
  }
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && $("readerCoverDialog").style.display !== "none") {
    closeReaderCoverDialog();
    return;
  }
  if (currentView !== "reader") return;
  const tag = (document.activeElement?.tagName || "").toLowerCase();
  if (tag === "input" || tag === "textarea" || tag === "select") return;
  if (previewData?.active_mode === "images") {
    if (e.key === "ArrowLeft" && readerImgIdx > 0) {
      readerImgIdx -= 1;
      renderReaderImages();
    } else if (e.key === "ArrowRight" && previewData && readerImgIdx < previewData.pages.length - 1) {
      readerImgIdx += 1;
      renderReaderImages();
    }
    return;
  }
  if (readerLayout !== "horizontal") return;
  if (e.key === "ArrowRight" || e.key === "PageDown") {
    e.preventDefault();
    turnReaderPage(1);
  } else if (e.key === "ArrowLeft" || e.key === "PageUp") {
    e.preventDefault();
    turnReaderPage(-1);
  }
});
$("imgPrevBtn").addEventListener("click", () => {
  if (readerImgIdx > 0) {
    readerImgIdx -= 1;
    renderReaderImages();
  }
});
$("imgNextBtn").addEventListener("click", () => {
  if (previewData && readerImgIdx < previewData.pages.length - 1) {
    readerImgIdx += 1;
    renderReaderImages();
  }
});
$("imgPageSelect").addEventListener("change", () => {
  readerImgIdx = Number($("imgPageSelect").value) || 0;
  renderReaderImages();
});

// Settings & Quick Status Chips
async function openSettingsModal() {
  await loadSettings();
  await loadAmazonStatus();
  $("setProvider").value = settingsData.provider || "gemini_sub";
  $("setOcrWorkers").value = settingsData.ocr_workers || 6;
  $("setGeminiSubModel").value = settingsData.gemini_sub_model || "gemini-4-hydrogen-low";
  $("setChatgptSubModel").value = settingsData.chatgpt_sub_model || "";
  $("setAmazonStatus").textContent = amazonStatus?.has_profile
    ? "✅ Đã có phiên đăng nhập Amazon"
    : "⚠️ Chưa đăng nhập Amazon";
  $("setGeminiSubStatus").textContent = settingsData.has_gemini_sub
    ? "✅ Sẵn sàng"
    : "❌ Chưa thấy agy CLI";
  $("setChatgptSubStatus").textContent = settingsData.has_chatgpt_sub
    ? "✅ Đã đăng nhập"
    : "⚠️ Chưa đăng nhập";
  $("setOpenaiKey").value = settingsData.openai_api_key || "";
  $("setOpenaiOcrModel").value = settingsData.openai_ocr_model || "gpt-6-luna";
  $("setOpenaiTranslateModel").value = settingsData.openai_translate_model || "gpt-6-luna";
  $("setOpenaiBaseUrl").value = settingsData.openai_base_url || "";
  $("setGeminiKey").value = settingsData.gemini_api_key || "";
  $("setGeminiOcrModel").value = settingsData.gemini_ocr_model || "gemini-3-flash-preview";
  $("setGeminiTranslateModel").value = settingsData.gemini_translate_model || "gemini-3-flash-preview";
  $("settingsModal").style.display = "flex";
}

$("openSettingsBtn").addEventListener("click", openSettingsModal);
$("quickAiBtn").addEventListener("click", openSettingsModal);
$("bannerSettingsBtn").addEventListener("click", openSettingsModal);
$("quickAmazonBtn").addEventListener("click", () => {
  if (currentView !== "new") switchView("new");
  $("shelfPanel").style.display = "flex";
});
$("cancelSettingsBtn").addEventListener("click", () => ($("settingsModal").style.display = "none"));

async function triggerSubLogin(provider) {
  try {
    const res = await api("/api/providers/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider })
    });
    alert(res.message);
  } catch (err) {
    alert(err.message);
  }
}
$("loginGeminiSubBtn").addEventListener("click", () => triggerSubLogin("gemini_sub"));
$("loginChatgptSubBtn").addEventListener("click", () => triggerSubLogin("chatgpt_sub"));
$("bannerLoginGeminiBtn").addEventListener("click", () => triggerSubLogin("gemini_sub"));
$("bannerLoginChatgptBtn").addEventListener("click", () => triggerSubLogin("chatgpt_sub"));

$("saveSettingsBtn").addEventListener("click", async () => {
  try {
    await api("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        provider: $("setProvider").value,
        ocr_workers: Number($("setOcrWorkers").value) || 6,
        gemini_sub_model: $("setGeminiSubModel").value.trim() || "gemini-4-hydrogen-low",
        chatgpt_sub_model: $("setChatgptSubModel").value.trim(),
        openai_api_key: $("setOpenaiKey").value.trim(),
        openai_ocr_model: $("setOpenaiOcrModel").value.trim() || "gpt-6-luna",
        openai_translate_model: $("setOpenaiTranslateModel").value.trim() || "gpt-6-luna",
        openai_base_url: $("setOpenaiBaseUrl").value.trim(),
        gemini_api_key: $("setGeminiKey").value.trim(),
        gemini_ocr_model: $("setGeminiOcrModel").value.trim() || "gemini-3-flash-preview",
        gemini_translate_model: $("setGeminiTranslateModel").value.trim() || "gemini-3-flash-preview"
      })
    });
    $("settingsModal").style.display = "none";
    await loadSettings();
  } catch (err) {
    alert(err.message);
  }
});

// Background Poll
async function pollLoop() {
  try {
    await loadAmazonStatus();
    if (currentBookId) {
      const prevCount = currentBookDetail?.page_count || 0;
      const prevStatus = currentBookDetail?.latest_job?.status;
      const prevExports = currentBookDetail?.exports?.length || 0;
      await refreshCurrentBook();
      const newCount = currentBookDetail?.page_count || 0;
      const newStatus = currentBookDetail?.latest_job?.status;
      const newExports = currentBookDetail?.exports?.length || 0;
      if (newCount !== prevCount || newStatus !== prevStatus || newExports !== prevExports) {
        const res = await api("/api/books");
        books = res.books || [];
        renderSidebar();
        if (currentView === "reader") {
          await loadPreviewData();
        }
      }
    }
  } catch (_) {}
}

(async function bootstrap() {
  await loadEnvironmentLabel();
  await loadSettings();
  await loadAmazonStatus();
  await loadBooks(true);
  switchView("new");
  syncNewBookWorkflowUI();
  setInterval(pollLoop, 2000);
})();
