(function () {
  "use strict";

  var DEFAULT_API_BASE = "https://universal-screen-translation.vercel.app";
  var DEFAULT_LOCALE = "zh-CN";

  var toggleEl = document.getElementById("toggle-enabled");
  var localeEl = document.getElementById("locale-select");
  var apiBaseEl = document.getElementById("api-base");
  var badgeEl = document.getElementById("status-badge");
  var btnTranslate = document.getElementById("btn-translate");
  var btnRestore = document.getElementById("btn-restore");
  var statDom = document.getElementById("stat-dom");
  var statCache = document.getElementById("stat-cache");
  var statMs = document.getElementById("stat-ms");
  var statusMsg = document.getElementById("status-msg");

  function setStatus(text) {
    statusMsg.textContent = text || "";
  }

  function updateBadge(enabled) {
    badgeEl.textContent = enabled ? "ON" : "OFF";
    badgeEl.className = enabled ? "badge on" : "badge";
  }

  function sendToActiveTab(msg, cb) {
    chrome.tabs.query({ active: true, currentWindow: true }, function (tabs) {
      if (!tabs || !tabs[0] || !tabs[0].id) {
        if (cb) cb(null);
        return;
      }
      chrome.tabs.sendMessage(tabs[0].id, msg, function (resp) {
        if (chrome.runtime.lastError) {
          setStatus("Reload the web page once after installing the extension.");
          if (cb) cb(null);
          return;
        }
        if (cb) cb(resp || null);
      });
    });
  }

  function refreshStats() {
    sendToActiveTab({ type: "UT_GET_STATS" }, function (resp) {
      if (!resp) return;
      statDom.textContent = String(resp.domTranslated || 0);
      statCache.textContent = String(resp.cacheHits || 0);
      statMs.textContent = String(Math.round(resp.lastLatencyMs || 0));
    });
  }

  function saveConfig(extra, cb) {
    var payload = Object.assign(
      {
        ut_enabled: toggleEl.checked,
        ut_localeTarget: localeEl.value,
        ut_apiBase: (apiBaseEl.value || DEFAULT_API_BASE).trim().replace(/\/+$/, "")
      },
      extra || {}
    );
    chrome.storage.sync.set(payload, function () {
      if (cb) cb(payload);
    });
  }

  chrome.storage.sync.get(
    {
      ut_enabled: false,
      ut_localeTarget: DEFAULT_LOCALE,
      ut_apiBase: DEFAULT_API_BASE
    },
    function (items) {
      toggleEl.checked = Boolean(items.ut_enabled);
      localeEl.value = items.ut_localeTarget || DEFAULT_LOCALE;
      apiBaseEl.value = items.ut_apiBase || DEFAULT_API_BASE;
      updateBadge(toggleEl.checked);
      refreshStats();
    }
  );

  toggleEl.addEventListener("change", function () {
    var enabled = toggleEl.checked;
    updateBadge(enabled);
    setStatus(enabled ? "Translating page..." : "Restoring original text...");
    saveConfig({ ut_enabled: enabled }, function (cfg) {
      sendToActiveTab({
        type: "UT_SET_CONFIG",
        enabled: enabled,
        locale: cfg.ut_localeTarget,
        apiBase: cfg.ut_apiBase
      }, function () {
        setStatus(enabled ? "Translation active." : "Restored original text.");
        setTimeout(refreshStats, 400);
      });
    });
  });

  localeEl.addEventListener("change", function () {
    saveConfig({}, function (cfg) {
      if (toggleEl.checked) {
        setStatus("Switching language...");
        sendToActiveTab({ type: "UT_SET_LOCALE", locale: cfg.ut_localeTarget, apiBase: cfg.ut_apiBase }, function () {
          setStatus("Translated to " + cfg.ut_localeTarget);
          setTimeout(refreshStats, 400);
        });
      }
    });
  });

  apiBaseEl.addEventListener("change", function () {
    saveConfig({}, function (cfg) {
      sendToActiveTab({ type: "UT_SET_API_BASE", apiBase: cfg.ut_apiBase });
    });
  });

  btnTranslate.addEventListener("click", function () {
    toggleEl.checked = true;
    updateBadge(true);
    setStatus("Translating page...");
    saveConfig({ ut_enabled: true }, function (cfg) {
      sendToActiveTab({
        type: "UT_SET_CONFIG",
        enabled: true,
        locale: cfg.ut_localeTarget,
        apiBase: cfg.ut_apiBase
      }, function () {
        setStatus("Translated to " + cfg.ut_localeTarget);
        setTimeout(refreshStats, 400);
      });
    });
  });

  btnRestore.addEventListener("click", function () {
    toggleEl.checked = false;
    updateBadge(false);
    saveConfig({ ut_enabled: false }, function () {
      sendToActiveTab({ type: "UT_SET_ENABLED", enabled: false }, function () {
        setStatus("Restored original text.");
        refreshStats();
      });
    });
  });
})();
