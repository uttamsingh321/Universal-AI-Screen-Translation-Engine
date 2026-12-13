/**
 * Universal Web Reader (Layer A: Live DOM + Layer B: Canvas/Image Visual Reading)
 * Works as:
 *   1. A 1-line <script src="/web-reader/universal-web-reader.js" data-app-id="..." data-locale="hi-IN"></script>
 *   2. A Chrome Extension (Manifest V3) content script
 */
(function (global) {
  "use strict";

  if (typeof document === "undefined" || typeof window === "undefined") {
    return;
  }

  if (global.__UNIVERSAL_WEB_READER_LOADED__) {
    return;
  }
  global.__UNIVERSAL_WEB_READER_LOADED__ = true;

  var SKIP_TAGS = {
    SCRIPT: true,
    STYLE: true,
    NOSCRIPT: true,
    TEMPLATE: true,
    TEXTAREA: true,
    CODE: true,
    PRE: true
  };

  var UI_ATTRS = ["placeholder", "aria-label", "title"];
  var RTL_LOCALES = ["ar", "he", "fa", "ur"];

  // WeakMaps preserve original source text without polluting DOM structure
  var textNodeOriginals = new WeakMap(); // Text -> { original: string, id: string, translatedLocale: string|null }
  var trackedTextNodes = [];           // [{ node, parentEl, meta }]
  var attrOriginals = new WeakMap();     // Element -> { [attrName]: { original: string, id: string, translatedLocale: string|null } }
  var dirOriginals = new WeakMap();      // Element -> string|null
  var elementIdMap = new WeakMap();      // Node -> string
  var canvasHashMap = new WeakMap();     // Element -> { hash: string, locale: string }
  var canvasOverlayMap = new WeakMap();  // Element -> HTMLElement[]

  var nextIdCounter = 1;
  var isApplying = false;
  var mutationTimer = null;
  var scrollTimer = null;
  var intersectionObserver = null;
  var mutationObserver = null;
  var observedOffscreenElements = new WeakSet();
  var pendingElements = new Set();

  var state = {
    appId: "web-dashboard",
    localeTarget: "en-US",
    sourceLocale: "en",
    apiBase: "",
    enabled: true,
    stats: {
      domTranslated: 0,
      canvasTranslated: 0,
      cacheHits: 0,
      aiCalls: 0,
      lastLatencyMs: 0
    }
  };

  function detectScriptConfig() {
    var scriptEl = document.currentScript;
    if (!scriptEl) {
      scriptEl = document.querySelector(
        'script[data-app-id], script[src*="universal-web-reader.js"]'
      );
    }
    if (scriptEl) {
      var appId = scriptEl.getAttribute("data-app-id");
      var locale = scriptEl.getAttribute("data-locale");
      var sourceLocale = scriptEl.getAttribute("data-source-locale");
      var apiBase = scriptEl.getAttribute("data-api-base");
      if (appId) state.appId = appId.trim();
      if (locale) state.localeTarget = locale.trim();
      if (sourceLocale) state.sourceLocale = sourceLocale.trim();
      if (apiBase !== null) {
        state.apiBase = apiBase.trim().replace(/\/+$/, "");
      } else if (scriptEl.src && /^https?:/i.test(scriptEl.src)) {
        try {
          var parsed = new URL(scriptEl.src);
          if (parsed.origin !== window.location.origin) {
            state.apiBase = parsed.origin;
          }
        } catch (_) {
          // Ignore malformed URL
        }
      }
    }
    if (!state.apiBase && window.location.protocol === "file:") {
      state.apiBase = "http://127.0.0.1:8000";
    }
  }

  function isSourceLocale(locale) {
    if (!locale) return true;
    var normTarget = locale.toLowerCase().split("-")[0];
    var normSource = (state.sourceLocale || "en").toLowerCase().split("-")[0];
    return normTarget === normSource;
  }

  function isRtlLocale(locale) {
    if (!locale) return false;
    var base = locale.toLowerCase().split("-")[0];
    return RTL_LOCALES.indexOf(base) !== -1;
  }

  function isCjkLocale(locale) {
    if (!locale) return false;
    return locale.toLowerCase().split("-")[0] === "zh";
  }

  function inferElementRole(el) {
    if (!el || !el.tagName) return "generic";
    var tag = el.tagName.toUpperCase();
    var ariaRole = (el.getAttribute && el.getAttribute("role") || "").toLowerCase();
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

  function getStableId(node, suffix) {
    var base = elementIdMap.get(node);
    if (!base) {
      if (node.nodeType === 1 && node.id) {
        base = "dom_" + node.id;
      } else {
        base = "ut_" + nextIdCounter++;
      }
      elementIdMap.set(node, base);
    }
    return suffix ? base + "_" + suffix : base;
  }

  function hasTranslatableText(str) {
    if (!str) return false;
    var trimmed = str.trim();
    if (!trimmed || trimmed.length <= 1) return false;
    // Skip already-stubbed prefixes like "[zh-cn] ..." to prevent prefix loops
    if (/^\[[a-z]{2}(?:-[a-z]{2})?\]\s/i.test(trimmed)) return false;
    // Skip text that already contains CJK when target is Chinese
    if (state.localeTarget && state.localeTarget.toLowerCase().indexOf("zh") === 0 && /[\u4e00-\u9fff]/.test(trimmed)) {
      return false;
    }
    // Require at least one Latin/source letter (do not re-translate pure target glyphs)
    return /[a-zA-Z\u00C0-\u024F]/.test(trimmed);
  }

  function isIgnoredElement(el) {
    if (!el || el.nodeType !== 1) return true;
    if (SKIP_TAGS[el.tagName]) return true;
    if (el.hasAttribute("data-ut-ignore") || el.hasAttribute("data-ut-overlay")) {
      return true;
    }
    if (el.closest && el.closest("[data-ut-ignore], [data-ut-overlay]")) {
      return true;
    }
    return false;
  }

  function isElementVisible(el) {
    if (!el || el.nodeType !== 1) return false;
    if (isIgnoredElement(el)) return false;

    var style = window.getComputedStyle(el);
    if (!style) return false;
    if (style.display === "none" || style.visibility === "hidden") {
      return false;
    }
    var rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) {
      return false;
    }
    return true;
  }

  function isInViewport(rect, margin) {
    var m = typeof margin === "number" ? margin : 150;
    var vw = window.innerWidth || document.documentElement.clientWidth || 1024;
    var vh = window.innerHeight || document.documentElement.clientHeight || 768;
    return (
      rect.bottom >= -m &&
      rect.top <= vh + m &&
      rect.right >= -m &&
      rect.left <= vw + m
    );
  }

  function rgbToHex(colorStr, fallback) {
    if (!colorStr || colorStr === "transparent") return fallback;
    if (colorStr.charAt(0) === "#") return colorStr.toUpperCase();
    var match = colorStr.match(/rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)(?:\s*,\s*([\d.]+))?\s*\)/i);
    if (!match) return fallback;
    if (match[4] !== undefined && parseFloat(match[4]) === 0) {
      return null; // Fully transparent
    }
    var r = parseInt(match[1], 10);
    var g = parseInt(match[2], 10);
    var b = parseInt(match[3], 10);
    return (
      "#" +
      [r, g, b]
        .map(function (c) {
          var hex = Math.max(0, Math.min(255, c)).toString(16);
          return hex.length === 1 ? "0" + hex : hex;
        })
        .join("")
        .toUpperCase()
    );
  }

  function resolveBgColor(el) {
    var curr = el;
    while (curr && curr.nodeType === 1) {
      var style = window.getComputedStyle(curr);
      if (style) {
        var hex = rgbToHex(style.backgroundColor, null);
        if (hex) return hex;
      }
      curr = curr.parentElement;
    }
    return "#FFFFFF";
  }

  function extractElementStyle(el) {
    var style = window.getComputedStyle(el);
    var textColor = style ? rgbToHex(style.color, "#1A1A1A") || "#1A1A1A" : "#1A1A1A";
    var bgColor = resolveBgColor(el);
    var fontSize = style && style.fontSize ? Math.round(parseFloat(style.fontSize)) || 14 : 14;
    var direction = style && style.direction === "rtl" ? "RTL" : "LTR";
    return {
      textColor: textColor,
      bgColor: bgColor,
      fontSize: fontSize,
      direction: direction
    };
  }

  function toBounds(rect) {
    return {
      x: Math.round(rect.left + window.scrollX),
      y: Math.round(rect.top + window.scrollY),
      w: Math.max(1, Math.round(rect.width)),
      h: Math.max(1, Math.round(rect.height))
    };
  }

  function getOrCreateOverlayRoot() {
    var root = document.getElementById("ut-overlay-root");
    if (!root) {
      root = document.createElement("div");
      root.id = "ut-overlay-root";
      root.setAttribute("data-ut-overlay", "true");
      root.setAttribute("data-ut-ignore", "true");
      root.style.position = "absolute";
      root.style.top = "0";
      root.style.left = "0";
      root.style.width = "0";
      root.style.height = "0";
      root.style.pointerEvents = "none";
      root.style.zIndex = "2147483640";
      document.body.appendChild(root);
    }
    return root;
  }

  function clearAllCanvasOverlays() {
    var root = document.getElementById("ut-overlay-root");
    if (root) {
      root.innerHTML = "";
    }
    canvasHashMap = new WeakMap();
    canvasOverlayMap = new WeakMap();
  }

  function clearCanvasOverlaysFor(el) {
    var existing = canvasOverlayMap.get(el);
    if (existing && existing.length) {
      existing.forEach(function (node) {
        if (node.parentNode) node.parentNode.removeChild(node);
      });
    }
    canvasOverlayMap.delete(el);
  }

  function observeOffscreen(el) {
    if (!intersectionObserver || observedOffscreenElements.has(el)) return;
    observedOffscreenElements.add(el);
    intersectionObserver.observe(el);
  }

  /**
   * Layer A: Live DOM Reading using TreeWalker + UI attribute extraction
   */
  function collectDomElements(rootNode) {
    var root = rootNode || document.body;
    if (!root) return [];

    var items = [];
    var seenAttrEls = new WeakSet();

    var walker = document.createTreeWalker(
      root,
      NodeFilter.SHOW_TEXT,
      {
        acceptNode: function (node) {
          var parent = node.parentElement;
          if (!parent || isIgnoredElement(parent)) {
            return NodeFilter.FILTER_REJECT;
          }
          if (!hasTranslatableText(node.nodeValue)) {
            return NodeFilter.FILTER_SKIP;
          }
          return NodeFilter.FILTER_ACCEPT;
        }
      }
    );

    var textNode;
    while ((textNode = walker.nextNode())) {
      var parentEl = textNode.parentElement;
      if (!isElementVisible(parentEl)) continue;

      var rect = parentEl.getBoundingClientRect();
      if (!isInViewport(rect, 150)) {
        observeOffscreen(parentEl);
        continue;
      }

      var meta = textNodeOriginals.get(textNode);
      if (!meta) {
        meta = {
          original: textNode.nodeValue,
          id: getStableId(textNode, "txt"),
          translatedLocale: null
        };
        textNodeOriginals.set(textNode, meta);
        trackedTextNodes.push({ node: textNode, parentEl: parentEl, meta: meta });
      }

      if (meta.translatedLocale === state.localeTarget) {
        continue;
      }

      var styleInfo = extractElementStyle(parentEl);
      var trimmed = meta.original.trim();
      items.push({
        kind: "text",
        node: textNode,
        parentEl: parentEl,
        meta: meta,
        payload: {
          id: meta.id,
          text: trimmed,
          bounds: toBounds(rect),
          source: "dom",
          bgColor: styleInfo.bgColor,
          textColor: styleInfo.textColor,
          direction: styleInfo.direction,
          fontSize: styleInfo.fontSize,
          role: inferElementRole(parentEl)
        }
      });
    }

    // Collect UI attributes: placeholder, aria-label, title, and <input type="button|submit"> values
    var attrSelector = "[placeholder], [aria-label], [title], input[type='button'], input[type='submit']";
    var candidates = [];
    if (root.nodeType === 1 && root.matches && root.matches(attrSelector)) {
      candidates.push(root);
    }
    if (root.querySelectorAll) {
      var found = root.querySelectorAll(attrSelector);
      for (var i = 0; i < found.length; i++) {
        candidates.push(found[i]);
      }
    }

    for (var j = 0; j < candidates.length; j++) {
      var el = candidates[j];
      if (seenAttrEls.has(el)) continue;
      seenAttrEls.add(el);
      if (!isElementVisible(el)) continue;

      var elRect = el.getBoundingClientRect();
      if (!isInViewport(elRect, 150)) {
        observeOffscreen(el);
        continue;
      }

      var attrMap = attrOriginals.get(el);
      if (!attrMap) {
        attrMap = {};
        attrOriginals.set(el, attrMap);
      }

      var attrsToRead = UI_ATTRS.slice();
      if (
        el.tagName === "INPUT" &&
        (el.type === "button" || el.type === "submit")
      ) {
        attrsToRead.push("value");
      }

      var elStyle = extractElementStyle(el);
      for (var k = 0; k < attrsToRead.length; k++) {
        var attrName = attrsToRead[k];
        var rawVal = attrName === "value" ? el.value : el.getAttribute(attrName);
        if (!hasTranslatableText(rawVal)) continue;

        var attrMeta = attrMap[attrName];
        if (!attrMeta) {
          attrMeta = {
            original: rawVal,
            id: getStableId(el, "attr_" + attrName),
            translatedLocale: null
          };
          attrMap[attrName] = attrMeta;
        }

        if (attrMeta.translatedLocale === state.localeTarget) {
          continue;
        }

        items.push({
          kind: "attr",
          el: el,
          attrName: attrName,
          meta: attrMeta,
          payload: {
            id: attrMeta.id,
            text: attrMeta.original.trim(),
            bounds: toBounds(elRect),
            source: "dom",
            bgColor: elStyle.bgColor,
            textColor: elStyle.textColor,
            direction: elStyle.direction,
            fontSize: elStyle.fontSize,
            role: inferElementRole(el)
          }
        });
      }
    }

    return items;
  }

  function applyDomTranslations(items, translatedList) {
    if (!state.enabled) return;
    var byId = {};
    for (var i = 0; i < translatedList.length; i++) {
      byId[translatedList[i].id] = translatedList[i];
    }

    var rtlTarget = isRtlLocale(state.localeTarget);
    var cjkTarget = isCjkLocale(state.localeTarget);

    isApplying = true;
    try {
      for (var j = 0; j < items.length; j++) {
        var item = items[j];
        var res = byId[item.payload.id];
        if (!res || !res.translatedText) continue;

        if (item.kind === "text") {
          var orig = item.meta.original;
          var leadingMatch = orig.match(/^\s*/);
          var trailingMatch = orig.match(/\s*$/);
          var leading = leadingMatch ? leadingMatch[0] : "";
          var trailing = trailingMatch ? trailingMatch[0] : "";
          item.node.nodeValue = leading + res.translatedText + trailing;
          item.meta.translatedLocale = state.localeTarget;

          if (item.parentEl) {
            if (!dirOriginals.has(item.parentEl)) {
              dirOriginals.set(item.parentEl, item.parentEl.getAttribute("dir"));
            }
            if (rtlTarget || res.direction === "RTL") {
              item.parentEl.setAttribute("dir", "rtl");
            }
            if (cjkTarget) {
              item.parentEl.style.fontFamily = '"Noto Sans SC", "PingFang SC", "Microsoft YaHei", sans-serif';
              item.parentEl.style.lineHeight = "1.25";
            }
          }
          state.stats.domTranslated++;
        } else if (item.kind === "attr") {
          if (item.attrName === "value") {
            item.el.value = res.translatedText;
          } else {
            item.el.setAttribute(item.attrName, res.translatedText);
          }
          item.meta.translatedLocale = state.localeTarget;
          state.stats.domTranslated++;
        }
      }
    } finally {
      isApplying = false;
    }
  }

  function restoreOriginals() {
    isApplying = true;
    try {
      for (var t = 0; t < trackedTextNodes.length; t++) {
        var entry = trackedTextNodes[t];
        if (entry.meta && entry.meta.translatedLocale !== null) {
          entry.node.nodeValue = entry.meta.original;
          entry.meta.translatedLocale = null;
        }
        if (entry.parentEl && dirOriginals.has(entry.parentEl)) {
          var origDir = dirOriginals.get(entry.parentEl);
          if (origDir === null) {
            entry.parentEl.removeAttribute("dir");
          } else {
            entry.parentEl.setAttribute("dir", origDir);
          }
        }
      }
      if (document.body) {

        var allEls = document.body.querySelectorAll("*");
        for (var i = 0; i < allEls.length; i++) {
          var el = allEls[i];
          var attrMap = attrOriginals.get(el);
          if (!attrMap) continue;
          var keys = Object.keys(attrMap);
          for (var k = 0; k < keys.length; k++) {
            var attrName = keys[k];
            var attrMeta = attrMap[attrName];
            if (attrMeta && attrMeta.translatedLocale !== null) {
              if (attrName === "value") {
                el.value = attrMeta.original;
              } else {
                el.setAttribute(attrName, attrMeta.original);
              }
              attrMeta.translatedLocale = null;
            }
          }
        }
      }
      clearAllCanvasOverlays();
    } finally {
      isApplying = false;
    }
  }

  /**
   * Layer B: Canvas / Image Visual Reading via /api/v1/translate/frame
   */
  function simpleHash(str) {
    var h = 2166136261;
    var step = Math.max(1, Math.floor(str.length / 512));
    for (var i = 0; i < str.length; i += step) {
      h ^= str.charCodeAt(i);
      h += (h << 1) + (h << 4) + (h << 7) + (h << 8) + (h << 24);
    }
    return (h >>> 0).toString(16) + "_" + str.length;
  }

  function captureElementBitmap(el) {
    try {
      if (el.tagName === "CANVAS") {
        return el.toDataURL("image/png");
      }
      if (el.tagName === "IMG" && el.complete && el.naturalWidth > 0) {
        var offscreen = document.createElement("canvas");
        offscreen.width = el.naturalWidth;
        offscreen.height = el.naturalHeight;
        var ctx = offscreen.getContext("2d");
        if (!ctx) return null;
        ctx.drawImage(el, 0, 0);
        return offscreen.toDataURL("image/png");
      }
    } catch (_) {
      // Tainted canvas or cross-origin image
      return null;
    }
    return null;
  }

  function renderVisualOverlays(targetEl, blocks) {
    clearCanvasOverlaysFor(targetEl);
    if (!blocks || !blocks.length) return;

    var root = getOrCreateOverlayRoot();
    var rect = targetEl.getBoundingClientRect();
    var scaleX = targetEl.naturalWidth ? rect.width / targetEl.naturalWidth : 1;
    var scaleY = targetEl.naturalHeight ? rect.height / targetEl.naturalHeight : 1;
    if (targetEl.tagName === "CANVAS" && targetEl.width) {
      scaleX = rect.width / targetEl.width;
      scaleY = rect.height / targetEl.height;
    }

    var created = [];
    for (var i = 0; i < blocks.length; i++) {
      var blk = blocks[i];
      if (!blk || !blk.bbox || !blk.translated_text) continue;

      var overlay = document.createElement("div");
      overlay.setAttribute("data-ut-overlay", "true");
      overlay.setAttribute("data-ut-ignore", "true");
      overlay.textContent = blk.translated_text;

      var left = rect.left + window.scrollX + blk.bbox.x * scaleX;
      var top = rect.top + window.scrollY + blk.bbox.y * scaleY;
      var width = Math.max(12, blk.bbox.width * scaleX);
      var height = Math.max(12, blk.bbox.height * scaleY);

      overlay.style.position = "absolute";
      overlay.style.left = Math.round(left) + "px";
      overlay.style.top = Math.round(top) + "px";
      overlay.style.minWidth = Math.round(width) + "px";
      overlay.style.minHeight = Math.round(height) + "px";
      overlay.style.backgroundColor = blk.bg_color || "#FFFFFF";
      overlay.style.color = blk.text_color || "#1A1A1A";
      overlay.style.fontSize = Math.max(10, Math.round((blk.font_size || 12) * scaleY)) + "px";
      overlay.style.fontFamily = "system-ui, -apple-system, Segoe UI, sans-serif";
      overlay.style.lineHeight = "1.2";
      overlay.style.padding = "1px 4px";
      overlay.style.borderRadius = "3px";
      overlay.style.boxSizing = "border-box";
      overlay.style.pointerEvents = "none";
      overlay.style.direction = blk.direction === "RTL" ? "rtl" : "ltr";
      overlay.style.whiteSpace = "nowrap";

      root.appendChild(overlay);
      created.push(overlay);
    }

    canvasOverlayMap.set(targetEl, created);
    state.stats.canvasTranslated += created.length;
  }

  function processVisualElements(rootNode) {
    var root = rootNode || document.body;
    if (!root || !root.querySelectorAll) return Promise.resolve();

    var visuals = root.querySelectorAll("canvas, img");
    var tasks = [];

    for (var i = 0; i < visuals.length; i++) {
      (function (el) {
        if (!isElementVisible(el)) return;
        var rect = el.getBoundingClientRect();
        if (rect.width < 24 || rect.height < 24) return; // Skip tiny icons
        if (!isInViewport(rect, 150)) {
          observeOffscreen(el);
          return;
        }

        var dataUrl = captureElementBitmap(el);
        if (!dataUrl) return;

        var hash = simpleHash(dataUrl);
        var prev = canvasHashMap.get(el);
        if (prev && prev.hash === hash && prev.locale === state.localeTarget) {
          return;
        }
        canvasHashMap.set(el, { hash: hash, locale: state.localeTarget });

        var payload = {
          window: {
            window_id: getStableId(el, "visual"),
            app_name: state.appId,
            process_name: "browser",
            title: document.title || "Web Dashboard",
            dpi_scale: window.devicePixelRatio || 1.0,
            adapter_type: "visual"
          },
          target_lang: state.localeTarget,
          source_lang: state.sourceLocale,
          image_base64: dataUrl,
          frame_hash: hash
        };

        var p = fetch(state.apiBase + "/api/v1/translate/frame", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload)
        })
          .then(function (resp) {
            if (!resp.ok) return null;
            return resp.json();
          })
          .then(function (data) {
            if (data && Array.isArray(data.blocks) && data.blocks.length > 0) {
              renderVisualOverlays(el, data.blocks);
            }
          })
          .catch(function () {
            // Silently ignore transient network/CORS failures
          });

        tasks.push(p);
      })(visuals[i]);
    }

    return Promise.all(tasks);
  }

  function translateRoot(rootNode) {
    if (!state.enabled || !document.body) {
      return Promise.resolve();
    }

    if (isSourceLocale(state.localeTarget)) {
      restoreOriginals();
      return Promise.resolve();
    }

    var items = collectDomElements(rootNode);
    var domPromise = Promise.resolve();

    if (items.length > 0) {
      var requestPayload = {
        appId: state.appId,
        localeTarget: state.localeTarget,
        sourceLocale: state.sourceLocale,
        elements: items.map(function (it) {
          return it.payload;
        })
      };

      domPromise = fetch(state.apiBase + "/api/v1/translate/elements", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(requestPayload)
      })
        .then(function (resp) {
          if (!resp.ok) {
            throw new Error("HTTP " + resp.status);
          }
          return resp.json();
        })
        .then(function (data) {
          if (data && Array.isArray(data.elements)) {
            applyDomTranslations(items, data.elements);
            state.stats.cacheHits += data.cacheHits || 0;
            state.stats.aiCalls += data.aiCalls || 0;
            state.stats.lastLatencyMs = data.totalLatencyMs || 0;
          }
        })
        .catch(function (err) {
          if (typeof console !== "undefined" && console.warn) {
            console.warn("[UniversalWebReader] /api/v1/translate/elements error:", err);
          }
        });
    }

    var visualPromise = processVisualElements(rootNode);
    return Promise.all([domPromise, visualPromise]);
  }

  function flushPendingMutations() {
    mutationTimer = null;
    if (!state.enabled || isSourceLocale(state.localeTarget)) {
      pendingElements.clear();
      return;
    }
    var targets = Array.from(pendingElements);
    pendingElements.clear();
    if (targets.length === 0) return;

    // If many nodes changed, do a clean body pass; otherwise translate changed subtrees
    if (targets.length > 20) {
      translateRoot(document.body);
    } else {
      targets.forEach(function (el) {
        if (document.body.contains(el)) {
          translateRoot(el);
        }
      });
    }
  }

  function scheduleMutationFlush(target) {
    if (target && target.nodeType === 1 && !isIgnoredElement(target)) {
      pendingElements.add(target);
    } else if (target && target.nodeType === 3 && target.parentElement && !isIgnoredElement(target.parentElement)) {
      pendingElements.add(target.parentElement);
    }
    if (mutationTimer) clearTimeout(mutationTimer);
    mutationTimer = setTimeout(flushPendingMutations, 120);
  }

  function setupObservers() {
    if (typeof IntersectionObserver !== "undefined" && !intersectionObserver) {
      intersectionObserver = new IntersectionObserver(
        function (entries) {
          if (!state.enabled || isSourceLocale(state.localeTarget)) return;
          for (var i = 0; i < entries.length; i++) {
            if (entries[i].isIntersecting) {
              var target = entries[i].target;
              intersectionObserver.unobserve(target);
              observedOffscreenElements.delete(target);
              translateRoot(target);
            }
          }
        },
        { rootMargin: "150px" }
      );
    }

    if (typeof MutationObserver !== "undefined" && !mutationObserver && document.body) {
      mutationObserver = new MutationObserver(function (mutations) {
        if (isApplying || !state.enabled || isSourceLocale(state.localeTarget)) {
          return;
        }
        for (var i = 0; i < mutations.length; i++) {
          var m = mutations[i];
          if (m.type === "characterData") {
            var textNode = m.target;
            if (textNode.parentElement && !isIgnoredElement(textNode.parentElement)) {
              // Source app updated text (e.g., live KPI ticker): update stored original
              var existing = textNodeOriginals.get(textNode);
              if (existing) {
                existing.original = textNode.nodeValue;
                existing.translatedLocale = null;
              }
              scheduleMutationFlush(textNode.parentElement);
            }
          } else if (m.type === "attributes") {
            var attrTarget = m.target;
            if (!isIgnoredElement(attrTarget)) {
              var attrMap = attrOriginals.get(attrTarget);
              if (attrMap && attrMap[m.attributeName]) {
                var newVal =
                  m.attributeName === "value"
                    ? attrTarget.value
                    : attrTarget.getAttribute(m.attributeName);
                attrMap[m.attributeName].original = newVal;
                attrMap[m.attributeName].translatedLocale = null;
              }
              scheduleMutationFlush(attrTarget);
            }
          } else if (m.type === "childList") {
            for (var j = 0; j < m.addedNodes.length; j++) {
              scheduleMutationFlush(m.addedNodes[j]);
            }
          }
        }
      });

      mutationObserver.observe(document.body, {
        childList: true,
        subtree: true,
        characterData: true,
        attributes: true,
        attributeFilter: ["placeholder", "aria-label", "title", "value"]
      });
    }

    window.addEventListener(
      "scroll",
      function () {
        if (!state.enabled || isSourceLocale(state.localeTarget)) return;
        if (scrollTimer) clearTimeout(scrollTimer);
        scrollTimer = setTimeout(function () {
          translateRoot(document.body);
        }, 150);
      },
      { passive: true }
    );
  }

  function loadChromeExtensionConfig(callback) {
    if (
      typeof chrome !== "undefined" &&
      chrome.storage &&
      (chrome.storage.sync || chrome.storage.local)
    ) {
      if (!state.apiBase) state.apiBase = "https://universal-screen-translation.vercel.app";
      if (state.localeTarget === "en-US") state.localeTarget = "zh-CN";
      state.enabled = false;
      var store = chrome.storage.sync || chrome.storage.local;
      try {
        store.get(
          ["ut_appId", "ut_localeTarget", "ut_apiBase", "ut_enabled"],
          function (items) {
            if (items) {
              if (items.ut_appId) state.appId = items.ut_appId;
              if (items.ut_localeTarget) state.localeTarget = items.ut_localeTarget;
              if (items.ut_apiBase) state.apiBase = items.ut_apiBase.replace(/\/+$/, "");
              if (typeof items.ut_enabled === "boolean") state.enabled = items.ut_enabled;
            }
            callback();
          }
        );
      } catch (_) {
        callback();
      }

      if (chrome.runtime && chrome.runtime.onMessage) {
        chrome.runtime.onMessage.addListener(function (msg, _sender, sendResponse) {
          if (!msg || !msg.type) return;
          if (msg.type === "UT_GET_STATS") {
            sendResponse(api.getStats());
            return;
          }
          if (msg.type === "UT_SET_API_BASE" && msg.apiBase) {
            state.apiBase = String(msg.apiBase).replace(/\/+$/, "");
            sendResponse({ ok: true, apiBase: state.apiBase });
            return;
          }
          if (msg.type === "UT_SET_CONFIG") {
            if (msg.apiBase) state.apiBase = String(msg.apiBase).replace(/\/+$/, "");
            if (msg.locale) state.localeTarget = msg.locale;
            api.setEnabled(Boolean(msg.enabled));
            sendResponse({ ok: true, enabled: state.enabled, locale: state.localeTarget });
            return;
          }
          if (msg.type === "UT_SET_LOCALE" && msg.locale) {
            if (msg.apiBase) state.apiBase = String(msg.apiBase).replace(/\/+$/, "");
            api.setLocale(msg.locale).then(function () {
              sendResponse({ ok: true, locale: state.localeTarget });
            });
            return true;
          }
          if (msg.type === "UT_SET_ENABLED") {
            api.setEnabled(Boolean(msg.enabled));
            sendResponse({ ok: true, enabled: state.enabled });
          }
        });
      }
    } else {
      callback();
    }
  }

  var api = {
    setLocale: function (locale) {
      state.localeTarget = locale || "en-US";
      clearAllCanvasOverlays();
      if (isSourceLocale(state.localeTarget)) {
        restoreOriginals();
        return Promise.resolve();
      }
      return translateRoot(document.body);
    },
    setEnabled: function (enabled) {
      state.enabled = Boolean(enabled);
      if (!state.enabled) {
        restoreOriginals();
      } else {
        translateRoot(document.body);
      }
    },
    translateNow: function () {
      return translateRoot(document.body);
    },
    restoreOriginals: restoreOriginals,
    getStats: function () {
      return Object.assign({}, state.stats, {
        appId: state.appId,
        localeTarget: state.localeTarget,
        enabled: state.enabled
      });
    }
  };

  global.UniversalWebReader = api;

  function boot() {
    detectScriptConfig();
    loadChromeExtensionConfig(function () {
      setupObservers();
      if (state.enabled && !isSourceLocale(state.localeTarget)) {
        translateRoot(document.body);
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})(typeof window !== "undefined" ? window : globalThis);
