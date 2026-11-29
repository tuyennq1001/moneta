// Background Service Worker for Moneta Kindle Bridge

let captureState = {
  running: false,
  tabId: null,
  windowId: null,
  serverUrl: "http://127.0.0.1:8765",
  bookId: "",
  direction: "left",
  delayMs: 1500,
  maxPages: 1000,
  sameLimit: 3,
  savedCount: 0,
  totalPages: 0,
  duplicateCount: 0,
  statusText: "Sẵn sàng",
  error: "",
  debuggerAttached: false
};

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function broadcastState() {
  try {
    await chrome.storage.local.set({ captureState });
  } catch (_) {}
}

async function attachDebuggerSafe(tabId) {
  try {
    await chrome.debugger.attach({ tabId }, "1.3");
    await chrome.debugger.sendCommand({ tabId }, "Page.enable");
    captureState.debuggerAttached = true;
    return true;
  } catch (err) {
    console.warn("Debugger attach warning (falling back to captureVisibleTab):", err);
    captureState.debuggerAttached = false;
    return false;
  }
}

async function detachDebuggerSafe(tabId) {
  if (!tabId || !captureState.debuggerAttached) return;
  try {
    await chrome.debugger.detach({ tabId });
  } catch (_) {}
  captureState.debuggerAttached = false;
}

async function captureFrameBase64(tabId, windowId) {
  if (captureState.debuggerAttached) {
    try {
      const res = await chrome.debugger.sendCommand(
        { tabId },
        "Page.captureScreenshot",
        { format: "png", fromSurface: true }
      );
      if (res && res.data) {
        return res.data;
      }
    } catch (err) {
      console.warn("Page.captureScreenshot failed, trying captureVisibleTab:", err);
    }
  }
  const dataUrl = await chrome.tabs.captureVisibleTab(windowId, { format: "png" });
  return dataUrl.replace(/^data:image\/\w+;base64,/, "");
}

async function turnPageInTab(tabId, direction, useClickFallback = false) {
  const isLeft = direction === "left";
  const key = isLeft ? "ArrowLeft" : "ArrowRight";
  const code = isLeft ? "ArrowLeft" : "ArrowRight";
  const vk = isLeft ? 37 : 39;

  if (captureState.debuggerAttached) {
    try {
      if (useClickFallback) {
        // Query layout metrics to click clean left/right turn zone
        const metrics = await chrome.debugger.sendCommand({ tabId }, "Page.getLayoutMetrics");
        const vw = metrics?.cssLayoutViewport?.clientWidth || 1200;
        const vh = metrics?.cssLayoutViewport?.clientHeight || 800;
        const x = isLeft ? Math.max(24, Math.floor(vw * 0.04)) : Math.min(vw - 24, Math.floor(vw * 0.96));
        const y = Math.floor(vh * 0.5);

        await chrome.debugger.sendCommand({ tabId }, "Input.dispatchMouseEvent", {
          type: "mousePressed",
          x,
          y,
          button: "left",
          clickCount: 1
        });
        await sleep(50);
        await chrome.debugger.sendCommand({ tabId }, "Input.dispatchMouseEvent", {
          type: "mouseReleased",
          x,
          y,
          button: "left",
          clickCount: 1
        });
        return;
      }

      await chrome.debugger.sendCommand({ tabId }, "Input.dispatchKeyEvent", {
        type: "rawKeyDown",
        key,
        code,
        windowsVirtualKeyCode: vk,
        nativeVirtualKeyCode: vk
      });
      await sleep(40);
      await chrome.debugger.sendCommand({ tabId }, "Input.dispatchKeyEvent", {
        type: "keyUp",
        key,
        code,
        windowsVirtualKeyCode: vk,
        nativeVirtualKeyCode: vk
      });
      return;
    } catch (err) {
      console.warn("Debugger input dispatch failed, trying scripting fallback:", err);
    }
  }

  // Fallback via scripting injection if debugger is detached
  await chrome.scripting.executeScript({
    target: { tabId },
    func: (dir, clickFallback) => {
      const left = dir === "left";
      if (clickFallback) {
        const chevron = document.querySelector(
          left ? "#kr-chevron-left, .kr-chevron-left" : "#kr-chevron-right, .kr-chevron-right"
        );
        if (chevron) {
          chevron.click();
          return;
        }
        const x = left ? 30 : window.innerWidth - 30;
        const y = Math.floor(window.innerHeight / 2);
        const el = document.elementFromPoint(x, y) || document.body;
        el.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, clientX: x, clientY: y }));
        return;
      }
      const keyName = left ? "ArrowLeft" : "ArrowRight";
      const keyCode = left ? 37 : 39;
      const target = document.querySelector("canvas") || document.activeElement || document.body;
      for (const evtType of ["keydown", "keyup"]) {
        target.dispatchEvent(
          new KeyboardEvent(evtType, {
            key: keyName,
            code: keyName,
            keyCode,
            which: keyCode,
            bubbles: true,
            cancelable: true
          })
        );
      }
    },
    args: [direction, useClickFallback]
  });
}

