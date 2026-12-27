/**
 * FundFacts UI — loads /api/config, posts to /api/chat, renders Stitch response cards.
 */
(function () {
  "use strict";

  var MAX_CHARS = 500;
  var POLICY_TYPES = {
    REFUSAL_ADVISORY: true,
    REDIRECT_PERFORMANCE: true,
    REFUSAL_PII: true,
    OUT_OF_SCOPE: true,
    ABSTENTION: true,
    CLARIFICATION: true,
  };

  var els = {
    welcome: document.getElementById("welcome"),
    welcomeMessage: document.getElementById("welcome-message"),
    disclaimerText: document.getElementById("disclaimer-text"),
    exampleList: document.getElementById("example-list"),
    schemeList: document.getElementById("scheme-list"),
    messages: document.getElementById("messages"),
    loading: document.getElementById("loading-indicator"),
    form: document.getElementById("chat-form"),
    input: document.getElementById("composer-input"),
    charCount: document.getElementById("char-count"),
    sendBtn: document.getElementById("send-btn"),
  };

  var busy = false;

  function escapeHtml(text) {
    return String(text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  /** Prefer "Fund (Direct, Growth)" when the API returns "Fund Direct Growth". */
  function formatSchemeName(name) {
    var raw = String(name || "").trim();
    if (/\(Direct,\s*Growth\)/i.test(raw)) return raw;
    return raw.replace(/\s+Direct\s+Growth$/i, " (Direct, Growth)");
  }

  function updateCharCount() {
    if (!els.input || !els.charCount) return;
    els.charCount.textContent = String(els.input.value.length);
  }

  function setBusy(next) {
    busy = next;
    if (els.sendBtn) els.sendBtn.disabled = next;
    if (els.input) els.input.disabled = next;
    if (els.loading) {
      els.loading.classList.toggle("is-visible", next);
      els.loading.setAttribute("aria-hidden", next ? "false" : "true");
    }
  }

  function scrollToBottom() {
    window.requestAnimationFrame(function () {
      window.scrollTo({ top: document.body.scrollHeight, behavior: "smooth" });
    });
  }

  function appendUserMessage(text) {
    var wrap = document.createElement("div");
    wrap.className = "msg-user";
    wrap.innerHTML =
      '<div class="msg-user__bubble"><p>' + escapeHtml(text) + "</p></div>";
    els.messages.appendChild(wrap);
  }

  function appendAssistantResponse(payload) {
    var isPolicy = POLICY_TYPES[payload.response_type] === true;
    var cardClass = "response-card" + (isPolicy ? " response-card--policy" : "");
    var sourceUrl = payload.source_url || "#";
    var sourceLabel = payload.source_label || "Official source";
    var footer = payload.footer || "";

    var bodyHtml;
    if (isPolicy) {
      bodyHtml =
        '<div class="response-card__body-row">' +
        '<span class="material-symbols-outlined" aria-hidden="true">info</span>' +
        '<p class="response-card__body">' +
        escapeHtml(payload.answer || "") +
        "</p></div>";
    } else {
      bodyHtml =
        '<p class="response-card__body">' +
        escapeHtml(payload.answer || "") +
        "</p>";
    }

    var wrap = document.createElement("div");
    wrap.className = "msg-assistant";
    wrap.innerHTML =
      '<article class="' +
      cardClass +
      '" data-response-type="' +
      escapeHtml(payload.response_type || "") +
      '">' +
      bodyHtml +
      '<div class="response-card__source">' +
      '<span class="source-label">Source</span>' +
      '<a class="source-link" href="' +
      escapeHtml(sourceUrl) +
      '" target="_blank" rel="noopener noreferrer">' +
      escapeHtml(sourceLabel) +
      "</a></div>" +
      (footer
        ? '<footer class="response-card__footer">' + escapeHtml(footer) + "</footer>"
        : "") +
      "</article>";
    els.messages.appendChild(wrap);
  }

  function appendError(message) {
    var wrap = document.createElement("div");
    wrap.className = "msg-assistant";
    wrap.innerHTML =
      '<article class="response-card response-card--error" role="alert">' +
      '<p class="response-card__body">' +
      escapeHtml(message) +
      "</p></article>";
    els.messages.appendChild(wrap);
  }

  function renderExamples(questions) {
    els.exampleList.innerHTML = "";
    (questions || []).forEach(function (q) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "example-chip";
      btn.textContent = q;
      btn.addEventListener("click", function () {
        if (busy) return;
        els.input.value = q;
        updateCharCount();
        submitQuery(q);
      });
      els.exampleList.appendChild(btn);
    });
  }

  function renderSchemes(schemes) {
    els.schemeList.innerHTML = "";
    (schemes || []).forEach(function (name) {
      var chip = document.createElement("span");
      chip.className = "scheme-chip";
      chip.textContent = formatSchemeName(name);
      els.schemeList.appendChild(chip);
    });
  }

  async function loadConfig() {
    var res = await fetch("/api/config");
    if (!res.ok) throw new Error("Config request failed");
    var data = await res.json();
    if (data.disclaimer && els.disclaimerText) {
      els.disclaimerText.textContent = data.disclaimer;
    }
    if (data.welcome_message && els.welcomeMessage) {
      els.welcomeMessage.textContent = data.welcome_message;
    }
    renderExamples(data.example_questions);
    renderSchemes(data.supported_schemes);
  }

  async function submitQuery(raw) {
    var text = String(raw || "").trim();
    if (!text || busy) return;
    if (text.length > MAX_CHARS) {
      text = text.slice(0, MAX_CHARS);
    }

    appendUserMessage(text);
    els.input.value = "";
    updateCharCount();
    setBusy(true);
    scrollToBottom();

    try {
      var res = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query: text }),
      });

      var payload = null;
      try {
        payload = await res.json();
      } catch (_err) {
        payload = null;
      }

      if (res.status === 429) {
        appendError(
          (payload && payload.detail) ||
            "Too many requests. Please wait a moment and try again."
        );
      } else if (!res.ok) {
        var detail =
          (payload && (payload.detail || payload.message)) ||
          "Something went wrong. Please try again.";
        if (Array.isArray(detail)) {
          detail = detail
            .map(function (item) {
              return item.msg || JSON.stringify(item);
            })
            .join(" ");
        }
        appendError(String(detail));
      } else {
        appendAssistantResponse(payload);
      }
    } catch (_networkErr) {
      appendError(
        "Unable to reach FundFacts. Check your connection and try again."
      );
    } finally {
      setBusy(false);
      scrollToBottom();
      if (els.input) els.input.focus();
    }
  }

  function onSubmit(event) {
    event.preventDefault();
    submitQuery(els.input.value);
  }

  function onKeyDown(event) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submitQuery(els.input.value);
    }
  }

  function init() {
    if (els.input) {
      els.input.addEventListener("input", updateCharCount);
      els.input.addEventListener("keydown", onKeyDown);
    }
    if (els.form) {
      els.form.addEventListener("submit", onSubmit);
    }
    updateCharCount();

    loadConfig().catch(function () {
      renderExamples([
        "What is the expense ratio of HDFC Mid Cap Fund Direct Growth?",
        "What is the exit load for HDFC Small Cap Fund Direct Growth?",
        "How do I download a mutual fund capital gains statement?",
      ]);
      renderSchemes([
        "HDFC Mid Cap Fund Direct Growth",
        "HDFC Small Cap Fund Direct Growth",
        "HDFC Large Cap Fund Direct Growth",
        "HDFC Silver ETF FoF Direct Growth",
        "HDFC Multi Cap Fund Direct Growth",
      ]);
      appendError("Could not load configuration. You can still try asking a question.");
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
