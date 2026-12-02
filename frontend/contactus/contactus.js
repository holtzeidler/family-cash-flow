function setErr(el, msg) {
  if (!el) return;
  el.textContent = msg || "";
  el.hidden = !msg;
}

function setOk(el, show, msg) {
  if (!el) return;
  if (msg) el.textContent = msg;
  el.hidden = !show;
}

function hideContactTroubleshoot() {
  var box = document.getElementById("contactTroubleshoot");
  var list = document.getElementById("contactTroubleshootList");
  if (box) box.hidden = true;
  if (list) list.innerHTML = "";
}

function addTroubleshootLi(list, text) {
  var li = document.createElement("li");
  li.textContent = text;
  list.appendChild(li);
}

function showContactTips(tips) {
  var list = document.getElementById("contactTroubleshootList");
  var box = document.getElementById("contactTroubleshoot");
  if (!list || !box) return;
  list.innerHTML = "";
  tips.forEach(function (tip) {
    addTroubleshootLi(list, tip);
  });
  box.hidden = tips.length === 0;
}

function logContactFailureForDevs(kind, status, detail) {
  try {
    console.warn("[BalanceWhiz contact] " + kind, status || "", String(detail || "").slice(0, 300));
  } catch (_) {}
}

function showContactTroubleshootFromApi(status, detail) {
  logContactFailureForDevs("Send failed", status, detail);
  if (status === 429) {
    showContactTips([
      "You've sent several messages in a short time. Please wait about 15 minutes, then try again.",
    ]);
    return;
  }
  if (status === 400 || status === 422) {
    showContactTips(["Please check your name, a valid email address, and that your message isn't empty."]);
    return;
  }
  if (status === 503) {
    showContactTips([
      "We opened your email app with your message so you can send it directly to " + getSupportEmail() + ".",
    ]);
    return;
  }
  showContactTips([
    "If this keeps happening, email us directly at " + getSupportEmail() + " and we'll get back to you.",
  ]);
}

function showContactTroubleshootTimeout() {
  logContactFailureForDevs("Send timed out");
  showContactTips([
    "That took longer than expected. We opened your email app with your message so you can send it directly to " +
      getSupportEmail() +
      ".",
  ]);
}

function showContactTroubleshootNetwork() {
  logContactFailureForDevs("Network error");
  showContactTips([
    "We couldn't reach our servers. Please check your connection. We opened your email app with your message so you can send it directly to " +
      getSupportEmail() +
      ".",
  ]);
}

function buildMailtoUrl({ to, subject, body }) {
  const parts = [];
  if (subject) parts.push(`subject=${encodeURIComponent(subject)}`);
  if (body) parts.push(`body=${encodeURIComponent(body)}`);
  const qs = parts.length ? `?${parts.join("&")}` : "";
  return `mailto:${to}${qs}`;
}

function getSupportEmail() {
  return "support@balancewhiz.com";
}

function getApiBase() {
  const b = window.API_BASE && window.API_BASE !== "__API_BASE__" ? window.API_BASE : "";
  return String(b || "").replace(/\/$/, "");
}

const BW_API_ACCESS_TOKEN_KEY = "bw_api_access_token";

function apiBearerAuthHeaders() {
  try {
    const t = sessionStorage.getItem(BW_API_ACCESS_TOKEN_KEY) || localStorage.getItem(BW_API_ACCESS_TOKEN_KEY);
    if (t && String(t).trim()) return { Authorization: `Bearer ${String(t).trim()}` };
  } catch (_) {}
  return {};
}

async function api(path, method = "GET") {
  const apiBase = getApiBase();
  const fullPath = `${apiBase}${path}`;
  await fetch(fullPath, {
    method,
    headers: { ...apiBearerAuthHeaders() },
    credentials: "include",
  });
}

function initLogout() {
  const btn = document.getElementById("logoutBtn");
  if (!btn) return;
  btn.addEventListener("click", async () => {
    try {
      await api("/api/auth/logout", "POST");
    } catch (_) {}
    try {
      sessionStorage.removeItem(BW_API_ACCESS_TOKEN_KEY);
      localStorage.removeItem(BW_API_ACCESS_TOKEN_KEY);
    } catch (_) {}
    window.location.href = "/";
  });
}

initLogout();

