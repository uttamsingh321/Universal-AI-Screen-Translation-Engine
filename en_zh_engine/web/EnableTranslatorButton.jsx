import React, { useEffect, useState } from "react";

/**
 * Drop-in React navbar toggle button for the Universal Translation Engine.
 * Works with `web/universal-translator.js` loaded in index.html.
 */
export function EnableTranslatorButton({
  className = "",
  labelOff = "EN · Enable Translator",
  labelOn = "中文 · Translator ON",
}) {
  const [enabled, setEnabled] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (window.UniversalTranslator) {
      setEnabled(Boolean(window.UniversalTranslator.isEnabled()));
    }
  }, []);

  const handleToggle = async () => {
    if (!window.UniversalTranslator || busy) return;
    setBusy(true);
    try {
      await window.UniversalTranslator.toggle();
      setEnabled(Boolean(window.UniversalTranslator.isEnabled()));
    } finally {
      setBusy(false);
    }
  };

  return (
    <button
      id="ut-enable-translator-btn"
      type="button"
      data-ut-ignore="true"
      aria-pressed={enabled}
      disabled={busy}
      onClick={handleToggle}
      className={className}
      style={{
        padding: "6px 12px",
        borderRadius: "8px",
        border: `1px solid ${enabled ? "#3b82f6" : "#334155"}`,
        background: enabled ? "#2563eb" : "#0f172a",
        color: enabled ? "#ffffff" : "#e2e8f0",
        fontSize: "13px",
        fontWeight: 600,
        cursor: busy ? "wait" : "pointer",
      }}
    >
      {enabled ? labelOn : labelOff}
    </button>
  );
}

export default EnableTranslatorButton;
