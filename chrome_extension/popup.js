const serverUrlEl = document.getElementById("serverUrl");
const bookSelectEl = document.getElementById("bookSelect");
const newBookFieldsEl = document.getElementById("newBookFields");
const bookTitleEl = document.getElementById("bookTitle");
const directionEl = document.getElementById("direction");
const maxPagesEl = document.getElementById("maxPages");
const delayMsEl = document.getElementById("delayMs");
const sameLimitEl = document.getElementById("sameLimit");
const resumeCheckEl = document.getElementById("resumeCheck");
const startBtn = document.getElementById("startBtn");
const stopBtn = document.getElementById("stopBtn");
const openUiBtn = document.getElementById("openUiBtn");
const statusBox = document.getElementById("statusBox");
const connBadge = document.getElementById("connBadge");

let currentTab = null;

function cleanKindleTabTitle(rawTitle, urlStr) {
  let t = (rawTitle || "").trim();
  t = t.replace(/^Kindle Cloud Reader\s*[-–|:]\s*/i, "");
  t = t.replace(/\s*[-–|:]\s*Kindle.*$/i, "");
  if (!t || /^Kindle/i.test(t)) {
    try {
      const u = new URL(urlStr);
      const asin = u.searchParams.get("asin");
      if (asin) return `Kindle-${asin}`;
    } catch (_) {}
  }
  return t || "Sách Kindle Web";
}

async function loadBooksFromServer() {
  const base = serverUrlEl.value.trim().replace(/\/+$/, "");
  try {
    const resp = await fetch(`${base}/api/books`);
    if (!resp.ok) throw new Error("Server error");
    const data = await resp.json();
    connBadge.textContent = "Đã kết nối Server";
    connBadge.style.color = "#4ade80";

    const prevVal = bookSelectEl.value;
    bookSelectEl.innerHTML = '<option value="__new__">+ Tạo sách mới từ tab hiện tại</option>';
    for (const b of data.books || []) {
      const opt = document.createElement("option");
      opt.value = b.book_id;
      opt.textContent = `${b.title} (${b.page_count} trang)`;
      opt.dataset.direction = b.reading_direction || "left";
      bookSelectEl.appendChild(opt);
    }
    if ([...bookSelectEl.options].some((o) => o.value === prevVal)) {
      bookSelectEl.value = prevVal;
    }
    toggleNewBookFields();
  } catch (_) {
    connBadge.textContent = "Chưa bật Server";
    connBadge.style.color = "#f87171";
  }
}

function toggleNewBookFields() {
  const isNew = bookSelectEl.value === "__new__";
  newBookFieldsEl.style.display = isNew ? "block" : "none";
  if (!isNew) {
    const selectedOpt = bookSelectEl.selectedOptions[0];
    if (selectedOpt?.dataset?.direction) {
      directionEl.value = selectedOpt.dataset.direction;
    }
  }
}

bookSelectEl.addEventListener("change", toggleNewBookFields);

openUiBtn.addEventListener("click", () => {
  const base = serverUrlEl.value.trim().replace(/\/+$/, "");
  chrome.tabs.create({ url: base });
});

function renderState(st) {
  if (!st) return;
  statusBox.textContent = st.statusText || "Sẵn sàng";
  statusBox.classList.toggle("error", Boolean(st.error));
  startBtn.style.display = st.running ? "none" : "block";
  stopBtn.style.display = st.running ? "block" : "none";
}

startBtn.addEventListener("click", async () => {
  const base = serverUrlEl.value.trim().replace(/\/+$/, "");
  if (!currentTab || !currentTab.url || !currentTab.url.includes("read.amazon.")) {
    statusBox.textContent = "Hãy mở tab đọc sách trên read.amazon.co.jp hoặc read.amazon.com trước!";
    statusBox.classList.add("error");
    return;
  }

  let bookId = bookSelectEl.value;
  try {
    if (bookId === "__new__") {
      const title = bookTitleEl.value.trim() || cleanKindleTabTitle(currentTab.title, currentTab.url);
      const createResp = await fetch(`${base}/api/books`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title,
          author: "Kindle",
          reading_direction: directionEl.value,
          source_type: "web"
        })
      });
      if (!createResp.ok) {
        throw new Error("Không tạo được dự án sách trên Server. Hãy chắc chắn đã chạy ./start.sh");
      }
      const created = await createResp.json();
      bookId = created.book_id;
      await loadBooksFromServer();
      bookSelectEl.value = bookId;
      toggleNewBookFields();
    }

    chrome.runtime.sendMessage(
      {
        action: "START_CAPTURE",
        config: {
          tabId: currentTab.id,
          windowId: currentTab.windowId,
          serverUrl: base,
          bookId,
          direction: directionEl.value,
          maxPages: Number(maxPagesEl.value) || 1000,
          delayMs: Number(delayMsEl.value) || 1500,
          sameLimit: Number(sameLimitEl.value) || 3,
          resume: resumeCheckEl.checked
        }
      },
      (res) => {
        if (res && !res.ok) {
          statusBox.textContent = res.error;
          statusBox.classList.add("error");
        }
      }
    );
  } catch (err) {
    statusBox.textContent = err.message || String(err);
    statusBox.classList.add("error");
  }
});

stopBtn.addEventListener("click", () => {
  chrome.runtime.sendMessage({ action: "STOP_CAPTURE" });
});

chrome.storage.onChanged.addListener((changes) => {
  if (changes.captureState?.newValue) {
    renderState(changes.captureState.newValue);
  }
});

(async function init() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  currentTab = tab || null;
  if (currentTab) {
    bookTitleEl.value = cleanKindleTabTitle(currentTab.title, currentTab.url);
    if (currentTab.url?.includes("read.amazon.co.jp")) {
      directionEl.value = "left";
    }
  }
  await loadBooksFromServer();
  chrome.runtime.sendMessage({ action: "GET_STATE" }, (st) => renderState(st));
})();