// Live form validity: enable the Send button only when name, a roughly valid
// email, and a non-empty message are present. Subject defaults to "General
// question" so it never blocks submission.
function initContactValidation() {
  const f = document.getElementById("contactForm");
  if (!f) return;
  const nameEl = document.getElementById("contactName");
  const emailEl = document.getElementById("contactEmail");
  const messageEl = document.getElementById("contactMessage");
  const sendBtn = document.getElementById("contactSendBtn");
  if (!sendBtn) return;
  const emailRe = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
  const refresh = () => {
    const okName = String(nameEl?.value || "").trim().length > 0;
    const okEmail = emailRe.test(String(emailEl?.value || "").trim());
    const okMsg = String(messageEl?.value || "").trim().length > 0;
    sendBtn.disabled = !(okName && okEmail && okMsg);
  };
  for (const el of [nameEl, emailEl, messageEl]) {
    if (!el) continue;
    el.addEventListener("input", refresh);
    el.addEventListener("blur", refresh);
  }
  refresh();
}

initContactValidation();

const form = document.getElementById("contactForm");
const errEl = document.getElementById("contactErr");
const okEl = document.getElementById("contactOk");
const nameEl = document.getElementById("contactName");
const emailEl = document.getElementById("contactEmail");
const subjectEl = document.getElementById("contactSubject");
const messageEl = document.getElementById("contactMessage");
const sendBtn = document.getElementById("contactSendBtn");

async function readErrorFromResponse(res) {
  var text = await res.text();
  var detail = text.slice(0, 600) || "Request failed.";
  try {
    var j = JSON.parse(text);
    if (j && typeof j.detail === "string") detail = j.detail;
    else if (j && j.detail != null) detail = JSON.stringify(j.detail);
  } catch (_) {
    /* ignore */
  }
  return { status: res.status, detail: detail };
}

function openMailtoFallback(name, email, subject, msg) {
  const to = getSupportEmail();
  const fullSubject = subject ? `BalanceWhiz: ${subject}` : "BalanceWhiz: Contact Us";
  const body = `Name: ${name}\n` + `Email: ${email}\n\n` + `${msg}\n`;
  window.location.href = buildMailtoUrl({ to, subject: fullSubject, body });
}

if (form) {
  form.addEventListener("submit", async function (e) {
    e.preventDefault();
    setErr(errEl, "");
    setOk(okEl, false);
    hideContactTroubleshoot();

    const name = String((nameEl && nameEl.value) || "").trim();
    const email = String((emailEl && emailEl.value) || "").trim();
    const subject = String((subjectEl && subjectEl.value) || "").trim() || "General question";
    const msg = String((messageEl && messageEl.value) || "").trim();

    if (!name) {
      setErr(errEl, "Please add your name so we know who we're replying to.");
      hideContactTroubleshoot();
      return;
    }
    if (!email) {
      setErr(errEl, "Please add an email address so we can reply.");
      hideContactTroubleshoot();
      return;
    }
    if (!msg) {
      setErr(errEl, "Tell us a bit about what we can help with.");
      hideContactTroubleshoot();
      return;
    }

    const supportEmail = getSupportEmail();
    const friendlyError =
      "We couldn't send your message right now. Please try again in a moment, or email us directly at " +
      supportEmail + ".";

    const apiBase = getApiBase();
    const sendLabel = "Send message";
    if (sendBtn) {
      sendBtn.disabled = true;
      sendBtn.textContent = "Sending…";
    }

    try {
      if (apiBase) {
        var ctrl = new AbortController();
        var tid = setTimeout(function () {
          ctrl.abort();
        }, 36000);
        var res;
        try {
          res = await fetch(apiBase + "/api/public/contact", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name: name, email: email, subject: subject, message: msg }),
            credentials: "omit",
            signal: ctrl.signal,
          });
        } finally {
          clearTimeout(tid);
        }
        if (res.ok) {
          form.reset();
          if (sendBtn) sendBtn.disabled = true;
          setOk(
            okEl,
            true,
            "Thanks — your message has been sent. We'll reply to " + email + " within 1–2 business days."
          );
          hideContactTroubleshoot();
          return;
        }
        if (res.status === 503) {
          // Server can't send mail right now → keep things calm, still open mailto.
          showContactTroubleshootFromApi(503, "");
          setErr(errEl, friendlyError);
          openMailtoFallback(name, email, subject, msg);
          return;
        }
        var errInfo = await readErrorFromResponse(res);
        setErr(errEl, friendlyError);
        showContactTroubleshootFromApi(errInfo.status, errInfo.detail);
        return;
      }

      hideContactTroubleshoot();
      openMailtoFallback(name, email, subject, msg);
    } catch (err) {
      setErr(errEl, friendlyError);
      if (err && err.name === "AbortError") {
        showContactTroubleshootTimeout();
      } else {
        showContactTroubleshootNetwork();
      }
      openMailtoFallback(name, email, subject, msg);
    } finally {
      if (sendBtn) {
        sendBtn.textContent = sendLabel;
        // Re-run validation so button reflects current field state.
        try {
          var ev = new Event("input");
          if (nameEl) nameEl.dispatchEvent(ev);
        } catch (_) {
          sendBtn.disabled = false;
        }
      }
    }
  });
}
