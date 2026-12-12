(function (global) {
  "use strict";

  var currentScript = document.currentScript;
  var API_URL = (currentScript && currentScript.getAttribute("data-api-url")) || "http://localhost:8000/translate";
  var API_KEY = (currentScript && currentScript.getAttribute("data-api-key")) || "ute_live_xhr_9f8a7c6b5d4e3f2a1b0c9d8e7f6a5b4c";
  var APP_ID = (currentScript && currentScript.getAttribute("data-app-id")) || "xhr-ismartux-web";
  var LOCALE_SOURCE = "en";
  var LOCALE_TARGET = (currentScript && currentScript.getAttribute("data-target")) || "zh-CN";
  var AUTO_MOUNT = !(currentScript && currentScript.getAttribute("data-auto-mount") === "false");
  var BIND_SELECTOR = currentScript && currentScript.getAttribute("data-bind-selector");
  var STORAGE_KEY = "ut_cache_en_zh_cn_v1";

  var SKIP_TAGS = {
    SCRIPT: true,
    STYLE: true,
    NOSCRIPT: true,
    TEMPLATE: true,
    TEXTAREA: true,
    CODE: true,
    PRE: true,
    SVG: true
  };
  var UI_ATTRS = ["placeholder", "aria-label", "title"];

  var memoryCache = loadStorageCache();
  var nodeOriginals = new WeakMap();
  var attrOriginals = new WeakMap();
  var styleOriginals = new WeakMap();
  var trackedNodes = [];
  var trackedAttrs = [];
  var trackedParents = [];
  var idMap = new WeakMap();
  var nextId = 1;

  var enabled = false;
  var isApplying = false;
  var debounceTimer = null;
  var toggleBtn = null;
  var boundButtons = [];

  var stats = {
    totalElementsRead: 0,
    uniqueSent: 0,
    localCacheHits: 0,
    tmHits: 0,
    dictHits: 0,
    glossaryHits: 0,
    modelHits: 0,
    lastFullPageMs: 0,
    lastRestoreMs: 0
  };

  function loadStorageCache() {
    var map = new Map();
    try {
      var raw = global.localStorage && global.localStorage.getItem(STORAGE_KEY);
      if (raw) {
        var obj = JSON.parse(raw);
        Object.keys(obj).forEach(function (k) { map.set(k, obj[k]); });
      }
    } catch (_) {}
    return map;
  }

  function saveStorageCache() {
    try {
      if (!global.localStorage) return;
      var obj = {};
      var count = 0;
      memoryCache.forEach(function (v, k) {
        if (count++ < 5000) obj[k] = v;
      });
      global.localStorage.setItem(STORAGE_KEY, JSON.stringify(obj));
    } catch (_) {}
  }

  function getStableId(node, suffix) {
    var base = idMap.get(node);
    if (!base) {
      base = "ut_" + nextId++;
      idMap.set(node, base);
    }
    return suffix ? base + "_" + suffix : base;
  }

  function hasEnglish(str) {
    return Boolean(str && /[A-Za-z]/.test(str.trim()));
  }

  function isIgnored(el) {
    return Boolean(el && el.closest && el.closest("[data-ut-ignore='true']"));
  }

  function isVisible(el) {
    if (!el || el.nodeType !== 1) return false;
    if (SKIP_TAGS[el.tagName] || isIgnored(el)) return false;
    var cs = global.getComputedStyle(el);
    if (!cs || cs.display === "none" || cs.visibility === "hidden" || parseFloat(cs.opacity) === 0) {
      return false;
    }
    var rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }

  function inferRole(el) {
    if (!el || !el.tagName) return "generic";
    var tag = el.tagName.toUpperCase();
    var ariaRole = ((el.getAttribute && el.getAttribute("role")) || "").toLowerCase();
    if (tag === "BUTTON" || ariaRole === "button" || (tag === "INPUT" && (el.type === "button" || el.type === "submit"))) {
      return "button";
    }
    if (tag === "TH" || ariaRole === "columnheader" || ariaRole === "rowheader") {
      return "table_header";
    }
    if (ariaRole === "menuitem" || tag === "NAV" || (el.closest && el.closest("nav"))) {
      return "menu";
    }
    return "generic";
  }

  function toBounds(rect) {
    return {
      x: Math.round(rect.left),
      y: Math.round(rect.top),
      w: Math.max(1, Math.round(rect.width)),
      h: Math.max(1, Math.round(rect.height))
    };
  }

  function collectPageElements(root) {
    var items = [];
    if (!root) return items;

    var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
    var node;
    while ((node = walker.nextNode())) {
      var parentEl = node.parentElement;
      if (!parentEl || !isVisible(parentEl)) continue;

      var meta = nodeOriginals.get(node);
      if (meta && meta.translated) continue;

      var raw = node.nodeValue || "";
      if (!hasEnglish(raw)) continue;

      if (!meta) {
        meta = { id: getStableId(node), original: raw, translated: false };
        nodeOriginals.set(node, meta);
        trackedNodes.push({ node: node, parentEl: parentEl, meta: meta });
      }
      items.push({
        kind: "text",
        node: node,
        parentEl: parentEl,
        meta: meta,
        payload: {
          id: meta.id,
          text: meta.original.trim(),
          bounds: toBounds(parentEl.getBoundingClientRect()),
          source: "dom",
          role: inferRole(parentEl)
        }
      });
    }

    var selector = "[placeholder], [aria-label], [title], input[type='button'], input[type='submit']";
    var candidates = root.querySelectorAll ? root.querySelectorAll(selector) : [];
    for (var i = 0; i < candidates.length; i++) {
      var el = candidates[i];
      if (!isVisible(el)) continue;
      var attrMap = attrOriginals.get(el);
      if (!attrMap) {
        attrMap = {};
        attrOriginals.set(el, attrMap);
      }
      var attrs = UI_ATTRS.slice();
      if (el.tagName === "INPUT" && (el.type === "button" || el.type === "submit")) {
        attrs.push("value");
      }
      var rect = el.getBoundingClientRect();
      for (var k = 0; k < attrs.length; k++) {
        var attrName = attrs[k];
        var val = attrName === "value" ? el.value : el.getAttribute(attrName);
        if (!hasEnglish(val)) continue;
        var attrMeta = attrMap[attrName];
        if (attrMeta && attrMeta.translated) continue;
        if (!attrMeta) {
          attrMeta = { id: getStableId(el, "attr_" + attrName), original: val, translated: false };
          attrMap[attrName] = attrMeta;
          trackedAttrs.push({ el: el, attrName: attrName, meta: attrMeta });
        }
        items.push({
          kind: "attr",
          el: el,
          attrName: attrName,
          meta: attrMeta,
          payload: {
            id: attrMeta.id,
            text: attrMeta.original.trim(),
            bounds: toBounds(rect),
            source: "dom",
            role: inferRole(el)
          }
        });
      }
    }
    return items;
  }

  function applyBatchInFrame(assignments) {
    return new Promise(function (resolve) {
      global.requestAnimationFrame(function () {
        isApplying = true;
        try {
          for (var i = 0; i < assignments.length; i++) {
            var item = assignments[i].item;
            var res = assignments[i].res;
            if (!res || !res.translatedText) continue;

            if (item.kind === "text") {
              var orig = item.meta.original;
              var leading = (orig.match(/^\s*/) || [""])[0];
              var trailing = (orig.match(/\s*$/) || [""])[0];
              item.node.nodeValue = leading + res.translatedText + trailing;
              item.meta.translated = true;

              if (item.parentEl) {
                if (!styleOriginals.has(item.parentEl)) {
                  styleOriginals.set(item.parentEl, {
                    fontFamily: item.parentEl.style.fontFamily,
                    lineHeight: item.parentEl.style.lineHeight
                  });
                  trackedParents.push(item.parentEl);
                }
                item.parentEl.style.fontFamily = '"Noto Sans SC", "PingFang SC", "Microsoft YaHei", sans-serif';
                item.parentEl.style.lineHeight = "1.25";
              }
            } else if (item.kind === "attr") {
              if (item.attrName === "value") item.el.value = res.translatedText;
              else item.el.setAttribute(item.attrName, res.translatedText);
              item.meta.translated = true;
            }
          }
        } finally {
          isApplying = false;
          resolve();
        }
      });
    });
  }

  async function translatePage(root) {
    var tStart = performance.now();
    var items = collectPageElements(root || document.body);
    if (!items.length) return { translated: 0, totalMs: 0 };

    stats.totalElementsRead += items.length;
    var cachedAssignments = [];
    var uniqueMap = new Map();

    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      var key = it.payload.text.toLowerCase() + "::" + it.payload.role;
      var cached = memoryCache.get(key);
      if (cached) {
        stats.localCacheHits++;
        cachedAssignments.push({ item: it, res: { translatedText: cached.translatedText, sourceTier: "LOCAL_CACHE" } });
      } else {
        var bucket = uniqueMap.get(key);
        if (!bucket) {
          bucket = { payload: it.payload, items: [] };
          uniqueMap.set(key, bucket);
        }
        bucket.items.push(it);
      }
    }

    var allAssignments = cachedAssignments.slice();
    if (uniqueMap.size > 0) {
      var batchPayloads = [];
      var buckets = [];
      uniqueMap.forEach(function (b) {
        batchPayloads.push(b.payload);
        buckets.push(b);
      });
      stats.uniqueSent += batchPayloads.length;

      var resp = await fetch(API_URL, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-API-Key": API_KEY
        },
        body: JSON.stringify({
          appId: APP_ID,
          localeSource: LOCALE_SOURCE,
          localeTarget: LOCALE_TARGET,
          elements: batchPayloads
        })
      });
      if (!resp.ok) throw new Error("Translate API HTTP " + resp.status);
      var data = await resp.json();

      var byId = {};
      (data.elements || []).forEach(function (el) { byId[el.id] = el; });

      for (var bIdx = 0; bIdx < buckets.length; bIdx++) {
        var b = buckets[bIdx];
        var res = byId[b.payload.id];
        if (!res) continue;

        if (res.sourceTier === "TM_L1") stats.tmHits += b.items.length;
        else if (res.sourceTier === "DICT_SEED") stats.dictHits += b.items.length;
        else if (res.sourceTier === "GLOSSARY") stats.glossaryHits += b.items.length;
        else stats.modelHits += b.items.length;

        var cacheKey = b.payload.text.toLowerCase() + "::" + b.payload.role;
        memoryCache.set(cacheKey, { translatedText: res.translatedText, sourceTier: res.sourceTier });
        for (var m = 0; m < b.items.length; m++) {
          allAssignments.push({ item: b.items[m], res: res });
        }
      }
      saveStorageCache();
    }

    await applyBatchInFrame(allAssignments);
    stats.lastFullPageMs = Math.round((performance.now() - tStart) * 1000) / 1000;
    return { translated: allAssignments.length, totalMs: stats.lastFullPageMs };
  }

  function restoreEnglish() {
    var tStart = performance.now();
    isApplying = true;
    try {
      for (var i = 0; i < trackedNodes.length; i++) {
        var entry = trackedNodes[i];
        if (entry.meta.translated) {
          entry.node.nodeValue = entry.meta.original;
          entry.meta.translated = false;
        }
      }
      for (var j = 0; j < trackedAttrs.length; j++) {
        var a = trackedAttrs[j];
        if (a.meta.translated) {
          if (a.attrName === "value") a.el.value = a.meta.original;
          else a.el.setAttribute(a.attrName, a.meta.original);
          a.meta.translated = false;
        }
      }
      for (var k = 0; k < trackedParents.length; k++) {
        var p = trackedParents[k];
        var origStyle = styleOriginals.get(p);
        if (origStyle) {
          p.style.fontFamily = origStyle.fontFamily;
          p.style.lineHeight = origStyle.lineHeight;
        }
      }
    } finally {
      isApplying = false;
      stats.lastRestoreMs = Math.round((performance.now() - tStart) * 1000) / 1000;
    }
    return stats.lastRestoreMs;
  }

  function scheduleDynamicTranslate() {
    if (!enabled) return;
    if (debounceTimer) clearTimeout(debounceTimer);
    debounceTimer = setTimeout(function () {
      if (enabled) translatePage(document.body).catch(function () {});
    }, 80);
  }

  var observer = new MutationObserver(function (mutations) {
    if (!enabled || isApplying) return;
    for (var i = 0; i < mutations.length; i++) {
      if (mutations[i].addedNodes && mutations[i].addedNodes.length > 0) {
        scheduleDynamicTranslate();
        return;
      }
    }
  });

  // Hook SPA navigation (React Router / History API) so route changes translate automatically
  if (global.history && global.history.pushState) {
    var origPush = global.history.pushState;
    global.history.pushState = function () {
      var ret = origPush.apply(this, arguments);
      scheduleDynamicTranslate();
      return ret;
    };
    global.addEventListener("popstate", scheduleDynamicTranslate);
  }

  function updateButtonUI() {
    if (toggleBtn) {
      if (enabled) {
        toggleBtn.textContent = "中文 · Translator ON";
        toggleBtn.setAttribute("aria-pressed", "true");
        toggleBtn.style.background = "#2563eb";
        toggleBtn.style.color = "#ffffff";
        toggleBtn.style.borderColor = "#3b82f6";
      } else {
        toggleBtn.textContent = "EN · Enable Translator";
        toggleBtn.setAttribute("aria-pressed", "false");
        toggleBtn.style.background = "#0f172a";
        toggleBtn.style.color = "#e2e8f0";
        toggleBtn.style.borderColor = "#334155";
      }
    }
    for (var i = 0; i < boundButtons.length; i++) {
      var b = boundButtons[i];
      b.setAttribute("data-ut-ignore", "true");
      b.setAttribute("aria-pressed", enabled ? "true" : "false");
      b.textContent = enabled ? "中文" : "EN";
    }
  }

  async function setEnabled(nextState) {
    enabled = Boolean(nextState);
    updateButtonUI();
    if (enabled) {
      if (document.body) {
        observer.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: UI_ATTRS });
      }
      return await translatePage(document.body);
    } else {
      observer.disconnect();
      return { restoredMs: restoreEnglish() };
    }
  }

  function bindButton(el) {
    if (!el || boundButtons.indexOf(el) !== -1) return el;
    el.setAttribute("data-ut-ignore", "true");
    el.addEventListener("click", function (ev) {
      ev.preventDefault();
      setEnabled(!enabled);
    });
    boundButtons.push(el);
    updateButtonUI();
    return el;
  }

  function mountToggleButton(targetEl) {
    if (toggleBtn && document.contains(toggleBtn)) return toggleBtn;
    var btn = document.createElement("button");
    btn.id = "ut-enable-translator-btn";
    btn.type = "button";
    btn.setAttribute("data-ut-ignore", "true");
    btn.style.cssText = [
      "position:fixed",
      "top:12px",
      "right:18px",
      "z-index:2147483647",
      "padding:7px 14px",
      "border-radius:8px",
      "border:1px solid #334155",
      "font-size:13px",
      "font-weight:600",
      "cursor:pointer",
      "box-shadow:0 4px 14px rgba(0,0,0,0.35)",
      "transition:all 0.15s ease"
    ].join(";");
    btn.addEventListener("click", function () {
      setEnabled(!enabled);
    });
    toggleBtn = btn;
    updateButtonUI();
    (targetEl || document.body || document.documentElement).appendChild(btn);
    return btn;
  }

  function init() {
    if (BIND_SELECTOR) {
      var existing = document.querySelector(BIND_SELECTOR);
      if (existing) bindButton(existing);
    }
    if (AUTO_MOUNT && !BIND_SELECTOR) {
      mountToggleButton();
    }
  }

  if (document.body) {
    init();
  } else {
    document.addEventListener("DOMContentLoaded", init);
  }

  global.UniversalTranslator = {
    configure: function (opts) {
      if (opts && opts.apiUrl) API_URL = opts.apiUrl;
      if (opts && opts.appId) APP_ID = opts.appId;
      if (opts && opts.target) LOCALE_TARGET = opts.target;
    },
    bindButton: bindButton,
    mount: mountToggleButton,
    toggle: function () { return setEnabled(!enabled); },
    enable: function () { return setEnabled(true); },
    disable: function () { return setEnabled(false); },
    setLanguage: function (lang) {
      if (String(lang || "").toLowerCase().indexOf("zh") === 0) {
        LOCALE_TARGET = lang;
        return setEnabled(true);
      }
      return setEnabled(false);
    },
    isEnabled: function () { return enabled; },
    translateNow: function () { return translatePage(document.body); },
    getReport: function () {
      return {
        appId: APP_ID,
        localeTarget: LOCALE_TARGET,
        apiUrl: API_URL,
        enabled: enabled,
        totalElementsRead: stats.totalElementsRead,
        uniqueSentToApi: stats.uniqueSent,
        cacheHits: stats.localCacheHits + stats.tmHits + stats.dictHits + stats.glossaryHits,
        localCacheHits: stats.localCacheHits,
        tmHits: stats.tmHits,
        dictHits: stats.dictHits,
        glossaryHits: stats.glossaryHits,
        modelHits: stats.modelHits,
        lastFullPageMs: stats.lastFullPageMs,
        lastRestoreMs: stats.lastRestoreMs
      };
    }
  };
})(window);