async function runCaptureLoop(config) {
  captureState = {
    running: true,
    tabId: config.tabId,
    windowId: config.windowId,
    serverUrl: (config.serverUrl || "http://127.0.0.1:8765").replace(/\/+$/, ""),
    bookId: config.bookId,
    direction: config.direction || "left",
    delayMs: Math.max(500, Number(config.delayMs) || 1500),
    maxPages: Math.max(1, Number(config.maxPages) || 1000),
    sameLimit: Math.max(2, Number(config.sameLimit) || 3),
    savedCount: 0,
    totalPages: 0,
    duplicateCount: 0,
    statusText: "Đang kết nối tab Kindle...",
    error: "",
    debuggerAttached: false
  };
  await broadcastState();

  const { tabId, windowId, serverUrl, bookId } = captureState;

  try {
    // Initialize session on Python backend
    const initResp = await fetch(`${serverUrl}/api/books/${encodeURIComponent(bookId)}/web-capture/start`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        same_limit: captureState.sameLimit,
        resume: config.resume !== false
      })
    });
    if (!initResp.ok) {
      const txt = await initResp.text();
      throw new Error(`Không kết nối được Server (${initResp.status}): ${txt}`);
    }

    await attachDebuggerSafe(tabId);
    // Let top toolbar settle
    await sleep(600);

    while (captureState.running && captureState.savedCount < captureState.maxPages) {
      const b64Png = await captureFrameBase64(tabId, windowId);
      const ingestResp = await fetch(`${serverUrl}/api/books/${encodeURIComponent(bookId)}/web-capture/ingest`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ image_base64: b64Png })
      });

      const payload = await ingestResp.json();
      if (!ingestResp.ok) {
        throw new Error(payload.detail || "Lỗi lưu ảnh trên Server");
      }

      captureState.totalPages = payload.total_pages || captureState.totalPages;
      captureState.savedCount = payload.saved_in_session || captureState.savedCount;
      captureState.duplicateCount = payload.consecutive_duplicates || 0;

      if (payload.status === "saved") {
        captureState.statusText = `Đã chụp ${payload.page_name} (${captureState.savedCount}/${captureState.maxPages})`;
        await broadcastState();
        if (captureState.savedCount >= captureState.maxPages) {
          captureState.statusText = `Hoàn tất đủ ${captureState.savedCount} trang!`;
          break;
        }
      } else {
        captureState.statusText = `Đang kiểm tra cuối sách (trùng ${captureState.duplicateCount}/${captureState.sameLimit})...`;
        await broadcastState();
        if (payload.done) {
          captureState.statusText = `Đã chụp xong cuối sách! (Tổng ${captureState.totalPages} trang)`;
          break;
        }
      }

      if (!captureState.running) break;

      // Use margin click fallback if previous arrow key didn't turn page
      const useClickFallback = captureState.duplicateCount >= 1;
      await turnPageInTab(tabId, captureState.direction, useClickFallback);

      // Add slight natural jitter (0-250ms)
      const jitter = Math.floor(Math.random() * 250);
      await sleep(captureState.delayMs + jitter);
    }
  } catch (err) {
    captureState.error = err?.message || String(err);
    captureState.statusText = `Lỗi: ${captureState.error}`;
  } finally {
    captureState.running = false;
    await detachDebuggerSafe(tabId);
    await broadcastState();
  }
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg?.action === "GET_STATE") {
    sendResponse(captureState);
    return true;
  }
  if (msg?.action === "START_CAPTURE") {
    if (captureState.running) {
      sendResponse({ ok: false, error: "Đang có tiến trình chụp chạy sẵn." });
      return true;
    }
    runCaptureLoop(msg.config);
    sendResponse({ ok: true });
    return true;
  }
  if (msg?.action === "STOP_CAPTURE") {
    captureState.running = false;
    captureState.statusText = "Đang dừng...";
    broadcastState();
    sendResponse({ ok: true });
    return true;
  }
  return false;
});

chrome.debugger.onDetach.addListener((source) => {
  if (source.tabId === captureState.tabId) {
    captureState.debuggerAttached = false;
  }
});
